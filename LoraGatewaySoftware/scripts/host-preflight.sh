#!/bin/sh
# Read-only unless explicitly asked to create .env.hardware. No radio/SPI transfers.
set -eu
task_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$task_root"
case "${1:-}" in
  "") preflight_write=false ;;
  --write-env) preflight_write=true ;;
  *) echo "Usage: sh scripts/host-preflight.sh [--write-env]" >&2; exit 2 ;;
esac
echo "Host: $(uname -srm)"
if command -v docker >/dev/null 2>&1; then
  docker --version
  docker compose version || true
  if docker info >/dev/null 2>&1; then
    echo "Docker engine: reachable"
  else
    echo "Docker engine: unavailable to this user"
  fi
else
  echo "Docker: not installed (see README)"
fi
if command -v gpioinfo >/dev/null 2>&1; then
  gpioinfo || true
else
  echo "gpioinfo: optional; install gpiod on Raspberry Pi OS"
fi
PREFLIGHT_WRITE="$preflight_write" python3 - <<'PY'
import fcntl
import glob
import os
import platform
import stat
import struct
from pathlib import Path

matches = []
for chip_path in sorted(glob.glob('/dev/gpiochip*')):
    try:
        with open(chip_path, 'rb', buffering=0) as chip:
            info = bytearray(68)  # struct gpiochip_info: name[32], label[32], uint32 lines
            fcntl.ioctl(chip.fileno(), 0x8044B401, info, True)  # GPIO_GET_CHIPINFO_IOCTL
        name, label, lines = struct.unpack('32s32sI', info)
        label = label.split(b'\0')[0].decode()
        print(f'{chip_path}: label={label} lines={lines} gid={os.stat(chip_path).st_gid}')
        if 'rp1' in label.lower():
            matches.append(chip_path)
    except OSError as exc:
        print(f'{chip_path}: cannot inspect: {exc}')

spi = Path(os.environ.get('SPI_DEVICE', '/dev/spidev0.0'))
available = spi.exists() and stat.S_ISCHR(spi.stat().st_mode)
print(f'SPI: {spi}, character_device={available}')
print(f'RP1 matches: {len(matches)}')
if os.environ['PREFLIGHT_WRITE'] == 'true':
    if platform.machine() != 'aarch64' or struct.calcsize('P') != 8:
        raise SystemExit('Hardware setup requires Raspberry Pi OS 64-bit (aarch64).')
    if not available or len(matches) != 1:
        raise SystemExit('Enable SPI and ensure access to exactly one RP1 chip before generating mappings.')
    chip = Path(matches[0])
    content = (f'GPIO_CHIP={chip.name.removeprefix("gpiochip")}\n'
               f'GPIO_CHIP_PATH={chip}\nGPIO_GID={chip.stat().st_gid}\n'
               f'SPI_DEVICE={spi}\nSPI_GID={spi.stat().st_gid}\n')
    Path('.env.hardware').write_text(content, encoding='utf-8')
    print('Wrote .env.hardware (host-specific device paths and numeric groups).')
else:
    print('Preflight finished; missing hardware is allowed. No pins claimed, no radio accessed.')
PY
