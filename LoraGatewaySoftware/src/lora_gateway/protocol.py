"""Semtech UDP v2 framing. Tokens are opaque bytes, never host-endian integers."""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
from dataclasses import dataclass
from enum import IntEnum

from lora_gateway.radio.base import RxPacket, TxPacket


class Kind(IntEnum):
    PUSH_DATA = 0
    PUSH_ACK = 1
    PULL_DATA = 2
    PULL_RESP = 3
    PULL_ACK = 4
    TX_ACK = 5


class ProtocolError(ValueError):
    def __init__(self, reason: str, error: str = "COLLISION_PACKET"):
        super().__init__(reason)
        self.error = error


@dataclass(frozen=True)
class Message:
    kind: Kind
    token: bytes
    eui: str | None = None
    body: dict | None = None


EUI_KINDS = {Kind.PUSH_DATA, Kind.PULL_DATA, Kind.TX_ACK}
JSON_KINDS = {Kind.PUSH_DATA, Kind.PULL_RESP, Kind.TX_ACK}


def encode(kind: Kind, token: bytes, eui: str | None = None, body: dict | None = None) -> bytes:
    if len(token) != 2:
        raise ProtocolError("Token must contain two bytes")
    header = bytes([2]) + token + bytes([kind])
    if kind in EUI_KINDS:
        if eui is None or not re.fullmatch(r"[0-9a-fA-F]{16}", eui):
            raise ProtocolError("Missing or invalid EUI")
        header += bytes.fromhex(eui)
    if kind in JSON_KINDS:
        if body is None and kind != Kind.TX_ACK:
            raise ProtocolError("Missing JSON object")
        if body is not None:
            header += json.dumps(body, separators=(",", ":"), allow_nan=False).encode("utf-8")
    elif body is not None:
        raise ProtocolError("Unexpected body")
    return header


def _object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def decode(data: bytes) -> Message:
    if len(data) < 4 or len(data) > 8192 or data[0] != 2:
        raise ProtocolError("Invalid UDP size or protocol version")
    try:
        kind = Kind(data[3])
    except ValueError as exc:
        raise ProtocolError("Unknown UDP identifier") from exc
    offset = 12 if kind in EUI_KINDS else 4
    if len(data) < offset:
        raise ProtocolError("Truncated EUI")
    body = None
    raw = data[offset:]
    if kind in JSON_KINDS and raw:
        try:
            body = json.loads(raw, object_pairs_hook=_object,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise ProtocolError("Malformed JSON") from exc
        if not isinstance(body, dict):
            raise ProtocolError("JSON root must be an object")
    elif raw or kind in (Kind.PUSH_DATA, Kind.PULL_RESP):
        raise ProtocolError("Unexpected or missing body")
    return Message(kind, data[1:3], data[4:12].hex().upper() if kind in EUI_KINDS else None, body)


def timestamp_us(monotonic_ns: int) -> int:
    return (monotonic_ns // 1000) & 0xFFFFFFFF


def signed_delta_us(target: int, now: int) -> int:
    return ((target - now + 2**31) % 2**32) - 2**31


def rxpk(packet: RxPacket) -> dict:
    return {"tmst": timestamp_us(packet.rx_done_ns), "chan": 0, "rfch": 0,
            "freq": packet.frequency_hz / 1e6, "stat": 1 if packet.crc_ok else -1,
            "modu": "LORA", "datr": f"SF{packet.sf}BW{packet.bandwidth_hz // 1000}",
            "codr": f"4/{packet.coding_rate}", "rssi": round(packet.rssi), "lsnr": packet.snr,
            "size": len(packet.payload), "data": base64.b64encode(packet.payload).decode("ascii")}


def parse_txpk(body: dict) -> TxPacket:
    obj = body.get("txpk")
    if not isinstance(obj, dict):
        raise ProtocolError("Missing txpk object")

    def integer(key: str, low: int, high: int, default=None) -> int:
        value = obj.get(key, default)
        if type(value) is not int or not low <= value <= high:
            raise ProtocolError(f"Invalid txpk.{key}", "TX_POWER" if key == "powe" else "COLLISION_PACKET")
        return value

    if "tmms" in obj or "time" in obj:
        raise ProtocolError("GPS/absolute time scheduling is unsupported", "GPS_UNLOCKED")
    if obj.get("modu") != "LORA":
        raise ProtocolError("Only LORA modulation is supported")
    if integer("rfch", 0, 255) != 0:
        raise ProtocolError("Only RF chain 0 is supported", "TX_FREQ")
    freq = obj.get("freq")
    if type(freq) not in (int, float) or not math.isfinite(freq) or not 863 <= freq <= 870:
        raise ProtocolError("Invalid TX frequency", "TX_FREQ")
    rate = obj.get("datr")
    match = re.fullmatch(r"SF(7|8|9|10|11|12)BW(125|250|500)", rate) if isinstance(rate, str) else None
    if match is None or obj.get("codr") not in ("4/5", "4/6", "4/7", "4/8"):
        raise ProtocolError("Unsupported LoRa data/coding rate")
    if obj.get("ipol") is not True or obj.get("ncrc", False) is not True:
        raise ProtocolError("LoRaWAN downlink requires explicit ipol=true and ncrc=true")
    size = integer("size", 1, 255)
    data = obj.get("data")
    if not isinstance(data, str) or len(data) > 344:
        raise ProtocolError("Invalid Base64 size")
    try:
        # Semtech allows missing padding. Reject junk, whitespace and interior padding.
        raw = base64.b64decode(data + "=" * (-len(data) % 4), validate=True)
        if base64.b64encode(raw).decode().rstrip("=") != data.rstrip("="):
            raise ValueError("Noncanonical Base64")
    except (ValueError, binascii.Error) as exc:
        raise ProtocolError("Invalid Base64") from exc
    if len(raw) != size:
        raise ProtocolError("txpk.size does not match decoded bytes")
    immediate = obj.get("imme", False)
    if type(immediate) is not bool:
        raise ProtocolError("txpk.imme must be boolean")
    if immediate and "tmst" in obj:
        raise ProtocolError("Ambiguous immediate and timestamp timing")
    target = None if immediate else integer("tmst", 0, 0xFFFFFFFF)
    return TxPacket(raw, round(freq * 1e6), int(match[1]), int(match[2]) * 1000,
                    int(obj["codr"][-1]), integer("powe", 2, 17),
                    integer("prea", 6, 65535, 8), True, False, target)


def tx_ack(token: bytes, eui: str, error: str = "NONE") -> bytes:
    return encode(Kind.TX_ACK, token, eui, {"txpk_ack": {"error": error}})
