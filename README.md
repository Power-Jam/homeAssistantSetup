# Home Assistant setup

- [LoRa-gatewaysoftware en installatiehandleiding](LoraGatewaySoftware/README.md)
- [LoRa-gateway als Home Assistant-app (single-channel, RFM9x op Pi 5)](LoraGatewayHomeAssistantApp/README.md)

## Lokale configuratie

Maak voor de LoRa-gateway een lokale kopie van het veilige voorbeeldbestand:

```powershell
if (-not (Test-Path LoraGatewaySoftware/.env)) {
    Copy-Item LoraGatewaySoftware/.env.example LoraGatewaySoftware/.env
}
```

Dit bewaart een bestaande `.env`. Vul serveradressen, gateway-ID's en andere eigen
instellingen uitsluitend in de lokale `.env` in. De bestaande `.env` blijft
lokaal bewaard en wordt niet door Git meegenomen.

De `.gitignore` sluit ook andere lokale env-bestanden, sleutels, credentials,
Home Assistant-secrets en runtimegegevens, Docker-cache, builds en archieven uit.
Alleen `.env.example` en env-voorbeelden die op `.example` eindigen zijn toegestaan;
zet ook daarin nooit echte geheimen. Voor Home Assistant-configuratie horen
geheimen in een lokaal `secrets.yaml`, met `!secret`-verwijzingen in de gedeelde YAML.

De oorspronkelijke Git-administratie van de gekopieerde LoRa-map is lokaal
bewaard in `LoraGatewaySoftware/.git-backup/`. Deze genegeerde back-up bewaart de
oude geschiedenis; de bronbestanden vallen nu onder de Git-repo in deze hoofdmap.
De `.dockerignore` houdt deze back-up en lokale configuratie ook buiten de
Docker-buildcontext.

## Voor een commit

Controleer vanuit deze hoofdmap welke bestanden Git zou toevoegen:

```sh
git add --dry-run .
git status --short --untracked-files=all
```

Gebruik geen `git add -f` voor lokale configuratie. Ignore-regels beschermen geen
bestanden die al gevolgd worden: controleer bij latere wijzigingen ook de staged
diff voordat je commit.
