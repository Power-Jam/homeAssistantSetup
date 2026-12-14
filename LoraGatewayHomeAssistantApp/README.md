# LoRa gateway as a Home Assistant app (add-on)

Single-channel LoRaWAN gateway for a **Raspberry Pi 5 running Home Assistant OS** with an
**Adafruit RFM9x (SX1276)** on SPI. The app receives uplinks on one channel (default
**868.3 MHz, SF7, BW125**), forwards them over **Semtech UDP** to a network server
(ChirpStack or The Things Network), and sends the downlinks (Class A, RX1/RX2) at the right moment.
A live dashboard in the Home Assistant sidebar shows every packet, the connection status and the
legal limits.

```
 end device (e.g. SCB-5000) ── radio, 868.3 MHz SF7 ──►  Pi 5 + RFM9x              ── internet, UDP 1700 ──►  ChirpStack
                            ◄── downlinks ────────────   Home Assistant + this app  ◄─────────────────────────
                                                          └─ dashboard in the sidebar
```

This is an **experimental single-channel gateway**, not a LoRaWAN-compliant multi-channel gateway:
the end device has to stay on the same channel and SF.

Current version: **1.2.0**. See [CHANGELOG.md](CHANGELOG.md).

## Files

| File | What it is |
|---|---|
| `config.yaml` | App definition for Home Assistant (options, SPI/GPIO access, sidebar panel) |
| `Dockerfile` | Builds the image (Python 3.11 + gpiod, Blinka, RFM9x, spidev) |
| `start.sh` | Entry point: turns the options into environment variables, starts the dashboard and the forwarder |
| `forwarder.py` | The gateway itself: CAD scanning, receiving, Semtech UDP, timed downlinks, legal limits |
| `devaddrs.json` | Empty starting file for your device's learned DevAddr |
| `web/` | Dashboard (`index.html`) and raw packet table (`packets.html`) |
| `DOCS.md` | Short manual, shown on the app's *Documentation* tab |
| `CHANGELOG.md` | What changed in each version |

## Installing

1. Turn on SPI in `config.txt` on the Home Assistant OS boot partition (`hassos-boot`, e.g. with the
   SD card in another computer): `dtparam=spi=on`, and at the bottom `[pi5]` `dtoverlay=nospi10` and
   `[all]` `dtoverlay=spi0-0cs`. Then restart. `spi0-0cs` turns on SPI0 **without** letting the kernel use
   the chip-select pins: `forwarder.py` drives CS (GPIO7) itself.
2. Install the app in one of these two ways:
   - **Locally:** copy this folder to the local apps folder on Home Assistant OS
     (`/addons/`, or `/local_apps/` in newer versions), for example as `/local_apps/lora_gateway/`.
     Then in Home Assistant → **Settings → Apps (Add-ons) → App store** → ⋮ → **Check for updates**.
     **LoRa Gateway** appears under *Local apps*.
   - **From GitHub:** App store → ⋮ → **Repositories** → add `https://github.com/Power-Jam/homeAssistantSetup`
     (the `repository.yaml` file in the main folder makes this possible). **LoRa Gateway** then appears in
     the store. Note: this is a different app from a locally installed one, so stop or remove the local one
     first (only one app can use the radio) and fill in the options again.
3. Install it. Home Assistant builds the container on the Pi itself; the first time takes a few minutes.
4. Fill in your own values on the **Configuration** tab (see below). Turn on **Watchdog** and
   **Show in sidebar**, and start the app.
5. Check the log: you should see `Gateway <EUI> -> <server>:1700 | scanning ... | downlinks ON, max 10 dBm ...`
   and a `stat:` line every 30 s.

After changing the files: `ha apps rebuild local_lora_gateway`
(or in older versions `ha addons rebuild local_lora_gateway`). After a new version number in `config.yaml`:
`ha apps update local_lora_gateway`.

## Configuration

| Option | Meaning |
|---|---|
| `gateway_eui` | Gateway EUI (16 hex characters), as registered in the network server |
| `ttn_server` | Address of the network server (UDP port 1700), e.g. your ChirpStack server or `eu1.cloud.thethings.network`. The name dates from when the gateway used TTN; renaming it would wipe the saved value on existing installs |
| `freqs` / `sfs` | Channel and spreading factor it receives on (default `868.3` and `7`). Several: comma-separated (slower per channel) |
| `tx_offset_us` | Fine-tunes when downlinks are sent, in µs (default `-3000` = 3 ms earlier) |
| `tx_power_max` | Highest transmit power in dBm (5–16, default `10`). The legal maximum is about 16 dBm EIRP **including** antenna gain: 10 dBm is fine with antennas up to 6 dBi |
| `deveuis` | DevEUI(s) of your own devices, comma-separated. Only those are forwarded; empty = everything |

Real EUIs and server addresses go only into Home Assistant, not into this repo.

### What ChirpStack needs

- A **gateway** with the same Gateway ID as `gateway_eui`.
- In `region_eu868.toml` → `[regions.network]`:
  - `rx_window=1`: replies in RX1, on the same channel as the uplink (see below).
  - `downlink_tx_power=10`: ChirpStack then doesn't ask for more power than the gateway may transmit.

## Wiring RFM9x → Pi 5

| RFM9x | Pi pin | BCM |
|---|---|---|
| VIN | 1 (3.3 V) | – |
| GND | 6 | – |
| G0 (DIO0) | 29 | GPIO5 |
| SCK | 23 | GPIO11 |
| MISO | 21 | GPIO9 |
| MOSI | 19 | GPIO10 |
| CS | 26 | GPIO7 / CE1 |
| RST | 22 | GPIO25 |

Never transmit without an antenna (8.2 cm wire for 868 MHz).

## Legal limits (South Africa, 868 MHz)

According to ICASA (Radio Frequency Spectrum Regulations, Annexure B), 868.0–868.6 MHz
(868.1 / 868.3 / 868.5) allows **25 mW e.r.p. (about 16 dBm EIRP including antenna gain)** and, through the
standards that row refers to (SANS 300 220 / CEPT/ERC/REC 70-03), a **duty cycle of at most 1%**: 36 s of
transmitting per hour. The same values apply in the EU.

From version 1.2.0 the gateway enforces this itself:

- **Power:** every downlink goes out at no more than `tx_power_max` (default 10 dBm), and never above the
  sub-band's maximum. If ChirpStack asks for more, it is sent at 10 dBm and reported as *capped*.
- **Duty cycle:** per sub-band, the gateway adds up the transmit time of the last hour (plus downlinks
  already scheduled). A downlink that would go over 90% of the legal limit (32.4 of the 36 s on
  868.0–868.6 MHz) is refused, and ChirpStack gets `DUTY_CYCLE_OVERFLOW`. A downlink on a frequency
  outside the allowed sub-bands is refused with `TX_FREQ`.
- The transmit time used is saved in `/data/airtime.json`, so a restart doesn't reset the hour.
- Everything is visible on the dashboard (see below) and in the log.

The **end device** has to keep to the limits too: the SCB-5000 limits itself to 10 s of airtime per hour
and needs its own power cap in the firmware (`LORA_TX_POWER_MAX_DBM`).

## Dashboard

Open it with **LoRa Gateway** in the sidebar, or at `http://<home-assistant-ip>:8080`. Every 2 s it reads
`packets.json` (the last 200 events) and every 5 s `status.json`, and shows:

- an **animation** of each packet: device → gateway → ChirpStack, and replies coming back;
- **tiles:** when the device was last heard, signal strength, number of packets up/down, how precisely the
  replies were timed, and **Legal limits**: transmit time this hour against 36 s (the bar goes
  green → orange → red) and the transmit power used;
- **warnings** at the top: when a device keeps asking to join, when replies were refused to stay within the
  limits, or when ChirpStack asked for more power than allowed;
- the **connection status:** 🟢 *Connected* (data received after the join), 🟢 *Joined* (join accept sent and
  the device hasn't asked again), 🟣 *Not connected* (the device is asking to join);
- a **signal graph** of every uplink, with green (connected) and purple (joining) periods and a marker at
  every join accept: *joined ✓* or *lost ✗*;
- **"What happened":** every event in plain language, with power and airtime for every reply.

The data itself is encrypted; sensor values are in ChirpStack/Grafana. Device names are set at the top of
the `<script>` block in `web/index.html` (`NAMES`, `DEFAULT_NAME`).

## How the code works

**`start.sh`** reads the options from `/data/options.json` and turns them into environment variables, tells
Blinka it's on a Pi 5 (Home Assistant hides the device tree from apps), uses `/data` for everything that has
to survive a restart, starts a small web server on port 8080, and runs `forwarder.py` in a loop: if it stops
(for example because the radio stopped answering), it starts again after 3 s.

**`forwarder.py`** talks directly to the radio's registers and to the network server over the Semtech UDP
protocol:

- **Uplinks:** the radio keeps running *Channel Activity Detection* (CAD, ~2 ms). When it sees activity it
  switches to receive. The DIO0 pin (GPIO5) signals "CAD done", "packet received" and "transmit done" as an
  interrupt, so the program sleeps instead of constantly reading the radio (CPU from ~51% to 4%). Every
  packet gets a timestamp in µs (`tmst`) and goes to the network server as `PUSH_DATA`, with RSSI and SNR.
  Register access goes directly through `spidev` (~31 µs per register instead of ~300 µs through Blinka).
- **Downlinks:** a `PULL_DATA` every 5 s, so the server can reach the gateway through NAT. The server sends
  a reply (`PULL_RESP`) with the exact time to transmit it. The gateway first checks the legal limits (see
  above), confirms with `TX_ACK`, loads the packet into the radio just before that moment, and starts the
  transmission on the microsecond (`started 0.00 ms after target` in the log). Downlinks use inverted IQ
  and no payload CRC; at SF11/12 LowDataRateOptimize is on.
- **Device filter (`deveuis`):** join requests contain the DevEUI. Data packets only contain the DevAddr
  that is handed out again at every join; after sending a join accept, the gateway learns the next DevAddr
  (`00…`/`01…` ChirpStack, `26…`/`27…` TTN) and saves it in `/data/devaddrs.json`. Other devices are
  skipped (`ignored`).
- **Statistics:** every 30 s a status message to the server (gateway online) and a `stat:` line in the log
  with `rx_ok`, `ignored`, the transmit time this hour and the power cap, among others. Every packet goes
  into `packets.json`; the limits go into `status.json`.

Times in the log and on the dashboard are South African time (UTC+2); the server gets UTC.

## What was needed to get OTAA joins working (with ChirpStack)

- **Network server: downlinks in RX1.** In ChirpStack `region_eu868.toml` → `[regions.network]` `rx_window=1`.
  The reply then comes on the same channel as the uplink (868.3 MHz SF7). Replies in RX2
  (869.525 MHz SF12) never reached the device.
- **Gateway: LowDataRateOptimize for SF11/SF12 downlinks.** Without this setting, SF12 downlinks arrived
  corrupted (MIC error on the device). It's in `forwarder.py` (`tx_prepare`).
- **Gateway: learning the DevAddr after a join.** After a join accept the filter learns the device's new
  DevAddr. It accepts TTN addresses (`26…`/`27…`) and ChirpStack addresses with NetID 000000 (`00…`/`01…`).
- **End device (SX1262, Waveshare Core1262):** the RF switch pins have to be in RadioLib's standard order:
  `radio.setRfSwitchPins(RXEN, TXEN)`. The other way round, the link lost about 35 dB.

## Troubleshooting

| Symptom | Check |
|---|---|
| App won't start, SPI "not permitted" | SPI turned on in `config.txt`? Does `/dev/spidev0.0` exist? |
| `RADIO NOT RESPONDING` | Wiring, 3.3 V, the RST and CS pins |
| `DIO0 did not fire` | The G0 → GPIO5 wire. It still works without it, but uses more CPU |
| Gateway offline in ChirpStack | `ttn_server` and Gateway ID correct? UDP port 1700 reachable? |
| Join request forwarded, but the device keeps asking to join | `rx_window=1`, `tx_offset_us`, the device's RF switch, the keys on both sides. Watch 🟢/🟣 on the dashboard |
| `ignored ...` for your own device | `deveuis` correct? After a new join the DevAddr is learned again |
| `downlink REFUSED (duty cycle)` / 🛑 on the dashboard | The server is sending more than 1% airtime allows. Schedule fewer downlinks |
| ⚡ "ChirpStack asked for … dBm" | Set `downlink_tx_power` in ChirpStack to `tx_power_max` or lower |
| `forwarder exited with code 137` | The Pi ran out of memory and Linux stopped the program (`ha host logs \| grep -i oom`). The app restarts it |
