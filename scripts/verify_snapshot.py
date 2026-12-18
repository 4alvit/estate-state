#!/usr/bin/env python3
"""Check the whole snapshot against its own contract, and say what is in it.

The push is the last act of a pass, so this runs before it: a tree that fails its own
schema never reaches a reader, and a half-written tree is not a smaller truth.

    python3 scripts/verify_snapshot.py .
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import estate_state as state  # noqa: E402


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    root = Path(argv[0] if argv else ".").resolve()
    manifest = json.loads((root / "state" / "manifest.json").read_text())
    levers = json.loads((root / "state" / "levers.json").read_text())
    try:
        counts = state.verify_tree(root)
    except state.Refusal as refusal:
        print("::error title=Refused::%s" % refusal)
        return 1
    print("snapshot at %s: %d run(s) across %d partition(s), %d lever(s), %d unreadable "
          "section(s), generated %s"
          % (root, sum(partition["runs"] for partition in manifest.get("partitions") or []),
             counts["partitions"], len(levers.get("levers") or []),
             len(levers.get("unreadable") or []), manifest.get("generated_at")))
    for entry in levers.get("unreadable") or []:
        print("  unreadable: %s %s -> HTTP %s (%s)"
              % (entry["scope"], entry["endpoint"], entry["status"], entry["detail"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
