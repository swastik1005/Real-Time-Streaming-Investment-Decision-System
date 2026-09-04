"""CI guard: agents may not reach past the MCP/port boundary.

Claiming agents access data "exclusively through tools" and leaving a direct
database or bus import in place is the easiest claim in this project to
falsify, so it is checked mechanically rather than by review.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WATCHED = REPO / "services" / "agents"
FORBIDDEN = {"pymongo", "montydb", "pathway", "confluent_kafka", "kafka"}
FORBIDDEN_PREFIXES = ("services.bus", "services.db")


def main() -> int:
    if not WATCHED.exists():
        print(f"nothing to check: {WATCHED} does not exist")
        return 0

    violations: list[str] = []
    for path in sorted(WATCHED.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                root = name.split(".")[0]
                if root in FORBIDDEN or name.startswith(FORBIDDEN_PREFIXES):
                    violations.append(
                        f"{path.relative_to(REPO)}:{node.lineno}: imports {name}"
                    )

    if violations:
        print("MCP BOUNDARY VIOLATION — agents must not import infrastructure directly:")
        for v in violations:
            print(f"  {v}")
        print(
            "\nAgents receive data through the app context and the LLM/tool layer. "
            "Adding an adapter must not open a back door."
        )
        return 1

    print(f"MCP boundary OK — no forbidden imports under {WATCHED.relative_to(REPO)}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
