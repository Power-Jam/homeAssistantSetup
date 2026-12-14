# Changelog

## 1.2.0
- **Legal limits built in.** Transmit power capped at `tx_power_max` (new option, default 10 dBm).
  Every downlink is checked against the 1% duty cycle of its sub-band over a rolling hour (the gateway
  uses at most 90% of it) and refused with `DUTY_CYCLE_OVERFLOW` if it would go over; downlinks on a
  frequency outside the allowed sub-bands are refused with `TX_FREQ`. The transmit time of the last hour
  survives a restart (`/data/airtime.json`).
- The log shows, for every downlink, the power asked for, the power used and the transmit time this hour.
- Dashboard: new **Legal limits** tile (transmit time this hour against the legal 36 s, transmit power),
  warnings when a reply was refused or ChirpStack asked for more power than allowed, and power + airtime
  for every reply in the event list.

## 1.1.5
- Dashboard: shows **Joined** as soon as the join accept is sent and the device doesn't ask to join again,
  instead of waiting for its first data message. Green "joined" zone in the signal graph.

## 1.1.4
- Dashboard: connection status (connected / joined / not connected), coloured "connected" and "joining"
  periods in the signal graph, join requests drawn as diamonds, a marker at every join accept
  ("joined" or "lost").

## 1.1.3
- Everything on the dashboard and in the packet table says ChirpStack instead of The Things Network.
- Uplinks are logged as "forwarded to ChirpStack".

## 1.1.2 and earlier
- Single-channel LoRaWAN gateway as a Home Assistant app (moved over from the Docker Compose setup):
  CAD scanning, DIO0 interrupt, downlinks with exact timing, device filter with DevAddr learning, live
  dashboard and raw packet table in the Home Assistant sidebar.
- DevAddr learning accepts ChirpStack's default NetID (DevAddr starts with 00/01) and TTN's (26/27).
