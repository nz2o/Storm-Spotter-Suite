# Documentation

Index of project documentation for Storm Spotter Suite.

| Document | Purpose |
|---|---|
| [Requirements](requirements.md) | What we are building toward — goals, scope, and functional/non-functional requirements |
| [Manuals](manuals/README.md) | Executive and feature summaries, and the install, configuration, admin, moderator, net control, user and operations guides |
| [Installation](installation.md) | How to set up the project locally and (optionally) via CI/CD |
| [Manual deploy](local deployment guide) | Running the latest dev image on another server, step by step |
| [Terminology](terminology.md) | Names used in the app, Slack and docs; FEMA ICS plain-language rules (FR-48) |
| [MVP1 schema review](schema/mvp1-schema-review.md) | Database design for MVP1, decisions pending DBA sign-off, with the exact [DDL](schema/mvp1-ddl.sql) |
| [Trademarks](trademarks.md) | Project naming/logo policy, SKYWARN®/NWS non-affiliation notice, third-party marks |
| [Disclaimer](disclaimer.md) | No-warranty, no-life-safety-use, and no-support terms |
| [Privacy Policy](privacy-policy.md) | What data is collected, who it's shared with, and user data rights |
| [Code of Conduct](code-of-conduct.md) | Content and behavior rules — photo restrictions, legal content, enforcement |
| [Root README](../README.md) | What the app is and how to use it |
| [License](../LICENSE) | Apache License 2.0 (full text) |

## Structure

```
docs/
├── README.md          # this index
├── requirements.md     # requirements document
├── installation.md     # installation & setup procedures
├── local deployment guide    # step-by-step deploy on another server
├── manuals/            # guides by audience, with screenshots (images/) and draw.io diagrams (diagrams/)
├── terminology.md      # naming and ICS plain-language rules
├── schema/
│   ├── mvp1-schema-review.md  # MVP1 database design for DBA review
│   └── mvp1-ddl.sql           # generated DDL (pg_dump of migrated schema)
├── trademarks.md        # trademark policy & SKYWARN/NWS non-affiliation
├── disclaimer.md        # warranty, safety, and support disclaimers
├── privacy-policy.md    # data collection, sharing, and user rights
└── code-of-conduct.md   # content and behavior rules
```
