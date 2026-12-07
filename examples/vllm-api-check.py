#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check localhost vLLM API authentication and model readiness without logging secrets."""
import argparse
import http.client
import importlib.util
import json
import os
from pathlib import Path
import sys

spec = importlib.util.spec_from_file_location(
    "serve_policy", Path(__file__).resolve().with_name("vllm-tp4-serve.py"))
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)

MAX_BODY = 1024 * 1024


def request(port, token=None):
    # Direct loopback connection; no proxy environment, redirects, or URL input.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        headers = {"Accept": "application/json"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        conn.request("GET", "/v1/models", headers=headers)
        response = conn.getresponse()
        body = response.read(MAX_BODY + 1)
        policy.require(len(body) <= MAX_BODY, "oversized model-list response")
        return response.status, body
    finally:
        conn.close()


def verify(port, key, name, requester=request):
    code, _ = requester(port)
    policy.require(code == 401, f"missing-key request must return 401, got {code}")
    # Use an unrelated dummy, guaranteed not to equal the real key.
    wrong = "A" * 32 if key != "A" * 32 else "B" * 32
    code, _ = requester(port, wrong)
    policy.require(code == 401, f"invalid-key request must return 401, got {code}")
    code, body = requester(port, key)
    policy.require(code == 200, f"authenticated model-list request must return 200, got {code}")
    data = json.loads(body)
    policy.require(isinstance(data, dict) and isinstance(data.get("data"), list)
                   and any(isinstance(item, dict) and item.get("id") == name
                           for item in data["data"]), "expected served model absent")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--api-key-file", required=True, type=Path)
    parser.add_argument("--port", default=8000, type=policy.integer(1024, 65535))
    parser.add_argument("--served-model-name", default="p2p-model", type=policy.model_name)
    args = parser.parse_args()
    policy.require(os.geteuid() != 0, "run as the dedicated serving user, not root")
    key = policy.private_key(args.api_key_file, os.geteuid())
    verify(args.port, key, args.served_model_name)
    print("VLLM API CHECK PASS: missing/invalid key rejected; authenticated model visible.")
    print("This checks /v1/models only, not other endpoints, inference, or transport.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (policy.Refuse, OSError, ValueError, http.client.HTTPException) as exc:
        # Don't emit response bodies, request headers, or JSON parse contents.
        print("VLLM API CHECK FAIL: " + (
            str(exc) if isinstance(exc, policy.Refuse) else type(exc).__name__),
            file=sys.stderr)
        sys.exit(1)
