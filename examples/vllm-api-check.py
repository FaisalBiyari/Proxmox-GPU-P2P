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

identity_spec = importlib.util.spec_from_file_location(
    "serve_identity", Path(__file__).resolve().with_name("serve_identity.py"))
identity = importlib.util.module_from_spec(identity_spec)
identity_spec.loader.exec_module(identity)

MAX_BODY = 1024 * 1024


def request(port, token=None, *, expected_identity, uid):
    # Direct loopback connection; no proxy environment, redirects, or URL input.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.connect()
        conn.auto_open = 0  # never silently reconnect after the ownership check
        identity.verify_connected(conn.sock, expected_identity, uid)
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


def unique_json(items):
    data = {}
    for k, v in items:
        policy.require(k not in data, "duplicate model response JSON key")
        data[k] = v
    return data


def reject_constant(value):
    raise policy.Refuse("nonfinite model response JSON constant")


def verify(port, key, name, requester):
    code, _ = requester(port)
    policy.require(code == 401, f"missing-key request must return 401, got {code}")
    # Use an unrelated dummy, guaranteed not to equal the real key.
    wrong = "A" * 32 if key != "A" * 32 else "B" * 32
    code, _ = requester(port, wrong)
    policy.require(code == 401, f"invalid-key request must return 401, got {code}")
    code, body = requester(port, key)
    policy.require(code == 200, f"authenticated model-list request must return 200, got {code}")
    data = json.loads(body, object_pairs_hook=unique_json, parse_constant=reject_constant)
    policy.require(isinstance(data, dict) and isinstance(data.get("data"), list)
                   and any(isinstance(item, dict) and item.get("id") == name
                           for item in data["data"]), "expected served model absent")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--api-key-file", required=True, type=Path)
    parser.add_argument("--server-identity", required=True,
                        help="trusted launch console SERVING_IDENTITY (boot-id:pid:start-ticks)")
    parser.add_argument("--port", default=8000, type=policy.integer(1024, 65535))
    parser.add_argument("--served-model-name", default="p2p-model", type=policy.model_name)
    args = parser.parse_args()
    policy.require(os.geteuid() != 0, "run as the dedicated serving user, not root")
    uid = os.geteuid()
    identity.assert_process(args.server_identity, uid)
    key = policy.private_key(args.api_key_file, uid)
    verify(args.port, key, args.served_model_name,
           lambda port, token=None: request(port, token, expected_identity=args.server_identity, uid=uid))
    print("VLLM API CHECK PASS: missing/invalid key rejected; authenticated model visible.")
    print("This checks /v1/models only, not other endpoints, inference, or transport.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (policy.Refuse, identity.Refuse, OSError, ValueError, http.client.HTTPException) as exc:
        # Don't emit response bodies, request headers, or JSON parse contents.
        print("VLLM API CHECK FAIL: " + (
            str(exc) if isinstance(exc, (policy.Refuse, identity.Refuse)) else type(exc).__name__),
            file=sys.stderr)
        sys.exit(1)
