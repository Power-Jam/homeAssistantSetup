from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lora_gateway.config import Config


def candidate_eui(mac: str) -> str:
    normalized = mac.replace(":", "").replace("-", "")
    if not re.fullmatch(r"[0-9a-fA-F]{12}", normalized):
        raise ValueError("MAC must contain six hexadecimal octets")
    raw = bytes.fromhex(normalized)
    if raw[0] & 1 or raw == bytes(6):
        raise ValueError("Use a stable unicast MAC address")
    # Gateway convention: insert FFFE, do not flip the universal/local bit.
    return (raw[:3] + b"\xff\xfe" + raw[3:]).hex().upper()


def write_health(config: Config, snapshot: dict, *, pending: int, running: bool = True) -> dict:
    ages = snapshot["network"]["last_ack_age_s"]
    network_ok = all(age is not None and age <= config.network_health_s for age in ages.values())
    snapshot.update({"heartbeat_ns": time.monotonic_ns(), "running": running,
                     "radio_mode": config.radio_mode, "forwarding_enabled": config.forwarding_enabled,
                     "tx_enabled": config.tx_enabled, "tx_pending": pending,
                     "network_ack_healthy": network_ok if config.forwarding_enabled else None})
    path = Path(config.health_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(snapshot, separators=(",", ":")), encoding="utf-8")
    os.replace(temp, path)
    return snapshot


def read_health(path: str, require_network: bool = False) -> tuple[dict, bool]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        age = (time.monotonic_ns() - data["heartbeat_ns"]) / 1e9
        local_ok = bool(data["running"] and data["radio"]["ready"] and 0 <= age <= 30)
        data["heartbeat_age_s"] = round(age, 3)
        data["healthy"] = local_ok and (not require_network or data["network_ack_healthy"] is True)
        return data, data["healthy"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"healthy": False, "reason": f"health unavailable: {type(exc).__name__}"}, False
