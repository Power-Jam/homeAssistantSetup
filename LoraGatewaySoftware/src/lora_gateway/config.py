"""Validated environment configuration; importing this module has no side effects."""

from __future__ import annotations

import math
import ipaddress
import os
import re
from dataclasses import dataclass, field
from typing import Mapping


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RadioConfig:
    frequency_hz: int = 868_100_000
    sf: int = 7
    bandwidth_hz: int = 125_000
    coding_rate: int = 5
    sync_word: int = 0x34
    preamble: int = 8

    def __post_init__(self) -> None:
        if not 863_000_000 <= self.frequency_hz <= 870_000_000:
            raise ConfigError("LORA_FREQUENCY_MHZ must be in EU863-870")
        if self.sf not in range(7, 13):
            raise ConfigError("LORA_SF must be 7..12 (explicit header)")
        if self.bandwidth_hz not in (125_000, 250_000, 500_000):
            raise ConfigError("LORA_BANDWIDTH_HZ must be 125000, 250000 or 500000")
        if self.coding_rate not in (5, 6, 7, 8):
            raise ConfigError("LORA_CODING_RATE must be 5..8 (4/5..4/8)")
        if self.sync_word != 0x34:
            raise ConfigError("LoRaWAN requires LORA_SYNC_WORD=0x34")
        if not 6 <= self.preamble <= 65535:
            raise ConfigError("LORA_PREAMBLE must be 6..65535")


@dataclass(frozen=True)
class Config:
    radio_mode: str = "mock"
    forwarding_enabled: bool = False
    gateway_eui: str = ""
    server_host: str = ""
    server_port_up: int = 1700
    server_port_down: int = 1700
    spi_device: str = "/dev/spidev0.0"
    spi_speed_hz: int = 1_000_000
    gpio_chip: str = "auto"
    gpio_cs: int = 17
    gpio_reset: int = 25
    gpio_dio0: int = 5
    gpio_dio1: int = 6
    gpio_dio2: int = 13
    rx: RadioConfig = field(default_factory=RadioConfig)
    tx_enabled: bool = False
    tx_allowed_freq_hz: tuple[int, ...] = (868_100_000, 869_525_000)
    tx_power_dbm: int | None = None
    tx_duty_cycle: float | None = None
    tx_state_path: str = "/var/lib/lora-gateway/duty-cycle.json"
    tx_allow_immediate: bool = False
    tx_min_lead_ms: float = 50.0
    tx_max_horizon_s: float = 30.0
    tx_prepare_ms: float = 20.0
    tx_startup_us: int = 1500
    tx_max_late_us: int = 5000
    tx_done_margin_ms: float = 250.0
    queue_size: int = 32
    pull_interval_s: float = 10.0
    stat_interval_s: float = 30.0
    ack_timeout_s: float = 3.0
    network_health_s: float = 120.0
    health_path: str = "/run/lora-gateway/health.json"
    log_level: str = "INFO"
    mock_interval_s: float = 0.0
    mock_payload_hex: str = "0102030405"

    def __post_init__(self) -> None:
        if self.radio_mode not in ("mock", "sx1276"):
            raise ConfigError("RADIO_MODE must be mock or sx1276")
        if self.gateway_eui and not re.fullmatch(r"[0-9a-fA-F]{16}", self.gateway_eui):
            raise ConfigError("GATEWAY_EUI must contain exactly 16 hexadecimal characters")
        if self.forwarding_enabled:
            if not self.gateway_eui or int(self.gateway_eui, 16) in (0, 2**64 - 1):
                raise ConfigError("Forwarding requires a stable, nonzero GATEWAY_EUI")
            if not self.server_host or any(c.isspace() for c in self.server_host) or "://" in self.server_host:
                raise ConfigError("SERVER_HOST is mandatory: a hostname/IP, without scheme or port")
            if any(c in self.server_host for c in ("/", "\\", "\0", "[", "]")):
                raise ConfigError("SERVER_HOST must not contain a path, NUL or URL brackets")
            if ":" in self.server_host:
                try:
                    ipaddress.IPv6Address(self.server_host)
                except ValueError as exc:
                    raise ConfigError("Set SERVER_PORT_UP/DOWN separately; SERVER_HOST is a bare host/IP") from exc
        for port in (self.server_port_up, self.server_port_down):
            if not 1 <= port <= 65535:
                raise ConfigError("Server ports must be 1..65535")
        if not re.fullmatch(r"/dev/spidev\d+\.\d+", self.spi_device):
            raise ConfigError("SPI_DEVICE must be /dev/spidevBUS.CS")
        if not 100_000 <= self.spi_speed_hz <= 5_000_000:
            raise ConfigError("SPI_SPEED_HZ must be 100000..5000000")
        if self.gpio_chip != "auto" and not re.fullmatch(r"(?:/dev/gpiochip)?\d+", self.gpio_chip):
            raise ConfigError("GPIO_CHIP must be auto, an index or /dev/gpiochipN")
        pins = (self.gpio_cs, self.gpio_reset, self.gpio_dio0, self.gpio_dio1, self.gpio_dio2)
        if len(set(pins)) != len(pins) or any(p < 0 or p > 27 for p in pins):
            raise ConfigError("GPIO assignments must be distinct BCM numbers in 0..27")
        if set(pins) & {7, 8, 9, 10, 11}:
            raise ConfigError("GPIO assignments must not claim SPI0/CE0/CE1 pins")
        if not self.tx_allowed_freq_hz or any(not 863_000_000 <= f <= 870_000_000 for f in self.tx_allowed_freq_hz):
            raise ConfigError("TX_ALLOWED_FREQ_MHZ must be a nonempty EU868 allowlist")
        if self.tx_power_dbm is not None and not 2 <= self.tx_power_dbm <= 17:
            raise ConfigError("TX_POWER_DBM must be 2..17 (RFM95 PA_BOOST, no +20 dBm mode)")
        if self.tx_duty_cycle is not None and not 0 < self.tx_duty_cycle <= 0.01:
            raise ConfigError("TX_DUTY_CYCLE must be a fraction >0 and <=0.01")
        if self.tx_enabled and (self.tx_power_dbm is None or self.tx_duty_cycle is None or not self.tx_state_path):
            raise ConfigError("TX requires explicit TX_POWER_DBM, TX_DUTY_CYCLE and TX_STATE_PATH")
        # Only these two lab sub-bands have an implemented airtime policy.
        if self.tx_enabled and any(not (868_000_000 <= f <= 868_600_000 or 869_400_000 <= f <= 869_650_000)
                                   for f in self.tx_allowed_freq_hz):
            raise ConfigError("TX allowlist must fit implemented 868.0-868.6 / 869.4-869.65 MHz sub-bands")
        positive = (self.tx_min_lead_ms, self.tx_max_horizon_s, self.tx_prepare_ms,
                    self.tx_done_margin_ms, self.pull_interval_s, self.stat_interval_s,
                    self.ack_timeout_s, self.network_health_s)
        if any(not math.isfinite(v) or v <= 0 for v in positive):
            raise ConfigError("Timing intervals must be finite and positive")
        if not self.tx_min_lead_ms > self.tx_prepare_ms + self.tx_startup_us / 1000:
            raise ConfigError("TX_MIN_LEAD_MS must exceed preparation + startup time")
        if not self.tx_min_lead_ms / 1000 < self.tx_max_horizon_s <= 60:
            raise ConfigError("TX_MAX_HORIZON_S must exceed minimum lead and be <=60")
        if not 0 <= self.tx_startup_us <= 100_000 or not 0 <= self.tx_max_late_us <= 100_000:
            raise ConfigError("TX_STARTUP_US and TX_MAX_LATE_US must be 0..100000")
        if not 1 <= self.queue_size <= 256:
            raise ConfigError("QUEUE_SIZE must be 1..256")
        if not math.isfinite(self.mock_interval_s) or self.mock_interval_s < 0:
            raise ConfigError("MOCK_INTERVAL_S must be finite and >=0")
        try:
            payload = bytes.fromhex(self.mock_payload_hex)
        except ValueError as exc:
            raise ConfigError("MOCK_PAYLOAD_HEX must be hex bytes") from exc
        if not 1 <= len(payload) <= 255:
            raise ConfigError("Mock payload must contain 1..255 bytes")
        if self.log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            raise ConfigError("LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        env = os.environ if env is None else env

        def s(key: str, default: str = "") -> str:
            return env.get(key, default).strip()

        def b(key: str, default: bool = False) -> bool:
            value = s(key, str(default)).lower()
            if value not in ("true", "false"):
                raise ConfigError(f"{key} must be true or false")
            return value == "true"

        def i(key: str, default: int) -> int:
            try:
                return int(s(key, str(default)), 0) if s(key, str(default)).lower().startswith("0x") else int(s(key, str(default)))
            except ValueError as exc:
                raise ConfigError(f"{key} must be an integer") from exc

        def f(key: str, default: float) -> float:
            try:
                value = float(s(key, str(default)))
            except ValueError as exc:
                raise ConfigError(f"{key} must be a number") from exc
            if not math.isfinite(value):
                raise ConfigError(f"{key} must be finite")
            return value

        try:
            allowed = tuple(round(float(x.strip()) * 1e6) for x in s("TX_ALLOWED_FREQ_MHZ", "868.1,869.525").split(","))
        except (ValueError, OverflowError) as exc:
            raise ConfigError("Invalid TX_ALLOWED_FREQ_MHZ") from exc
        return cls(
            radio_mode=s("RADIO_MODE", "mock"), forwarding_enabled=b("FORWARDING_ENABLED"),
            gateway_eui=s("GATEWAY_EUI").upper(), server_host=s("SERVER_HOST"),
            server_port_up=i("SERVER_PORT_UP", 1700), server_port_down=i("SERVER_PORT_DOWN", 1700),
            spi_device=s("SPI_DEVICE", "/dev/spidev0.0"), spi_speed_hz=i("SPI_SPEED_HZ", 1_000_000),
            gpio_chip=s("GPIO_CHIP", "auto"), gpio_cs=i("GPIO_CS", 17), gpio_reset=i("GPIO_RESET", 25),
            gpio_dio0=i("GPIO_DIO0", 5), gpio_dio1=i("GPIO_DIO1", 6), gpio_dio2=i("GPIO_DIO2", 13),
            rx=RadioConfig(round(f("LORA_FREQUENCY_MHZ", 868.1) * 1e6), i("LORA_SF", 7),
                           i("LORA_BANDWIDTH_HZ", 125_000), i("LORA_CODING_RATE", 5),
                           i("LORA_SYNC_WORD", 0x34), i("LORA_PREAMBLE", 8)),
            tx_enabled=b("TX_ENABLED"), tx_allowed_freq_hz=allowed,
            tx_power_dbm=i("TX_POWER_DBM", 0) if s("TX_POWER_DBM") else None,
            tx_duty_cycle=f("TX_DUTY_CYCLE", 0) if s("TX_DUTY_CYCLE") else None,
            tx_state_path=s("TX_STATE_PATH", "/var/lib/lora-gateway/duty-cycle.json"),
            tx_allow_immediate=b("TX_ALLOW_IMMEDIATE"), tx_min_lead_ms=f("TX_MIN_LEAD_MS", 50),
            tx_max_horizon_s=f("TX_MAX_HORIZON_S", 30), tx_prepare_ms=f("TX_PREPARE_MS", 20),
            tx_startup_us=i("TX_STARTUP_US", 1500), tx_max_late_us=i("TX_MAX_LATE_US", 5000),
            tx_done_margin_ms=f("TX_DONE_MARGIN_MS", 250), queue_size=i("QUEUE_SIZE", 32),
            pull_interval_s=f("PULL_INTERVAL_S", 10), stat_interval_s=f("STAT_INTERVAL_S", 30),
            ack_timeout_s=f("ACK_TIMEOUT_S", 3), network_health_s=f("NETWORK_HEALTH_S", 120),
            health_path=s("HEALTH_PATH", "/run/lora-gateway/health.json"),
            log_level=s("LOG_LEVEL", "INFO").upper(), mock_interval_s=f("MOCK_INTERVAL_S", 0),
            mock_payload_hex=s("MOCK_PAYLOAD_HEX", "0102030405"),
        )
