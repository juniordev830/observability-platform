"""Refresh only the generated import edges in the README."""
import argparse
import ast
from pathlib import Path
import re
import sys

START = "    %% import-map:start\n"
END = "    %% import-map:end\n"
NODE_IDS = {"server": "A", "telemetry": "B", "monitoring": "C"}
STEM = re.compile(r"[A-Za-z_][A-Za-z_0-9]*\Z")


def imports(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0]
        elif isinstance(node, ast.Import):
            yield from (alias.name.split(".")[0] for alias in node.names)


def update(readme, sources):
    if readme.count(START) != 1 or readme.count(END) != 1:
        raise ValueError("expected exactly one pair of import-map markers")
    before, rest = readme.split(START)
    if END not in rest:
        raise ValueError("import-map markers out of order")
    _, after = rest.split(END)
    edges = sorted({(origin, target) for origin, code in sources.items()
                    for target in imports(code)
                    if target in sources and origin != target
                    and STEM.fullmatch(origin) and STEM.fullmatch(target)})
    names = sorted({name for edge in edges for name in edge if name not in NODE_IDS})
    ids = NODE_IDS | {name: f"MOD_{i}" for i, name in enumerate(names)}
    nodes = [f'    {ids[name]}("Módulo local<br/>{name}.py")\n'
             for name in names]
    arrows = [f'    {ids[a]} -->|"importa"| {ids[b]}\n' for a, b in edges]
    return before + START + "".join(nodes + arrows) + END + after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check without writing")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    readme = root / "README.md"
    try:
        original = readme.read_bytes().decode("utf-8")
        sources = {p.stem: p.read_text(encoding="utf-8")
                   for p in root.glob("*.py")
                   if not p.name.startswith("test_") and not p.is_symlink() and p.is_file() and STEM.fullmatch(p.stem)}
        if not NODE_IDS.keys() <= sources.keys():
            raise ValueError("mapped entry points changed; review the diagram manually")
        result = update(original, sources).encode("utf-8")
    except (SyntaxError, ValueError, OSError) as exc:
        parser.exit(2, f"architecture map: {exc}\n")
    if result == original.encode("utf-8"):
        return 0
    if args.check:
        print("Run python tools/update_architecture.py to refresh the map.", file=sys.stderr)
        return 1
    readme.write_bytes(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
