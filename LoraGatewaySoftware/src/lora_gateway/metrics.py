from __future__ import annotations

import threading
import time
from collections import Counter


class Metrics:
    def __init__(self, clock_ns=time.monotonic_ns):
        self.clock_ns = clock_ns
        self.lock = threading.Lock()
        self.counts = Counter()
        self.previous = Counter()
        self.last_ack = {"up": None, "down": None}
        self.radio = {"ready": False, "timestamp_verified": False}
        self.network_error: str | None = None

    def inc(self, name: str, count: int = 1) -> None:
        with self.lock:
            self.counts[name] += count

    def ack(self, direction: str) -> None:
        with self.lock:
            self.last_ack[direction] = self.clock_ns()
            self.counts[f"{direction}_acked"] += 1

    def set_radio(self, health: dict) -> None:
        with self.lock:
            self.radio = dict(health)

    def clock_verified(self) -> bool:
        with self.lock:
            return bool(self.radio.get("timestamp_verified"))

    def set_network_error(self, error: str | None) -> None:
        with self.lock:
            self.network_error = error

    def status(self) -> dict:
        """RF counters since last status; ACK ratio over this process lifetime."""
        with self.lock:
            delta = self.counts - self.previous
            self.previous = self.counts.copy()
            result = {name: delta[name] for name in ("rxnb", "rxok", "rxfw", "dwnb", "txnb")}
            result["ackr"] = round(100 * self.counts["up_acked"] / self.counts["up_sent"], 1) if self.counts["up_sent"] else 0.0
            return result

    def snapshot(self) -> dict:
        now = self.clock_ns()
        with self.lock:
            return {"radio": dict(self.radio), "counters": dict(self.counts),
                    "network": {"last_ack_age_s": {
                        key: (now - value) / 1e9 if value is not None else None
                        for key, value in self.last_ack.items()}, "error": self.network_error}}
