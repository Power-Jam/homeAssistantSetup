"""Deterministic injectable radio. Sample RSSI/SNR are explicitly synthetic."""

from __future__ import annotations

import queue
import time
from threading import Event

from lora_gateway.config import Config, RadioConfig
from lora_gateway.radio.base import RxPacket, TxPacket, TxResult, airtime_s


class MockRadio:
    def __init__(self, config: Config, clock_ns=time.monotonic_ns):
        self.config = config
        self.rx = config.rx
        self.clock_ns = clock_ns
        self.packets: queue.Queue[RxPacket] = queue.Queue(config.queue_size)
        self.transmitted: list[bytes] = []  # Bounded inspection history, never hardware metrics.
        self.ready = False
        self.next_sample = 0

    def initialize(self) -> None:
        self.ready = True
        self.next_sample = self.clock_ns() + int(self.config.mock_interval_s * 1e9)

    def configure_rx(self, config: RadioConfig) -> None:
        self.rx = config

    def inject(self, packet: RxPacket) -> None:
        self.packets.put_nowait(packet)

    def receive(self, timeout: float) -> RxPacket | None:
        interval = self.config.mock_interval_s
        if interval > 0 and self.clock_ns() >= self.next_sample:
            self.next_sample = self.clock_ns() + int(interval * 1e9)
            return RxPacket(bytes.fromhex(self.config.mock_payload_hex), self.rx.frequency_hz,
                            self.rx.sf, self.rx.bandwidth_hz, self.rx.coding_rate,
                            -82, 7.5, True, self.clock_ns())
        try:
            return self.packets.get(timeout=max(0, timeout))
        except queue.Empty:
            return None

    def transmit(self, packet: TxPacket, deadline_ns: int, stop: Event) -> TxResult:
        if not self.config.tx_enabled:
            return TxResult(False, None, None, None, "tx_disabled")
        if packet.power_dbm > self.config.tx_power_dbm or packet.frequency_hz not in self.config.tx_allowed_freq_hz:
            return TxResult(False, None, None, None, "tx_policy")
        try:
            if stop.wait(max(0, (deadline_ns - self.clock_ns()) / 1e9)):
                return TxResult(False, None, None, None, "shutdown")
            start = self.clock_ns()
            if start - deadline_ns > self.config.tx_max_late_us * 1000:
                return TxResult(False, None, None, None, "too_late_at_execution")
            self.transmitted.append(packet.payload)
            del self.transmitted[:-32]
            if stop.wait(airtime_s(packet)):
                return TxResult(False, start, start, None, "shutdown")
            return TxResult(True, start, start, self.clock_ns())
        finally:
            self.configure_rx(self.config.rx)

    def health(self) -> dict:
        return {"ready": self.ready, "backend": "mock", "synthetic": True,
                "timestamp_verified": True}

    def close(self) -> None:
        self.ready = False
