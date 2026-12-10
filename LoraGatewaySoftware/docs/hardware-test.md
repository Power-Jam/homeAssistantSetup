# Hardwaretest en meetrapport

Softwaretests, een geslaagde ARM64-build en een UDP-ACK bewijzen nog geen RF-werking. Voer onderstaande fasen in volgorde uit met de bestaande Pi 5/RFM95W. Noteer bij elke fase PASS, FAIL of NOT RUN en bewaar echte logs/metingen. Gebruik alleen de eigen gecontroleerde node en een toegestane labserver. Dit project bevat geen radio- of netwerkresultaten die zonder meting als echt worden gepresenteerd.

## A. Host en registers, nog geen TX

1. Noteer Pi-model, OS (`cat /etc/os-release`), `uname -a`, `uname -m`, Docker/Compose-versie, voeding, radio-variant en antenne.
2. Controleer bedrading spanningsloos aan de hand van [wiring.md](wiring.md), daarna SPI inschakelen en herstarten.
3. Voer `sh scripts/host-preflight.sh --write-env` uit. Bewaar het RP1-label, pad, devicegroepen en de chipinformatie; deze zijn hostspecifiek.
4. Stop andere GPIO-/SPI-programma's en een bestaande gateway. Voer uit:

   ```sh
   sh scripts/gateway.sh hardware down
   sh scripts/gateway.sh hardware build
   sh scripts/gateway.sh hardware run --rm --no-deps gateway probe
   ```

5. Verwacht `version: 18` (0x12), `ready: true`, EU868-configuratie en correcte registerreadbacks. De timestampstatus mag vóór het eerste echte DIO0-event nog `unverified` zijn. Een fout geeft geen fictieve versie of succes terug.
6. Controleer met een logic analyzer op de echte Pi mode 0, 1MHz-SCK, BCM17 laag gedurende een gehele transactie en correcte kernel-`SPI_NO_CS`-werking. Controleer dat CE0/CE1 niet interfereren en dat DIO0 een bruikbaar signaal geeft.

## B. Ruwe RF-ontvangst

1. Laat `FORWARDING_ENABLED=false` en `TX_ENABLED=false`. Start de gateway en logs:

   ```sh
   sh scripts/gateway.sh hardware up -d
   sh scripts/gateway.sh hardware logs -f gateway
   ```

2. Gebruik een onafhankelijke gecontroleerde zender met 868,1 MHz/SF7/BW125/CR4/5, explicit header, preamble 8, syncword 0x34, normale IQ en CRC. Laat afstand/verzwakking voldoende zijn om oversturing te vermijden.
3. Zend bekende bytes die ook in de eerste vier posities herkenbaar zijn. Voor een ruwe drivertest mag dit een ongeldige LoRaWAN-fixture zijn; die bewijst uitsluitend byteoverdracht. Stuur zulke fixtures niet naar een publiek netwerk.
4. Vergelijk een ontvangen Semtech `rxpk.data` in de eigen labserver/testpeer met de oorspronkelijke bytes. De standaardgatewaylogs bevatten geen payloadbytes; gebruik de labserverregistratie of een gecontroleerde directe drivercapture. Leg grootte en volledige Base64/hex vast, inclusief de eerste vier bytes. Voeg/strip geen RadioHead-header op de testzender.
5. Noteer echte RSSI en signed SNR. Controleer dat CRC-fouten en een ontbrekende uplink-CRC worden geteld maar geen doorgestuurde rxpk opleveren.
6. Vergelijk de DIO0-flank met het tijdstempel in de capture. Controleer `event_clock`, `callback_lag_us`, `irq_drops` en `irq_without_verified_timestamp` in health. Meet de spreiding bij CPU-/SPI-belasting; een logtijd alleen meet geen echte RF-timing.

## C. Ontvangst naar netwerkserver en MQTT

1. Registreer EUI, device en keys op de eigen server volgens [server-setup.md](server-setup.md). Zet endpoint en EUI in `.env`; laat TX uit.
2. Hermaak de container. Vereis recente upstream- én downstream-ACKs met `health --require-network`.
3. Zend een geldig LoRaWAN-frame van de gecontroleerde, geactiveerde node. Controleer de gateway-ontvangst, serveraanvaarding, application-uplink en MQTT-event met hetzelfde device/frame counter. Een succesvolle join kan in deze ontvangstfase niet worden aangenomen als daarvoor nog een downlink nodig is.
4. Verbreek de netwerkroute naar de eigen server tijdelijk. Controleer begrensde queues, ACK-time-outs en oplopende backoff. Herstel de route en controleer nieuwe ACKs en nieuwe uplinks. Oude frames worden niet onbeperkt opnieuw verzonden.
5. Herstart de gatewaycontainer. Controleer dezelfde EUI, vrijgegeven GPIO bij stoppen, een nieuwe radio-initialisatie en herstel van verbinding. De container mag geen tweede radio-eigenaar toelaten.

## D. Experimentele downlinks en joins

Begin pas na geslaagde ontvangst met aangesloten antenne en geverifieerde gebruikslocatie, frequenties, ERP/EIRP, zendvermogen en duty-cycle. Vermogen in de configuratie is radio-output, niet inclusief antennewinst. Kies zelf de geverifieerde waarden; er staat geen impliciete TX-toestemming of standaardvermogen in `.env.example`.

1. Stel expliciet `TX_ENABLED=true`, `TX_POWER_DBM=<geverifieerde grens>` en `TX_DUTY_CYCLE=<geverifieerde fractie <=0.01>` in. Houd `TX_ALLOW_IMMEDIATE=false`. Controleer dat het `duty-state`-volume blijft bestaan en dat de systeemklok is gesynchroniseerd.
2. Configureer server/node voor dezelfde RX1/RX2-parameters. EU-regiodefault en TTN RX2 kunnen verschillen. De server moet downlinks met `ipol=true`, `ncrc=true`, RF-keten 0, toegestane frequentie/vermogen en `tmst` aanbieden.
3. Meet de tijd voor SPI-configuratie en de werkelijke RF-start. Kalibreer `TX_PREPARE_MS` en `TX_STARTUP_US`; de standaard 1500 us is alleen een beginwaarde. Leg SPI-TX-opdracht, RF-start, RF-einde, DIO0/TxDone en gewenste deadline naast elkaar vast. Rapporteer aantal proeven, mediaan, p95 en grootste timingfout.
4. Test apart normale RX1 (vaak 1 s) en RX2 (vaak 2 s), met de feitelijke server-/nodewaarden. Controleer de nodepayload en node-/serverstatus, niet alleen TX_ACK. Houd voldoende tijd tussen proeven voor het conservatieve subbandbudget.
5. Test join RX1/RX2 apart (vaak 5 s/6 s, afhankelijk van configuratie). Herhaal OTAA alleen als echte join-aanvaarding en eerste application-uplink meetbaar zijn. Verifieer daarna dat server-MAC-commando's/ADR de labinstellingen niet onbedoeld wijzigen.
6. Bied in een geïsoleerde proef te late/vroege, overlappende, te sterke en niet-toegestane aanvragen aan. Controleer TX_ACK-rejectie en dat de radio niet zendt. Test ook een volle wachtrij en uitgeput zendtijdbudget.
7. Onderzoek een gecontroleerde TxDone-time-out zonder de antenne los te koppelen. Controleer foutmelding en herstel van 868,1MHz/SF7-continuous-RX. Ontbrekende hardwarecontrole is geen geslaagde time-outtest op RF.
8. Stop met SIGTERM (`compose stop`) en controleer nette exit en vrijgegeven GPIO. Herstart met behoud van volume en verifieer dat eerdere airtime-reserveringen nog gelden. Zet TX weer uit wanneer de proef klaar is.

Class B/C, betrouwbare OTAA, normale kanaalhoppende dekking en publieke TTN-compatibiliteit zijn geen gegarandeerde eigenschappen van deze hardware/software.

## Vast te leggen resultaten

| Criterium | Resultaat | Bewijs |
|---|---|---|
| ARM64-image bouwt/import werkt | PASS / FAIL / NOT RUN | Buildlog, image-ID, architecture |
| RP1/SPI probe 0x12 en CS | PASS / FAIL / NOT RUN | Probe en logic analyzer |
| Ruwe bytes exact / CRC-filtering | PASS / FAIL / NOT RUN | Origineel versus volledige capture |
| RxDone-tijd, RSSI/SNR gemeten | PASS / FAIL / NOT RUN | Hardwaretrace, health, spreiding |
| Geldige server-application-uplink | PASS / FAIL / NOT RUN | Server-event en frame counter |
| MQTT-dashboardevent | PASS / FAIL / NOT RUN | Application-topic en gebeurtenis |
| RX1-downlink ontvangen | PASS / FAIL / NOT RUN | Nodebevestiging en tijdmetingen |
| RX2-downlink ontvangen | PASS / FAIL / NOT RUN | Nodebevestiging en tijdmetingen |
| OTAA inclusief joinvensters | PASS / FAIL / NOT RUN | Join-event en volgende uplink |
| Disconnect/herstart/SIGTERM | PASS / FAIL / NOT RUN | Logs, GPIO-eigenaarschap, dezelfde EUI |
