"""Runs every import found in OpenViking's source, including ones inside functions.

Usage: check_imports.py <source root> <report>   (run with the interpreter to test)
Writes one line per import that fails, so two environments can be compared.
"""

import ast
import contextlib
import importlib
import io
import sys
import warnings
from pathlib import Path

root, report = Path(sys.argv[1]), Path(sys.argv[2])
warnings.simplefilter("ignore")
wanted: set[tuple[str, str]] = set()
for package in ("openviking", "openviking_cli"):
    for path in (root / package).rglob("*.py"):
        parts = path.relative_to(root).with_suffix("").parts
        module = parts[:-1] if parts[-1] == "__init__" else parts
        parent = parts[:-1]
        wanted.add((".".join(module), ""))
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                wanted.update((a.name, "") for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = parent[: len(parent) - node.level + 1] if node.level else ()
                name = ".".join([*base, *([node.module] if node.module else [])])
                wanted.update((name, a.name) for a in node.names)

failures = []
for module, name in sorted(wanted):
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            found = importlib.import_module(module)
            if name and name != "*" and not hasattr(found, name):
                importlib.import_module(f"{module}.{name}")
    except BaseException as error:
        failures.append(f"{module} {name}: {type(error).__name__}: {error}".replace("\n", " "))
report.write_text("\n".join(failures) + "\n")
print(f"{len(wanted)} imports, {len(failures)} fail, {len(sys.modules)} modules loaded")
