# Storm Spotter Suite manuals

| Document | For | What it covers |
|---|---|---|
| [Executive summary](executive-summary.md) | Leaders, sponsors, partner agencies | What the suite is, who it serves, why it matters, what it costs to run |
| [Feature summary](feature-summary.md) | Everyone | Every feature in one place, with links to the guide that explains it |
| [Install guide](install-guide.md) | Whoever deploys the server | Requirements, deploying the stack, the first-time setup wizard, updating |
| [Configuration guide](configuration-guide.md) | Administrators setting the site up | Every Config page, in the order the setup wizard follows |
| [Admin guide](admin-guide.md) | Administrators | Day-to-day work: accounts, roles, alerts and Slack, data admin, statistics |
| [Moderator guide](moderator-guide.md) | Moderators | Reviewing flags, hiding reports and photos, suspending accounts |
| [Net control guide](net-control-guide.md) | Net control stations (NCS), Net Managers | Starting and running a net, Regulars, reports, after-action reports |
| [Disclaimer, Safety & Support](../disclaimer.md) | All users | Safety, warranty, liability, photo and media release, and support |
| [User guide](user-guide.md) | Spotters and members | Signing in, the live map, sending reports, places, profile, distress calls |
| [Operations guide](operations-guide.md) | DBAs and technical staff | Services, database logins, keys, backups, upgrades, monitoring, troubleshooting |

## Technical references

- [Public data model and ER diagrams](../data-model.md)
- [Offline operations roadmap](../offline.md)
- [Installation and site settings](../installation.md)
- [Accounts, privacy, and roles](../accounts.md)
- [Spotter reports and places](../reports.md)
- [Live map and radar](../map.md)
- [APRS, FCC data, geocoding, and people positions](../location-data.md)
- [Net settings and statistics](../nets.md)
- [NWS alerts and Slack relay](../alerts.md)
- [Read-only API](../api.md)
- [Keys, database logins, and PostgreSQL tuning](../infrastructure.md)
- [Requirements and implementation status](../requirements.md)

## Screenshots and diagrams

- **Screenshots** (`images/`) are real pages of the application. They were taken on a test
  stack seeded with made-up people, callsigns, alerts and reports (Central Alabama, the
  Birmingham and Huntsville offices). None of it is real data.
- **Mermaid diagrams** show decisions and procedures directly in the Markdown. See the [diagram index](diagrams/README.md).
- **Draw.io diagrams** (`diagrams/`) are draw.io files. Each `.png` beside a `.drawio` file was
  exported with the diagram embedded, so you can open either one in draw.io
  (app.diagrams.net or the desktop app), edit it and export it again. See
  [diagrams/README.md](diagrams/README.md).
