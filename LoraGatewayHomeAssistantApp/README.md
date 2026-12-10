# LoRa-gateway als Home Assistant-app (add-on)

Single-channel LoRaWAN-gateway voor een **Raspberry Pi 5 met Home Assistant OS** en een
**Adafruit RFM9x (SX1276)** op SPI. De app ontvangt uplinks op één kanaal (standaard
**868,3 MHz, SF7, BW125**), stuurt ze via **Semtech UDP** door naar een netwerkserver
(ChirpStack of The Things Network) en verstuurt de downlinks (Class A, RX1/RX2) op het juiste tijdstip.
In de zijbalk van Home Assistant staat een dashboard met de ontvangen pakketten.

Dit is een **experimentele single-channel gateway**, geen LoRaWAN-conforme multichannelgateway:
het eindapparaat moet vast op hetzelfde kanaal en dezelfde SF staan.

## Bestanden

| Bestand | Wat het is |
|---|---|
| `config.yaml` | App-definitie voor Home Assistant (opties, SPI/GPIO-toegang, zijbalkpaneel) |
| `Dockerfile` | Bouwt de image (Python 3.11 + gpiod, Blinka, RFM9x, spidev) |
| `start.sh` | Startpunt: zet de opties om naar omgevingsvariabelen, start het dashboard en de forwarder |
| `forwarder.py` | De gateway zelf: CAD-scan, ontvangst, Semtech UDP, getimede downlinks |
| `devaddrs.json` | Leeg startbestand voor de geleerde DevAddr van je apparaat |
| `web/` | Dashboard (`index.html`) en ruwe pakkettabel (`packets.html`) |

## Installeren

1. Zet SPI aan in `/boot/firmware/config.txt` van Home Assistant OS
   (`dtparam=spi=on`, en onderaan `[pi5]` `dtoverlay=nospi10` en `[all]` `dtoverlay=spi0-0cs`). Herstart daarna.
2. Kopieer deze map naar de map voor lokale apps op Home Assistant OS
   (`/addons/`, of `/local_apps/` in nieuwere versies), bijvoorbeeld als `/local_apps/lora_gateway/`.
3. Home Assistant → **Instellingen → Apps (add-ons) → App-winkel** → ⋮ → **Controleren op updates**.
   Onder *Lokale apps* verschijnt **LoRa Gateway**. Installeer hem.
4. Vul op het tabblad **Configuratie** je eigen waarden in (zie hieronder) en start de app.
5. Controleer het logboek: je ziet `Gateway <EUI> -> <server>:1700 | scanning ...` en elke 30 s een `stat:`-regel.

Na een wijziging in de bestanden: `ha apps rebuild local_lora_gateway`
(of in oudere versies `ha addons rebuild local_lora_gateway`).

## Configuratie

| Optie | Betekenis |
|---|---|
| `gateway_eui` | Gateway EUI (16 hex-tekens), zoals geregistreerd in de netwerkserver |
| `ttn_server` | Adres van de netwerkserver (UDP-poort 1700), bv. je ChirpStack-server of `eu1.cloud.thethings.network` |
| `freqs` / `sfs` | Kanaal en spreading factor waarop ontvangen wordt (standaard `868.3` en `7`) |
| `tx_offset_us` | Fijnafstelling van het zendtijdstip van downlinks (standaard `-3000`) |
| `deveuis` | DevEUI('s) van je eigen apparaten, komma-gescheiden. Alleen die worden doorgestuurd; leeg = alles |

Echte EUI's en serveradressen vul je alleen in Home Assistant in, niet in deze repo.

## Bedrading RFM9x → Pi 5

| RFM9x | Pi-pin | BCM |
|---|---|---|
| VIN | 1 (3,3 V) | – |
| GND | 6 | – |
| G0 (DIO0) | 29 | GPIO5 |
| SCK | 23 | GPIO11 |
| MISO | 21 | GPIO9 |
| MOSI | 19 | GPIO10 |
| CS | 26 | GPIO7 / CE1 |
| RST | 22 | GPIO25 |

Zend nooit zonder antenne (8,2 cm draad voor 868 MHz).

## Wat nodig was om OTAA-joins werkend te krijgen (met ChirpStack)

- **Netwerkserver: downlinks in RX1.** In ChirpStack `region_eu868.toml` → `[regions.network]` `rx_window=1`.
  Dan komt het antwoord op hetzelfde kanaal als de uplink (868,3 MHz SF7). Antwoorden in RX2
  (869,525 MHz SF12) kwamen niet aan bij het apparaat.
- **Gateway: LowDataRateOptimize bij SF11/SF12-downlinks.** Zonder deze instelling kwamen SF12-downlinks
  verminkt aan (MIC-fout op het apparaat). Zit in `forwarder.py` (`tx_prepare`).
- **Gateway: DevAddr leren na een join.** Het filter leert na een join-accept het nieuwe DevAddr van het
  apparaat. Het accepteert TTN-adressen (`26…`/`27…`) en ChirpStack-adressen met NetID 000000 (`00…`/`01…`).
- **Eindapparaat (SX1262, Waveshare Core1262):** de RF-switchpinnen moeten in RadioLib in de standaardvolgorde
  staan: `radio.setRfSwitchPins(RXEN, TXEN)`. Omgekeerd verloor de verbinding zo'n 35 dB.

## Wettelijke grenzen

In EU868 geldt per subband een maximale zendtijd per uur (duty cycle) en een maximaal vermogen,
bijvoorbeeld 1 % (36 s per uur) en 25 mW ERP voor 868,0–868,6 MHz. Deze versie bewaakt de duty cycle
nog niet zelf: houd downlinks op SF7 en beperk hun aantal.
