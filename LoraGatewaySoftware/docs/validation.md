# Uitgevoerde validatie — 3 december 2026

Testhost: Windows, Python 3.12.6, Docker Desktop 4.53.0 met Linux/amd64-engine en ARM64-emulatie. Containers gebruiken het gepinde Python 3.12.16-image. **Er was geen fysieke Raspberry Pi/radio of gecontroleerde LoRaWAN-node beschikbaar.** Een ARM64-emulatietest is geen Pi/RF-meting.

De oorspronkelijke specificatie is bewaard in de eerste lokale Git-commit `395b707`. De implementatie is lokaal gecommit; er is niets gepusht. De gebruiksspecifieke `.env` blijft buiten Git en buiten het image. Die bevat de door de gebruiker gekozen EUI en het bevestigde Europese TTN-adres. Forwarding staat alleen in de hardwareconfiguratie aan; TX blijft uit.

## Resultaten per acceptatiecriterium

| Criterium | Resultaat | Bewijs / grens |
|---|---|---|
| Inspectie, bestaande specificatie behouden, configuratie | PASS | Aanvankelijk alleen de specificatie aanwezig; startupvalidatie en offline defaults getest. |
| Python-tests op Windows | PASS | 39 ontdekt: 38 geslaagd, POSIX-SIGTERM-test bewust overgeslagen. |
| Volledige tests in Linux/ARM64 | PASS | **39 tests, geen skips, 7,883 s**, exit 0; netwerk uitsluitend loopback. |
| Mock-, test- en hardwareimage bouwen voor ARM64 | PASS | Alle drie gebouwd, `image inspect` geeft `linux/arm64`. |
| ARM64 hardwaredependencies uit bron | PASS | lgpio 0.2.2.0 en spidev 3.8 gecompileerd met gecontroleerde SHA256-bronnen. |
| Offline nonroot-driverimport | PASS | Zonder netwerk/devices, read-only: `arch=aarch64 lgpio=lgpio.py_0.2.2.0 spidev_import=OK`. |
| Mock Compose zonder devices/netwerkverkeer | PASS | `user=10001:10001 read_only=true caps=[ALL] devices=0 health=healthy`; forwarding/TX geforceerd uit. |
| Health onderscheidt radio en netwerk | PASS | Unit-tests en werkende lichte containerprobe; netwerk-ACK-health apart van liveness. |
| Hostpreflight zonder radio | PASS | Exit 0 op Linux zonder SPI/RP1; geen pins geclaimd en geen radio benaderd. Shellsyntax gecontroleerd. |
| Hardware-Compose syntaxis en twee device mappings | PASS | Gerenderd met expliciete **testwaarden** voor pad/GIDs; dit is geen echte Pi-permissietest. |
| Ruwe registerdriver, IRQ, CRC, bytes en readbacks | PASS | Fake SPI/GPIO: RxCurrentAddr, complete payload incl. eerste vier bytes, HF-RSSI/signed SNR, IQ/CRC en errata. |
| Alle zes UDP-berichtsoorten / timestamps | PASS | Golden binary fixtures, token/EUI-bytevolgorde, Base64, malformed input en rollover. |
| UDP ACKs, status, peers, reconnect | PASS | Loopbackintegratie: aparte sockets, token- en bronfiltering, time-outs, DNS-backoff en herstel. |
| Twee containers op intern Docker-netwerk | PASS | Lokale fake server ontvangt rxpk/stat/PULL. Capture: `up_sent=106/up_acked=106`, `down_sent=21/down_acked=21`, `rxfw=102`, `network_ack_healthy=true`. RF-data uit MockRadio is synthetisch. |
| Downlinkplanner en duty-cycle | PASS | Fake-clock-tests voor rollover, te vroeg/laat, overlap, queue vol, power/frequency, TX uit, immediatebeleid, persistent/corrupt/onbeschrijfbaar budget en klokstap. |
| Raw TX en RX-herstel bij fout/time-out | PASS | Fake hardware: exact TX-FIFO zonder prefix, beide IQ-registers, CRC uit, TxDone/time-out en herstel na SPI-fout. |
| SIGTERM en software-opruiming | PASS | POSIX-subprocestest; afzonderlijke mockcontainer na `compose stop`: `status=exited exit=0`. Echte GPIO-release moet op de Pi worden getest. |
| Echte Pi 5/RP1/SPI-probe 0x12 en CS-signalen | NOT RUN | Fysieke hardware niet verbonden met deze testomgeving. |
| Echte RF-ontvangst / RSSI/SNR / RxDone-timing | NOT RUN | Alleen gemockte registerwaarden gebruikt; geen RF-/logic-analyzermetingen. |
| Echte ChirpStack/TTN-application-uplink | NOT RUN | Serverinstellingen voorbereid; geen echte LoRaWAN-node of public-serverproef uitgevoerd. |
| MQTT-/dashboardaflevering | NOT RUN | Installatie/integratie beschreven; geen aangesloten application-server/dashboard getest. |
| Over-air RX1/RX2, joinvensters en OTAA | NOT RUN | Scheduler getest, echte RF-vensters en node-ontvangst niet aangetoond. |
| Native ARM64-build op een fysieke Pi | NOT RUN | ARM64 is op deze Windows-host geëmuleerd. |

## Uitgevoerde commando's

De Docker-opdrachten hieronder zijn op de testhost uitgevoerd met de expliciete CLI-prefix `docker --config .docker-local --host npipe:////./pipe/dockerDesktopLinuxEngine`. Op de Pi gebruik je gewoon `docker` met de eigen Engine-context.

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -v
```

Resultaat: `Ran 39 tests`, `OK (skipped=1)`.

```sh
docker build --platform linux/arm64 --target mock -t pi5-lora-gateway:mock .
docker build --platform linux/arm64 --target test -t pi5-lora-gateway:test .
docker build --platform linux/arm64 --target hardware -t pi5-lora-gateway:hardware .
docker run --rm --platform linux/arm64 --network none pi5-lora-gateway:test -q
```

Resultaat: alle builds exit 0; testcontainer `Ran 39 tests in 7.883s`, `OK`. Het hardwareimage gaf tijdens de build `Hardware dependency import OK`. Afhankelijkheden worden gecompileerd, niet overgenomen uit een niet-gecontroleerde ARM-wheel.

```sh
docker compose -p pi5-lora-smoke-20261203 --env-file .env -f compose.yaml up -d --no-build --wait --wait-timeout 45
docker inspect --format 'user={{.Config.User}} read_only={{.HostConfig.ReadonlyRootfs}} caps={{json .HostConfig.CapDrop}} devices={{len .HostConfig.Devices}} health={{.State.Health.Status}}' pi5-lora-smoke-20261203-gateway-1
docker compose -p pi5-lora-smoke-20261203 --env-file .env -f compose.yaml stop
docker inspect --format 'status={{.State.Status}} exit={{.State.ExitCode}}' pi5-lora-smoke-20261203-gateway-1
```

Resultaat: healthy, nonroot/read-only/capabilities verwijderd, geen devices; gestopt met exit 0.

```sh
docker compose -p pi5-lora-lab-20261203 --env-file .env -f compose.yaml -f compose.lab.yaml up -d --no-build
docker exec pi5-lora-lab-20261203-gateway-1 python -m lora_gateway.healthcheck --require-network
```

Resultaat: exit 0, radio mock-ready, beide ACK-richtingen gezond en lokale synthetische rxpk bytegelijk afgeleverd. Het interne Docker-netwerk publiceert geen poorten en heeft geen externe route. Tijdelijke testcontainers, netwerken en lege testvolumes zijn na afloop verwijderd; de gebouwde images blijven lokaal beschikbaar.

## Image-identificaties van deze build

| Tag | Platform | Lokale image-ID |
|---|---|---|
| pi5-lora-gateway:hardware | linux/arm64 | `sha256:120355184cffaf30910f97ca496910f36efab92a738eb696ada5bc992437519c` |
| pi5-lora-gateway:mock | linux/arm64 | `sha256:14208e68d560636131a5ad23692708c133cbdb53fbaebacd3b36f8be901870a7` |
| pi5-lora-gateway:test | linux/arm64 | `sha256:efc3825dbab1ed13da550def41e855da18cf7394297ec54735f1dc94a87074a3` |

## Resterende stappen op de Pi

Volg de hostinstallatie en bedrading in [README](../README.md) en voer daarna [hardware-test.md](hardware-test.md) uit. Begin met de echte 0x12-registerprobe, daarna ontvangst met een gecontroleerde node, serveraanvaarding en MQTT. Beoordeel downlinks/OTAA pas na echte timingmetingen. De single-channelbeperking blijft gelden, ook als UDP-ACKs werken.
