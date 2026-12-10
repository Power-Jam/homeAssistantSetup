# Configuratie

Compose laadt `.env`. De hardwarehelper gebruikt `.env.hardware` daarnaast voor Compose-interpolatie van de ontdekte devices en groepen. Hardware-Compose forceert `RADIO_MODE=sx1276` en gebruikt forwarding/TX uit `.env`. Standaard-Compose forceert `mock` en schakelt forwarding en TX uit; de expliciete laboverride schakelt alleen forwarding naar de lokale testserver in. Python buiten Compose leest de procesomgeving, niet automatisch een `.env`-bestand. Booleans accepteren uitsluitend `true`/`false` (hoofdletterongevoelig). Ongeldige configuratie stopt vóór het openen van de radio.

| Variabele | Standaard | Betekenis / validatie |
|---|---|---|
| RADIO_MODE | mock | `mock` of `sx1276`. Hardware-imports gebeuren alleen bij sx1276. |
| FORWARDING_ENABLED | false | UDP-worker inschakelen; anders geen DNS of externe netwerkverbindingen. |
| GATEWAY_EUI | leeg | Stabiele, unieke 16 hextekens. Bij forwarding verplicht; geen nul/broadcast-EUI. |
| SERVER_HOST | leeg | Verplichte hostname/IP bij forwarding; zonder scheme/pad/poort. Geen publieke standaardserver. |
| SERVER_PORT_UP | 1700 | Upstream UDP-poort, 1–65535. |
| SERVER_PORT_DOWN | 1700 | Downstream UDP-poort, 1–65535. |
| SPI_DEVICE | /dev/spidev0.0 | Linux SPI-character-device. |
| SPI_SPEED_HZ | 1000000 | 100000–5000000; begin met 1 MHz. |
| GPIO_CHIP | auto | RP1-labeldetectie; expliciete index of `/dev/gpiochipN` mogelijk. |
| GPIO_CS | 17 | Software-chipselect, BCM. |
| GPIO_RESET | 25 | Actief-lage reset, BCM. |
| GPIO_DIO0 | 5 | Interrupt voor RxDone/TxDone, BCM. |
| GPIO_DIO1 | 6 | Gereserveerd, niet geclaimd. |
| GPIO_DIO2 | 13 | Gereserveerd, niet geclaimd. |
| LORA_FREQUENCY_MHZ | 868.1 | EU863–870 ontvangstfrequentie; afstemmen op de gecontroleerde node. |
| LORA_SF | 7 | Spreading factor 7–12; één SF tegelijk. |
| LORA_BANDWIDTH_HZ | 125000 | 125000, 250000 of 500000. |
| LORA_CODING_RATE | 5 | Noemer 5–8 voor 4/5–4/8. LoRaWAN gebruikt normaal 4/5. |
| LORA_SYNC_WORD | 0x34 | LoRaWAN public syncword; andere waarden worden afgewezen. |
| LORA_PREAMBLE | 8 | 6–65535 symbolen. Explicit header, normale RX-IQ en uplink-CRC staan vast. |
| TX_ENABLED | false | Zenden expliciet toestaan. Vereist vermogen, duty-cycle en statuspad. |
| TX_ALLOWED_FREQ_MHZ | 868.1,869.525 | Exacte allowlist, in MHz. Voor TX alleen geïmplementeerde subbanden. |
| TX_POWER_DBM | leeg | Verplichte vermogensbovengrens bij TX, 2–17 dBm via PA_BOOST. Geen 20dBm-modus. |
| TX_DUTY_CYCLE | leeg | Expliciete fractie >0 en ≤0.01, bijvoorbeeld `0.001` voor 0,1%. |
| TX_STATE_PATH | /var/lib/lora-gateway/duty-cycle.json | Persistent zendtijdreserveringsbestand. Corrupte/onbeschrijfbare status blokkeert TX. |
| TX_ALLOW_IMMEDIATE | false | `imme=true` toestaan voor expliciet labgebruik. Wordt ingepland na minimum lead time. |
| TX_MIN_LEAD_MS | 50 | Minimale aankondigingstijd, groter dan voorbereiding + startup. |
| TX_MAX_HORIZON_S | 30 | Maximale vooruitplanning, maximaal 60 s. |
| TX_PREPARE_MS | 20 | Radio reserveren/configureren zoveel ms vóór de deadline; werkelijk meten. |
| TX_STARTUP_US | 1500 | Initiële schatting van SPI-TX-opdracht tot RF-start; geen gekalibreerde garantie. |
| TX_MAX_LATE_US | 5000 | Bij uitvoering later dan deze tolerantie wordt TX overgeslagen. |
| TX_DONE_MARGIN_MS | 250 | Extra wacht-/reserveringsmarge boven berekende airtime bij TxDone-time-out. |
| QUEUE_SIZE | 32 | 1–256; RX/IRQ/TX-wachtrijen zijn begrensd. UDP pending/replaylimiet = 4× deze waarde. |
| PULL_INTERVAL_S | 10 | UDP keepalive, ook zonder RF-verkeer. Voor TTS kan 5 s passender zijn. |
| STAT_INTERVAL_S | 30 | Interval voor echte protocolstatistieken. |
| ACK_TIMEOUT_S | 3 | Pending ACK-token verloopt na dit interval. Geen onbeperkte hertransmissies. |
| NETWORK_HEALTH_S | 120 | Maximale leeftijd van beide ACK-richtingen voor netwerkhealth. |
| HEALTH_PATH | /run/lora-gateway/health.json | Atomair healthbestand; moet schrijfbaar zijn. Heartbeat elke 2 s, verloopt na 30 s. |
| LOG_LEVEL | INFO | DEBUG, INFO, WARNING, ERROR. Payloadbytes en sleutels worden niet gelogd. |
| MOCK_INTERVAL_S | 0 | Synthetische ontvangst om de zoveel seconden; 0 is uit. Alleen mockbackend. |
| MOCK_PAYLOAD_HEX | 0102030405 | 1–255 synthetische payloadbytes; geen geauthenticeerd LoRaWAN-frame. |

De vijf GPIO-toewijzingen moeten verschillende BCM-nummers 0–27 zijn en mogen SPI0/CE0/CE1 niet overlappen. Timings moeten eindig en positief zijn; NaN/Infinity worden geweigerd.

Alleen `.env.hardware` bevat de volgende extra Compose-velden. Deze zijn geen radio-instellingen en worden door de hostpreflight geschreven:

| Variabele | Herkomst |
|---|---|
| GPIO_CHIP_PATH | Werkelijk `/dev/gpiochipN` met RP1-label. |
| GPIO_GID | Numerieke hostgroep van dat device. |
| SPI_GID | Numerieke hostgroep van SPI_DEVICE. |

Het Dockerimage is gebaseerd op een vastgelegde multiarchdigest van Python 3.12.16 / Debian Bookworm. Runtime: Python-standaardbibliotheek. Hardware: `spidev==3.8`, `lgpio==0.2.2.0`, met SHA256-gecontroleerde bronarchieven in `requirements.lock`. De build gebruikt SWIG en `PYPI=1`, zodat de lgpio C-library wordt meegecompileerd. De runtimewerkmap is schrijfbaar op tmpfs omdat lgpio bij import een notificatie-FIFO maakt.
