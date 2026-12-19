#!/usr/bin/env python3
"""Runs the Python tests and reports what our changes broke.

  scripts/test_server.py                    every test
  scripts/test_server.py tests/server/...   some folders or files

Each test file gets a process of its own, because tests that share one affect each other.
They are forked from one that has loaded the large libraries, which take longer than most tests.
Tests that fail run again in a new process, because some libraries crash in a forked one, and on
the upstream release we are based on. What fails there too does not count. Needs uv, and the compiled parts from packaging/macos/build.sh.
"""

import argparse
import contextlib
import gc
import hashlib
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BUILD = REPO / "build"
TIMES = BUILD / "test-times.json"
# Tests of a server that already runs somewhere, or of other products.
NOT_HERE = ("tests/api_test/", "tests/oc2ov_test/")
EXTRAS = ("test", "gemini", "mysql", "postgres", "reporting", "expiry")
FILE_TIMEOUT = 600
# Loaded once. Nothing of OpenViking, which reads the home folder while loading, and nothing
# that starts threads, like pandas: a process forked from one with threads can freeze.
LIBRARIES = """pytest pytest_asyncio numpy openai litellm lark_oapi google.genai fastapi
uvicorn volcenginesdkarkruntime sqlalchemy bs4 pdfplumber PIL tiktoken""".split()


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


def pytest_collection_modifyitems(items):
    """Keeps the tests asked for. Unlike arguments, these may be missing in a release."""
    if only := json.loads(os.environ.get("OPENVIKING_TEST_ONLY", "[]")):
        items[:] = [item for item in items if item.nodeid in only]


def pytest_collection_finish():
    """The garbage collector need not look through everything that was loaded again and again."""
    gc.collect()
    gc.freeze()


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


# A tree of files, and a test file or a test in it.
Test = tuple[Path, str]


def test_files(tree: Path, paths: list[str]) -> list[str]:
    found = set()
    for path in paths:
        full = tree / path
        if not full.exists():
            sys.exit(f"There is no {path}")
        files = full.rglob("test_*.py") if full.is_dir() else [full]
        found.update(str(file.relative_to(tree)) for file in files)
    return [file for file in found if not file.startswith(NOT_HERE)]


def start_file(
    tree: Path, pycache: Path, file: str, tests: list[str], home: Path, fresh: bool = False
) -> int:
    """Runs a test file, or some of its tests, in a process of its own."""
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
    if child := os.fork():
        return child
    code = 70
    try:
        os.setsid()
        signal.alarm(FILE_TIMEOUT)
        with open(home / "output", "wb") as output:
            os.dup2(output.fileno(), 1)
            os.dup2(output.fileno(), 2)
        os.chdir(tree)
        scripts = str(Path(__file__).resolve().parent)
        os.environ |= {
            "HOME": str(home),
            "PYTHONPATH": os.pathsep.join([str(tree), scripts]),
            # Without saved bytecode, every process would compile everything again.
            "PYTHONPYCACHEPREFIX": str(pycache),
            "OPENVIKING_TEST_RESULTS": str(home / "results"),
            "OPENVIKING_TEST_ONLY": json.dumps(tests),
        }
        sys.pycache_prefix = str(pycache)
        sys.path[:] = [str(tree), scripts, *(path for path in sys.path if path != scripts)]
        arguments = ["-q", "-o", "addopts=", "-p", "no:cacheprovider", "-p", "test_server"]
        arguments += ["--basetemp", str(home / "tmp"), file]
        if fresh:
            os.execv(sys.executable, [sys.executable, "-m", "pytest", *arguments])
        sys.argv = ["pytest", *arguments]
        import pytest

        code = int(pytest.main(arguments))
        sys.stdout.flush()
        sys.stderr.flush()
    except BaseException:
        import traceback

        traceback.print_exc()
        sys.stderr.flush()
    finally:
        os._exit(code)


def result(file: str, home: Path, status: int) -> tuple[dict[str, str], int]:
    """Why each failed test failed, and how many passed."""
    results = home / "results"
    lines = results.read_text().splitlines() if results.exists() else []
    reported = [json.loads(line) for line in lines]
    failed = {test: why for test, why in reported if why is not None}
    passed = len({test for test, _ in reported} - failed.keys())
    code = os.waitstatus_to_exitcode(status)
    # 0 and 1: it ran to the end, 2: it could not be loaded, 5: nothing to run.
    if code not in (0, 1, 2, 5) or (code == 2 and not failed):
        output = (home / "output").read_text(errors="replace")
        output = (
            output[max(0, output.rfind("Fatal Python error")) :][:3000]
            if code < 0
            else output[-3000:]
        )
        late = code == -signal.SIGALRM
        failed[file] = f"Not finished after {FILE_TIMEOUT} seconds\n{output}" if late else output
    return failed, passed


def run(work: dict[Test, list[str]], jobs: int, fresh: bool = False) -> tuple[dict[Test, str], int]:
    """Runs these tests of these files, or all tests where none are named."""
    times = json.loads(TIMES.read_text()) if TIMES.exists() else {}
    # The longest first, so that none is left over at the end.
    waiting = sorted(work, key=lambda one: times.get(one[1], 5))
    running, failed, passed, finished = {}, {}, 0, 0
    try:
        while waiting or running:
            while waiting and len(running) < jobs:
                tree, file = waiting.pop()
                home = Path(tempfile.mkdtemp(prefix="openviking-tests-"))
                child = start_file(
                    tree, BUILD / "test-pycache", file, work[tree, file], home, fresh
                )
                running[child] = tree, file, home, time.monotonic()
            child, status = os.wait()
            tree, file, home, started = running.pop(child)
            broken, count = result(file, home, status)
            shutil.rmtree(home, ignore_errors=True)
            if not work[tree, file]:
                times[file] = round(time.monotonic() - started, 1)
            failed |= {(tree, test): why for test, why in broken.items()}
            passed += count
            finished += 1
            if sys.stdout.isatty():
                print(f"\r{finished} of {len(work)} files", end="", flush=True)
    finally:
        for child, (_, _, home, _) in running.items():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child, signal.SIGKILL)
            shutil.rmtree(home, ignore_errors=True)
        TIMES.write_text(json.dumps(times, indent=0, sort_keys=True))
    if sys.stdout.isatty():
        print()
    return failed, passed


def upstream_release() -> Path:
    """The files of the upstream release that our branch is based on."""
    find = ["git", "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*"]
    release = subprocess.run(find, cwd=REPO, check=True, capture_output=True, text=True)
    tree = BUILD / "test-release" / release.stdout.strip()
    if not tree.exists():
        shutil.rmtree(tree.parent, ignore_errors=True)
        new = tree.with_name(f"{tree.name}.new")
        new.mkdir(parents=True)
        pack = ["git", "archive", tree.name]
        archive = subprocess.run(pack, cwd=REPO, check=True, stdout=subprocess.PIPE)
        subprocess.run(["tar", "x", "-C", new], input=archive.stdout, check=True)
        new.rename(tree)
    add_compiled_parts(tree)
    return tree


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("paths", nargs="*", default=["tests"])
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    options = parser.parse_args()
    started = time.monotonic()
    python = environment()
    if os.environ.get("OPENVIKING_TEST_PROCESS") != "1":
        # Again with the packages the tests use, and without the user's own settings.
        env = {
            key: os.environ[key] for key in ("PATH", "LANG", "TMPDIR", "HOME") if key in os.environ
        }
        env |= {
            "OPENVIKING_TEST_PROCESS": "1",
            "PYTHONPYCACHEPREFIX": str(BUILD / "test-pycache"),
            # macOS ends a forked process that uses some of its frameworks otherwise.
            "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
        }
        os.execve(python, [str(python), __file__, *sys.argv[1:]], env)
    os.environ["HOME"] = os.environ.get("TMPDIR", "/tmp")  # Libraries must not see the user's.
    os.nice(5)  # Whoever uses the computer goes first.
    # Otherwise LiteLLM asks macOS for its proxies, which starts threads.
    os.environ["no_proxy"] = "localhost"
    for library in LIBRARIES:
        importlib.import_module(library)
    del os.environ["no_proxy"]
    del os.environ["OPENVIKING_TEST_PROCESS"]

    add_compiled_parts(REPO)
    failed, passed = run({(REPO, f): [] for f in test_files(REPO, options.paths)}, options.jobs)
    release = upstream_release()
    # What failed there, which stays the same.
    record = release.with_name(f"{release.name}.failed.json")
    upstream = set(json.loads(record.read_text())) if record.exists() else set()
    first = {test: why for (_, test), why in failed.items() if test not in upstream}
    repeat: dict[Test, list[str]] = {}
    for test in first:
        file = test.partition("::")[0]
        for tree in (REPO, release):
            if (tree / file).exists():
                repeat.setdefault((tree, file), []).append(test)
    # All of a file that could not run to its end.
    repeat = {one: [] if one[1] in tests else tests for one, tests in repeat.items()}
    again, _ = run(repeat, options.jobs, fresh=True)
    # Only what fails in both, so that chance does not excuse a test for good.
    upstream |= {test for test in first if (REPO, test) in again and (release, test) in again}
    record.write_text(json.dumps(sorted(upstream), indent=0))
    # Some tests depend on luck, upstream too. Ours fail every time.
    for _ in range(2):
        suspects = {test for tree, test in again if tree == REPO} - upstream
        repeat = {one: tests for one, tests in repeat.items() if one[0] == REPO}
        repeat = {one: tests for one, tests in repeat.items() if suspects & {one[1], *tests}}
        still, _ = run(repeat, options.jobs, fresh=True)
        again = {one: why for one, why in again.items() if one[1] not in suspects or one in still}
    ours = {}
    for test, why in sorted(first.items()):
        if (REPO, test) not in again:
            telling = ("E  ", "Fatal Python error", "Not finished")
            reason = [line for line in why.splitlines() if line.startswith(telling)] or [why[-300:]]
            print(f"Does not always fail, so it is not counted: {test}")
            print(f"  {reason[0][:300]}")
        elif test not in upstream:
            ours[test] = again[REPO, test]
    for test, why in ours.items():
        print(f"\n=== {test}\n{why}")
    print(
        f"\n{passed} passed, {len(ours)} failed because of our changes, "
        f"{len(failed) - len(ours)} others ({time.monotonic() - started:.0f} s)"
    )
    sys.exit(bool(ours))


if __name__ == "__main__":
    main()
