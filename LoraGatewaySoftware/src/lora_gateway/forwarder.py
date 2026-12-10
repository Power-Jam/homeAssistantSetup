"""Independent upstream/downstream connected UDP sockets with bounded state."""

from __future__ import annotations

import hashlib
import logging
import queue
import secrets
import selectors
import socket
import threading
import time
from collections import OrderedDict

from lora_gateway.config import Config
from lora_gateway.metrics import Metrics
from lora_gateway.protocol import Kind, ProtocolError, decode, encode, rxpk, tx_ack
from lora_gateway.radio.base import RxPacket
from lora_gateway.scheduler import Scheduler

LOG = logging.getLogger(__name__)


class UDPForwarder(threading.Thread):
    def __init__(self, config: Config, packets: queue.Queue[RxPacket], scheduler: Scheduler,
                 metrics: Metrics, stop: threading.Event, *, clock_ns=time.monotonic_ns):
        super().__init__(name="semtech-udp", daemon=True)
        self.config = config
        self.packets = packets
        self.scheduler = scheduler
        self.metrics = metrics
        self.stop = stop
        self.clock_ns = clock_ns
        self.selector = selectors.DefaultSelector()
        self.sockets: dict[str, socket.socket] = {}
        self.pending: dict[str, dict[bytes, int]] = {"up": {}, "down": {}}
        self.replays: OrderedDict[tuple[bytes, bytes], tuple[int, bytes]] = OrderedDict()
        self.last_ack = {"up": 0, "down": 0}
        self.next_pull_ns = 0
        self.next_stat_ns = 0
        self.next_connect_ns = 0
        self.backoff_s = 0.25
        self.pending_limit = config.queue_size * 4
        self.last_warning_ns = -10**18

    def _warn(self, message: str, *args) -> None:
        now = self.clock_ns()
        if now - self.last_warning_ns >= 5_000_000_000:
            LOG.warning(message, *args)
            self.last_warning_ns = now

    def _connect(self) -> None:
        try:
            for direction, port in (("up", self.config.server_port_up), ("down", self.config.server_port_down)):
                addresses = socket.getaddrinfo(self.config.server_host, port, type=socket.SOCK_DGRAM)
                error = OSError("No UDP addresses resolved")
                for family, socktype, proto, _, address in addresses:
                    sock = socket.socket(family, socktype, proto)
                    try:
                        # Kernel filters source address AND source port on connected UDP.
                        sock.connect(address)
                        sock.setblocking(False)
                        self.selector.register(sock, selectors.EVENT_READ, direction)
                        self.sockets[direction] = sock
                        break
                    except OSError as exc:
                        error = exc
                        sock.close()
                else:
                    raise error
            now = self.clock_ns()
            self.last_ack = {"up": now, "down": now}
            self.next_pull_ns = self.next_stat_ns = now
            self.metrics.set_network_error("awaiting_ack")
            LOG.info("udp_peer_resolved host=%s up=%s down=%s", self.config.server_host,
                     self.sockets["up"].getpeername(), self.sockets["down"].getpeername())
        except OSError:
            self._disconnect("dns_or_connect_failed")

    def _close_sockets(self) -> None:
        for sock in self.sockets.values():
            self.selector.unregister(sock)
            sock.close()
        self.sockets.clear()
        for pending in self.pending.values():
            self.metrics.inc("ack_abandoned", len(pending))
            pending.clear()

    def _disconnect(self, reason: str) -> None:
        self._close_sockets()
        self.metrics.set_network_error(reason)
        self.metrics.inc("network_reconnects")
        self._warn("udp_offline reason=%s retry_s=%.2f", reason, self.backoff_s)
        self.next_connect_ns = self.clock_ns() + int(self.backoff_s * 1e9)
        self.backoff_s = min(30, self.backoff_s * 2)

    def _send(self, direction: str, kind: Kind, body: dict | None = None) -> bool:
        pending = self.pending[direction]
        if len(pending) >= self.pending_limit:
            self.metrics.inc("pending_token_overflow")
            return False
        token = secrets.token_bytes(2)
        while token in pending:
            token = secrets.token_bytes(2)
        self.sockets[direction].send(encode(kind, token, self.config.gateway_eui, body))
        pending[token] = self.clock_ns()
        self.metrics.inc(f"{direction}_sent")
        return True

    def _handle(self, direction: str, data: bytes) -> None:
        try:
            message = decode(data)
        except ProtocolError as exc:
            self.metrics.inc("udp_malformed")
            self._warn("udp_malformed reason=%s", exc)
            if direction == "down" and len(data) >= 4 and data[0] == 2 and data[3] == Kind.PULL_RESP:
                self.sockets["down"].send(tx_ack(data[1:3], self.config.gateway_eui, "COLLISION_PACKET"))
            return
        ack_kind = Kind.PUSH_ACK if direction == "up" else Kind.PULL_ACK
        if message.kind == ack_kind:
            if self.pending[direction].pop(message.token, None) is None:
                self.metrics.inc("ack_unmatched")
            else:
                self.metrics.ack(direction)
                self.last_ack[direction] = self.clock_ns()
                self.backoff_s = 0.25
                self.metrics.set_network_error(None)
            return
        if direction != "down" or message.kind != Kind.PULL_RESP:
            self.metrics.inc("udp_unexpected")
            return
        now = self.clock_ns()
        while self.replays and next(iter(self.replays.values()))[0] < now:
            self.replays.popitem(last=False)
        key = (message.token, hashlib.sha256(data[4:]).digest())
        prior = self.replays.get(key)
        if prior is not None:
            self.sockets["down"].send(prior[1])
            self.metrics.inc("downlink_replayed")
            return
        self.metrics.inc("dwnb")
        decision = self.scheduler.submit(message.body, timestamp_verified=self.metrics.clock_verified())
        acknowledgement = tx_ack(message.token, self.config.gateway_eui, decision.error)
        self.sockets["down"].send(acknowledgement)
        self.replays[key] = (now + 60_000_000_000, acknowledgement)
        while len(self.replays) > self.pending_limit:
            self.replays.popitem(last=False)
        self.metrics.inc("tx_scheduled" if decision.error == "NONE" else "tx_rejected")
        LOG.info("downlink_admission error=%s reason=%s", decision.error, decision.reason)

    def _expire(self) -> None:
        before = self.clock_ns() - int(self.config.ack_timeout_s * 1e9)
        for direction, pending in self.pending.items():
            for token, sent in list(pending.items()):
                if sent < before:
                    del pending[token]
                    self.metrics.inc(f"{direction}_ack_timeout")

    def _outgoing(self) -> None:
        now = self.clock_ns()
        if now >= self.next_pull_ns:
            self._send("down", Kind.PULL_DATA)
            self.next_pull_ns = now + int(self.config.pull_interval_s * 1e9)
        if now >= self.next_stat_ns:
            status = self.metrics.status()
            status["time"] = time.strftime("%Y-%m-%d %H:%M:%S GMT", time.gmtime())
            self._send("up", Kind.PUSH_DATA, {"stat": status})
            self.next_stat_ns = now + int(self.config.stat_interval_s * 1e9)
        for _ in range(16):
            try:
                packet = self.packets.get_nowait()
            except queue.Empty:
                break
            if now - packet.rx_done_ns > 30_000_000_000:
                self.metrics.inc("uplink_expired")
                continue
            try:
                if self._send("up", Kind.PUSH_DATA, {"rxpk": [rxpk(packet)]}):
                    self.metrics.inc("rxfw")
                else:
                    self.metrics.inc("uplink_dropped")
            except OSError:
                self.metrics.inc("uplink_dropped")
                raise

    def run(self) -> None:
        try:
            while not self.stop.is_set():
                if not self.sockets:
                    if self.clock_ns() >= self.next_connect_ns:
                        self._connect()  # DNS may block this daemon worker, never the radio owner.
                    if not self.sockets:
                        self.stop.wait(0.05)
                        continue
                try:
                    self._expire()
                    self._outgoing()
                    for key, _ in self.selector.select(timeout=0.02):
                        # recv is capped: oversized UDP datagrams become malformed, never unbounded.
                        self._handle(key.data, key.fileobj.recv(8193))
                    reconnect_s = max(1, 3 * self.config.pull_interval_s,
                                      3 * self.config.stat_interval_s, 3 * self.config.ack_timeout_s)
                    if any(self.clock_ns() - value > reconnect_s * 1e9 for value in self.last_ack.values()):
                        self._disconnect("ack_silence")  # Refresh DNS after a lost server/route.
                except OSError:
                    self._disconnect("socket_error")
        except Exception:
            LOG.exception("udp_worker_failed")
            self.metrics.set_network_error("worker_failed")
            self.stop.set()
        finally:
            self._close_sockets()
            self.selector.close()
