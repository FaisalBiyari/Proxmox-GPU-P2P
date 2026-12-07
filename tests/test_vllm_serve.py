# SPDX-License-Identifier: MIT
"""Offline launcher security tests; no vLLM, ROCm or GPU required."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "examples" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


p = load("policy", "vllm-tp4-serve.py")
probe = load("probe", "vllm-api-check.py")
KEY = "s" * 48


class Launcher(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.key = self.base / "api.key"
        self.key.write_text(KEY + "\n")
        self.key.chmod(0o600)
        self.venv = self.base / "venv"
        (self.venv / "bin").mkdir(parents=True)
        (self.venv / "pyvenv.cfg").touch()
        exe = self.venv / "bin/vllm"
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
        self.model = self.base / "model with spaces"
        self.model.mkdir()
        (self.model / "config.json").write_text("{}")
        (self.model / "model.safetensors").touch()
        self.uid = os.getuid()
        # In normal CI the runner is unprivileged. Do not run the launcher
        # as root or monkeypatch production filesystem ownership.
        if self.uid == 0:
            self.skipTest("launcher policy fixtures require an unprivileged user")

    def args(self, *extras):
        return p.parser().parse_args(["--model", str(self.model),
                                     "--api-key-file", str(self.key), *extras])

    def launch(self, *extras, env=None):
        return p.launch(self.args(*extras), self.venv, env or {}, self.uid)

    def test_original_performance_defaults_preserved(self):
        argv, env, key = self.launch()
        for k, value in (("--tensor-parallel-size", "4"), ("--dtype", "float16"),
                         ("--gpu-memory-utilization", "0.90"),
                         ("--max-model-len", "131072"), ("--port", "8000"),
                         ("--distributed-executor-backend", "mp"),
                         ("--served-model-name", "p2p-model")):
            self.assertEqual(argv[argv.index(k)+1], value)
        self.assertIn("--disable-custom-all-reduce", argv)
        self.assertEqual(env["NCCL_P2P_DISABLE"], "0")
        self.assertEqual(env["NCCL_DEBUG"], "INFO")
        self.assertEqual(key, KEY)

    def test_security_defaults_and_no_credential_in_argv(self):
        argv, env, key = self.launch(env={"VLLM_API_KEY": "inherited-secret",
                                         "HF_TOKEN": "hub-secret",
                                         "VLLM_SERVER_DEV_MODE": "1",
                                         "VLLM_ALLOW_RUNTIME_LORA_UPDATING": "1",
                                         "VLLM_ALLOW_INSECURE_SERIALIZATION": "1",
                                         "NCCL_DEBUG_FILE": "/tmp/old",
                                         "PYTHONPATH": "/tmp/injected",
                                         "LD_LIBRARY_PATH": "/reviewed/rocm",
                                         "NCCL_ALGO": "Ring"})
        self.assertEqual(argv[argv.index("--host")+1], "127.0.0.1")
        self.assertEqual(argv[argv.index("--load-format")+1], "safetensors")
        self.assertNotIn("--trust-remote-code", argv)
        self.assertNotIn("--api-key", argv)
        self.assertIn("--disable-fastapi-docs", argv)
        self.assertIn("--no-enable-log-requests", argv)
        self.assertEqual(argv[argv.index("--allowed-origins")+1], "[]")
        self.assertNotIn(KEY, repr(argv))
        self.assertNotIn(KEY, repr(env))
        for var in ("VLLM_API_KEY", "HF_TOKEN", "NCCL_DEBUG_FILE", "PYTHONPATH"):
            self.assertNotIn(var, env)
        for var in ("VLLM_SERVER_DEV_MODE", "VLLM_ALLOW_RUNTIME_LORA_UPDATING",
                    "VLLM_ALLOW_INSECURE_SERIALIZATION"):
            self.assertEqual(env[var], "0")
        self.assertEqual(env["HF_HUB_OFFLINE"], "1")
        self.assertEqual(env["LD_LIBRARY_PATH"], "/reviewed/rocm")
        self.assertEqual(env["NCCL_ALGO"], "Ring")

    def test_reviewed_model_code_and_tuning_opt_in(self):
        argv, _, _ = self.launch("--trust-reviewed-model-code", "--dtype", "bfloat16",
                                 "--max-model-len", "8192",
                                 "--gpu-memory-utilization", "0.75", "--port", "8003")
        self.assertIn("--trust-remote-code", argv)
        self.assertEqual(argv[argv.index("--dtype")+1], "bfloat16")
        self.assertEqual(argv[argv.index("--max-model-len")+1], "8192")
        self.assertEqual(argv[argv.index("--gpu-memory-utilization")+1], "0.75")

    def test_reject_arbitrary_options(self):
        for extra in (["--host", "0.0.0.0"], ["--api-key", "secret"],
                      ["--trust-remote-code"], ["--tensor-parallel-size", "2"],
                      ["--port", "0"], ["--gpu-memory-utilization", "1.0"],
                      ["--max-model-len", "-1"], ["--served-model-name", "bad\nname"],
                      ["--dtype", "auto"], ["--trust-reviewed-model"]):
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                self.args(*extra)

    def test_reject_root_and_disabled_p2p(self):
        with self.assertRaisesRegex(p.Refuse, "never root"):
            p.launch(self.args(), self.venv, {}, 0)
        with self.assertRaisesRegex(p.Refuse, "NCCL_P2P_DISABLE"):
            self.launch(env={"NCCL_P2P_DISABLE": "1"})

    def test_reject_missing_model_or_venv(self):
        (self.model / "model.safetensors").unlink()
        with self.assertRaisesRegex(p.Refuse, "safetensors"):
            self.launch()
        with self.assertRaisesRegex(p.Refuse, "absolute local"):
            p.local_model(Path("org/model"))
        with self.assertRaisesRegex(p.Refuse, "virtual environment"):
            p.launch(self.args(), self.base / "missing", {}, self.uid)

    def test_key_permissions_and_unsafe_formats(self):
        for mode in (0o644, 0o400, 0o666):
            self.key.chmod(mode)
            with self.assertRaises(p.Refuse):
                self.launch()
        self.key.chmod(0o600)
        for text in ("", "short", KEY + "\nsecond", KEY + " ", "a"*129):
            self.key.write_text(text)
            with self.assertRaises(p.Refuse):
                self.launch()

    def test_symlink_hardlink_fifo_rejected(self):
        other = self.base / "other"
        self.key.rename(other)
        self.key.symlink_to(other)
        with self.assertRaises(OSError):
            self.launch()
        self.key.unlink()
        os.link(other, self.key)
        with self.assertRaises(p.Refuse):
            self.launch()
        self.key.unlink()
        os.mkfifo(self.key, 0o600)
        with self.assertRaises(p.Refuse):
            self.launch()

    def test_unsafe_parent_rejected(self):
        self.base.chmod(0o777)
        try:
            with self.assertRaisesRegex(p.Refuse, "parent directory"):
                self.launch()
        finally:
            self.base.chmod(0o700)

    def test_preflight_never_receives_key_and_refuses_missing_cli(self):
        argv, env, key = self.launch()
        calls = []
        def runner(command, **kwargs):
            self.assertNotIn("VLLM_API_KEY", kwargs["env"])
            calls.append(command)
            return subprocess.CompletedProcess(command, 0,
                "--api-key --disable-fastapi-docs --no-enable-log-requests --allowed-origins "
                "--load-format --distributed-executor-backend --disable-custom-all-reduce")
        p.preflight(argv, env, "python", runner)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][-1], "--help=all")
        self.assertIn(p.RUNTIME_CHECK, calls[1])
        with self.assertRaisesRegex(p.Refuse, "missing"):
            p.preflight(argv, env, "python", lambda *a, **k:
                        subprocess.CompletedProcess([], 0, "--api-key"))
        with self.assertRaises(p.Refuse):
            p.preflight(argv, {**env, "VLLM_API_KEY": key}, "python", runner)


class ApiProbe(unittest.TestCase):
    def test_auth_and_expected_model(self):
        tokens = []
        def request(port, token=None):
            tokens.append(token)
            if token != KEY:
                return 401, b"{}"
            return 200, json.dumps({"data": [{"id": "p2p-model"}]}).encode()
        self.assertTrue(probe.verify(8000, KEY, "p2p-model", request))
        self.assertIsNone(tokens[0])
        self.assertNotEqual(tokens[1], KEY)
        self.assertEqual(tokens[2], KEY)

    def test_unprotected_endpoint_never_receives_real_key(self):
        tokens = []
        def request(port, token=None):
            tokens.append(token)
            return 200, b"{}"
        with self.assertRaises(probe.policy.Refuse):
            probe.verify(8000, KEY, "p2p-model", request)
        self.assertEqual(tokens, [None])

    def test_bad_model_or_wrong_status(self):
        for status, body in ((403, b"{}"), (200, b'{"data":[{"id":"wrong"}]}'),
                             (200, b'{"data":null}')):
            def request(port, token=None):
                return (status, body) if token == KEY else (401, b"{}")
            with self.assertRaises(probe.policy.Refuse):
                probe.verify(8000, KEY, "p2p-model", request)


if __name__ == "__main__":
    unittest.main()
