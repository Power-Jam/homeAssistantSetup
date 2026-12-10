# Labserver, The Things Stack en dashboard

## Eigen ChirpStack-lab

De gateway is een packet forwarder. De netwerkserver registreert nodes, controleert MIC/frame counters en verwerkt OTAA of ABP. Bewaar de nodekeys op de node/server, niet in dit project.

1. Gebruik voor een afzonderlijke labserver de officiële [ChirpStack Docker-quickstart](https://www.chirpstack.io/docs/getting-started/docker.html) en [voorbeeldrepository](https://github.com/chirpstack/chirpstack-docker). Die bevat een EU868-configuratie, MQTT-broker en Gateway Bridge met Semtech UDP op poort 1700. Volg de actuele configuratie in die repository en verander de initiële beheerdersgegevens.
2. Beperk de server tot het vertrouwde labnetwerk of een VPN. Alleen de **server** moet UDP 1700 vanaf de Pi kunnen ontvangen. Deze gatewaycontainer publiceert geen poorten en gebruikt geen host networking.
3. Maak in ChirpStack een gateway met dezelfde 16-hex-Gateway-EUI als `.env`. Controleer de actieve EU868-regio en de EU868-topicprefix tussen Gateway Bridge en ChirpStack. De forwarder spreekt [Semtech UDP v2](https://www.chirpstack.io/docs/chirpstack-gateway-bridge/backends/semtech-udp.html), geen MQTT naar de Gateway Bridge.
4. Zet in `.env` `SERVER_HOST` op het bereikbare LAN-/VPN-adres van de Gateway Bridge, beide UDP-poorten op de serverpoorten en `FORWARDING_ENABLED=true`. Bij een server op dezelfde Pi is `127.0.0.1` vanuit een gewone container niet het hostadres; gebruik een echt bereikbaar adres of een expliciet gedeeld Docker-netwerk met servicenaam.
5. Registreer een eigen gecontroleerde end device en een passend EU868-deviceprofiel. Begin met ontvangst van een reeds geactiveerde labnode of een gecontroleerde ABP-test met correcte frame counters. OTAA vereist een werkende downlink en wordt pas in de latere testfase beoordeeld.
6. Stel de testnode expliciet vast in op **868,1 MHz / SF7 / BW125 / CR4/5 / syncword 0x34**, normale uplink-IQ en uplink-CRC. Zet ADR en kanaalhoppen voor deze geïsoleerde proef uit indien de nodefirmware dat ondersteunt. De server kan anders MAC-commando's versturen die deze instelling veranderen; configureer ook de server voor de gecontroleerde proef.
7. Houd server en node consistent voor RX1 delay/offset, RX2 frequentie/data rate en joinvensters. EU868 LoRaWAN-default RX2 is 869,525 MHz/SF12BW125, maar een serverplan kan dat aanpassen. De gateway volgt de expliciete `txpk` binnen zijn allowlist.
8. Hermaak de gatewaycontainer en controleer eerst PUSH/PULL-ACKs. Zend vervolgens een echte labuplink en verifieer achtereenvolgens radio-ontvangst, Gateway Bridge/gateway-event, node-event in de server, application-uplink en het MQTT-event. Bewaar de bijbehorende tijden/frame counters als bewijs.

Het vastzetten van een node op één kanaal is een labmaatregel. De hardware ontvangt geen volledige normale EU868-kanaalset en biedt geen bruikbare algemene dekking voor hoppende nodes.

## Toegestane The Things Stack / TTN-proef

[The Things Stack ondersteunt Semtech UDP](https://www.thethingsindustries.com/docs/hardware/gateways/concepts/udp/), maar dat maakt deze single-channelradio geen conforme gateway. [TTN beschrijft de beperkingen van single-channelapparaten](https://www.thethingsnetwork.org/docs/gateways/start/single-channel/); dat is bovendien een als verouderd gemarkeerde V2-pagina. Gebruik de huidige TTS-documentatie voor instellingen en ga niet uit van toelating/werking op het publieke netwerk. Voer deze proef alleen uit op een daarvoor toegestane instantie.

- Registreer Gateway-ID en dezelfde Gateway-EUI in de Console; kies het passende EU863–870-frequentieplan.
- Neem het **Gateway Server-adres van die specifieke instantie/cluster** over in `SERVER_HOST`. Gebruik het adres volgens [TTS gateway troubleshooting](https://www.thethingsindustries.com/docs/hardware/gateways/troubleshooting/), zonder URL-prefix. Er is bewust geen vast `eu1...`- of oud V2-routeradres in de code ingebouwd.
- Semtech UDP is niet geauthenticeerd. Een TTS-instelling die een geauthenticeerde gatewayverbinding vereist, kan deze transportmethode blokkeren; controleer dit bij de beheerder van de testinstantie.
- Stel voor TTS zo nodig `PULL_INTERVAL_S=5` in; TTS beschrijft een korte keepalive-/disconnectdetectie. Controleer Live Data en beide ACK-richtingen.
- Controleer de **werkelijke RX2-data rate** in serverplan en node. Het [TTN EU868-plan](https://www.thethingsnetwork.org/docs/lorawan/frequency-plans/) gebruikt 869,525 MHz/SF9BW125, terwijl de LoRaWAN-regiodefault SF12 is. Een SF12-aanname mag daarom niet zomaar worden overgenomen voor TTN.
- Een groene verbinding of PULL_ACK bewijst alleen de UDP-route. De afzonderlijke application-uplink en node-ontvangst van downlinks bepalen het werkelijke resultaat.

## Dashboard via MQTT/API

Een dashboard leest **application-events van de netwerkserver**. Het leest niet rechtstreeks de SX1276-FIFO en decrypt geen LoRaWAN in de gateway. Maak de dashboardclient op een afzonderlijke host/app en configureer daar TLS en een account met passende rechten. Sla MQTT/API-sleutels op in de configuratie van die client, buiten deze repository en buiten shell-history.

| Server | Uplink-topic | Downlinkwachtrij |
|---|---|---|
| ChirpStack | `application/APPLICATION_ID/device/DEV_EUI/event/up` | `application/APPLICATION_ID/device/DEV_EUI/command/down` |
| TTS met tenant | `v3/APPLICATION_ID@TENANT_ID/devices/DEVICE_ID/up` | `v3/APPLICATION_ID@TENANT_ID/devices/DEVICE_ID/down/push` |
| TTS Open Source | `v3/APPLICATION_ID/devices/DEVICE_ID/up` | `v3/APPLICATION_ID/devices/DEVICE_ID/down/push` |

ChirpStack-publicatie voor een gecontroleerde node, met de eigen DevEUI:

```json
{"devEui":"EIGEN_16_HEX_EUI","confirmed":false,"fPort":10,"data":"AQI="}
```

TTS-publicatie voor dezelfde applicatiefunctie:

```json
{"downlinks":[{"f_port":10,"frm_payload":"AQI=","priority":"NORMAL"}]}
```

Dit zijn applicatiepayloads die de server in een LoRaWAN-frame verpakt en versleutelt; het zijn geen `txpk`-berichten voor directe verzending naar de radio. Een Class A-node opent ontvangstmogelijkheden na zijn uplink. Een dashboardactie belandt eerst in de serverwachtrij en is geen belofte van onmiddellijke aflevering. Test zowel een node-event/MQTT-uplink als de daadwerkelijke node-ontvangst van een gequeueueerde downlink.

Bronnen: [ChirpStack MQTT](https://www.chirpstack.io/docs/chirpstack/integrations/mqtt.html), [TTS MQTT](https://www.thethingsindustries.com/docs/integrations/other-integrations/mqtt/).
