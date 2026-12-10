from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import queue
import signal
import sys
import threading
import time

from lora_gateway.config import Config, ConfigError
from lora_gateway.diagnostics import candidate_eui, read_health, write_health
from lora_gateway.forwarder import UDPForwarder
from lora_gateway.metrics import Metrics
from lora_gateway.radio.mock import MockRadio
from lora_gateway.scheduler import Scheduler

LOG = logging.getLogger("lora_gateway")


def make_radio(config: Config):
    if config.radio_mode == "mock":
        return MockRadio(config)
    from lora_gateway.radio.sx1276 import SX1276
    return SX1276(config)


def run(config: Config, run_seconds: float | None = None) -> int:
    stop = threading.Event()
    previous_signals = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous_signals[sig] = signal.signal(sig, lambda *_: stop.set())
    metrics = Metrics()
    packets = queue.Queue(config.queue_size)
    radio = make_radio(config)
    forwarder = None
    scheduler = None
    initialized = False
    result = 0
    try:
        scheduler = Scheduler(config)
        radio.initialize()
        initialized = True
        metrics.set_radio(radio.health())
        if config.forwarding_enabled:
            forwarder = UDPForwarder(config, packets, scheduler, metrics, stop)
            forwarder.start()
        LOG.info("gateway_started mode=%s forwarding=%s tx=%s freq_mhz=%.6f SF=%s BW=%s",
                 config.radio_mode, config.forwarding_enabled, config.tx_enabled,
                 config.rx.frequency_hz / 1e6, config.rx.sf, config.rx.bandwidth_hz)
        if config.radio_mode == "mock":
            LOG.warning("mock_radio: all generated RF measurements are synthetic")
        next_health = 0
        end = time.monotonic() + run_seconds if run_seconds is not None else None
        while not stop.is_set() and (end is None or time.monotonic() < end):
            reservation = scheduler.take_due()
            if reservation is not None:
                try:
                    outcome = radio.transmit(reservation.packet, reservation.deadline_ns, stop)
                    if outcome.done:
                        metrics.inc("txnb")
                    else:
                        metrics.inc("tx_failed")
                    error_us = ((outcome.estimated_start_ns - reservation.deadline_ns) / 1000
                                if outcome.estimated_start_ns is not None else None)
                    LOG.info("tx_result done=%s reason=%s estimated_start_error_us=%s command_ns=%s done_ns=%s",
                             outcome.done, outcome.reason, error_us, outcome.command_ns, outcome.done_ns)
                finally:
                    scheduler.complete()
            else:
                packet = radio.receive(scheduler.wait_s())
                if packet is not None:
                    metrics.set_radio(radio.health())
                    metrics.inc("rxnb")
                    if packet.crc_ok and packet.payload:
                        metrics.inc("rxok")
                        LOG.info("rx_packet bytes=%s rssi=%.2f snr=%.2f timestamp_verified=%s synthetic=%s",
                                 len(packet.payload), packet.rssi, packet.snr, packet.timestamp_verified,
                                 config.radio_mode == "mock")
                        if config.forwarding_enabled:
                            try:
                                packets.put_nowait(packet)
                            except queue.Full:
                                metrics.inc("uplink_queue_full")
                    else:
                        metrics.inc("rx_crc_or_length_error")
            if time.monotonic() >= next_health:
                metrics.set_radio(radio.health())
                write_health(config, metrics.snapshot(), pending=scheduler.pending())
                next_health = time.monotonic() + 2
        if metrics.snapshot()["network"]["error"] == "worker_failed":
            result = 1
    except Exception:
        LOG.exception("gateway_failed")
        result = 1
    finally:
        stop.set()
        if forwarder is not None:
            forwarder.join(timeout=3)
        if initialized:
            try:
                radio.close()
            except Exception:
                LOG.exception("radio_close_failed")
                result = 1
        metrics.set_radio({"ready": False, "backend": config.radio_mode})
        try:
            write_health(config, metrics.snapshot(), pending=scheduler.pending() if scheduler else 0, running=False)
        except OSError:
            LOG.error("Could not write final health state")
        for sig, handler in previous_signals.items():
            signal.signal(sig, handler)
        LOG.info("gateway_stopped counters=%s", json.dumps(metrics.snapshot()["counters"], sort_keys=True))
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experimental single-channel EU868 Semtech UDP gateway")
    commands = parser.add_subparsers(dest="command")
    runner = commands.add_parser("run", help="Run gateway; defaults are mock, offline, TX off")
    runner.add_argument("--run-seconds", type=float, help="Stop after a finite smoke test")
    commands.add_parser("config", help="Validate configuration and print nonsecret settings")
    commands.add_parser("probe", help="Initialize selected radio and read registers; never forwards or transmits")
    health = commands.add_parser("health", help="Read local liveness and separate network ACK health")
    health.add_argument("--require-network", action="store_true")
    health.add_argument("--path", help="Override health file path")
    eui = commands.add_parser("eui", help="Print a candidate EUI; persist it in .env yourself")
    eui.add_argument("--mac", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "eui":
            print(candidate_eui(args.mac))
            return 0
        if args.command == "health":
            import os
            data, healthy = read_health(args.path or os.environ.get("HEALTH_PATH", "/run/lora-gateway/health.json"),
                                        args.require_network)
            print(json.dumps(data, sort_keys=True))
            return 0 if healthy else 1
        config = Config.from_env()
        logging.basicConfig(level=config.log_level, stream=sys.stdout,
                            format="%(asctime)s %(levelname)s %(name)s %(message)s")
        if args.command == "config":
            settings = dataclasses.asdict(config)
            print(json.dumps(settings, indent=2, sort_keys=True))
            return 0
        if args.command == "probe":
            radio = make_radio(dataclasses.replace(config, tx_enabled=False, forwarding_enabled=False))
            radio.initialize()
            try:
                print(json.dumps({"radio": radio.health(), "rx": dataclasses.asdict(config.rx)}, indent=2))
            finally:
                radio.close()
            return 0
        seconds = getattr(args, "run_seconds", None)
        if seconds is not None and (not 0 < seconds <= 86400):
            raise ConfigError("--run-seconds must be >0 and <=86400")
        return run(config, seconds)
    except (ConfigError, ValueError) as exc:
        parser.error(str(exc))
    except Exception as exc:
        LOG.error("%s: %s", type(exc).__name__, exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
