from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol
from threading import Event

from lora_gateway.config import RadioConfig


@dataclass(frozen=True)
class RxPacket:
    payload: bytes
    frequency_hz: int
    sf: int
    bandwidth_hz: int
    coding_rate: int
    rssi: float
    snr: float
    crc_ok: bool
    rx_done_ns: int
    timestamp_verified: bool = True


@dataclass(frozen=True)
class TxPacket:
    payload: bytes
    frequency_hz: int
    sf: int
    bandwidth_hz: int
    coding_rate: int
    power_dbm: int
    preamble: int = 8
    inverted_iq: bool = True
    crc_enabled: bool = False
    target_us: int | None = None


@dataclass(frozen=True)
class TxResult:
    done: bool
    command_ns: int | None
    estimated_start_ns: int | None
    done_ns: int | None
    reason: str = ""


def airtime_s(packet: TxPacket) -> float:
    """SX1276 datasheet section 4.1.1.7, explicit header and exact PHY bytes."""
    symbol = (2**packet.sf) / packet.bandwidth_hz
    de = int(symbol >= 0.016)
    numerator = 8 * len(packet.payload) - 4 * packet.sf + 28 + 16 * packet.crc_enabled
    payload_symbols = 8 + max(math.ceil(numerator / (4 * (packet.sf - 2 * de))) * packet.coding_rate, 0)
    return (packet.preamble + 4.25 + payload_symbols) * symbol


class Radio(Protocol):
    def initialize(self) -> None: ...
    def configure_rx(self, config: RadioConfig) -> None: ...
    def receive(self, timeout: float) -> RxPacket | None: ...
    def transmit(self, packet: TxPacket, deadline_ns: int, stop: Event) -> TxResult: ...
    def health(self) -> dict: ...
    def close(self) -> None: ...
