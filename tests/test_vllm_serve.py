# SPDX-License-Identifier: MIT
"""Offline launcher security tests; no vLLM, ROCm or GPU required."""
import http.server
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import tempfile
import unittest
from unittest.mock import patch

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
        (self.venv / "bin/activate").write_text("# synthetic activation\n")
        (self.venv / "bin/python").symlink_to(Path(sys.executable).resolve())
        exe = self.venv / "bin/vllm"
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
        self.model = self.base / "model with spaces"
        self.model.mkdir()
        (self.model / "config.json").write_text("{}")
        (self.model / "model.safetensors").write_bytes(b"fixture")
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
            with self.assertRaisesRegex(p.Refuse, "unsafe directory|parent directory"):
                self.launch()
        finally:
            self.base.chmod(0o700)

    def test_model_symlink_and_special_files_refused(self):
        target = self.base / "outside"
        target.write_text("outside")
        for name, make in (("link", lambda q: q.symlink_to(target)),
                           ("fifo", lambda q: os.mkfifo(q))):
            item = self.model / name
            make(item)
            try:
                with self.subTest(name=name), self.assertRaises(p.Refuse):
                    self.launch()
            finally:
                item.unlink()

    def test_nested_untrusted_mode_refused(self):
        nested = self.model / "tokenizer"
        nested.mkdir()
        file = nested / "config.json"
        file.write_text("{}")
        file.chmod(0o666)
        with self.assertRaises(p.Refuse):
            self.launch()
        file.chmod(0o644)
        nested.chmod(0o777)
        with self.assertRaises(p.Refuse):
            self.launch()

    def test_empty_model_files_refused(self):
        weights = self.model / "model.safetensors"
        weights.write_bytes(b"")
        with self.assertRaisesRegex(p.Refuse, "empty safetensors"):
            self.launch()

    def test_activation_and_executable_paths_refused(self):
        activate = self.venv / "bin/activate"
        activate.chmod(0o666)
        with self.assertRaises(p.Refuse):
            self.launch()
        activate.chmod(0o644)
        exe = self.venv / "bin/vllm"
        exe.rename(self.base / "other-exe")
        exe.symlink_to(self.base / "other-exe")
        with self.assertRaises(p.Refuse):
            self.launch()

    def test_venv_and_model_root_aliases_refused(self):
        alias = self.base / "alias"
        alias.symlink_to(self.venv, target_is_directory=True)
        with self.assertRaises(p.Refuse):
            p.validate_venv(alias, self.uid)
        alias.unlink()
        alias.symlink_to(self.model, target_is_directory=True)
        with self.assertRaises(p.Refuse):
            p.local_model(alias, self.uid)

    def test_loader_overrides_and_python_environment(self):
        for name in ("LD_PRELOAD", "LD_AUDIT"):
            with self.subTest(name=name), self.assertRaises(p.Refuse):
                self.launch(env={name: "untrusted.so"})
        _, env, _ = self.launch(env={"PYTHONSTARTUP": "/tmp/untrusted",
                                      "PYTHONUSERBASE": "/tmp/userbase",
                                      "LD_LIBRARY_PATH": "/reviewed/rocm"})
        self.assertNotIn("PYTHONSTARTUP", env)
        self.assertNotIn("PYTHONUSERBASE", env)
        self.assertEqual(env["PYTHONNOUSERSITE"], "1")
        self.assertEqual(env["PYTHONSAFEPATH"], "1")
        self.assertEqual(env["LD_LIBRARY_PATH"], "/reviewed/rocm")

    def test_wrapper_refuses_unsafe_activation_before_sourcing(self):
        marker = self.base / "activation-ran"
        activate = self.venv / "bin/activate"
        activate.write_text("touch -- " + repr(str(marker)) + "\n")
        activate.chmod(0o666)
        result = subprocess.run(["bash", str(ROOT / "examples/vllm-tp4-serve.sh"),
                                 "--venv", str(self.venv), "--plan"],
                                capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(marker.exists())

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


    def test_duplicate_or_nonfinite_model_json_refused(self):
        for body in (b'{"data":[],"data":[{"id":"p2p-model"}]}',
                     b'{"data":[{"id":"p2p-model","x":NaN}]}'):
            def request(port, token=None):
                return (200, body) if token == KEY else (401, b"{}")
            with self.assertRaises(probe.policy.Refuse):
                probe.verify(8000, KEY, "p2p-model", request)

    def test_ownership_refusal_precedes_http_headers(self):
        with patch.object(probe.http.client, "HTTPConnection") as connection:
            conn = connection.return_value
            with patch.object(probe.identity, "verify_connected",
                              side_effect=probe.identity.Refuse("wrong peer")):
                with self.assertRaises(probe.identity.Refuse):
                    probe.request(8000, KEY, expected_identity="fixture", uid=1000)
            conn.connect.assert_called_once()
            conn.request.assert_not_called()
            conn.close.assert_called_once()
            self.assertEqual(conn.auto_open, 0)


class ProcessIdentity(unittest.TestCase):
    def test_boot_pid_and_ticks(self):
        ident = probe.identity.process_identity(os.getpid(), os.geteuid())
        boot, pid, ticks = probe.identity.identity(ident)
        self.assertEqual(pid, os.getpid())
        self.assertGreater(ticks, 0)
        self.assertEqual(probe.identity.assert_process(ident, os.geteuid()), pid)
        for wrong in (f"{boot}:{pid}:{ticks+1}",
                      f"00000000-0000-0000-0000-000000000001:{pid}:{ticks}"):
            with self.assertRaises(probe.identity.Refuse):
                probe.identity.assert_process(wrong, os.geteuid())

    def test_malformed_identity_and_exited_stat_refused(self):
        for bad in ("", "fixture", "00000000-0000-0000-0000-000000000000:1:1",
                    "00000000-0000-0000-0000-000000000001:0:1"):
            with self.assertRaises(probe.identity.Refuse):
                probe.identity.identity(bad)
        tail = " ".join(["S"] + ["0"] * 18 + ["99"])
        self.assertEqual(probe.identity.start_ticks("123 (a tricky ) name) " + tail, 123), 99)
        with self.assertRaises(probe.identity.Refuse):
            probe.identity.start_ticks("123 (dead) " + tail.replace("S", "Z", 1), 123)

    def test_exact_tcp_tuple_and_ambiguous_inode(self):
        local, remote = "0100007F:1F40", "0100007F:BEEF"
        line = f"0: {local} {remote} 01 0:0 0:0 0 1000 0 12345"
        self.assertEqual(probe.identity.established_inode([line], local, remote), 12345)
        self.assertIsNone(probe.identity.established_inode([line], remote, local))
        self.assertIsNone(probe.identity.established_inode([line.replace(" 01 ", " 06 ")], local, remote))
        self.assertIsNone(probe.identity.established_inode([line.replace("12345", "0")], local, remote))
        with self.assertRaises(probe.identity.Refuse):
            probe.identity.established_inode([line, line], local, remote)

    def local_http(self):
        received = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                token = self.headers.get("Authorization")
                received.append(token)
                good = token == "Bearer " + KEY
                body = b'{"data":[{"id":"p2p-model"}]}' if good else b"{}"
                self.send_response(200 if good else 401)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        def close():
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
        self.addCleanup(close)
        return server.server_port, received

    def test_real_loopback_owner_accepts_all_three_requests(self):
        port, received = self.local_http()
        uid = os.geteuid()
        ident = probe.identity.process_identity(os.getpid(), uid)
        self.assertTrue(probe.verify(port, KEY, "p2p-model",
                       lambda port, token=None: probe.request(port, token,
                                                            expected_identity=ident, uid=uid)))
        self.assertEqual(received, [None, "Bearer " + "A"*32, "Bearer " + KEY])

    def test_real_unrelated_listener_receives_no_request(self):
        port, received = self.local_http()
        child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(20)"])
        def stop():
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
        self.addCleanup(stop)
        uid = os.geteuid()
        ident = probe.identity.process_identity(child.pid, uid)
        real_check = probe.identity.verify_connected
        with patch.object(probe.identity, "verify_connected",
                          side_effect=lambda sock, expected, uid: real_check(sock, expected, uid,
                                                                           timeout=0.25)):
            with self.assertRaisesRegex(probe.identity.Refuse, "not owned"):
                probe.request(port, KEY, expected_identity=ident, uid=uid)
        self.assertEqual(received, [])


if __name__ == "__main__":
    unittest.main()
