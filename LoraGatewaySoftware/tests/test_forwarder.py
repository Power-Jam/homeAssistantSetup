import dataclasses
import queue
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from lora_gateway.__main__ import run
from lora_gateway.config import Config
from lora_gateway.forwarder import UDPForwarder
from lora_gateway.metrics import Metrics
from lora_gateway.protocol import Kind, decode, encode
from lora_gateway.radio.base import RxPacket
from lora_gateway.scheduler import Scheduler
from tests.fake_udp_server import FakeUDPServer
from tests.helpers import txpk


def eventually(predicate, timeout=3):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Condition not reached before timeout")


class ForwarderTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeUDPServer().start()
        self.addCleanup(self.server.close)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = dataclasses.replace(Config(), forwarding_enabled=True,
                         gateway_eui="B827EBFFFE123456", server_host="127.0.0.1",
                         server_port_up=self.server.address[1], server_port_down=self.server.address[1],
                         pull_interval_s=0.05, stat_interval_s=0.1, ack_timeout_s=0.15,
                         health_path=str(Path(self.temp.name) / "health.json"))
        self.packets = queue.Queue(self.config.queue_size)
        self.scheduler = Scheduler(self.config)
        self.metrics = Metrics()
        self.metrics.set_radio({"ready": True, "timestamp_verified": True})
        self.stop = threading.Event()
        self.forwarder = UDPForwarder(self.config, self.packets, self.scheduler, self.metrics, self.stop)

    def start(self):
        self.forwarder.start()
        self.addCleanup(self.shutdown)

    def shutdown(self):
        self.stop.set()
        self.forwarder.join(timeout=2)
        self.assertFalse(self.forwarder.is_alive())

    def test_push_pull_status_ack_and_distinct_sockets(self):
        self.start()
        packet = RxPacket(b"\xff\x00\x01\x02\x03", 868_100_000, 7, 125_000, 5,
                          -83, 7.5, True, time.monotonic_ns())
        self.metrics.inc("rxnb")
        self.metrics.inc("rxok")
        self.packets.put_nowait(packet)
        pull, down_peer = self.server.wait_for(Kind.PULL_DATA)
        message, up_peer = self.server.wait_for(Kind.PUSH_DATA, lambda m: "rxpk" in m.body)
        self.assertNotEqual(up_peer[1], down_peer[1])
        self.assertEqual(message.eui, self.config.gateway_eui)
        self.assertEqual(message.body["rxpk"][0]["data"], "/wABAgM=")
        eventually(lambda: self.metrics.snapshot()["counters"].get("up_acked", 0) >= 2)
        self.server.wait_for(Kind.PUSH_DATA, lambda m: "stat" in m.body and m.body["stat"]["ackr"] > 0)
        eventually(lambda: len([m for m, _ in self.server.received if m.kind == Kind.PULL_DATA]) >= 2)
        self.assertEqual(self.metrics.snapshot()["counters"]["rxfw"], 1)

    def test_downlink_disabled_malformed_response_and_replay(self):
        self.start()
        self.server.send_downlink(txpk())
        acknowledgement, _ = self.server.wait_for(Kind.TX_ACK)
        self.assertEqual(acknowledgement.token, b"\xAB\xCD")
        self.assertEqual(acknowledgement.body["txpk_ack"]["error"], "COLLISION_PACKET")
        self.server.send_downlink(txpk())
        eventually(lambda: self.metrics.snapshot()["counters"].get("downlink_replayed", 0) == 1)
        self.assertEqual(self.metrics.snapshot()["counters"]["dwnb"], 1)
        self.server.socket.sendto(bytes.fromhex("02123403") + b"{broken", self.server.down_peer)
        malformed, _ = self.server.wait_for(Kind.TX_ACK, lambda m: m.token == b"\x12\x34")
        self.assertEqual(malformed.body["txpk_ack"]["error"], "COLLISION_PACKET")

    def test_downlink_accepted_only_when_reserved_and_replay_does_not_enqueue_twice(self):
        enabled = dataclasses.replace(self.config, tx_enabled=True, tx_power_dbm=14, tx_duty_cycle=0.01,
                                      tx_state_path=str(Path(self.temp.name) / "duty.json"))
        self.scheduler = Scheduler(enabled)
        self.forwarder = UDPForwarder(enabled, self.packets, self.scheduler, self.metrics, self.stop)
        self.start()
        body = txpk((time.monotonic_ns() // 1000 + 1_000_000) & 0xFFFFFFFF)
        self.server.send_downlink(body)
        ack, _ = self.server.wait_for(Kind.TX_ACK)
        self.assertEqual(ack.body["txpk_ack"]["error"], "NONE")
        self.assertEqual(self.scheduler.pending(), 1)
        self.server.send_downlink(body)
        eventually(lambda: self.metrics.snapshot()["counters"].get("downlink_replayed", 0) == 1)
        self.assertEqual(self.scheduler.pending(), 1)

    def test_ack_matching_and_connected_peer_source_validation(self):
        self.server.acknowledge = False
        self.start()
        pull, peer = self.server.wait_for(Kind.PULL_DATA)
        self.server.socket.sendto(encode(Kind.PULL_ACK, b"\xFF\xFF"), peer)
        eventually(lambda: self.metrics.snapshot()["counters"].get("ack_unmatched", 0) >= 1)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rogue:
            rogue.sendto(encode(Kind.PULL_ACK, pull.token), peer)
        time.sleep(0.03)
        self.assertEqual(self.metrics.snapshot()["counters"].get("down_acked", 0), 0)
        self.server.socket.sendto(encode(Kind.PULL_ACK, pull.token), peer)
        eventually(lambda: self.metrics.snapshot()["counters"].get("down_acked", 0) == 1)

    def test_timeouts_bounded_tokens_and_ack_recovery(self):
        self.server.acknowledge = False
        self.start()
        eventually(lambda: self.metrics.snapshot()["counters"].get("down_ack_timeout", 0) >= 1)
        self.assertLessEqual(len(self.forwarder.pending["down"]), self.forwarder.pending_limit)
        self.server.acknowledge = True
        eventually(lambda: self.metrics.snapshot()["counters"].get("down_acked", 0) >= 1)
        eventually(lambda: self.metrics.snapshot()["counters"].get("up_acked", 0) >= 1)

    def test_ack_silence_reconnect_and_dns_failure_backoff(self):
        self.server.acknowledge = False
        self.start()
        eventually(lambda: self.metrics.snapshot()["counters"].get("network_reconnects", 0) >= 1, timeout=2)
        self.server.acknowledge = True
        eventually(lambda: self.metrics.snapshot()["counters"].get("down_acked", 0) >= 1)
        self.shutdown()
        isolated = UDPForwarder(self.config, queue.Queue(1), self.scheduler, Metrics(), threading.Event())
        with patch("lora_gateway.forwarder.socket.getaddrinfo", side_effect=socket.gaierror("offline")):
            isolated._connect()
            first = isolated.next_connect_ns
            self.assertFalse(isolated.sockets)
            self.assertEqual(isolated.backoff_s, 0.5)
            isolated._connect()
            self.assertEqual(isolated.backoff_s, 1.0)
            self.assertGreater(isolated.next_connect_ns, first)
        isolated.selector.close()

    def test_default_mock_has_no_network_and_empty_queue(self):
        cfg = dataclasses.replace(Config(), health_path=self.config.health_path)
        with patch("lora_gateway.forwarder.socket.getaddrinfo") as dns:
            self.assertEqual(run(cfg, 0.05), 0)
            dns.assert_not_called()

    def test_crc_failures_are_counted_and_never_forwarded(self):
        cfg = dataclasses.replace(self.config, mock_interval_s=0)
        from lora_gateway.radio.mock import MockRadio
        radio = MockRadio(cfg)
        radio.inject(RxPacket(b"12345", 868_100_000, 7, 125_000, 5, -82, 0, False, time.monotonic_ns()))
        with patch("lora_gateway.__main__.make_radio", return_value=radio):
            self.assertEqual(run(cfg, 0.15), 0)
        import json
        health = json.loads(Path(cfg.health_path).read_text())
        self.assertEqual(health["counters"]["rxnb"], 1)
        self.assertEqual(health["counters"].get("rxok", 0), 0)
        self.assertEqual(health["counters"].get("rxfw", 0), 0)
        self.assertFalse(radio.ready)


if __name__ == "__main__":
    unittest.main()
