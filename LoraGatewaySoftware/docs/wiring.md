# AF3072 / RFM95W op Raspberry Pi 5

Schakel de Pi volledig uit voor aansluiten. De software gebruikt **BCM-nummers**; de laatste kolom geeft de **fysieke 40-pins headerpositie**. Deze bedrading volgt de aangeleverde specificatie.

| AF3072 | BCM / functie | Fysieke Pi-pin |
|---|---|---:|
| VIN | 3,3 V | 1 |
| GND | Massa | 6 |
| SCK | GPIO11 / SPI0 SCLK | 23 |
| MISO | GPIO9 / SPI0 MISO | 21 |
| MOSI | GPIO10 / SPI0 MOSI | 19 |
| CS | GPIO17 / software-CS | 11 |
| RST | GPIO25 | 22 |
| G0 / DIO0 | GPIO5 / RxDone en TxDone | 29 |
| G1 / DIO1 | GPIO6 / optioneel, niet geclaimd | 31 |
| G2 / DIO2 | GPIO13 / optioneel, niet geclaimd | 33 |

Laat EN, G3–G5 en 3Vo onaangesloten. VIN is de voedingsingang; 3Vo is geen tweede VIN. De GPIO-logica van de Pi is 3,3 V. Houd draden kort en gebruik een gemeenschappelijke massa. Sluit vóór RF-proeven een geschikte 868MHz-antenne aan op het juiste antennepunt van de breakout. Gebruik geen 433MHz-module voor deze configuratie.

De SPI-bus wordt via `/dev/spidev0.0` geopend in mode 0, initieel op 1 MHz. De driver vereist `no_cs=true`, trekt BCM17 laag voor de gehele SPI-transactie en maakt die pin ook na een uitzondering weer hoog. CE0/CE1 worden niet als GPIO geclaimd. Stop andere SPI0-gebruikers tijdens de tests en controleer de CS/SCK-signalen zo nodig met een logic analyzer.

RP1 kan op verschillende gpiochipindices verschijnen. De hostpreflight leest de kernel-chipinformatie; de container controleert die informatie opnieuw met `lgpio`. Alleen CS, reset en DIO0 worden geclaimd. DIO1/DIO2 zijn gereserveerd voor later gebruik.

De registerprobe verwacht `RegVersion (0x42) = 0x12`. Dit bewijst SPI-communicatie met een passend chiptype; ontvangstgevoeligheid, antenne en RF-timing volgen uit afzonderlijke proeven.

Bronnen: [Adafruit-product](https://www.adafruit.com/product/3072), [pinbeschrijving van de fabrikant](https://learn.adafruit.com/adafruit-rfm69hcw-and-rfm96-rfm95-rfm98-lora-packet-padio-breakouts/pinouts), [Semtech SX1276-documentatie](https://www.semtech.com/products/wireless-rf/lora-connect/sx1276).
