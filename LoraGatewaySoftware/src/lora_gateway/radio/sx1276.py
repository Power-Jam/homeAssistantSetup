"""Raw SX1276 driver, one owning thread, software CS and queued DIO0 events.

Register definitions: Semtech SX1276/77/78/79 datasheet rev.7 (May 2020).
Errata 2.1/2.3: Semtech LoRaMac-node SX1276 reference driver.
No RadioHead framing or LoRaWAN payload interpretation is used.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from pathlib import Path

from lora_gateway.config import Config, RadioConfig
from lora_gateway.radio.base import RxPacket, TxPacket, TxResult, airtime_s

LOG = logging.getLogger(__name__)

FIFO = 0x00
OP_MODE = 0x01
FRF_MSB = 0x06
PA_CONFIG = 0x09
PA_RAMP = 0x0A
OCP = 0x0B
LNA = 0x0C
FIFO_PTR = 0x0D
FIFO_TX_BASE = 0x0E
FIFO_RX_BASE = 0x0F
FIFO_RX_CURRENT = 0x10
IRQ_MASK = 0x11
IRQ_FLAGS = 0x12
RX_BYTES = 0x13
PKT_SNR = 0x19
PKT_RSSI = 0x1A
HOP_CHANNEL = 0x1C
MODEM1 = 0x1D
MODEM2 = 0x1E
PREAMBLE_MSB = 0x20
PAYLOAD_LENGTH = 0x22
MAX_PAYLOAD = 0x23
HOP_PERIOD = 0x24
MODEM3 = 0x26
IF_FREQ2 = 0x2F
IF_FREQ1 = 0x30
DETECT_OPTIMIZE = 0x31
INVERT_IQ = 0x33
HIGH_BW1 = 0x36
DETECT_THRESHOLD = 0x37
SYNC_WORD = 0x39
HIGH_BW2 = 0x3A
INVERT_IQ2 = 0x3B
DIO_MAPPING1 = 0x40
VERSION = 0x42
PA_DAC = 0x4D
RX_DONE = 0x40
CRC_ERROR = 0x20
TX_DONE = 0x08


class RadioError(RuntimeError):
    pass


def discover_gpiochip(lgpio, override: str = "auto", paths=None) -> tuple[int, str]:
    """Read the kernel chip label through lgpio, including inside a device-only container."""
    if override != "auto":
        paths = [Path(f"/dev/gpiochip{override}") if override.isdigit() else Path(override)]
    elif paths is None:
        paths = sorted(Path("/dev").glob("gpiochip*"))
    matches = []
    errors = []
    for path in paths:
        match = re.fullmatch(r"gpiochip(\d+)", Path(path).name)
        if not match:
            continue
        index = int(match[1])
        handle = None
        try:
            handle = lgpio.gpiochip_open(index)
            info = lgpio.gpio_get_chip_info(handle)
            # lgpio 0.2.2.0: [status, line_count, name, label].
            if len(info) != 4 or info[0] != 0:
                raise RadioError("Unable to read GPIO chip info")
            label = info[3].decode() if isinstance(info[3], bytes) else str(info[3])
            if "rp1" in label.lower() or override != "auto":
                matches.append((index, label))
        except Exception as exc:
            errors.append(f"{path}: {exc}")
        finally:
            if handle is not None:
                lgpio.gpiochip_close(handle)
    if len(matches) != 1:
        raise RadioError("Expected one accessible RP1 GPIO chip; check device mapping/permissions or GPIO_CHIP. "
                         + "; ".join(errors))
    return matches[0]


def map_event_clock(tick_ns: int, arrival_ns: int, wall_ns: int) -> tuple[int, str, int]:
    """Verify clock origin on every event; never assume lgpio's timestamp epoch.

    Linux GPIO alerts can use monotonic or (old kernels) realtime nanoseconds.
    Realtime is mapped with the callback's sampled wall/monotonic pair. Unknown
    domains or callbacks delayed >500ms are rejected, rather than invented.
    """
    for domain, now in (("monotonic", arrival_ns), ("realtime-mapped", wall_ns)):
        lag = now - tick_ns
        if 0 <= lag <= 500_000_000:
            return arrival_ns - lag, domain, lag
    raise RadioError("GPIO timestamp clock cannot be verified (or event delayed >500ms)")


class SX1276:
    def __init__(self, config: Config, *, spi=None, gpio=None, clock_ns=time.monotonic_ns):
        self.config = config
        self.rx = config.rx
        self.spi = spi
        self.gpio = gpio
        self.clock_ns = clock_ns
        self.chip = None
        self.chip_label = None
        self.callback = None
        self.owner = None
        self.ready = False
        self.version = None
        self.events: queue.Queue[tuple[int, int, int]] = queue.Queue(config.queue_size)
        self.irq_drops = 0
        self.irq_missing = 0
        self.clock_domain = "unverified"
        self.callback_lag_us = None
        self.last_config_us = None
        self.spi_opened = False
        self.cs_claimed = False
        self.lora_entered = False

    def _assert_owner(self) -> None:
        if self.owner != threading.get_ident():
            raise RadioError("Only the radio owner thread may access SPI/GPIO")

    def _transfer(self, values: list[int]) -> list[int]:
        self._assert_owner()
        self.gpio.gpio_write(self.chip, self.config.gpio_cs, 0)
        try:
            result = self.spi.xfer2(values)
            if len(result) != len(values):
                raise RadioError("Short SPI transfer")
            return result
        finally:
            self.gpio.gpio_write(self.chip, self.config.gpio_cs, 1)

    def _read(self, address: int) -> int:
        return self._transfer([address & 0x7F, 0])[1]

    def _write(self, address: int, value: int) -> None:
        self._transfer([address | 0x80, value & 0xFF])

    def _checked(self, address: int, value: int) -> None:
        self._write(address, value)
        readback = self._read(address)
        if readback != value:
            raise RadioError(f"Register 0x{address:02X} readback 0x{readback:02X}, expected 0x{value:02X}")

    def _on_dio0(self, chip: int, gpio: int, level: int, tick: int) -> None:
        if level != 1:
            return
        arrival = self.clock_ns()
        wall = time.time_ns()
        try:
            self.events.put_nowait((tick, arrival, wall))
        except queue.Full:
            self.irq_drops += 1

    def _drain_events(self) -> None:
        while True:
            try:
                self.events.get_nowait()
            except queue.Empty:
                break

    def initialize(self) -> None:
        self.owner = threading.get_ident()
        try:
            if self.gpio is None:
                import lgpio
                self.gpio = lgpio
            index, self.chip_label = discover_gpiochip(self.gpio, self.config.gpio_chip)
            self.chip = self.gpio.gpiochip_open(index)
            self.gpio.gpio_claim_output(self.chip, self.config.gpio_cs, 1)
            self.cs_claimed = True
            self.gpio.gpio_claim_output(self.chip, self.config.gpio_reset, 1)
            self.gpio.gpio_claim_alert(self.chip, self.config.gpio_dio0, self.gpio.RISING_EDGE)
            self.callback = self.gpio.callback(self.chip, self.config.gpio_dio0,
                                               self.gpio.RISING_EDGE, self._on_dio0)
            if self.spi is None:
                import spidev
                self.spi = spidev.SpiDev()
            bus, cs = map(int, re.fullmatch(r"/dev/spidev(\d+)\.(\d+)", self.config.spi_device).groups())
            self.spi.open(bus, cs)
            self.spi_opened = True
            self.spi.mode = 0
            self.spi.max_speed_hz = self.config.spi_speed_hz
            self.spi.no_cs = True
            if not self.spi.no_cs:
                raise RadioError("SPI_NO_CS is unavailable; software CS cannot be guaranteed")
            self.gpio.gpio_write(self.chip, self.config.gpio_reset, 0)
            time.sleep(0.001)
            self.gpio.gpio_write(self.chip, self.config.gpio_reset, 1)
            time.sleep(0.010)
            self.version = self._read(VERSION)
            if self.version != 0x12:
                raise RadioError(f"SX1276 version 0x{self.version:02X}, expected 0x12; inspect wiring/power/SPI")
            # FSK standby, PA off, calibrate the HF RX chain before changing register banks.
            self._write(OP_MODE, 0x00)
            self._write(OP_MODE, 0x01)
            time.sleep(0.005)
            pa = self._read(PA_CONFIG)
            self._write(PA_CONFIG, 0)
            self._frequency(self.rx.frequency_hz)
            self._write(0x3B, self._read(0x3B) | 0x40)  # FSK RegImageCal: ImageCalStart.
            end = self.clock_ns() + 250_000_000
            while self._read(0x3B) & 0x20:  # ImageCalRunning, not ImageCalStart.
                if self.clock_ns() >= end:
                    raise RadioError("HF image calibration timed out")
                time.sleep(0.001)
            self._write(PA_CONFIG, pa)
            self._write(OP_MODE, 0x00)  # LongRangeMode can only change in sleep.
            self._checked(OP_MODE, 0x80)
            self.lora_entered = True
            self._write(OP_MODE, 0x81)
            time.sleep(0.005)
            self._checked(FIFO_TX_BASE, 0)
            self._checked(FIFO_RX_BASE, 0)
            self._checked(MAX_PAYLOAD, 255)
            self._checked(LNA, 0x23)  # LnaGain=1, HF LNA boost.
            self._checked(OCP, 0x2B)  # OCP on, 100 mA.
            self._checked(PA_DAC, 0x84)  # Normal PA mode; never enable +20dBm.
            self._checked(PA_RAMP, 0x09)  # 40us ramp.
            self.configure_rx(self.rx)
            self.ready = True
            LOG.info("radio_ready backend=sx1276 version=0x12 chip=%s SPI_NO_CS=true freq_hz=%s SF=%s BW=%s",
                     self.chip_label, self.rx.frequency_hz, self.rx.sf, self.rx.bandwidth_hz)
        except Exception:
            try:
                self.close()
            except Exception:
                LOG.warning("Additional SPI error during failed initialization cleanup")
            raise

    def _frequency(self, hz: int) -> None:
        frf = round(hz * (1 << 19) / 32_000_000)
        for address, shift in ((FRF_MSB, 16), (FRF_MSB + 1, 8), (FRF_MSB + 2, 0)):
            self._checked(address, (frf >> shift) & 255)

    def _modem(self, frequency_hz: int, sf: int, bw: int, cr: int, preamble: int,
               crc: bool, inverted_tx: bool) -> None:
        self._write(OP_MODE, 0x81)
        self._frequency(frequency_hz)
        self._checked(MODEM1, ({125_000: 7, 250_000: 8, 500_000: 9}[bw] << 4) | ((cr - 4) << 1))
        self._checked(MODEM2, (sf << 4) | (int(crc) << 2))
        self._checked(MODEM3, 0x04 | (0x08 if (2**sf) / bw >= 0.016 else 0))
        self._checked(PREAMBLE_MSB, preamble >> 8)
        self._checked(PREAMBLE_MSB + 1, preamble & 255)
        self._checked(SYNC_WORD, self.config.rx.sync_word)
        self._checked(HOP_PERIOD, 0)
        optimize = (self._read(DETECT_OPTIMIZE) & 0x78) | 0x03
        self._checked(DETECT_OPTIMIZE, optimize | (0x80 if bw == 500_000 else 0))
        self._checked(DETECT_THRESHOLD, 0x0A)
        # Errata 2.1: HF bandwidth 500kHz sensitivity; 2.3: spurious RX response.
        self._checked(HIGH_BW1, 0x02 if bw == 500_000 else 0x03)
        if bw == 500_000:
            self._checked(HIGH_BW2, 0x64)
        else:
            self._checked(IF_FREQ2, 0x00)
            self._checked(IF_FREQ1, 0x40)
        # Bit 0 has inverted polarity in Semtech's reference driver: 0 = TX inversion ON.
        iq = (self._read(INVERT_IQ) & ~0x41) | (0 if inverted_tx else 1)
        self._checked(INVERT_IQ, iq)  # RX bit6 always 0: normal uplink IQ.
        self._checked(INVERT_IQ2, 0x19 if inverted_tx else 0x1D)

    def configure_rx(self, config: RadioConfig) -> None:
        self._assert_owner()
        start = self.clock_ns()
        self.rx = config
        self._modem(config.frequency_hz, config.sf, config.bandwidth_hz, config.coding_rate,
                    config.preamble, True, False)
        self._checked(DIO_MAPPING1, 0x00)  # DIO0=RxDone; DIO1/2 unused/unclaimed.
        self._checked(IRQ_MASK, 0x9F)  # Unmask RxDone and PayloadCrcError.
        self._write(FIFO_PTR, 0)
        self._write(IRQ_FLAGS, 0xFF)  # Write one to clear.
        self._drain_events()
        self._checked(OP_MODE, 0x85)  # HF, LoRa, RX continuous.
        self.last_config_us = (self.clock_ns() - start) / 1000

    def receive(self, timeout: float) -> RxPacket | None:
        self._assert_owner()
        verified = False
        try:
            tick, arrival, wall = self.events.get(timeout=max(0, timeout))
            try:
                stamp, self.clock_domain, lag = map_event_clock(tick, arrival, wall)
                self.callback_lag_us = lag / 1000
                verified = True
            except RadioError as exc:
                LOG.error("rx_timestamp_unverified reason=%s", exc)
                self.clock_domain = "unverified"
                stamp = arrival
        except queue.Empty:
            stamp = self.clock_ns()
        flags = self._read(IRQ_FLAGS)
        if not flags & RX_DONE:
            if flags:
                self._write(IRQ_FLAGS, flags)
            return None
        if not verified:
            self.clock_domain = "unverified"
            self.irq_missing += 1
            LOG.warning("rx_irq_without_verified_timestamp; tmst is poll/callback estimate")
        # Freeze FIFO/metadata while extracting this packet. There is a short RX gap.
        self._write(OP_MODE, 0x81)
        try:
            crc_ok = not bool(flags & CRC_ERROR) and bool(self._read(HOP_CHANNEL) & 0x40)
            size = self._read(RX_BYTES)
            self._write(FIFO_PTR, self._read(FIFO_RX_CURRENT))
            raw = bytes(self._transfer([FIFO] + [0] * size)[1:]) if size else b""
            snr_raw = self._read(PKT_SNR)
            snr = (snr_raw if snr_raw < 128 else snr_raw - 256) / 4
            rssi = -157 + self._read(PKT_RSSI) + min(snr, 0)
            return RxPacket(raw, self.rx.frequency_hz, self.rx.sf, self.rx.bandwidth_hz,
                            self.rx.coding_rate, rssi, snr, crc_ok, stamp, verified)
        finally:
            self._write(IRQ_FLAGS, 0xFF)
            self._drain_events()
            self._write(OP_MODE, 0x85)

    def transmit(self, packet: TxPacket, deadline_ns: int, stop: threading.Event) -> TxResult:
        self._assert_owner()
        if not self.config.tx_enabled:
            return TxResult(False, None, None, None, "tx_disabled")
        if packet.power_dbm > self.config.tx_power_dbm or packet.frequency_hz not in self.config.tx_allowed_freq_hz:
            return TxResult(False, None, None, None, "tx_policy")
        command_ns = estimated_ns = None
        try:
            started = self.clock_ns()
            self._modem(packet.frequency_hz, packet.sf, packet.bandwidth_hz, packet.coding_rate,
                        packet.preamble, packet.crc_enabled, packet.inverted_iq)
            self._checked(PA_CONFIG, 0x80 | (packet.power_dbm - 2))  # PA_BOOST Pout=2+OutputPower.
            self._checked(DIO_MAPPING1, 0x40)  # DIO0=TxDone.
            self._checked(IRQ_MASK, 0xF7)
            self._write(FIFO_PTR, 0)
            self._transfer([FIFO | 0x80] + list(packet.payload))  # Exactly the received txpk bytes.
            self._checked(PAYLOAD_LENGTH, len(packet.payload))
            self._write(IRQ_FLAGS, 0xFF)
            self._drain_events()
            self.last_config_us = (self.clock_ns() - started) / 1000
            command_due = deadline_ns - self.config.tx_startup_us * 1000
            if stop.wait(max(0, (command_due - self.clock_ns()) / 1e9)):
                return TxResult(False, None, None, None, "shutdown")
            if self.clock_ns() - command_due > self.config.tx_max_late_us * 1000:
                return TxResult(False, None, None, None, "too_late_at_execution")
            self._write(OP_MODE, 0x83)
            command_ns = self.clock_ns()  # Observed SPI write completion, NOT measured RF start.
            estimated_ns = command_ns + self.config.tx_startup_us * 1000
            end = command_ns + int((airtime_s(packet) + self.config.tx_done_margin_ms / 1000) * 1e9)
            while self.clock_ns() < end and not stop.is_set():
                if self._read(IRQ_FLAGS) & TX_DONE:
                    done = self.clock_ns()
                    try:
                        tick, arrival, wall = self.events.get_nowait()
                        done, _, _ = map_event_clock(tick, arrival, wall)
                    except (queue.Empty, RadioError):
                        pass
                    return TxResult(True, command_ns, estimated_ns, done)
                stop.wait(0.001)
            return TxResult(False, command_ns, estimated_ns, None,
                            "shutdown" if stop.is_set() else "tx_done_timeout")
        finally:
            self.configure_rx(self.config.rx)

    def health(self) -> dict:
        self._assert_owner()
        # A real SPI read detects unplugged/broken hardware even when there is no RF traffic.
        live_version = self._read(VERSION) if self.ready else None
        if self.ready and live_version != 0x12:
            raise RadioError(f"Radio health version changed to {live_version!r}")
        return {"ready": self.ready, "backend": "sx1276", "version": live_version,
                "chip_label": self.chip_label, "timestamp_verified": self.clock_domain != "unverified",
                "event_clock": self.clock_domain, "callback_lag_us": self.callback_lag_us,
                "config_duration_us": self.last_config_us, "irq_drops": self.irq_drops,
                "irq_without_verified_timestamp": self.irq_missing}

    def close(self) -> None:
        self._assert_owner()
        self.ready = False
        if self.callback is not None:
            self.callback.cancel()
            self.callback = None
        try:
            if self.spi_opened and self.cs_claimed and self.chip is not None:
                self._write(OP_MODE, 0x80 if self.lora_entered else 0x00)
        finally:
            try:
                if self.spi is not None:
                    self.spi.close()
                    self.spi_opened = False
            finally:
                if self.chip is not None:
                    self.gpio.gpiochip_close(self.chip)
                    self.chip = None
