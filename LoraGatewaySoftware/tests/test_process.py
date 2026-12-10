import json
import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from lora_gateway.config import Config
from lora_gateway.diagnostics import read_health, write_health
from lora_gateway.metrics import Metrics
from lora_gateway.healthcheck import main as health_main


class HealthTests(unittest.TestCase):
    def test_radio_liveness_is_separate_from_network_ack_health(self):
        import dataclasses
        with tempfile.TemporaryDirectory() as temp:
            cfg = dataclasses.replace(Config(), forwarding_enabled=True, gateway_eui="B827EBFFFE123456",
                                       server_host="127.0.0.1", health_path=str(Path(temp) / "health.json"))
            metrics = Metrics()
            metrics.set_radio({"ready": True})
            write_health(cfg, metrics.snapshot(), pending=0)
            self.assertTrue(read_health(cfg.health_path)[1])
            self.assertFalse(read_health(cfg.health_path, require_network=True)[1])
            metrics.ack("up")
            metrics.ack("down")
            write_health(cfg, metrics.snapshot(), pending=0)
            self.assertTrue(read_health(cfg.health_path, require_network=True)[1])
            state = json.loads(Path(cfg.health_path).read_text())
            state["heartbeat_ns"] -= 31_000_000_000
            Path(cfg.health_path).write_text(json.dumps(state))
            self.assertFalse(read_health(cfg.health_path)[1])

    def test_lightweight_container_health_entrypoint_reports_network_separately(self):
        import dataclasses
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "health.json")
            cfg = dataclasses.replace(Config(), health_path=path)
            metrics = Metrics()
            metrics.set_radio({"ready": True})
            write_health(cfg, metrics.snapshot(), pending=0)
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(health_main(["--path", path]), 0)
            self.assertTrue(json.loads(output.getvalue())["healthy"])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(health_main(["--path", path, "--require-network"]), 1)

    @unittest.skipUnless(os.name == "posix", "Windows terminate is not POSIX SIGTERM; run in Linux container")
    def test_sigterm_exits_cleanly_and_marks_radio_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "health.json"
            env = {**os.environ, "RADIO_MODE": "mock", "FORWARDING_ENABLED": "false",
                   "TX_ENABLED": "false", "MOCK_INTERVAL_S": "0", "HEALTH_PATH": str(path)}
            process = subprocess.Popen([sys.executable, "-m", "lora_gateway", "run"],
                                       env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                end = time.monotonic() + 5
                while time.monotonic() < end and not path.exists() and process.poll() is None:
                    time.sleep(0.02)
                self.assertTrue(path.exists(), "Gateway failed before writing health")
                process.send_signal(signal.SIGTERM)
                output, _ = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 0, output)
                state = json.loads(path.read_text())
                self.assertFalse(state["running"])
                self.assertFalse(state["radio"]["ready"])
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
