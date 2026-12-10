"""Small container health entrypoint; does not import drivers or networking code."""

from __future__ import annotations

import argparse
import json
import os

from lora_gateway.diagnostics import read_health


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-network", action="store_true")
    parser.add_argument("--path", default=os.environ.get("HEALTH_PATH", "/run/lora-gateway/health.json"))
    args = parser.parse_args(argv)
    data, healthy = read_health(args.path, args.require_network)
    print(json.dumps(data, sort_keys=True))
    return 0 if healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
