from __future__ import annotations

import ast
from pathlib import Path


def main() -> int:
    silent: list[str] = []
    broad: list[str] = []
    silent_io: list[str] = []
    for path in Path("app").rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            print(f"Syntaxfehler: {path}:{exc.lineno}: {exc.msg}")
            return 1
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            type_name = node.type.id if isinstance(node.type, ast.Name) else ""
            is_exception = type_name == "Exception"
            if is_exception:
                broad.append(f"{path}:{node.lineno}")
                if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    silent.append(f"{path}:{node.lineno}")
            if type_name in {"OSError", "IOError", "PermissionError"} and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                silent_io.append(f"{path}:{node.lineno}")
    print(f"Breite Exception-Handler geprüft: {len(broad)}")
    if silent or silent_io:
        print("Nicht protokollierte allgemeine/I/O-Exception-Handler gefunden:")
        for item in [*silent, *silent_io]:
            print(f"  {item}")
        return 1
    print("OK: Keine stillen allgemeinen oder I/O-Exception-Handler im Anwendungscode.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
