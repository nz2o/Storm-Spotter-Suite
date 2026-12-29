# Release notes

Releases use `vMAJOR.MINOR.PATCH`. Increase the major number for incompatible changes,
the minor number for new features and the patch number for fixes. During the initial
`0.x` series, check each release for compatibility changes before upgrading.

## v0.1.0 (2026-12-29)

First public release for self-hosted storm spotting teams.

- Start the application, PostgreSQL 19 with PostGIS, Redis and background services
  with the [Docker installer](README.md#start-with-docker).
- Set up a site through the administrator wizard. New members can choose privacy
  settings and optional Home and Work locations, then replay setup from Profile.
- Share weather reports on the live map, manage net check-ins and configure
  weather alerts and Slack delivery.

### Installation and upgrades

Public images target Linux x86-64. Use `latest` for releases and `dev` for testing.
Both tags move. Record both image digests before upgrading if you need to identify
a particular build.

[Back up the database, media and keys](docs/manuals/operations-guide.md#backups)
before upgrading. Keep the same Compose project name. The stack runs migrations
during startup. Never remove volumes as part of an upgrade.

The admin site is local by default. See the [install guide](docs/manuals/install-guide.md#deploying)
for remote access and HTTPS. Review the [disclaimer](docs/disclaimer.md) before use.
