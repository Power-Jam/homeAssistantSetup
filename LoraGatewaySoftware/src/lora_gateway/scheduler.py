"""Bounded downlink admission, wrapping timestamps, collision and airtime policy."""

from __future__ import annotations

import heapq
import json
import math
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from lora_gateway.config import Config
from lora_gateway.protocol import ProtocolError, parse_txpk, signed_delta_us, timestamp_us
from lora_gateway.radio.base import TxPacket, airtime_s


def sub_band(frequency_hz: int) -> str:
    if 868_000_000 <= frequency_hz <= 868_600_000:
        return "868.0-868.6"
    if 869_400_000 <= frequency_hz <= 869_650_000:
        return "869.4-869.65"
    raise ProtocolError("No implemented airtime policy for this sub-band", "TX_FREQ")


class DutyLedger:
    """Persist reservations before ACK. Fail closed if state is corrupt/unwritable.

    Off-time policy is conservative: one reservation advances its entire sub-band
    by (airtime + late tolerance + timeout margin) / duty_fraction. Rejections or
    failed TX never refund budget. Restarts retain it via a Docker volume.
    """

    def __init__(self, path: str, clock_ns, wall_ns):
        self.path = Path(path)
        self.clock_ns = clock_ns
        self.wall_ns = wall_ns
        self.next_ns: dict[str, int] = {}
        self.anchor_mono = clock_ns()
        self.anchor_wall = wall_ns()
        if self.path.exists():
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
                if state["version"] != 1 or not isinstance(state["not_before_wall_ns"], dict):
                    raise ValueError("Invalid duty state format")
                for band, value in state["not_before_wall_ns"].items():
                    if band not in ("868.0-868.6", "869.4-869.65") or type(value) is not int or value < 0:
                        raise ValueError("Invalid duty reservation")
                    self.next_ns[band] = self.anchor_mono + max(0, value - self.anchor_wall)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ValueError("Cannot safely load TX duty state; inspect TX_STATE_PATH") from exc

    def reserve(self, band: str, start_ns: int, budget_ns: int) -> bool:
        mono = self.clock_ns()
        wall = self.wall_ns()
        if abs((wall - self.anchor_wall) - (mono - self.anchor_mono)) > 1_000_000_000:
            raise ValueError("Wall clock stepped >1s; restart after clock sync before TX")
        if start_ns < self.next_ns.get(band, 0):
            return False
        updated = {**self.next_ns, band: start_ns + budget_ns}
        record = {"version": 1, "not_before_wall_ns": {
            key: wall + max(0, value - mono) for key, value in updated.items()
        }}
        temporary = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(temporary, "w", encoding="utf-8") as stream:
                json.dump(record, stream, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            if os.name == "posix":
                directory = os.open(self.path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        except OSError as exc:
            raise ValueError("Cannot persist TX airtime budget") from exc
        self.next_ns = updated
        return True


@dataclass(order=True, frozen=True)
class Reservation:
    prepare_ns: int
    sequence: int
    deadline_ns: int = field(compare=False)
    end_ns: int = field(compare=False)
    packet: TxPacket = field(compare=False)


@dataclass(frozen=True)
class Decision:
    error: str
    reason: str
    reservation: Reservation | None = None


class Scheduler:
    def __init__(self, config: Config, clock_ns=time.monotonic_ns, wall_ns=time.time_ns):
        self.config = config
        self.clock_ns = clock_ns
        self.lock = threading.Lock()
        self.queue: list[Reservation] = []
        self.active: Reservation | None = None
        self.sequence = 0
        self.ledger = DutyLedger(config.tx_state_path, clock_ns, wall_ns) if config.tx_enabled else None

    def submit(self, body: dict, *, timestamp_verified: bool = True) -> Decision:
        if not self.config.tx_enabled:
            return Decision("COLLISION_PACKET", "tx_disabled")
        if not timestamp_verified:
            return Decision("COLLISION_PACKET", "rx_clock_unverified")
        try:
            packet = parse_txpk(body)
            if packet.frequency_hz not in self.config.tx_allowed_freq_hz:
                return Decision("TX_FREQ", "frequency_not_allowlisted")
            if packet.power_dbm > self.config.tx_power_dbm:
                return Decision("TX_POWER", "power_exceeds_configured_limit")
            band = sub_band(packet.frequency_hz)
            half_bw = packet.bandwidth_hz // 2
            band_edges = (868_000_000, 868_600_000) if band == "868.0-868.6" else (869_400_000, 869_650_000)
            if packet.frequency_hz - half_bw < band_edges[0] or packet.frequency_hz + half_bw > band_edges[1]:
                return Decision("TX_FREQ", "occupied_bandwidth_outside_sub_band")
        except ProtocolError as exc:
            return Decision(exc.error, str(exc))
        now = self.clock_ns()
        if packet.target_us is None:
            if not self.config.tx_allow_immediate:
                return Decision("TOO_LATE", "immediate_disabled")
            delta = math.ceil(self.config.tx_min_lead_ms * 1000)
        else:
            delta = signed_delta_us(packet.target_us, timestamp_us(now))
            if delta < self.config.tx_min_lead_ms * 1000:
                return Decision("TOO_LATE", "insufficient_lead_time")
            if delta > self.config.tx_max_horizon_s * 1e6:
                return Decision("TOO_EARLY", "outside_scheduling_horizon")
        duration = airtime_s(packet)
        if duration > 10:
            return Decision("COLLISION_PACKET", "airtime_exceeds_10s")
        deadline = now + delta * 1000
        prepare = deadline - round(self.config.tx_prepare_ms * 1e6)
        charged_ns = math.ceil((duration + self.config.tx_done_margin_ms / 1000
                                + self.config.tx_max_late_us / 1e6) * 1e9)
        end = deadline + charged_ns
        with self.lock:
            if len(self.queue) + int(self.active is not None) >= self.config.queue_size:
                return Decision("COLLISION_PACKET", "tx_queue_full")
            existing = self.queue + ([self.active] if self.active else [])
            if any(prepare < item.end_ns and end > item.prepare_ns for item in existing):
                return Decision("COLLISION_PACKET", "overlapping_radio_reservation")
            try:
                if not self.ledger.reserve(band, deadline, math.ceil(charged_ns / self.config.tx_duty_cycle)):
                    return Decision("COLLISION_PACKET", "sub_band_duty_cycle")
            except ValueError as exc:
                return Decision("COLLISION_PACKET", str(exc))
            self.sequence += 1
            reservation = Reservation(prepare, self.sequence, deadline, end, packet)
            heapq.heappush(self.queue, reservation)
        return Decision("NONE", "scheduled", reservation)

    def take_due(self) -> Reservation | None:
        with self.lock:
            if self.active is None and self.queue and self.queue[0].prepare_ns <= self.clock_ns():
                self.active = heapq.heappop(self.queue)
                return self.active
        return None

    def complete(self) -> None:
        with self.lock:
            self.active = None

    def wait_s(self, maximum: float = 0.02) -> float:
        with self.lock:
            if self.queue:
                return max(0, min(maximum, (self.queue[0].prepare_ns - self.clock_ns()) / 1e9))
        return maximum

    def pending(self) -> int:
        with self.lock:
            return len(self.queue) + int(self.active is not None)
