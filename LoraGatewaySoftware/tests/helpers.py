import base64


def txpk(target=100_000, **updates):
    packet = {"tmst": target, "rfch": 0, "freq": 868.1, "powe": 14, "modu": "LORA",
              "datr": "SF7BW125", "codr": "4/5", "ipol": True, "ncrc": True,
              "prea": 8, "size": 5, "data": base64.b64encode(b"\x01\x02\x03\x04\x05").decode()}
    packet.update(updates)
    return {"txpk": packet}


class FakeClock:
    def __init__(self, now_ns=1_000_000_000):
        self.now_ns = now_ns
        self.wall_offset = 1_800_000_000_000_000_000

    def mono(self):
        return self.now_ns

    def wall(self):
        return self.wall_offset + self.now_ns

    def advance(self, seconds):
        self.now_ns += round(seconds * 1e9)

    def target(self, after_us=100_000):
        return (self.now_ns // 1000 + after_us) & 0xFFFFFFFF


class FakeEvent:
    """Advance fake monotonic time without depending on the host OS timer precision."""
    def __init__(self, clock):
        self.clock = clock
        self.stopped = False

    def wait(self, seconds=0):
        if not self.stopped:
            self.clock.advance(max(0, seconds))
        return self.stopped

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True
