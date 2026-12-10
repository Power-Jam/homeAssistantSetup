import dataclasses
import threading
import time
import unittest
from unittest.mock import patch

from lora_gateway.config import Config, RadioConfig
from lora_gateway.radio.base import TxPacket
from lora_gateway.radio.sx1276 import (
    CRC_ERROR, DETECT_OPTIMIZE, DIO_MAPPING1, FIFO_PTR, FIFO_RX_CURRENT, FRF_MSB,
    HIGH_BW1, HIGH_BW2, HOP_CHANNEL, IF_FREQ1, IF_FREQ2, INVERT_IQ, INVERT_IQ2,
    IRQ_FLAGS, MODEM1, MODEM2, MODEM3, OP_MODE, PA_CONFIG, PAYLOAD_LENGTH,
    PKT_RSSI, PKT_SNR, RX_BYTES, RX_DONE, SYNC_WORD, TX_DONE, VERSION,
    RadioError, SX1276, discover_gpiochip, map_event_clock,
)
from tests.helpers import FakeClock, FakeEvent


class FakeCallback:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class FakeGPIO:
    RISING_EDGE = 1

    def __init__(self):
        self.values = {}
        self.claimed = []
        self.closed = []
        self.callback_fn = None
        self.callback_obj = FakeCallback()
        self.busy = False

    def gpiochip_open(self, index):
        return index

    def gpio_get_chip_info(self, handle):
        return [0, 54, f"gpiochip{handle}", "pinctrl-rp1" if handle == 4 else "pinctrl-bcm2712"]

    def gpiochip_close(self, handle):
        self.closed.append(handle)

    def gpio_claim_output(self, chip, pin, value):
        if self.busy:
            raise RadioError("GPIO busy")
        self.claimed.append(pin)
        self.values[pin] = value

    def gpio_claim_alert(self, chip, pin, edge):
        self.claimed.append(pin)

    def gpio_write(self, chip, pin, value):
        self.values[pin] = value

    def callback(self, chip, pin, edge, fn):
        self.callback_fn = fn
        return self.callback_obj


class FakeSPI:
    def __init__(self, gpio):
        self.gpio = gpio
        self.regs = bytearray(128)
        self.regs[VERSION] = 0x12
        self.regs[INVERT_IQ] = 0x27
        self.fifo = bytearray(256)
        self.pointer = 0
        self.opened = False
        self.closed = False
        self.fail_next = False
        self.auto_tx_done = True
        self.tx_snapshot = None
        self.fifo_writes = []
        self.transfers = []
        self.no_cs = False
        self.clock_ns = time.monotonic_ns

    def open(self, bus, cs):
        self.opened = True
        self.open_args = (bus, cs)

    def close(self):
        self.closed = True
        self.opened = False

    def xfer2(self, data):
        if not self.opened:
            raise OSError("SPI not open")
        if self.gpio.values.get(17) != 0:
            raise AssertionError("Software CS must stay asserted for the entire transfer")
        if self.fail_next:
            self.fail_next = False
            raise OSError("Injected SPI failure")
        self.transfers.append(list(data))
        address = data[0] & 0x7F
        writing = bool(data[0] & 0x80)
        result = [0]
        if address == 0:
            if writing:
                self.fifo_writes.append(bytes(data[1:]))
            for value in data[1:]:
                if writing:
                    self.fifo[self.pointer] = value
                    result.append(0)
                else:
                    result.append(self.fifo[self.pointer])
                self.pointer = (self.pointer + 1) % 256
            return result
        for index, value in enumerate(data[1:]):
            reg = address + index
            if writing:
                if reg == IRQ_FLAGS:
                    self.regs[reg] &= ~value
                else:
                    self.regs[reg] = value
                if reg == FIFO_PTR:
                    self.pointer = value
                if reg == OP_MODE and value == 0x83:
                    self.tx_snapshot = bytes(self.regs)
                    if self.auto_tx_done:
                        self.regs[IRQ_FLAGS] |= TX_DONE
                        self.gpio.callback_fn(4, 5, 1, self.clock_ns())
                result.append(0)
            else:
                result.append(self.regs[reg])
        return result

    def inject_rx(self, payload, *, crc=True, crc_present=True, snr_raw=0xF6):
        self.regs[RX_BYTES] = len(payload)
        self.regs[FIFO_RX_CURRENT] = 37
        for index, value in enumerate(payload):
            self.fifo[(37 + index) % 256] = value
        self.regs[PKT_RSSI] = 75
        self.regs[PKT_SNR] = snr_raw
        self.regs[HOP_CHANNEL] = 0x40 if crc_present else 0
        self.regs[IRQ_FLAGS] = RX_DONE | (0 if crc else CRC_ERROR)
        self.gpio.callback_fn(4, 5, 1, time.monotonic_ns())


class RegisterTests(unittest.TestCase):
    def make(self, *, enabled=False, clock_ns=time.monotonic_ns):
        cfg = dataclasses.replace(Config(), radio_mode="sx1276", gpio_chip="4", tx_enabled=enabled,
                                  tx_power_dbm=14 if enabled else None,
                                  tx_duty_cycle=0.01 if enabled else None, tx_done_margin_ms=1)
        gpio = FakeGPIO()
        spi = FakeSPI(gpio)
        spi.clock_ns = clock_ns
        radio = SX1276(cfg, spi=spi, gpio=gpio, clock_ns=clock_ns)
        return radio, spi, gpio

    def initialized(self, *, enabled=False, clock_ns=time.monotonic_ns):
        radio, spi, gpio = self.make(enabled=enabled, clock_ns=clock_ns)
        with patch("lora_gateway.radio.sx1276.time.sleep"):
            radio.initialize()
        self.addCleanup(radio.close)
        return radio, spi, gpio

    def test_chip_discovery_uses_label_not_index_and_real_lgpio_info_layout(self):
        gpio = FakeGPIO()
        self.assertEqual(discover_gpiochip(gpio, paths=["/dev/gpiochip0", "/dev/gpiochip4"]),
                         (4, "pinctrl-rp1"))
        self.assertEqual(gpio.closed, [0, 4])
        with self.assertRaises(RadioError):
            discover_gpiochip(gpio, paths=["/dev/gpiochip0"])

    def test_initial_registers_cs_and_only_required_gpio_claims(self):
        radio, spi, gpio = self.initialized()
        self.assertEqual(spi.open_args, (0, 0))
        self.assertTrue(spi.no_cs)
        self.assertEqual(spi.max_speed_hz, 1_000_000)
        self.assertEqual(gpio.claimed, [17, 25, 5])
        self.assertEqual(gpio.values[17], 1)
        self.assertEqual(spi.regs[OP_MODE], 0x85)
        self.assertEqual((spi.regs[MODEM1], spi.regs[MODEM2], spi.regs[MODEM3]), (0x72, 0x74, 0x04))
        self.assertEqual(spi.regs[SYNC_WORD], 0x34)
        self.assertEqual((spi.regs[INVERT_IQ], spi.regs[INVERT_IQ2]), (0x27, 0x1D))
        frf = int.from_bytes(spi.regs[FRF_MSB:FRF_MSB + 3], "big")
        self.assertLess(abs(frf * 32e6 / 2**19 - 868.1e6), 31)
        self.assertTrue(radio.health()["ready"])

    def test_rx_exact_fifo_current_address_signed_snr_and_hf_rssi(self):
        radio, spi, gpio = self.initialized()
        raw = bytes.fromhex("FF008012DEADBEEF")
        before = len(spi.transfers)
        spi.inject_rx(raw)
        self.assertEqual(len(spi.transfers), before)  # The GPIO callback performs zero SPI I/O.
        packet = radio.receive(0)
        self.assertEqual(packet.payload, raw)
        self.assertEqual(packet.snr, -2.5)
        self.assertEqual(packet.rssi, -84.5)
        self.assertTrue(packet.crc_ok)
        self.assertTrue(packet.timestamp_verified)
        self.assertLess(abs(packet.rx_done_ns - time.monotonic_ns()), 10_000_000)
        self.assertEqual(spi.regs[IRQ_FLAGS], 0)
        self.assertEqual(spi.regs[OP_MODE], 0x85)

    def test_crc_failed_or_missing_is_not_valid_uplink(self):
        radio, spi, _ = self.initialized()
        for options in ({"crc": False}, {"crc_present": False}):
            spi.inject_rx(b"\x01\x02\x03\x04", **options)
            self.assertFalse(radio.receive(0).crc_ok)
            self.assertEqual(spi.regs[OP_MODE], 0x85)

    def test_low_data_rate_and_500khz_errata(self):
        radio, spi, _ = self.initialized()
        radio.configure_rx(RadioConfig(sf=12))
        self.assertEqual(spi.regs[MODEM3], 0x0C)
        radio.configure_rx(RadioConfig(bandwidth_hz=500_000))
        self.assertEqual((spi.regs[HIGH_BW1], spi.regs[HIGH_BW2]), (0x02, 0x64))
        self.assertTrue(spi.regs[DETECT_OPTIMIZE] & 0x80)
        radio.configure_rx(RadioConfig())
        self.assertEqual(spi.regs[HIGH_BW1], 0x03)
        self.assertEqual((spi.regs[IF_FREQ2], spi.regs[IF_FREQ1]), (0, 0x40))
        self.assertFalse(spi.regs[DETECT_OPTIMIZE] & 0x80)

    def test_transmit_exact_raw_bytes_iq_crc_and_rx_restoration(self):
        clock = FakeClock()
        radio, spi, _ = self.initialized(enabled=True, clock_ns=clock.mono)
        payload = bytes.fromhex("20010203048000FF")
        packet = TxPacket(payload, 869_525_000, 12, 125_000, 5, 14)
        result = radio.transmit(packet, clock.mono() + 10_000_000, FakeEvent(clock))
        self.assertTrue(result.done)
        self.assertEqual(spi.fifo_writes[-1], payload)
        self.assertEqual(spi.tx_snapshot[PAYLOAD_LENGTH], len(payload))
        self.assertEqual((spi.tx_snapshot[INVERT_IQ], spi.tx_snapshot[INVERT_IQ2]), (0x26, 0x19))
        self.assertFalse(spi.tx_snapshot[MODEM2] & 4)
        self.assertEqual(spi.tx_snapshot[PA_CONFIG], 0x8C)
        self.assertEqual(spi.regs[OP_MODE], 0x85)
        self.assertEqual(spi.regs[DIO_MAPPING1], 0)
        self.assertEqual(spi.regs[MODEM2], 0x74)

    def test_tx_disabled_timeout_lateness_and_shutdown_restore_rx(self):
        radio, spi, _ = self.initialized()
        packet = TxPacket(b"12345", 868_100_000, 7, 125_000, 5, 14)
        self.assertEqual(radio.transmit(packet, time.monotonic_ns(), threading.Event()).reason, "tx_disabled")
        self.assertIsNone(spi.tx_snapshot)
        clock = FakeClock()
        enabled, enabled_spi, _ = self.initialized(enabled=True, clock_ns=clock.mono)
        enabled_spi.auto_tx_done = False
        result = enabled.transmit(packet, clock.mono() + 10_000_000, FakeEvent(clock))
        self.assertFalse(result.done)
        self.assertEqual(result.reason, "tx_done_timeout")
        self.assertEqual(enabled_spi.regs[OP_MODE], 0x85)
        late = enabled.transmit(packet, clock.mono() - 50_000_000, FakeEvent(clock))
        self.assertEqual(late.reason, "too_late_at_execution")
        stop = FakeEvent(clock)
        stop.set()
        self.assertEqual(enabled.transmit(packet, clock.mono() + 1_000_000, stop).reason, "shutdown")
        self.assertEqual(enabled_spi.regs[OP_MODE], 0x85)

    def test_spi_exception_releases_cs_and_other_threads_cannot_use_radio(self):
        radio, spi, gpio = self.initialized()
        spi.fail_next = True
        with self.assertRaises(OSError):
            radio._read(VERSION)
        self.assertEqual(gpio.values[17], 1)
        errors = []
        def other_owner():
            try:
                radio.receive(0)
            except RadioError as exc:
                errors.append(str(exc))
        thread = threading.Thread(target=other_owner)
        thread.start()
        thread.join()
        self.assertEqual(len(errors), 1)

    def test_tx_spi_exception_restores_original_rx(self):
        clock = FakeClock()
        radio, spi, gpio = self.initialized(enabled=True, clock_ns=clock.mono)
        transfer = radio._transfer
        def fail_fifo(values):
            if values[0] == 0x80:
                raise OSError("TX FIFO SPI failure")
            return transfer(values)
        packet = TxPacket(b"12345", 869_525_000, 12, 125_000, 5, 14)
        with patch.object(radio, "_transfer", side_effect=fail_fifo), self.assertRaisesRegex(OSError, "FIFO"):
            radio.transmit(packet, clock.mono() + 10_000_000, FakeEvent(clock))
        self.assertEqual(spi.regs[OP_MODE], 0x85)
        self.assertEqual(spi.regs[MODEM2], 0x74)
        self.assertEqual(spi.regs[INVERT_IQ2], 0x1D)
        self.assertEqual(gpio.values[17], 1)

    def test_bad_version_gpio_busy_and_readback_fail_with_cleanup(self):
        radio, spi, gpio = self.make()
        spi.regs[VERSION] = 0
        with patch("lora_gateway.radio.sx1276.time.sleep"), self.assertRaisesRegex(RadioError, "expected 0x12"):
            radio.initialize()
        self.assertTrue(spi.closed)
        self.assertTrue(gpio.callback_obj.cancelled)
        radio, spi, gpio = self.make()
        gpio.busy = True
        with self.assertRaisesRegex(RadioError, "GPIO busy"):
            radio.initialize()
        self.assertIn(4, gpio.closed)
        initialized, _, _ = self.initialized()
        with patch.object(initialized, "_read", return_value=0), self.assertRaisesRegex(RadioError, "readback"):
            initialized._checked(SYNC_WORD, 0x34)

    def test_clock_domains_and_unverified_polled_irq(self):
        mono, wall = 10_000_000_000, 1_800_000_000_000_000_000
        self.assertEqual(map_event_clock(mono - 1000, mono, wall), (mono - 1000, "monotonic", 1000))
        self.assertEqual(map_event_clock(wall - 2000, mono, wall), (mono - 2000, "realtime-mapped", 2000))
        with self.assertRaises(RadioError):
            map_event_clock(1, mono, wall)
        radio, spi, _ = self.initialized()
        spi.inject_rx(b"12345")
        radio._drain_events()
        self.assertFalse(radio.receive(0).timestamp_verified)
        self.assertFalse(radio.health()["timestamp_verified"])


if __name__ == "__main__":
    unittest.main()
