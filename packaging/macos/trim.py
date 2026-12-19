"""Removes what the bundled server cannot reach. Usage: trim.py <python prefix>

Every path and line below is expected to exist. If a dependency update moves one,
this fails instead of quietly shipping a bigger or a broken app.
"""

import multiprocessing
import py_compile
import re
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

prefix = Path(sys.argv[1])
lib = prefix / "lib"
stdlib = lib / "python3.13"
site = stdlib / "site-packages"


def remove(path: Path) -> None:
    shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()


def keep_only(folder: Path, names: set[str]) -> None:
    children = {p.name: p for p in folder.iterdir()}
    if missing := names - children.keys():
        sys.exit(f"{folder} no longer has {sorted(missing)}")
    for name in children.keys() - names:
        remove(children[name])


def drop_lines(path: Path, pattern: str) -> None:
    text = path.read_text()
    new, count = re.subn(pattern, "", text, flags=re.M)
    if not count:
        sys.exit(f"{path}: nothing matches {pattern}")
    path.write_text(new)


# --- Python itself: no Tk, no development files, no package installer.
keep_only(prefix, {"bin", "lib"})
keep_only(prefix / "bin", {"python3.13"})
keep_only(lib, {"python3.13"})  # the interpreter is linked statically
for name in ("idlelib", "tkinter", "turtledemo", "ensurepip", "config-3.13-darwin", "pydoc_data"):
    remove(stdlib / name)
for path in [*stdlib.glob("lib-dynload/_tkinter*"), *site.glob("pip"), *site.glob("pip-*")]:
    remove(path)

# --- Volcengine SDK: 120 cloud products; only the model client and its core are used.
used = {"volcenginesdkcore", "volcenginesdkark", "volcenginesdkarkruntime"}
for path in site.glob("volcenginesdk*"):
    if path.name not in used:
        remove(path)

# --- VikingBot: needs an optional set of dependencies that the app does not include.
remove(site / "vikingbot")

# --- Babel: only used to ask whether a locale exists, which checks for the file.
for path in site.glob("babel/locale-data/*.dat"):
    path.write_bytes(b"")

# --- Lark/Feishu: keep the services that importing documents uses. The client and
# the package import all ~60 eagerly, so those lines go too.
lark = site / "lark_oapi"
services = {"authen", "bitable", "board", "docx", "drive", "wiki"}
keep_only(lark / "api", services | {"__init__.py"})
others = rf"(?!(?:{'|'.join(services)})\b)\w+"
drop_lines(lark / "api/__init__.py", rf"^from \. import {others}\n")
drop_lines(lark / "client.py", rf"^from \.api\.{others}\.service import \w+\n")
drop_lines(lark / "client.py", rf"^ +client\.{others} = \w+Service\(self\._config\)\n")
# Receiving events and app registration need the removed services.
drop_lines(lark / "__init__.py", r"^from \. import ws\n")
drop_lines(lark / "__init__.py", r"^from \.(?:card|event|scene)[\w.]* import (?:\([^)]*\)|.*)\n")
for name in ("ws", "scene", "channel"):
    remove(lark / name)
keep_only(
    lark / "event", {"__init__.py", "context.py", "processor.py"}
)  # the kept services use these

# --- Studio: fallback fonts for PDFs that use Chinese, Japanese or Korean text
# without embedding a font. The rest of Studio uses the system's fonts.
fonts = list(site.glob("openviking/web_studio/dist/assets/NotoSans*-Regular-*.otf"))
if len(fonts) != 4:
    sys.exit(f"Expected 4 fallback fonts in Studio, found {len(fonts)}")
for path in fonts:
    remove(path)

# --- Tests, type stubs, headers, C sources, installer records.
for path in list(site.rglob("*")):
    if not path.exists() or path.relative_to(site).parts[0].startswith("openviking"):
        continue
    if path.is_dir():
        if path.name in {"tests", "test", "SelfTest", "__pycache__"}:
            remove(path)
    elif path.suffix in {".pyi", ".pyx", ".pxd", ".h", ".c", ".cpp", ".map"} or (
        path.name in {"RECORD", "INSTALLER", "REQUESTED"} and path.parent.suffix == ".dist-info"
    ):
        remove(path)
if (site / "bin").is_dir():
    remove(site / "bin")

# --- Native code: Apple silicon only, without local symbols.
for path in prefix.rglob("*"):
    if path.suffix not in {".so", ".dylib"} or path.is_symlink():
        continue
    archs = subprocess.check_output(["lipo", "-archs", path], text=True).split()
    if "arm64" not in archs:
        sys.exit(f"{path} has no arm64 code")
    if len(archs) > 1:
        subprocess.run(["lipo", path, "-thin", "arm64", "-output", path], check=True)
    subprocess.run(["strip", "-x", path], check=True, stderr=subprocess.DEVNULL)

# --- Bytecode: compiled now, because the signed bundle must never change. Most
# packages ship only bytecode. These keep their source, since they, or code that
# inspects them, read it at run time; it is also what makes tracebacks useful.
with_source = {
    "openviking",
    "openviking_cli",
    "openviking_sdk",
    "scrapy",
    "itemadapter",
    "pydantic",
    "fastapi",
    "wrapt",
}
for path in list(stdlib.rglob("__pycache__")):
    remove(path)


def compile_source(path: Path) -> None:
    keep = site in path.parents and path.relative_to(site).parts[0] in with_source
    target = None if keep else str(path) + "c"
    try:
        py_compile.compile(
            str(path),
            cfile=target,
            dfile=str(path.relative_to(prefix)),
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )
    except py_compile.PyCompileError:
        return  # a template or a file for another Python version: ship it as it is
    if not keep:
        path.unlink()


# Forked, because spawned workers would run this whole file again.
with ProcessPoolExecutor(4, mp_context=multiprocessing.get_context("fork")) as pool:
    list(pool.map(compile_source, list(stdlib.rglob("*.py")), chunksize=64))
