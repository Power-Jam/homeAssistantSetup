import dataclasses
import unittest

from lora_gateway.config import Config, ConfigError
from lora_gateway.diagnostics import candidate_eui


class ConfigTests(unittest.TestCase):
    def test_defaults_are_offline_mock_receive_only_eu868(self):
        cfg = Config.from_env({})
        self.assertEqual(cfg.radio_mode, "mock")
        self.assertFalse(cfg.forwarding_enabled)
        self.assertFalse(cfg.tx_enabled)
        self.assertEqual(cfg.rx.frequency_hz, 868_100_000)
        self.assertEqual((cfg.rx.sf, cfg.rx.bandwidth_hz), (7, 125_000))

    def test_forwarding_requires_explicit_server_and_persisted_eui(self):
        env = {"FORWARDING_ENABLED": "true"}
        with self.assertRaises(ConfigError):
            Config.from_env(env)
        env.update(GATEWAY_EUI="AABBCCFFFEDDEEFF", SERVER_HOST="127.0.0.1")
        self.assertTrue(Config.from_env(env).forwarding_enabled)
        for eui in ("", "0" * 16, "F" * 16, "00:11:22:33:44:55:66:77"):
            with self.subTest(eui=eui), self.assertRaises(ConfigError):
                Config.from_env({**env, "GATEWAY_EUI": eui})
        for host in ("https://server", "server:1700", "server/path", "[::1]", "server\0"):
            with self.subTest(host=host), self.assertRaises(ConfigError):
                Config.from_env({**env, "SERVER_HOST": host})
        self.assertEqual(Config.from_env({**env, "SERVER_HOST": "::1"}).server_host, "::1")

    def test_strict_invalid_configuration(self):
        cases = {"TX_ENABLED": "yes", "LORA_FREQUENCY_MHZ": "915", "LORA_SF": "6",
                 "LORA_BANDWIDTH_HZ": "8000", "LORA_CODING_RATE": "4", "LORA_SYNC_WORD": "0x12",
                 "GPIO_CS": "8", "GPIO_RESET": "17", "SPI_DEVICE": "/dev/null", "GPIO_CHIP": "rp1",
                 "SERVER_PORT_UP": "0", "SPI_SPEED_HZ": "9999999", "MOCK_INTERVAL_S": "nan",
                 "TX_DUTY_CYCLE": "0.02", "TX_POWER_DBM": "20", "TX_ALLOWED_FREQ_MHZ": "NaN",
                 "TX_MIN_LEAD_MS": "1", "QUEUE_SIZE": "257", "ACK_TIMEOUT_S": "0",
                 "TX_MAX_HORIZON_S": "90", "MOCK_PAYLOAD_HEX": "garbage", "LORA_SF": "7.5"}
        for key, value in cases.items():
            with self.subTest(key=key, value=value), self.assertRaises(ConfigError):
                Config.from_env({key: value})

    def test_tx_requires_power_and_duty_policy(self):
        for extra in ({}, {"TX_POWER_DBM": "14"}, {"TX_DUTY_CYCLE": "0.01"}):
            with self.subTest(extra=extra), self.assertRaises(ConfigError):
                Config.from_env({"TX_ENABLED": "true", **extra})
        cfg = Config.from_env({"TX_ENABLED": "true", "TX_POWER_DBM": "14", "TX_DUTY_CYCLE": "0.01"})
        self.assertTrue(cfg.tx_enabled)
        with self.assertRaises(ConfigError):
            dataclasses.replace(cfg, tx_allowed_freq_hz=(867_100_000,))

    def test_eui_helper_is_stable_and_does_not_flip_mac_bit(self):
        self.assertEqual(candidate_eui("b8:27:eb:12:34:56"), "B827EBFFFE123456")
        self.assertEqual(candidate_eui("B8-27-EB-12-34-56"), "B827EBFFFE123456")
        for invalid in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff", "bad"):
            with self.assertRaises(ValueError):
                candidate_eui(invalid)


if __name__ == "__main__":
    unittest.main()
