# Raspberry Pi 5 — Experimental EU868 LoRaWAN gateway

Implementation specification for Codex | v1.0 | 2026-12-03

## 1. Assignment to Codex

Implement a complete, maintainable repository for an experimental single-channel LoRaWAN gateway. Use the existing Raspberry Pi 5 and Adafruit AF3072 (RFM95W/SX1276); do not replace the radio with an SX1302/SX1303 or add a microcontroller. Run the application in Docker Compose on Raspberry Pi OS 64-bit (ARM64). Implement actual code, tests, installation instructions and diagnostics, not just scaffolding. Inspect the existing repository first and preserve unrelated files. Work in incremental commits if Git is available; do not push or expose credentials without permission.

The gateway receives LoRaWAN PHYPayload bytes over RF and forwards them to a network server using Semtech UDP v2. It must also implement best-effort Class A downlink transmission, with explicit timing/error reporting. The gateway is not an end device: no OTAA keys, decryption, MQTT application integration or device join logic belongs in the gateway. The network server handles these. The dashboard connects to the network server through MQTT/API, not directly to the radio.

**Limitations:** this radio receives only one frequency/spreading factor at a time, is half-duplex, and lacks a concentrator hardware timestamp. It cannot be a compliant multi-channel gateway. TTN does not officially support single-channel gateways. Default to an isolated private lab server (e.g. ChirpStack with Semtech UDP Gateway Bridge). Provide a configurable The Things Stack endpoint for authorized experiments only; do not assume public TTN use is permitted or functional. Do not claim that OTAA, RX1/RX2 or public TTN works until demonstrated. Never transmit without a suitable antenna and applicable regional authorization.

## 2. Architecture

```text
Controlled LoRaWAN end device
  | EU868, fixed uplink 868.1 MHz / SF7 / BW125
RFM95W <-> SPI0 + GPIO <-> Raspberry Pi 5
  | Docker Compose: radio driver + scheduler + Semtech UDP forwarder
  | Internet / lab LAN, UDP 1700
Private LoRaWAN network server (or authorized TTS test instance)
  | MQTT / HTTPS
Dashboard
```

## 3. Fixed hardware wiring

Use BCM numbering in software, physical header numbers for wiring. Power off Pi before connecting.

| AF3072 pin | BCM / function | Physical Pi pin |
|---|---|---:|
| VIN | 3.3 V | 1 |
| GND | Ground | 6 |
| SCK | GPIO11 / SPI0 SCLK | 23 |
| MISO | GPIO9 / SPI0 MISO | 21 |
| MOSI | GPIO10 / SPI0 MOSI | 19 |
| CS | GPIO17 / software chip select | 11 |
| RST | GPIO25 | 22 |
| G0 / DIO0 | GPIO5 (RxDone/TxDone) | 29 |
| G1 / DIO1 | GPIO6 (optional) | 31 |
| G2 / DIO2 | GPIO13 (optional) | 33 |

EN, G3–G5 and 3Vo (if present) remain unconnected. Attach a suitable 868 MHz antenna before RF tests. Do not confuse VIN and 3Vo. GPIO17 avoids Linux ownership of CE0/CE1. Use short wires and common ground. DIO1/DIO2 are reserved for future use, not required for first implementation. Verify the SX1276 version register (0x42, expected 0x12) and fail clearly if absent.

## 4. Technical decisions

- Python 3.11+; use `spidev` and `lgpio` for a dedicated raw SX1276 register driver. Use Pi 5 RP1 GPIO chip discovery via label, not a hard-coded gpiochip index (varies by OS/kernel). Allow explicit override. Verify on host and inside container.
- SPI mode 0, conservative initial clock 1 MHz, `/dev/spidev0.0`, software CS on GPIO17; set `no_cs` where supported and verify kernel CS does not interfere. Assert software CS over the entire transfer, release in finally. Do not claim CE0/CE1 via GPIO.
- Do not use unmodified Adafruit `send()` for LoRaWAN: it adds a RadioHead header. Its receive path also has RadioHead assumptions even with `with_header=True`. If using Adafruit code for reference, respect licensing; implement raw FIFO read/write with zero added/removed bytes.
- One radio owner thread/task only. GPIO callbacks queue events/timestamps; no SPI inside callbacks. UDP worker independent of radio; bounded queues, graceful SIGTERM, monotonic time. No web UI required.
- Default TX disabled. All actual transmissions require explicit enablement, a configured power limit and duty-cycle constraints. Do not fake hardware metrics or acknowledgements.

## 5. Radio configuration and driver

| Setting | Default |
|---|---|
| Region | EU863-870 (verify local regulations in South Africa before TX) |
| Uplink frequency | 868.1 MHz |
| Uplink data rate | SF7BW125 |
| Coding rate | 4/5 |
| Sync word | 0x34 (public LoRaWAN) |
| Preamble | 8 symbols |
| Header | Explicit |
| Uplink CRC | Enabled; discard failed CRC |
| Uplink IQ | Normal |
| Downlink IQ | Inverted; configure according to SX1276 datasheet |
| Downlink CRC | Disabled for standard LoRaWAN downlinks; validate txpk.ncrc |
| Downlink frequencies | Explicit allowlist; lab defaults 868.1 and 869.525 MHz |
| RX2 | EU868 default 869.525 MHz / SF12BW125, subject to server/device config |

Implement reset, sleep/standby, LoRa mode, frequency (FRF), modem config, sync word, IQ inversion (both relevant registers), FIFO pointers, IRQ flags and DIO mapping. Handle low-data-rate optimization according to symbol duration, AGC, correct HF RSSI offset and signed quarter-dB SNR. Read FIFO exactly from RxCurrentAddr for RxNbBytes; never decode/modify the PHYPayload. Capture RxDone timestamp as near the interrupt as possible (GPIO event clock must be mapped to monotonic domain and verified). Clear IRQs correctly; recover from timeouts and restore continuous RX after every TX or failure. Validate version and register readbacks. Consult SX1276 datasheet for all register values and errata; do not invent constants.

Implement `Radio` interface: initialize, receive event, configure RX, transmit raw bytes, health, close. `RxPacket` contains raw bytes, frequency, SF, BW, CR, RSSI, SNR, CRC status, RxDone monotonic timestamp. `MockRadio` permits injection of deterministic packets without GPIO/SPI.

## 6. Semtech UDP packet forwarder v2

Use protocol reference in section 12. Gateway EUI is an explicitly configured stable 16-hex-character identifier, unique to this installation; provide a helper to derive a candidate from a stable MAC, but persist the chosen EUI. Do not regenerate at boot. Network endpoint mandatory in forwarding mode; no hard-coded public server.

| Message | ID | Header / role |
|---|---:|---|
| PUSH_DATA | 0x00 | version, 2-byte token, ID, 8-byte EUI, JSON |
| PUSH_ACK | 0x01 | version, token, ID |
| PULL_DATA | 0x02 | version, token, ID, EUI |
| PULL_RESP | 0x03 | version, token, ID, JSON |
| PULL_ACK | 0x04 | version, token, ID |
| TX_ACK | 0x05 | version, token from PULL_RESP, ID, EUI, optional/error JSON |

Implement independent upstream/downstream UDP sockets, token matching, source validation (configured peer), timeouts, bounded pending tokens, metrics and periodic PULL_DATA (default 10 s) even without RF traffic. Send periodic real status (default 30 s); no fabricated GPS/location. Handle DNS/network failures with bounded retry and backoff; no unlimited queue or retry storm. No inbound port exposure required for normal UDP replies. UDP is unauthenticated/unencrypted; prefer trusted LAN or VPN. Do not log secrets.

Example uplink JSON (illustrative test fixture, not a valid authenticated LoRaWAN message):

```json
{"rxpk":[{"tmst":123456789,"chan":0,"rfch":0,"freq":868.1,"stat":1,"modu":"LORA","datr":"SF7BW125","codr":"4/5","rssi":-82,"lsnr":7.5,"size":5,"data":"AQIDBAU="}]}
```

Use standard Base64, exact payload length, measured RSSI/SNR. Frequency in MHz. `tmst` is a 32-bit wrapping microsecond clock derived from monotonic RxDone time, not Unix time or milliseconds. Omit unavailable GPS and UTC fields. Track real rxnb/rxok/rxfw/ackr/dwnb/txnb statistics per protocol. PUSH_ACK confirms UDP receipt, not LoRaWAN acceptance.

## 7. Downlink scheduling (experimental)

Parse `txpk` from PULL_RESP, strictly validate modulation, Base64 and size, frequency, SF/BW/CR, preamble, power, IQ inversion, CRC and timing. Reject unsupported FSK, GPS `tmms`, absolute `time`, malformed requests and unsupported RF chain with documented error behavior; support `tmst` and optionally `imme` only in explicit lab mode. Never transmit on arbitrary server-provided frequency/power. Validate `ipol` and `ncrc` against supported radio modes.

Use wrapping timestamp arithmetic: signed delta = ((target - now + 2**31) % 2**32) - 2**31. Convert accepted timestamp to monotonic deadline; configurable minimum lead time and max horizon, reject too late/too early. Account for measured SPI/configuration and TX startup delay; record actual TX start error. Reserve radio time for TX; reject overlaps, enforce regional sub-band airtime budget including preamble and payload. Conservative configurable limits; TX disabled until verified. Restore original 868.1/SF7 receive config after each TX. Send TX_ACK promptly on scheduling acceptance or rejection, using original token and protocol-defined errors (e.g. TOO_LATE, TOO_EARLY, COLLISION_PACKET, TX_FREQ, TX_POWER, GPS_UNLOCKED). A successful scheduling ACK is not proof of over-air success; log TX_DONE or timeout separately. Do not report success when TX disabled or scheduling failed; use a documented protocol-compatible rejection and log local reason.

Linux scheduling jitter and lack of SX130x timestamp counter limit accuracy. Measure RX1/RX2 success and latency with real hardware; do not promise reliable join or downlink. Test normal Class A windows and join windows with the private server/device settings; no Class B/C guarantee.

## 8. Repository layout and configuration

```text
README.md
Dockerfile
compose.yaml
.env.example
.gitignore
.dockerignore
pyproject.toml / requirements.lock
src/lora_gateway/
  __main__.py
  config.py
  radio/base.py
  radio/sx1276.py
  radio/mock.py
  protocol.py
  forwarder.py
  scheduler.py
  metrics.py
  diagnostics.py
tests/
  test_protocol.py
  test_radio_registers.py
  test_scheduler.py
  test_forwarder.py
  test_config.py
  fake_udp_server.py
scripts/host-preflight.sh
docs/wiring.md
docs/server-setup.md
docs/hardware-test.md
```

Environment configuration (validate at startup; document each field):

```dotenv
RADIO_MODE=mock
FORWARDING_ENABLED=false
GATEWAY_EUI=
SERVER_HOST=
SERVER_PORT_UP=1700
SERVER_PORT_DOWN=1700
SPI_DEVICE=/dev/spidev0.0
SPI_SPEED_HZ=1000000
GPIO_CHIP=auto
GPIO_CS=17
GPIO_RESET=25
GPIO_DIO0=5
GPIO_DIO1=6
GPIO_DIO2=13
LORA_FREQUENCY_MHZ=868.1
LORA_SF=7
LORA_BANDWIDTH_HZ=125000
LORA_CODING_RATE=5
LORA_SYNC_WORD=0x34
TX_ENABLED=false
TX_ALLOWED_FREQ_MHZ=868.1,869.525
# Require explicit verified TX power and duty-cycle policy before enabling TX
LOG_LEVEL=INFO
```

Mock mode must build and run without radio or device mounts, and default to no network traffic. Provide separate `mock` and `hardware` Compose profiles or override files. Hardware profile maps only required SPI/GPIO character devices, with host-discovered path/group permissions; do not default to privileged or host networking. Temporary privileged diagnostics allowed only as clearly documented troubleshooting. Use ARM64-compatible base image, pinned dependencies, multi-stage build if needed, nonroot runtime where GPIO permissions permit, read-only filesystem where practical, init, restart policy, healthcheck and bounded logs. Do not assume Debian packages or wheels exist: verify build on ARM64; use Raspberry Pi OS compatible dependencies or build lgpio from pinned source if needed. No host `/dev` blanket mount. No secrets in image or Git. Healthcheck must distinguish radio-ready from network ACK health, with sensible offline behavior.

## 9. Host installation and operation

Document Raspberry Pi OS 64-bit setup, Docker Engine and Compose installation using official guidance. Enable SPI on host: `sudo raspi-config nonint do_spi 0`, reboot, check `ls -l /dev/spidev* /dev/gpiochip*` and `gpioinfo`. Detect RP1 chip label and permission/group IDs. Ensure only one process owns GPIO and radio. Host preflight must work without radio, while hardware probe requires it. Document Docker group root-equivalent privileges.

Provide runnable commands for:

- Build and run mock mode, execute unit/integration tests without Pi hardware.
- Run hardware register probe, print detected version and radio config.
- Start receive-only gateway, tail logs, stop/restart and inspect health.
- Configure server endpoint and stable EUI in `.env`; start packet forwarding.
- Enable TX only after antenna, frequency/power/duty-cycle and private server verification.
- Recover from GPIO busy, bad SPI version, wrong device mapping, missing ACK, wrong sync word/frequency, CRC errors and timing failures.

Use `docker compose build`, `docker compose up -d`, `docker compose logs -f`, `docker compose down` with actual profile arguments documented. Provide an offline build/import smoke test before radio arrives.

## 10. Network server and dashboard

Document private ChirpStack (Semtech UDP Gateway Bridge) or private The Things Stack configuration; register Gateway EUI, correct EU868 plan, reachable UDP endpoint, and separate test end device. Select a controlled node capable of fixed 868.1 MHz/SF7 uplinks; standard hopping devices will lose packets. Document that forcing one channel is a lab-only workaround, not a compliant public network configuration. For authorized TTS testing, use the exact cluster gateway-server address from console, not legacy TTN V2 routers. No application key is needed in packet forwarder. Do not claim network success from PULL_ACK alone. Demonstrate server application uplink and MQTT delivery; dashboard downlink is queued at server and delivered at appropriate node receive window. No immediate downlink promise for Class A. Document MQTT integration separately; no need to build dashboard.

## 11. Implementation milestones and acceptance criteria

1. Repo inspection, configuration, Docker mock build, test runner and preflight. Mock starts without hardware and without external network traffic.
2. Raw radio driver: mocked SPI register transactions and IRQ tests; actual probe identifies 0x12; controlled transmitter payload arrives byte-for-byte, including first four bytes; CRC failures discarded.
3. Protocol: golden binary fixtures for all six message types, correct EUI/token endian order, Base64, malformed input and timestamp wrapping. Fake UDP server verifies PUSH/PULL/ACK, reconnect and periodic stats.
4. Scheduling: deterministic fake clock, rollover, too early/late, overlap, invalid frequency/power, disabled TX, duty-cycle limits, queue overflow, RX restoration and TX timeout. Verify raw TX FIFO contains exact bytes, no RadioHead prefix.
5. Hardware integration: run on Pi 5 with actual RFM95W, record RSSI/SNR and RxDone timing; test with authorized controlled node. Verify receive-only server delivery. Then separately test TX timing and downlink delivery if permitted.
6. Operational readiness: SIGTERM releases GPIO, container restart retains EUI, no secret leakage, readable health/logs, documented setup from clean OS. Test network disconnect/recovery. Provide Git diff and exact commands/results.

Final acceptance: report each criterion PASS/FAIL/NOT RUN. Distinguish mock tests, ARM64 Docker build, real GPIO/SPI test, real RF, network uplink, and real downlink. Never present unrun hardware tests as passed. If hardware/server unavailable, finish software and mock tests and document the exact remaining steps. Do not silently expand scope or use public TTN by default.

## 12. Primary references

- Adafruit AF3072: https://www.adafruit.com/product/3072
- Wiring/pinout: https://learn.adafruit.com/adafruit-rfm69hcw-and-rfm96-rfm95-rfm98-lora-packet-padio-breakouts/pinouts
- Adafruit RFM9x source (reference, RadioHead behavior): https://github.com/adafruit/Adafruit_CircuitPython_RFM9x/blob/main/adafruit_rfm9x.py
- Semtech SX1276 product/datasheet: https://www.semtech.com/products/wireless-rf/lora-connect/sx1276
- Semtech UDP protocol: https://github.com/Lora-net/packet_forwarder/blob/master/PROTOCOL.TXT
- TTS networking: https://www.thethingsindustries.com/docs/concepts/networking/
- TTS gateway troubleshooting: https://www.thethingsindustries.com/docs/hardware/gateways/troubleshooting/
- TTN regional plans: https://www.thethingsnetwork.org/docs/lorawan/frequencies-by-country/
- ChirpStack documentation: https://www.chirpstack.io/docs/
- Docker Engine Debian: https://docs.docker.com/engine/install/debian/

Verify current source/API versions and regional rules during implementation. This specification is an engineering plan, not proof of hardware compatibility or regulatory compliance. Hardware wiring follows the agreed pin assignments; implementation choices (raw driver, mock-first, private server, TX disabled by default) are deliberate recommendations for reliability and safety.
