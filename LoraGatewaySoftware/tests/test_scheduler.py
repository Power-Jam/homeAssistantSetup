import dataclasses
import tempfile
import unittest
from pathlib import Path

from lora_gateway.config import Config
from lora_gateway.protocol import parse_txpk
from lora_gateway.radio.base import airtime_s
from lora_gateway.scheduler import Scheduler
from tests.helpers import FakeClock, txpk


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = FakeClock()
        self.config = dataclasses.replace(Config(), tx_enabled=True, tx_power_dbm=14, tx_duty_cycle=0.01,
                                          tx_state_path=str(Path(self.temp.name) / "duty.json"))
        self.scheduler = Scheduler(self.config, self.clock.mono, self.clock.wall)

    def submit(self, after_us=100_000, **fields):
        return self.scheduler.submit(txpk(self.clock.target(after_us), **fields))

    def test_rollover_deadline_fake_clock_and_due_queue(self):
        self.clock.now_ns = (2**32 - 50_000) * 1000
        # Construct at the new time so clock-step protection has the same anchor.
        self.scheduler = Scheduler(self.config, self.clock.mono, self.clock.wall)
        decision = self.submit()
        self.assertEqual(decision.error, "NONE")
        self.assertEqual(decision.reservation.deadline_ns, self.clock.now_ns + 100_000_000)
        self.assertIsNone(self.scheduler.take_due())
        self.clock.advance(0.081)
        self.assertEqual(self.scheduler.take_due(), decision.reservation)
        self.assertEqual(self.scheduler.pending(), 1)
        self.scheduler.complete()
        self.assertEqual(self.scheduler.pending(), 0)

    def test_too_late_early_and_clock_unverified(self):
        self.assertEqual(self.submit(-1).error, "TOO_LATE")
        self.assertEqual(self.submit(49_999).error, "TOO_LATE")
        self.assertEqual(self.submit(30_000_001).error, "TOO_EARLY")
        self.assertEqual(self.scheduler.submit(txpk(), timestamp_verified=False).reason, "rx_clock_unverified")

    def test_disabled_frequency_power_modulation_and_gps(self):
        disabled = Scheduler(Config(), self.clock.mono, self.clock.wall)
        self.assertEqual(disabled.submit(txpk()).reason, "tx_disabled")
        self.assertEqual(self.submit(freq=868.3).error, "TX_FREQ")
        self.assertEqual(self.submit(powe=15).error, "TX_POWER")
        self.assertEqual(self.submit(modu="FSK").error, "COLLISION_PACKET")
        self.assertEqual(self.submit(tmms=1234).error, "GPS_UNLOCKED")
        self.assertEqual(self.submit(freq=869.525, datr="SF12BW500").error, "TX_FREQ")

    def test_collision_queue_overflow_and_sub_band_duty_cycle(self):
        self.assertEqual(self.submit().error, "NONE")
        self.assertEqual(self.submit(freq=869.525).reason, "overlapping_radio_reservation")
        self.assertEqual(self.submit(1_000_000).reason, "sub_band_duty_cycle")
        self.assertEqual(self.submit(1_000_000, freq=869.525).error, "NONE")
        one_slot = Scheduler(dataclasses.replace(self.config, queue_size=1,
                             tx_state_path=str(Path(self.temp.name) / "second.json")), self.clock.mono, self.clock.wall)
        self.assertEqual(one_slot.submit(txpk(self.clock.target())).error, "NONE")
        self.assertEqual(one_slot.submit(txpk(self.clock.target(1_000_000), freq=869.525)).reason, "tx_queue_full")

    def test_duty_reservation_survives_restart_and_expires(self):
        self.assertEqual(self.submit().error, "NONE")
        restarted = Scheduler(self.config, self.clock.mono, self.clock.wall)
        self.assertEqual(restarted.submit(txpk(self.clock.target(1_000_000))).reason, "sub_band_duty_cycle")
        self.clock.advance(40)
        self.assertEqual(restarted.submit(txpk(self.clock.target())).error, "NONE")

    def test_corrupt_unwritable_state_and_clock_step_fail_closed(self):
        Path(self.config.tx_state_path).write_text("broken", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "safely load"):
            Scheduler(self.config, self.clock.mono, self.clock.wall)
        self.clock.wall_offset += 2_000_000_000
        self.assertEqual(self.submit().error, "COLLISION_PACKET")
        bad_path = Path(self.temp.name) / "file"
        bad_path.write_text("not a directory", encoding="utf-8")
        bad = Scheduler(dataclasses.replace(self.config, tx_state_path=str(bad_path / "duty.json")),
                        self.clock.mono, self.clock.wall)
        self.assertEqual(bad.submit(txpk(self.clock.target())).error, "COLLISION_PACKET")

    def test_immediate_only_explicit_lab_mode_and_excess_airtime_rejected(self):
        request = txpk(imme=True)
        del request["txpk"]["tmst"]
        self.assertEqual(self.scheduler.submit(request).reason, "immediate_disabled")
        lab = Scheduler(dataclasses.replace(self.config, tx_allow_immediate=True), self.clock.mono, self.clock.wall)
        self.assertEqual(lab.submit(request).error, "NONE")
        self.assertEqual(self.submit(2_000_000, freq=869.525, datr="SF12BW125", prea=65535).reason,
                         "airtime_exceeds_10s")

    def test_known_airtime_vectors_crc_and_low_data_rate_optimization(self):
        self.assertAlmostEqual(airtime_s(parse_txpk(txpk())), 0.030976, places=6)
        self.assertAlmostEqual(airtime_s(parse_txpk(txpk(datr="SF12BW125"))), 0.827392, places=6)
        data = parse_txpk(txpk())
        self.assertGreaterEqual(airtime_s(dataclasses.replace(data, crc_enabled=True)), airtime_s(data))


if __name__ == "__main__":
    unittest.main()
