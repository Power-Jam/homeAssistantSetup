# Architectuur en protocolgedrag

De hoofdthread is de enige eigenaar van radio/SPI/GPIO. De lgpio-callback voegt uitsluitend een IRQ-tijdstempel toe aan een begrensde wachtrij. De radio-eigenaar leest registers/FIFO, behandelt de TX-planner en schrijft health. De afzonderlijke UDP-thread doet DNS, sockets, PUSH/PULL, ACK-validatie en downlinkadmission. Een trage resolver blokkeert de radiothread niet; de UDP-thread is een enkele daemon met begrensde backoff. SIGTERM/SIGINT onderbreken wachten en sluiten de radio.

## Ontvangst

De driver reset de radio, controleert versie 0x12, kalibreert de HF-ontvanger, schakelt in sleep naar LoRa en controleert configuratieregisters. Hij stelt FRF, explicit header, AGC, low-data-rate-optimalisatie op symboolduur, syncword, IQ, FIFO, DIO0 en IRQ-maskers in. De BW500-gevoeligheidsoptimalisatie en de spurious-RX-workaround voor BW125/250 volgen de Semtech-referentie.

Bij RxDone schakelt de radio kort naar standby om FIFO en metadata te lezen. Hij leest exact `RxNbBytes` vanaf `FifoRxCurrentAddr`. Alle bytes, inclusief de eerste vier, blijven behouden. Ontvangst met een CRC-fout of zonder aangegeven uplink-CRC wordt niet doorgestuurd. Signed SNR heeft stappen van 0,25 dB; RSSI gebruikt de HF-offset -157 en de negatieve SNR-correctie. Deze registermetingen vragen RF-kalibratie voor absolute nauwkeurigheid.

GPIO-tijdstempels worden per event vergeleken met monotonic en realtime. Een herkend realtime-event wordt naar monotonic vertaald; onbekende klokdomeinen of callbacks ouder dan 500 ms krijgen geen geverifieerde timing. Polling kan een gemiste IRQ herstellen, maar markeert de ontvangsttijd als onbetrouwbaar. Downlinkadmission wordt dan geblokkeerd totdat het klokdomein weer geverifieerd is. De software kan Linux-latency niet wegwerken.

`tmst = (RxDone_monotonic_ns // 1000) & 0xffffffff`. Er worden geen fictieve UTC/GPS/locatievelden toegevoegd aan `rxpk`. RadioHead-headers, decryption, MIC-controle en node-activatie behoren niet tot deze gateway.

## UDP

Alle zes Semtech UDP v2-berichtsoorten hebben fixtures. EUI-bytes staan in de geschreven volgorde op de draad; tokens zijn twee ongewijzigde bytes. Upstream en downstream gebruiken verschillende connected UDP-sockets. De kernel beperkt ontvangst tot de opgeloste server-IP/poort. Dat is bronfiltering, geen cryptografische authenticatie; gebruik een vertrouwd netwerk/VPN.

PUSH_ACK/PULL_ACK tellen uitsluitend bij een passend pending token op de juiste socket. Verlopen tokens worden verwijderd. Pending tokens en de 60s-cache voor identieke PULL_RESP-herhalingen hebben elk maximaal `4 * QUEUE_SIZE` entries. Identieke herhalingen krijgen dezelfde TX_ACK zonder een tweede TX-reservering. Uplinkwachtrijen zijn begrensd; frames ouder dan 30 s vervallen en er is geen eindeloze retry van RF-frames.

DNS-/socketfouten gebruiken backoff van 0,25 s tot 30 s. Langdurige ACK-stilte op een van beide richtingen forceert nieuwe DNS-resolutie na `max(1, 3*pull_interval, 3*stat_interval, 3*ack_timeout)` seconden. Geldige ACKs herstellen de backoff. UDP-datagrammen worden op maximaal 8193 bytes gelezen; >8192 wordt afgewezen. JSON met duplicate keys of niet-eindige getallen wordt geweigerd.

`rxnb`, `rxok`, `rxfw`, `dwnb` en `txnb` in `stat` geven de telling sinds het vorige statusbericht. `rxfw` telt een geslaagde UDP-send, geen LoRaWAN-acceptatie. `txnb` telt TxDone. `ackr` is de werkelijke cumulatieve PUSH_ACK/PUSH_DATA-verhouding sinds processtart. Het healthbestand bevat daarnaast cumulatieve fout-/wachtrijtellingen en afzonderlijke leeftijden van upstream/downstream-ACKs. De stat-tijd is de UTC-systeemklok, niet GPS.

## Downlinks

De parser accepteert uitsluitend LoRa op RF-keten 0, SF7–12, BW125/250/500, CR4/5–4/8, payload 1–255 bytes en een preamble 6–65535. Base64-padding mag volgens Semtech ontbreken; ongeldige bytes, onjuiste `size`, niet-canonieke codering en ambigue timing worden geweigerd. `ipol=true` en **expliciet** `ncrc=true` zijn verplicht. Weggelaten `ncrc` betekent volgens het algemene protocol geen gegarandeerde CRC-vrije downlink en wordt daarom hier afgewezen. Een server die dit veld weglaat moet voor dit lab correct worden ingesteld/aangepast.

Een aanvraag moet de exacte frequentie-allowlist, vermogenslimiet en een van de geïmplementeerde subbanden respecteren. Ook de nominale bezette bandbreedte moet in die subband passen. De totale airtime wordt berekend inclusief preamble, header, coding rate, CRC-keuze en low-data-rate-optimalisatie. Meer dan 10 s airtime wordt afgewezen.

De planner gebruikt signed wrapping delta `((target-now+2**31) % 2**32)-2**31`. Minimum lead, horizon, voorbereiding, actieve TX, toekomstige overlap en queuecapaciteit worden vóór ACK gecontroleerd. Het is een conservatieve planner: eerdere reserveringen in dezelfde subband worden niet herschikt.

Per subband (868,0–868,6 en 869,4–869,65 MHz) wordt een off-time-budget van `(airtime + late_tolerance + timeout_margin) / duty_fraction` opgeslagen vóór schedulingacceptatie. De maximale softwarefractie is voor beide 1%; de gebruiker moet zo nodig een lagere grens kiezen. Deze beleidskeuze is geen vaststelling van de wettelijke zendtijd/ERP/EIRP op de gebruikslocatie. Foutieve of mislukte TX krijgt geen budget terug. Het named volume bewaart het budget over herstarts; betrouwbare wall time is daarbij nodig. Een klokstap >1 s tijdens het proces blokkeert nieuwe reserveringen. Een kwijtgeraakt volume kan geen eerdere zendtijd reconstrueren.

De eigenaar configureert de radio vóór de deadline, schrijft exacte payloadbytes in FIFO en gebruikt voor geïnverteerde TX zowel `RegInvertIQ` als `RegInvertIQ2`. Bij te late uitvoering wordt TX overgeslagen. Na TxDone, time-out, shutdown of een fout wordt de oorspronkelijke ontvangstconfiguratie hersteld; een niet-herstelbare SPI-fout stopt de applicatie. Een SPI-opdracht plus `TX_STARTUP_US` geeft uitsluitend een **schatting** van de RF-start. Voor echte TX-timing is een RF-/logic-analyzermeting nodig.

| Situatie | TX_ACK error | Extra informatie |
|---|---|---|
| Geaccepteerd en budget opgeslagen | NONE | Alleen gereserveerd, nog geen over-air-bewijs. |
| Te weinig lead / `imme` uit | TOO_LATE | Lokale reden in log. |
| Deadline buiten horizon | TOO_EARLY | Geen reservering. |
| Frequentie/RF-keten/bandbreedte buiten beleid | TX_FREQ | Geen automatische retuning naar vrije frequenties. |
| Niet-ondersteund of te hoog vermogen | TX_POWER | Geen stilzwijgende vermogensverhoging/verlaging. |
| `tmms` of absolute `time` | GPS_UNLOCKED | Geen GPS-scheduler. |
| TX uit, onbetrouwbare RX-klok, overlap, volle queue, duty-cycle, ongeldige aanvraag | COLLISION_PACKET | Semtech heeft hiervoor niet steeds een passend afzonderlijk errorlabel; lokale reden wordt gelogd. |

Een latere TxDone-time-out verandert een reeds verstuurde TX_ACK niet. Bekijk altijd `tx_result` en bevestiging op node/server. Een uitgezonden LoRaWAN-frame kan door een node alsnog worden verworpen.

## Bronnen

- [Semtech UDP protocol](https://github.com/Lora-net/packet_forwarder/blob/master/PROTOCOL.TXT)
- [Semtech SX1276-product en datasheet/errata](https://www.semtech.com/products/wireless-rf/lora-connect/sx1276)
- [Semtech SX1276-referentiedriver](https://github.com/Lora-net/LoRaMac-node/blob/master/src/radio/sx1276/sx1276.c)
- [lgpio Python API](https://abyz.me.uk/lg/py_lgpio.html)

De implementatie is zelfstandig geschreven vanuit registerspecificaties. Er is geen Adafruit/RadioHead-drivercode overgenomen.
