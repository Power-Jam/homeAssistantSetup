#!/bin/bash
# Home Assistant add-on entry point: replaces compose.yml (settings, viewer, restart on exit)
set -e

# settings from the add-on Configuration tab (/data/options.json) -> environment for forwarder.py
eval "$(python3 -c '
import json, shlex
o = json.load(open("/data/options.json"))
m = {"GATEWAY_EUI": "gateway_eui", "TTN_SERVER": "ttn_server", "FREQS": "freqs",
     "SFS": "sfs", "TX_OFFSET_US": "tx_offset_us", "DEVEUIS": "deveuis",
     "TX_POWER_MAX": "tx_power_max"}
for env, key in m.items():
    print("export %s=%s" % (env, shlex.quote(str(o.get(key) or ""))))
')"

# Home Assistant hides /sys/firmware (device tree) from containers, so Blinka can't detect the board:
# tell it directly (Pi 5 -> bcm2712 pin code, which finds the GPIO chip via /dev/gpiochip*)
export BLINKA_FORCEBOARD=RASPBERRY_PI_5
export BLINKA_FORCECHIP=BCM2XXX

# /data survives add-on restarts and updates (like ./state and ./web did)
export STATE_FILE=/data/devaddrs.json
export WEB_DIR=/data/web
mkdir -p "$WEB_DIR"
cp /app/web-template/*.html "$WEB_DIR/"
[ -f "$STATE_FILE" ] || cp /app/devaddrs.seed.json "$STATE_FILE"

echo "LoRa gateway: EUI $GATEWAY_EUI -> $TTN_SERVER, $FREQS MHz SF$SFS, max ${TX_POWER_MAX:-10} dBm, devices: ${DEVEUIS:-all}"

# packet viewer / dashboard (was the "viewer" service): http://<pi-ip>:8080 and the HA sidebar
python3 -m http.server 8080 --directory "$WEB_DIR" > /dev/null 2>&1 &
WEB=$!
FWD=

# Home Assistant stops the add-on with SIGTERM: stop both processes and exit cleanly
stop() {
    echo "LoRa gateway: stopping"
    kill $FWD $WEB 2>/dev/null
    wait
    exit 0
}
trap stop TERM INT
set +e

# forwarder exits when the radio stops answering; restart it like "restart: unless-stopped" did
# (run in the background + wait, so the trap above fires immediately)
while true; do
    python3 -u /app/forwarder.py &
    FWD=$!
    wait $FWD
    echo "forwarder exited with code $?, restarting in 3 s"
    sleep 3 & wait $!
done
