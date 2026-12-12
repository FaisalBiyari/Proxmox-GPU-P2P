#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Read-only private archive of historical GitHub release assets and Actions artifacts.

Run as an unprivileged repository administrator on a trusted workstation.
Never extracts, executes, uploads or deletes evidence; never changes visibility.
A successful receipt attests only to the GitHub-reported sizes and digests.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

REPO = "FaisalBiyari/Proxmox-GPU-P2P"
BASE = f"repos/{REPO}"
TAG = "v1.0.0"
TAG_SHA = "3773a0821fd4848bdde92ac75f275e2a5351b75f"
RELEASE_ID = 460922916
SHA = re.compile(r"sha256:[0-9a-f]{64}\Z")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def api(endpoint, *, output=None, paginate=False, binary=False):
    argv = ["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint]
    if paginate:
        argv += ["--paginate", "--slurp"]
    if binary:
        argv += ["-H", "Accept: application/octet-stream"]
    return subprocess.run(argv, check=True, timeout=180, stderr=subprocess.PIPE,
                          stdout=subprocess.PIPE if output is None else output).stdout


def write_json(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def destination(path):
    require(os.geteuid() != 0, "run unprivileged")
    require(path.is_absolute() and ".." not in path.parts,
            "use an absolute new directory beneath a private parent")
    parent = path.parent
    require(parent.resolve(strict=True) == parent, "parent path must not contain symlinks")
    info = parent.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700,
            "parent must be an owned 0700 directory")
    path.mkdir(mode=0o700, exist_ok=False)
    require(stat.S_IMODE(path.stat().st_mode) == 0o700, "unsafe archive directory mode")
    return path


def entries(pages):
    require(isinstance(pages, list) and pages, "missing artifact inventory")
    require(all(isinstance(p, dict) and isinstance(p.get("artifacts"), list)
                for p in pages), "invalid artifact inventory page")
    items = [item for page in pages for item in page["artifacts"]]
    require(all(isinstance(x, dict) and type(x.get("id")) is int and x["id"] > 0
                and type(x.get("expired")) is bool
                and isinstance(x.get("expires_at"), str) for x in items),
            "invalid artifact identity or expiry")
    require(len({x["id"] for x in items}) == len(items), "duplicate artifact ID")
    require(all(type(p.get("total_count")) is int and p["total_count"] == len(items)
                for p in pages), "incomplete or changing paginated inventory")
    return sorted((x for x in items if not x["expired"]), key=lambda x: (x["expires_at"], x["id"]))


def verify_file(path, expected_size, expected_digest):
    require(type(expected_size) is int and expected_size >= 0, "invalid expected size")
    require(isinstance(expected_digest, str) and SHA.fullmatch(expected_digest),
            "missing or unsupported GitHub digest")
    require(path.stat().st_size == expected_size, "download size mismatch")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    actual = "sha256:" + digest.hexdigest()
    require(actual == expected_digest, "download digest mismatch")
    return actual


def save_item(root, item, kind, request=api):
    ident = item.get("id")
    require(type(ident) is int and ident > 0, "invalid evidence ID")
    require(kind in ("artifact", "release-asset"), "invalid evidence kind")
    if kind == "artifact":
        endpoint = f"{BASE}/actions/artifacts/{ident}/zip"
        size = item.get("size_in_bytes")
        suffix = ".zip"
    else:
        endpoint = f"{BASE}/releases/assets/{ident}"
        size = item.get("size")
        suffix = ".bin"
    name = f"{kind}-{ident}{suffix}"
    final = root / name
    partial = root / (name + ".partial")
    require(not final.exists(), "evidence destination exists")
    record = {"kind": kind, "id": ident, "name": item.get("name"),
              "expected_size": size, "expected_digest": item.get("digest"),
              "verified": False}
    try:
        with partial.open("xb") as stream:
            request(endpoint, output=stream, binary=True)
            stream.flush()
            os.fsync(stream.fileno())
        record["actual_digest"] = verify_file(partial, size, item.get("digest"))
        # The destination is new and private; never replace an existing archive.
        os.link(partial, final)
        partial.unlink()
        record.update(verified=True, file=name)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Keep partial/unverified bytes privately, never as verified evidence.
        record["error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        if partial.exists():
            record["unverified_file"] = partial.name
    return record


def archive(root, request=api):
    pages = json.loads(request(f"{BASE}/actions/artifacts?per_page=100", paginate=True))
    write_json(root / "artifact-inventory.json", pages)
    artifacts = entries(pages)
    records = []
    for item in artifacts:
        record = save_item(root, item, "artifact", request)
        records.append(record)
        write_json(root / f"receipt-artifact-{item['id']}.json", record)
        print(f"artifact {item['id']}: {'verified' if record['verified'] else 'UNVERIFIED'}", flush=True)
    # Expiring artifacts are archived before the legacy release.
    release = json.loads(request(f"{BASE}/releases/tags/{TAG}"))
    tag = json.loads(request(f"{BASE}/git/ref/tags/{TAG}"))
    write_json(root / "release.json", release)
    write_json(root / "tag.json", tag)
    require(release.get("id") == RELEASE_ID and release.get("tag_name") == TAG
            and tag.get("object", {}).get("type") == "commit"
            and tag.get("object", {}).get("sha") == TAG_SHA,
            "historical release/tag identity changed; review before proceeding")
    assets = release.get("assets")
    require(isinstance(assets, list) and all(isinstance(x, dict)
            and type(x.get("id")) is int and x["id"] > 0 for x in assets),
            "invalid release asset inventory")
    require(len({x["id"] for x in assets}) == len(assets), "duplicate release asset ID")
    require({x["id"] for x in assets} == {801513247, 801513216},
            "historical asset inventory changed; review missing or additional assets")
    for item in assets:
        record = save_item(root, item, "release-asset", request)
        records.append(record)
        write_json(root / f"receipt-release-asset-{item['id']}.json", record)
        print(f"release asset {item['id']}: {'verified' if record['verified'] else 'UNVERIFIED'}", flush=True)
    complete = all(record["verified"] for record in records)
    write_json(root / "receipt.json", {"repository": REPO, "tag": TAG, "tag_sha": TAG_SHA,
               "scope": "download bytes versus GitHub metadata only; no source correspondence or clearance",
               "complete": complete, "records": records})
    return complete


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    root = destination(args.destination)
    complete = archive(root)
    print("ARCHIVE VERIFIED" if complete else "ARCHIVE INCOMPLETE; DO NOT DELETE EVIDENCE")
    return 0 if complete else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        print("ARCHIVE REFUSE: " + (str(exc) if isinstance(exc, ValueError)
                                   else type(exc).__name__), file=sys.stderr)
        sys.exit(1)
