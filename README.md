# Storm Spotter Suite
## What is Storm Spotter Suite?
Storm Spotter Suite helps amateur radio teams work with weather and radio-oriented information sharing and coordination.

Spotters can share reports and locations on a live map, net control stations can track check-ins, and teams can receive National Weather Service alerts in Slack.

## Important Information
> ⚠️ **Not a life-safety tool.** This app does not replace official NOAA/NWS warnings, EAS/WEA alerts, or your local emergency management guidance. This app CAN fail, as can the data streams. Operator safety is the operator's responsibility. You are solely responsible for your own safety. Use your brain. This machine has none.

> ⚠️ **The developer is not responsible for damage or injury for your use of this tool.** By using this code, you agree that you will not sue me if you getharmed in any way, to include: kilt 👗, disassembled 🦾, diskaboomerated ⚡, knocked on your coconut 🧊, go to the land of Oz 🌪️, break a nail 💅, get your feelings hurt or become prone to fits of rage 😡, or experience any other injury 🤕, boo-boo 🩹, damage 🩼 or mental illness 🤪, resulting from the use of this code. See the [disclaimer](docs/disclaimer.md).

## Why was this built, instead of using someone else's existing solution?
See: [The Boring History/Old Men Arguing](docs/history.md)

## Start with Docker

Running Proxmox VE? You can [prepare a Docker container](docs/manuals/install-guide.md#proxmox-ve) first.

On a Linux x86-64 host with Docker Engine, Docker Compose, curl and Bash, choose
one command. Run it where you can create a new `storm-spotter-suite` folder.

**Latest release (recommended)**

```bash
curl -fsSL https://raw.githubusercontent.com/nz2o/Storm-Spotter-Suite/main/install.sh | bash -s -- latest
```

**Development build from the main branch**

```bash
curl -fsSL https://raw.githubusercontent.com/nz2o/Storm-Spotter-Suite/main/install.sh | bash -s -- dev
```

Both commands include **APRS** by default. Allow **8 GB of RAM minimum** for the
whole stack with APRS enabled. **12 GB or more is recommended.**
Append `--no-aprs` to skip it or
`--tiger` to add the local TIGER geocoder. You can [combine these options](docs/manuals/install-guide.md#aprs-and-tiger).

To [limit PostgreSQL to half the host’s RAM](docs/manuals/install-guide.md#postgresql-memory),
append `--postgres-half-ram` to either command.

The [installer](install.sh) detects the Docker host’s private IPv4 address and
prints the setup URL. Open that URL from a browser on the same trusted LAN.
Both sites use plain HTTP. Restrict ports 8000 and 8001 to trusted devices.

For localhost only, append `--local-only` after `latest` or `dev`. The installer
also falls back to localhost if detection fails. For a previous localhost install,
follow [direct LAN access](docs/manuals/install-guide.md#direct-lan-access) to change
the bindings without reinstalling.

Use the command printed by the installer to retrieve the one-time code on the host.

See the [install guide](docs/manuals/install-guide.md#deploying) for remote access,
manual installation and release images. Read the [release notes](CHANGELOG.md)
before updating an existing site.

## Start here

| I want to… | Where to start |
|---|---|
| See what the suite does | [Executive summary](docs/manuals/executive-summary.md) or [feature summary](docs/manuals/feature-summary.md) |
| Sign in, use the map, or send a spotter report | [User guide](docs/manuals/user-guide.md) |
| Run a net and prepare an after-action report | [Net control guide](docs/manuals/net-control-guide.md) |
| Review flags or handle anonymous reports | [Moderator guide](docs/manuals/moderator-guide.md) |
| Deploy the server and complete first-time setup | [Install guide](docs/manuals/install-guide.md) |
| Configure the site or set up Slack alerts | [Configuration guide](docs/manuals/configuration-guide.md) |
| Manage accounts and roles | [Admin guide](docs/manuals/admin-guide.md) |
| Back up, upgrade, or troubleshoot the stack | [Operations guide](docs/manuals/operations-guide.md) |

The [manuals index](docs/manuals/README.md) describes each guide’s audience and explains the sample data and editable diagrams.

## Technical reference

- [Installation and settings](docs/installation.md) covers Docker Compose, first-time setup, site settings, and health checks.
- [Technical references](docs/manuals/README.md#technical-references) cover individual features, infrastructure, and deployment pipelines.
- [Requirements](docs/requirements.md) tracks planned and implemented features.
- [Terminology](docs/terminology.md) explains the language used in the app, Slack, and the manuals.
- [Public data model](docs/data-model.md) explains how the tables connect with six ER diagrams and a searchable key catalog.
- [Offline operations](docs/offline.md) covers planned Raspberry Pi field operations with preloaded maps, local sign-in and brief connections to sync with a central server.
- [Database schema review](docs/schema/mvp1-schema-review.md) explains the design decisions behind the [SQL schema](docs/schema/mvp1-ddl.sql).

## Community and policies

- [Contributing](CONTRIBUTING.md) explains how to report bugs, test changes, and open a GitHub pull request.
- [Code of conduct](docs/code-of-conduct.md) explains the rules for people using the app, including what they can post in reports and photos.
- [Privacy policy](docs/privacy-policy.md) explains what data the suite collects, who can see it, and your rights.
- [Trademarks](docs/trademarks.md) covers project branding and independence from SKYWARN® and the NWS.
- [Disclaimer](docs/disclaimer.md) covers safety, warranty, and support.

## Support

There is no guaranteed support for this project — see [docs/disclaimer.md](docs/disclaimer.md). It's maintained by one person, for free. If your organization needs guaranteed support or uptime, fork it and build your own team around it, as permitted by the license below.

## License

Licensed under the [Apache License 2.0](LICENSE). This is a permissive open source license: anyone — individuals or organizations — may use, modify, and redistribute this software, including commercially, with no obligation to share changes back.

The license does **not** grant rights to the "Storm Spotter Suite" name, any logo, or the SKYWARN® mark — see [docs/trademarks.md](docs/trademarks.md) for the full policy, including a SKYWARN®/NWS non-affiliation notice. See [docs/disclaimer.md](docs/disclaimer.md) for warranty, safety, and support terms.

