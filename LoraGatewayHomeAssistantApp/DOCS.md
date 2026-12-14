# LoRa Gateway

Single-channel LoRaWAN gateway for an Adafruit RFM9x on the Raspberry Pi running Home Assistant. It forwards
your own devices' messages to the network server (ChirpStack) and sends the replies back, within the legal
limits (at most 1% transmit time per hour, limited transmit power). The dashboard is in the sidebar
(**LoRa Gateway**).

Full explanation of the hardware, installation and code: see `README.md` in the GitHub repository.

## Configuration

| Option | Example | Meaning |
|---|---|---|
| `gateway_eui` | `88A29EFFFE8C08D1` | Gateway ID (16 hex characters), the same as in ChirpStack |
| `ttn_server` | `192.168.1.20` | Address of the **ChirpStack** server (UDP port 1700). The name dates from the TTN days |
| `freqs` | `868.3` | Frequency or frequencies the gateway listens on, in MHz, comma-separated |
| `sfs` | `7` | Spreading factor(s), comma-separated |
| `tx_offset_us` | `-3000` | Shifts every downlink in µs; negative = earlier |
| `tx_power_max` | `10` | Highest transmit power in dBm (5–16). Legally ~16 dBm EIRP including antenna gain: 10 dBm is fine with antennas up to 6 dBi |
| `deveuis` | `70B3D57ED0079BC7` | Only forward these devices (DevEUIs, comma-separated). Empty = everything |

Restart the app after changing an option.

## Where to find things

- Dashboard: **LoRa Gateway** in the sidebar, or `http://<home-assistant-ip>:8080`.
- Raw packet table: the "raw packet table" link on the dashboard.
- Log: the app's **Log** tab. Every 30 s a `stat:` line with the transmit time this hour and the power cap.
