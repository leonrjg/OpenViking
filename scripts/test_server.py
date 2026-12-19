#!/usr/bin/env python3
"""Runs the Python tests and reports what our changes broke.

  scripts/test_server.py                    every test
  scripts/test_server.py tests/server/...   some folders or files
  scripts/test_server.py --record v0.5.9    after merging an upstream release: record which
                                            tests fail on that release itself

Each test file gets a process of its own, because tests that share one affect each other.
Tests in tests/known-failures.txt failed on the plain upstream release too, and do not
count. Needs uv, and the compiled parts from packaging/macos/build.sh.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BUILD = REPO / "build"
KNOWN = REPO / "tests/known-failures.txt"
TIMES = BUILD / "test-times.json"
# Tests of a server that already runs somewhere, or of other products.
NOT_HERE = ("tests/api_test/", "tests/oc2ov_test/")
EXTRAS = ("test", "gemini", "mysql", "postgres", "reporting", "expiry")
FILE_TIMEOUT = 600


def pytest_runtest_logreport(report):
    """This file is also the pytest plugin that writes down each result."""
    if report.failed:
        why = report.longreprtext[-3000:]
    elif getattr(report, "when", None) == "call" and report.passed:
        why = None
    else:
        return
    with open(os.environ["OPENVIKING_TEST_RESULTS"], "a") as f:
        f.write(json.dumps([report.nodeid, why]) + "\n")


def pytest_collectreport(report):
    if report.failed:
        pytest_runtest_logreport(report)


def environment() -> Path:
    """A virtual environment with every package the tests use, kept between runs."""
    folder = BUILD / "test-env"
    lock = hashlib.sha256((REPO / "uv.lock").read_bytes() + repr(EXTRAS).encode()).hexdigest()
    stamp = folder / ".lock"
    if not stamp.exists() or stamp.read_text() != lock:
        print("Setting up the packages for the tests...", flush=True)
        shutil.rmtree(folder, ignore_errors=True)
        BUILD.mkdir(exist_ok=True)
        wanted = BUILD / "test-requirements.txt"
        extras = [part for extra in EXTRAS for part in ("--extra", extra)]
        export = ["uv", "export", "-q", "--frozen", "--no-dev", "--no-emit-project"]
        export += ["--no-emit-workspace", "--format", "requirements-txt", "-o", str(wanted)]
        subprocess.run([*export, *extras], cwd=REPO, check=True)
        subprocess.run(["uv", "venv", "-q", "--python", "3.13", folder], cwd=REPO, check=True)
        install = ["uv", "pip", "install", "-q", "--python", folder / "bin/python"]
        install += ["--require-hashes", "--only-binary", ":all:", "--no-binary", "sgmllib3k"]
        subprocess.run([*install, "-r", wanted], cwd=REPO, check=True)
        stamp.write_text(lock)
    return folder / "bin/python"


def add_compiled_parts(tree: Path) -> None:
    wheels = list((BUILD / "macos/wheel").glob("*.whl"))
    if not wheels:
        sys.exit("The compiled parts are missing. Run packaging/macos/build.sh first.")
    with zipfile.ZipFile(wheels[0]) as wheel:
        for info in wheel.infolist():
            target = tree / info.filename
            if target.suffix == ".so" and (
                not target.exists() or target.stat().st_size != info.file_size
            ):
                wheel.extract(info, tree)


def test_files(tree: Path, paths: list[str]) -> list[str]:
    found = set()
    for path in paths:
        full = tree / path
        if not full.exists():
            sys.exit(f"There is no {path}")
        files = full.rglob("test_*.py") if full.is_dir() else [full]
        found.update(str(file.relative_to(tree)) for file in files)
    return [file for file in found if not file.startswith(NOT_HERE)]


def run_file(
    python: Path, tree: Path, pycache: Path, file: str
) -> tuple[str, float, dict[str, str], int]:
    """The seconds it took, why each failed test failed, and how many passed."""
    with tempfile.TemporaryDirectory(prefix="openviking-tests-") as name:
        home = Path(name)
        model = {"provider": "openai", "api_key": "test"}
        (home / ".openviking").mkdir()
        (home / ".openviking/ov.conf").write_text(
            json.dumps(
                {
                    "storage": {"workspace": str(home / "data")},
                    "embedding": {"dense": {**model, "model": "text-embedding-3-small"}},
                    "vlm": {**model, "model": "test"},
                }
            )
        )
        results = home / "results"
        env = {key: os.environ[key] for key in ("PATH", "LANG", "TMPDIR") if key in os.environ}
        env |= {
            "HOME": str(home),
            "PYTHONPATH": os.pathsep.join([str(tree), str(Path(__file__).parent)]),
            # Without saved bytecode, every process would compile everything again.
            "PYTHONPYCACHEPREFIX": str(pycache),
            "OPENVIKING_TEST_RESULTS": str(results),
        }
        command = [python, "-m", "pytest", "-q", "-o", "addopts=", "-p", "no:cacheprovider"]
        command += ["-p", "test_server", "--basetemp", home / "tmp", file]
        started = time.monotonic()
        try:
            done = subprocess.run(
                command, cwd=tree, env=env, capture_output=True, timeout=FILE_TIMEOUT
            )
            output = (done.stdout + done.stderr).decode(errors="replace")
            code = done.returncode
        except subprocess.TimeoutExpired:
            output, code = f"Not finished after {FILE_TIMEOUT} seconds", -1
        lines = results.read_text().splitlines() if results.exists() else []
        reported = [json.loads(line) for line in lines]
        failed = {test: why for test, why in reported if why is not None}
        passed = len({test for test, _ in reported} - failed.keys())
        # 0 and 1: it ran to the end, 2: it could not be loaded, 5: nothing to run.
        if code not in (0, 1, 2, 5) or (code == 2 and not failed):
            failed[file] = output[-3000:]
        return file, time.monotonic() - started, failed, passed


def run(python: Path, tree: Path, files: list[str], jobs: int) -> tuple[dict[str, str], int]:
    times = json.loads(TIMES.read_text()) if TIMES.exists() else {}
    # The longest first, so that none is left over at the end.
    files = sorted(files, key=lambda file: -times.get(file, 5))
    failed, passed = {}, 0
    show = sys.stdout.isatty()
    pycache = BUILD / "test-pycache"
    with ThreadPoolExecutor(jobs) as pool:
        running = [pool.submit(run_file, python, tree, pycache, file) for file in files]
        for number, done in enumerate(as_completed(running), 1):
            file, seconds, broken, count = done.result()
            times[file] = round(seconds, 1)
            TIMES.write_text(json.dumps(times, indent=0, sort_keys=True))
            failed |= broken
            passed += count
            if show:
                print(f"\r{number} of {len(files)} files", end="", flush=True)
    if show:
        print()
    return failed, passed


def record(python: Path, release: str, jobs: int) -> None:
    with tempfile.TemporaryDirectory(prefix="openviking-release-") as name:
        tree = Path(name) / "tree"
        tree.mkdir()
        archive = subprocess.Popen(["git", "archive", release], cwd=REPO, stdout=subprocess.PIPE)
        subprocess.run(["tar", "x", "-C", tree], stdin=archive.stdout, check=True)
        if archive.wait():
            sys.exit(f"There is no release {release}")
        add_compiled_parts(tree)
        failed, passed = run(python, tree, test_files(tree, ["tests"]), jobs)
        shutil.rmtree(BUILD / "test-pycache" / tree.resolve().relative_to("/"), ignore_errors=True)
    KNOWN.write_text(
        f"# Tests that fail on the plain upstream release {release}, as recorded by\n"
        "# scripts/test_server.py --record. They are not ours, so they do not count.\n"
        + "".join(f"{test}\n" for test in sorted(failed))
    )
    print(f"{release}: {passed} passed, {len(failed)} failed and recorded")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("paths", nargs="*", default=["tests"])
    parser.add_argument("--record", metavar="RELEASE")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 4) - 2))
    options = parser.parse_args()
    started = time.monotonic()
    python = environment()
    if options.record:
        return record(python, options.record, options.jobs)

    add_compiled_parts(REPO)
    failed, passed = run(python, REPO, test_files(REPO, options.paths), options.jobs)
    lines = KNOWN.read_text().splitlines() if KNOWN.exists() else []
    known = {line for line in lines if line and not line.startswith("#")}
    ours = {test: why for test, why in failed.items() if test not in known}
    if ours:
        # Once more with nothing else running, to tell a busy computer from a mistake.
        again, _ = run(python, REPO, sorted({test.partition("::")[0] for test in ours}), 1)
        for test in sorted(ours.keys() - again.keys()):
            print(f"Passed the second time, so it depends on timing: {test}")
        ours = {test: again[test] for test in ours if test in again}
    for test, why in sorted(ours.items()):
        print(f"\n=== {test}\n{why}")
    print(
        f"\n{passed} passed, {len(ours)} failed because of our changes, "
        f"{len(failed.keys() & known)} fail upstream too ({time.monotonic() - started:.0f} s)"
    )
    sys.exit(bool(ours))


if __name__ == "__main__":
    main()
