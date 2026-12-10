# Raspberry Pi 5 LoRa-gateway — EU868

Werkende Python-software en Docker Compose voor de **Adafruit AF3072 / RFM95W (SX1276)** uit [de specificatie](LORA_GATEWAY_CODEX_SPEC.md). De gateway ontvangt standaard op **868,1 MHz, SF7, BW125**, leest de volledige ruwe PHYPayload en stuurt die door via **Semtech UDP v2**. Experimentele Class A-downlinks zijn geïmplementeerd, maar zenden staat standaard uit.

Deze module ontvangt slechts één kanaal/SF tegelijk en is half-duplex. Een normale LoRaWAN-node wisselt kanalen; daardoor mis je met deze hardware pakketten. Dit is een **experimentele opstelling, geen LoRaWAN-conforme multichannelgateway**. Zie ook [TTN over single-channel gateways](https://www.thethingsnetwork.org/docs/gateways/start/single-channel/). Begin met een eigen labserver. Een TTS/TTN-serveradres is instelbaar voor een toegestane proef; publieke TTN-werking, OTAA en betrouwbare downlinks zijn niet aangetoond.

## 1. Eerst testen zonder Pi of radio

Installeer Docker Engine/Desktop met de Compose-plugin. Voer in deze projectmap uit:

```sh
test -f .env || cp .env.example .env
docker compose build
docker compose up -d
docker compose exec gateway python -m lora_gateway health
docker compose logs --tail=50 gateway
docker compose down
```

De standaardcontainer gebruikt `MockRadio`, opent geen SPI/GPIO en forceert forwarding en TX uit, ook wanneer je `.env` al voor de echte gateway hebt ingevuld. Er worden standaard ook geen testpakketten gegenereerd. `MOCK_INTERVAL_S=1` schakelt expliciet synthetische ontvangst in. Dit levert geen geldige, geauthenticeerde LoRaWAN-uplinks op. Gebruik `compose.lab.yaml` voor een expliciete lokale netwerktest.

Alle unit- en UDP-integratietests draaien zonder externe Python-pakketten:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
docker build --target test -t pi5-lora-gateway:test .
docker run --rm --network none pi5-lora-gateway:test
```

In PowerShell vervang je de eerste testopdracht door:

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -v
```

Voor een afzonderlijke, beperkte rooktest zonder netwerk:

```sh
docker run --rm --network none --read-only --cap-drop ALL \
  --tmpfs /run/lora-gateway:uid=10001,gid=10001,mode=0700 \
  pi5-lora-gateway:mock run --run-seconds 3
```

Compose geeft het mockimage de tag `pi5-lora-gateway:mock`. Voor een transporttest met twee containers op een geïsoleerd Docker-netwerk:

```sh
docker compose -p lora-lab -f compose.yaml -f compose.lab.yaml up -d --build
docker compose -p lora-lab -f compose.yaml -f compose.lab.yaml exec gateway python -m lora_gateway health --require-network
docker compose -p lora-lab -f compose.yaml -f compose.lab.yaml logs --tail=30
docker compose -p lora-lab -f compose.yaml -f compose.lab.yaml down
```

Dit test PUSH/PULL/ACK met een lokale testserver. De testserver is geen LoRaWAN-netwerkserver.

## 2. Raspberry Pi OS en Docker installeren

Gebruik **Raspberry Pi OS 64-bit** op de Pi 5. `uname -m` moet `aarch64` tonen en `getconf LONG_BIT` moet `64` tonen. Kopieer deze hele projectmap naar de Pi. Gebruik een degelijke voeding en houd de klok met NTP gesynchroniseerd.

Onderstaande installatie volgt [Docker Engine voor Debian](https://docs.docker.com/engine/install/debian/); controleer daar ook of jouw OS-versie wordt ondersteund. Verwijder eventueel conflicterende Docker-pakketten volgens die gids voordat je begint.

```sh
sudo apt-get update
sudo apt-get install -y ca-certificates curl gpiod
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: ${DEBIAN_CODENAME:-$VERSION_CODENAME}
Components: stable
Architectures: arm64
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker run --rm hello-world
```

Gebruik `sudo docker ...`, of voeg je account bewust toe aan de Docker-groep en log opnieuw in:

```sh
sudo usermod -aG docker "$USER"
```

De Docker-groep verleent praktisch rootrechten op de host. De gatewaycontainer zelf draait als UID/GID 10001, met een alleen-lezen bestandssysteem, zonder extra capabilities en met begrensde logs.

## 3. Bedraden en SPI inschakelen

Schakel de Pi uit voordat je bedrading wijzigt. Volg [docs/wiring.md](docs/wiring.md) voor de volledige tabel. De belangrijkste aansluitingen zijn CS=BCM17, RESET=BCM25, DIO0=BCM5 en SPI0 op BCM9/10/11. Gebruik VIN op 3,3 V en een geschikte 868MHz-antenne.

```sh
sudo raspi-config nonint do_spi 0
sudo reboot
```

Na opnieuw aanmelden, in de projectmap:

```sh
ls -l /dev/spidev* /dev/gpiochip*
gpioinfo
sh scripts/host-preflight.sh
test -f .env || cp .env.example .env
sh scripts/host-preflight.sh --write-env
```

De preflight zoekt de **RP1-chip op label**, bepaalt apparaatpaden/groepsnummers en schrijft `.env.hardware`. Er is geen vast gpiochipnummer: dit verschilt per kernel. Preflight zonder `--write-env` mag zonder aangesloten radio worden uitgevoerd en doet geen SPI-transfers. Bij onvoldoende hostrechten kun je de preflight met `sudo` uitvoeren.

## 4. Hardware bouwen, probe en alleen ontvangen

De helper kiest de juiste Compose-bestanden en beide env-bestanden:

```sh
sh scripts/gateway.sh hardware build
sh scripts/gateway.sh hardware run --rm --no-deps gateway probe
sh scripts/gateway.sh hardware up -d
sh scripts/gateway.sh hardware logs -f --tail=100 gateway
```

De probe moet **version=18 / 0x12** en `ready=true` tonen. De probe zendt niet en start geen UDP-forwarder. Stop een reeds draaiende gateway vóór een probe, zodat slechts één proces de pinnen bezit.

De hardwarehelper is een verkorting van bijvoorbeeld:

```sh
docker compose --env-file .env --env-file .env.hardware \
  -f compose.yaml -f compose.hardware.yaml up -d
```

Er worden uitsluitend het ontdekte GPIO-character-device en het gekozen SPI-device doorgegeven. CE0/CE1 worden niet als GPIO geclaimd; Linux SPI gebruikt `SPI_NO_CS`, met software-CS op BCM17. Controleer dit op de echte Pi volgens [de hardwaretest](docs/hardware-test.md).

## 5. Verbinden met een netwerkserver

Leid één kandidaat-Gateway-EUI af van een **stabiele** MAC, en bewaar de gekozen waarde in `.env` en in de serverregistratie:

```sh
cat /sys/class/net/eth0/address
sh scripts/gateway.sh hardware run --rm --no-deps gateway eui --mac B8:27:EB:12:34:56
```

Het MAC-adres hierboven is een voorbeeld. Gebruik je eigen adres en een unieke EUI. De helper schrijft niets en de applicatie genereert bij herstart geen nieuwe EUI.

Stel in `.env` in:

```dotenv
FORWARDING_ENABLED=true
GATEWAY_EUI=JE_EIGEN_16_HEX_TEKENS
SERVER_HOST=IP_OF_HOSTNAAM_VAN_JE_LABSERVER
SERVER_PORT_UP=1700
SERVER_PORT_DOWN=1700
TX_ENABLED=false
```

Gebruik bij een toegestane TTS-proef het exacte **Gateway Server-adres uit de Console**, zonder `https://`, pad of poort. Legacy TTN V2-routers worden niet gebruikt. De node moet voor het lab vast op 868,1 MHz/SF7/BW125 staan. [docs/server-setup.md](docs/server-setup.md) beschrijft ChirpStack, TTS, RX2-instellingen en de aparte MQTT-koppeling voor een dashboard.

```sh
sh scripts/gateway.sh hardware up -d --force-recreate
sh scripts/gateway.sh hardware exec gateway python -m lora_gateway health
sh scripts/gateway.sh hardware exec gateway python -m lora_gateway health --require-network
```

De gewone healthcheck controleert radio/liveness en blijft bruikbaar zonder netwerk. `--require-network` vereist daarnaast recente PUSH_ACK én PULL_ACK. Een UDP-ACK bewijst ontvangst door de UDP-server; controleer ook de echte application-uplink in de netwerkserver en MQTT. De gateway heeft geen AppKey, JoinEUI, sessiesleutels of MQTT-wachtwoord nodig.

## 6. Experimentele downlinks

Volg eerst het volledige [hardwaretestplan](docs/hardware-test.md). Verifieer antenne, toegestane regio, vermogen inclusief antennewinst, server/node-configuratie en gemeten timing. Zet pas daarna expliciet `TX_ENABLED=true`, `TX_POWER_DBM` en `TX_DUTY_CYCLE` in `.env`. `TX_POWER_DBM` is een bovengrens voor uitgevoerd vermogen, geen berekening van ERP/EIRP. De softwarelimieten vervangen geen lokale voorschriften; EU868 is niet in elk land hetzelfde bruikbaar.

Downlinks moeten een toegelaten frequentie, `ipol=true`, `ncrc=true` en een geldige `tmst` bevatten. Directe `imme`-transmissies zijn standaard verboden. Er is een conservatief, persistent zendtijdbudget per ondersteunde subband. Wis het `duty-state`-volume niet om die limiet te omzeilen. De hostklok moet betrouwbaar blijven bij herstart.

`TX_ACK=NONE` betekent dat een plek in de planner is gereserveerd. De afzonderlijke `tx_result done=true` betekent dat de radio TxDone meldde. Het logveld `estimated_start_error_us` vergelijkt de geplande tijd met de SPI-opdracht plus een instelbare opstartschatting; het meet geen RF-start op de antenne. Linux-jitter en het ontbreken van een concentratorteller beperken de nauwkeurigheid. OTAA/RX1/RX2 vereisen echte RF-validatie; Class B/C wordt niet gegarandeerd.

## 7. Beheer en probleemoplossing

```sh
sh scripts/gateway.sh hardware ps
sh scripts/gateway.sh hardware logs --tail=100 gateway
sh scripts/gateway.sh hardware restart gateway
sh scripts/gateway.sh hardware down
```

Gebruik na env-wijzigingen `up -d --force-recreate`; `restart` leest gewijzigde env-waarden niet opnieuw in. `down` bewaart het zendtijdvolume. Gebruik geen `down -v` tijdens RF-bedrijf.

| Probleem | Controle / herstel |
|---|---|
| Geen SPI-device | SPI op de host inschakelen en herstarten; preflight opnieuw uitvoeren. |
| GPIO busy | Andere radio-/GPIO-programma's en een bestaande gateway stoppen; geen twee probes tegelijk. |
| Permission denied | `.env.hardware` opnieuw maken; apparaatgroepen en container-`group_add` controleren. |
| Versie 0x00/0xFF of readback-fout | Pi uit; VIN/GND, MISO/MOSI/SCK, CS=17 en reset=25 controleren; korte kabels, SPI 1 MHz. |
| Geen ontvangst | Antenne, 868,1 MHz, SF7, BW125, CR4/5, syncword 0x34, normale IQ en uplink-CRC op de gecontroleerde node controleren. |
| CRC-fouten | Pakketten worden geteld en weggegooid; signaalniveau, bekabeling en zendinstellingen controleren. |
| Radio ready, geen ACK | Serveradres/UDP-poort, DNS, firewall, Gateway-EUI en serverlogs controleren; UDP heeft geen authenticatie/TLS. Gebruik een vertrouwd LAN/VPN. |
| ACK maar geen application-uplink | LoRaWAN-node-identiteit/keys/frame counters en serverregistratie controleren; gatewaybytes blijven versleuteld. |
| TOO_LATE/TOO_EARLY | Lead time, klokdomein, servervensters en netwerkvertraging meten; `TX_STARTUP_US` kalibreren. |
| COLLISION_PACKET | Logreden bekijken: TX uit, klok niet geverifieerd, overlap, volle wachtrij, zendtijdbudget of ongeldige aanvraag. |
| TX_DONE-time-out | Antenne/voeding/DIO0/registers onderzoeken; RX wordt hersteld, bij een blijvende SPI-fout stopt de applicatie. |

Alle variabelen staan in [docs/configuration.md](docs/configuration.md). Architectuur en protocolkeuzes staan in [docs/implementation.md](docs/implementation.md). De daadwerkelijk uitgevoerde controles en resterende hardwarestappen staan in [docs/validation.md](docs/validation.md).

## 8. ARM64 en offline transport

Op de Pi bouwt Docker vanzelf voor ARM64. Op een andere computer met ARM64-emulatie:

```sh
docker build --platform linux/arm64 --target hardware -t pi5-lora-gateway:hardware .
docker build --platform linux/arm64 --target mock -t pi5-lora-gateway:mock .
docker build --platform linux/arm64 --target test -t pi5-lora-gateway:test .
docker run --rm --platform linux/arm64 --network none pi5-lora-gateway:test
docker save -o lora-gateway-arm64.tar pi5-lora-gateway:hardware pi5-lora-gateway:mock
# Kopieer het tarbestand en de bron/configuratie naar de Pi:
docker load -i lora-gateway-arm64.tar
sh scripts/gateway.sh mock up -d --no-build
```

De eerste build heeft internet nodig voor het gepinde Python-image, de compiler en de gecontroleerde pakketbronnen. Daarna kunnen import, mocktests en ontvangst zonder internet werken. Forwarding vereist uiteraard bereikbaarheid van de ingestelde server. Het hardwareimage bouwt `lgpio` en `spidev` uit vastgelegde bronnen; het vertrouwt niet op beschikbare ARM64-wheels.
