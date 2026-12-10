import base64
import unittest

from lora_gateway.protocol import (Kind, ProtocolError, decode, encode, parse_txpk,
                                   rxpk, signed_delta_us, timestamp_us, tx_ack)
from lora_gateway.radio.base import RxPacket
from tests.helpers import txpk

EUI = "0102030405060708"
TOKEN = b"\x12\x34"


class ProtocolTests(unittest.TestCase):
    def test_golden_binary_fixtures_all_six_messages(self):
        fixtures = [
            (Kind.PUSH_DATA, {"rxpk": []}, "021234000102030405060708", b'{"rxpk":[]}'),
            (Kind.PUSH_ACK, None, "02123401", b""),
            (Kind.PULL_DATA, None, "021234020102030405060708", b""),
            (Kind.PULL_RESP, {"txpk": {}}, "02123403", b'{"txpk":{}}'),
            (Kind.PULL_ACK, None, "02123404", b""),
            (Kind.TX_ACK, {"txpk_ack": {"error": "NONE"}}, "021234050102030405060708",
             b'{"txpk_ack":{"error":"NONE"}}'),
        ]
        for kind, body, prefix, tail in fixtures:
            with self.subTest(kind=kind):
                wire = encode(kind, TOKEN, EUI, body)
                self.assertEqual(wire, bytes.fromhex(prefix) + tail)
                message = decode(wire)
                self.assertEqual((message.kind, message.token, message.body), (kind, TOKEN, body))
                self.assertEqual(message.eui, EUI if kind in (Kind.PUSH_DATA, Kind.PULL_DATA, Kind.TX_ACK) else None)
        self.assertIsNone(decode(encode(Kind.TX_ACK, TOKEN, EUI)).body)
        self.assertEqual(decode(tx_ack(TOKEN, EUI, "TOO_LATE")).body["txpk_ack"]["error"], "TOO_LATE")

    def test_unmodified_payload_and_microsecond_rollover(self):
        payload = bytes.fromhex("FF00123480AB01")
        packet = RxPacket(payload, 868_100_000, 7, 125_000, 5, -82, -2.5, True, (2**32 + 123) * 1000 + 999)
        data = rxpk(packet)
        self.assertEqual(data["tmst"], 123)
        self.assertEqual(data["size"], len(payload))
        self.assertEqual(base64.b64decode(data["data"]), payload)
        self.assertEqual(data["freq"], 868.1)
        self.assertEqual(data["lsnr"], -2.5)
        self.assertNotIn("time", data)
        self.assertNotIn("tmms", data)
        self.assertEqual(timestamp_us(1_000_999), 1000)
        self.assertEqual(signed_delta_us(5, 0xFFFFFFFE), 7)
        self.assertEqual(signed_delta_us(0xFFFFFFFE, 5), -7)

    def test_malformed_framing_and_json(self):
        cases = [b"", b"\x01\x00\x00\x02", b"\x02\x00\x00\xff", b"\x02\x00\x00\x02",
                 bytes.fromhex("02123400") + b"1234", bytes.fromhex("02123401") + b"extra",
                 bytes.fromhex("02123403"), bytes.fromhex("02123403") + b"[]",
                 bytes.fromhex("02123403") + b'{"x":NaN}',
                 bytes.fromhex("02123403") + b'{"txpk":{},"txpk":{}}',
                 bytes.fromhex("02123403") + b"\xff", b"x" * 8193]
        for data in cases:
            with self.subTest(data=data[:50]), self.assertRaises(ProtocolError):
                decode(data)

    def test_strict_downlink_validation_and_optional_base64_padding(self):
        packet = parse_txpk(txpk())
        self.assertEqual(packet.payload, bytes([1, 2, 3, 4, 5]))
        self.assertFalse(packet.crc_enabled)
        self.assertTrue(packet.inverted_iq)
        self.assertEqual(parse_txpk(txpk(data="AQIDBAU")).payload, packet.payload)
        bad_fields = [("modu", "FSK"), ("rfch", 1), ("freq", 915), ("freq", True), ("freq", float("nan")),
                      ("datr", "SF6BW125"), ("codr", "4/9"), ("ipol", False), ("ipol", 1),
                      ("ncrc", False), ("size", True), ("size", 6), ("data", "AQID BAU="),
                      ("data", "AQIDBAU=garbage"), ("data", "AQIDBAV="), ("powe", 18),
                      ("tmst", -1), ("tmst", 2**32), ("prea", 5), ("imme", "true")]
        for key, value in bad_fields:
            with self.subTest(key=key, value=value), self.assertRaises(ProtocolError):
                parse_txpk(txpk(**{key: value}))
        for field in ("ncrc", "ipol", "rfch", "tmst", "data"):
            body = txpk()
            del body["txpk"][field]
            with self.subTest(missing=field), self.assertRaises(ProtocolError):
                parse_txpk(body)
        for key in ("tmms", "time"):
            with self.assertRaises(ProtocolError) as caught:
                parse_txpk(txpk(**{key: 123}))
            self.assertEqual(caught.exception.error, "GPS_UNLOCKED")


if __name__ == "__main__":
    unittest.main()
