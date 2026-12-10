"""Local Semtech UDP lab peer. ACKs datagrams, does not authenticate LoRaWAN."""

from __future__ import annotations

import argparse
import json
import signal
import socket
import threading
import time
from collections import deque

from lora_gateway.protocol import Kind, decode, encode


class FakeUDPServer:
    def __init__(self, host="127.0.0.1", port=0, *, acknowledge=True, verbose=False):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind((host, port))
        self.socket.settimeout(0.05)
        self.address = self.socket.getsockname()
        self.acknowledge = acknowledge
        self.verbose = verbose
        self.received = deque(maxlen=512)
        self.condition = threading.Condition()
        self.stop = threading.Event()
        self.down_peer = None
        self.thread = threading.Thread(target=self._run, name="fake-udp-server", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        while not self.stop.is_set():
            try:
                data, peer = self.socket.recvfrom(8193)
                message = decode(data)
                if message.kind == Kind.PULL_DATA:
                    self.down_peer = peer
                if self.acknowledge and message.kind in (Kind.PUSH_DATA, Kind.PULL_DATA):
                    kind = Kind.PUSH_ACK if message.kind == Kind.PUSH_DATA else Kind.PULL_ACK
                    self.socket.sendto(encode(kind, message.token), peer)
                with self.condition:
                    self.received.append((message, peer))
                    self.condition.notify_all()
                if self.verbose:
                    print(json.dumps({"event": message.kind.name, "eui": message.eui,
                                      "body": message.body}), flush=True)
            except socket.timeout:
                continue
            except (OSError, ValueError):
                if not self.stop.is_set():
                    continue

    def wait_for(self, kind, predicate=lambda _: True, timeout=3):
        end = time.monotonic() + timeout
        with self.condition:
            while True:
                for message, peer in self.received:
                    if message.kind == kind and predicate(message):
                        return message, peer
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(f"Timed out waiting for {kind.name}")
                self.condition.wait(remaining)

    def send_downlink(self, body, token=b"\xAB\xCD"):
        self.wait_for(Kind.PULL_DATA)
        self.socket.sendto(encode(Kind.PULL_RESP, token, body=body), self.down_peer)

    def close(self):
        self.stop.set()
        self.thread.join(timeout=1)
        self.socket.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=1700)
    args = parser.parse_args()
    server = FakeUDPServer(args.host, args.port, verbose=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: server.stop.set())
    print(f"Fake UDP peer at {server.address}; protocol receipt only, no LoRaWAN acceptance", flush=True)
    try:
        while not server.stop.wait(0.1):
            pass
    finally:
        server.close()


if __name__ == "__main__":
    main()
