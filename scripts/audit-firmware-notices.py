#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Inventory notices in the exact SeaBIOS source tree for human review.

This is evidence collection, NOT a license classifier or redistribution
authorization. A file without a matching line can still be copyrighted.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

BASE = "b52ca86e094d19b58e2304417787e96b940e39c6"
NOTICE = re.compile(
    r"copyright|SPDX-License-Identifier|license|licence|public domain|"
    r"all rights reserved|permission is hereby|redistribution and use|"
    r"special exception|derived from|based on|written by|original author",
    re.IGNORECASE,
)


def inventory(root, source_tree=None):
    root = root.resolve(strict=True)
    base = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()
    if base != BASE:
        raise ValueError("unexpected upstream revision")
    source_tree = root if source_tree is None else source_tree.resolve(strict=True)
    files = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "-z"]
    ).split(b"\0")
    entries = []
    for name in files:
        if not name:
            continue
        rel = name.decode("utf-8")
        path = source_tree / rel
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"unexpected tracked object: {rel}")
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        matches = []
        if text is not None:
            for i, line in enumerate(text.splitlines(), 1):
                if NOTICE.search(line):
                    matches.append({"line": i, "text": line.strip()})
        entries.append({"path": rel, "sha256": hashlib.sha256(raw).hexdigest(),
                        "text": text is not None, "notice_matches": matches})
    return {"upstream_commit": base, "tracked_files": len(entries),
            "review_required": True, "files": entries}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tree", type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--source-tree", type=Path, help="reviewed exported and patched tree; tracked paths from pinned checkout")
    args = p.parse_args()
    report = inventory(args.tree, args.source_tree)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
        f.write("\n")
    files = report["files"]
    print(f"NOTICE INVENTORY: {len(files)} tracked files; "
          f"{sum(bool(x['notice_matches']) for x in files)} with matching lines; "
          "human review required")
    for e in files:
        if not e["notice_matches"]:
            print(f"NO MATCH (not a license conclusion): {e['path']}")
            continue
        # Full report retains all matching lines and file hashes. Keep CI
        # console concise: show likely terms/attribution in the first 80 lines.
        lines = [m["text"] for m in e["notice_matches"] if m["line"] <= 80]
        if lines and e["path"] not in ("COPYING", "COPYING.LESSER"):
            print(e["path"] + ": " + " | ".join(lines))
    print("NOTICE INVENTORY COMPLETE; NO AUTOMATED LEGAL CLEARANCE")


if __name__ == "__main__":
    main()
