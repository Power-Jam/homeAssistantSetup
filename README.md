# Home Assistant Setup

- [LoRa gateway software and installation guide](LoraGatewaySoftware/README.md)
- [LoRa gateway as a Home Assistant app (single-channel, RFM9x on Pi 5)](LoraGatewayHomeAssistantApp/README.md)

## Local Configuration

Create a local copy of the safe example configuration file for the LoRa gateway:

```powershell
if (-not (Test-Path LoraGatewaySoftware/.env)) {
    Copy-Item LoraGatewaySoftware/.env.example LoraGatewaySoftware/.env
}
```

This preserves any existing `.env` file. Enter server addresses, gateway IDs,
and other custom settings exclusively in the local `.env` file. The existing
`.env` file remains stored locally and is not tracked by Git.

The `.gitignore` also excludes other local environment files, keys, credentials,
Home Assistant secrets, runtime data, Docker cache, builds, and archives.
Only `.env.example` and environment example files ending in `.example` are
allowed. Never include actual secrets in these files either.

For Home Assistant configuration, secrets should be stored in a local
`secrets.yaml` file, using `!secret` references in the shared YAML files.

The original Git metadata of the copied LoRa directory is preserved locally
in `LoraGatewaySoftware/.git-backup/`. This ignored backup retains the
previous Git history, while the source files are now managed by the Git
repository in this root directory.

The `.dockerignore` also excludes this backup and local configuration
files from the Docker build context.

## Before Committing

From the root directory, check which files Git would add:

```sh
git add --dry-run .
git status --short --untracked-files=all
```

Do not use `git add -f` for local configuration files. Ignore rules do not
protect files that are already tracked. When making future changes, also
review the staged diff before committing.
