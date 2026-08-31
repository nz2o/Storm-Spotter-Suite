# Privacy Policy

This document is not part of the [Apache License 2.0](../LICENSE) and is not legal advice — see the [disclaimer](disclaimer.md) for the project's general no-warranty terms, which apply here too. It describes how Storm Spotter Suite is *designed* to collect, use, and share data.

**A note on self-hosting:** this software is open source and self-hostable (see [Installation](installation.md)). Whoever actually operates a given deployment — a club, a net, an NWS office, an individual — is the real data controller for that deployment, and may adopt, extend, or override this policy for their instance. This document describes the software's intended default behavior, modeled after the principles of the 2012 U.S. **Consumer Privacy Bill of Rights** — not a specific statutory framework. It does not claim formal compliance with GDPR, CCPA, or any other specific privacy law; a deployment operator with obligations under those laws is responsible for meeting them.

## The one thing to know before anything else

**Your phone number is always visible to the government-user role (FR-97), regardless of your public/private profile settings.** This is a deliberate design decision — real-time coordination with NWS during severe weather is the point of this app — but it means the phone number field is *not* subject to the individual-control principle below the way other fields are. Everything else on your profile, you control (FR-96).

## Individual Control

- You choose, per field, which parts of your profile are public and which stay private (FR-96) — with the phone-number exception above.
- Your custom private map overlays (e.g. addresses of loved ones, FR-90/91) are visible only to you. They are never included in reports, exports, or any other user's view.
- You can edit your own submitted storm reports until the net event they belong to concludes (FR-66); after that they're read-only for everyone.
- **There is no self-service deletion**, for either a storm report or an account, by design. You can't delete your own submitted report — only an administrator can (FR-118); moderators can flag or hide one (FR-68/107), not delete it. You can't delete your own account either — you can deactivate it (FR-119), which purges sensitive/private fields (phone, email, emergency contact — see the User Profile Data table's "On Deactivation" column) but retains public-facing attribution (name, callsign) so your past reports and net logs keep their record intact. **Data export** (downloading a copy of your own data) is a separate, still-unaddressed question — see Open Questions in [requirements.md](requirements.md).

## Transparency

- This app's behavior is defined in public documentation ([requirements.md](requirements.md), this file, [trademarks.md](trademarks.md), [disclaimer.md](disclaimer.md)) alongside the open source code itself — nothing about data handling is hidden in fine print.
- **Government-role users (FR-80) get read access to verified/dispositioned storm reports and exports across all districts/CWAs** (FR-81), not just their own net or organization — broader than a standard user's own scope. This is by design, to make the app useful to NWS, not an accident.
- **FCC ULS data about non-users:** the weekly ULS import (FR-24/25) geocodes and maps home locations for *all* licensed amateur radio operators in scope, not just people who've signed up for this app. That location data is already a public FCC record — but plotting it on a shared map is a real change in how easily accessible it is, and that's worth stating plainly rather than hiding behind "it was already public."
- See "Third-Party Services" below for exactly who else sees data that passes through this app.

## Respect for Context

- Data is collected to run storm-spotting and net-control operations — not sold, not used for advertising, and not fed to ad-tech trackers.
- Location data (FR-85/86/87) is used to show distance to map items, in the context you gave it for — not for background tracking. See the open question in [requirements.md](requirements.md) on whether it persists server-side.
- Login/activity data (FR-63/64) is used for rosters, audit trails, and account security — not behavioral profiling.

## Security

- Every account requires an individual login — no shared credentials (FR-19); authentication supports Google OAuth and database accounts (FR-20/21); access is role-based (FR-23/80).
- Login and logout events are recorded in their own audit table (FR-63), and key records carry created-by/modified-by tracking (FR-65).
- Database design (schema, indexing, partitioning) is held to DBA standards, not left to defaults (see [requirements.md](requirements.md), Non-Functional Requirements).
- None of the above is a guarantee against breach. Security is best-effort, same as everything else in this project — see the [disclaimer](disclaimer.md)'s no-warranty terms, which govern here too.

## Access and Accuracy

- You can view and edit your own profile information.
- You can edit your own storm reports up until the owning net event concludes (FR-66).
- There's no formal correction/appeals process defined yet beyond that — flagged as an open item.

## Focused Collection

- The [User Profile Data](requirements.md#user-profile-data) table in the requirements doc marks each field **Required**, **Requested**, or **Suggested** specifically so collection stays deliberate — "Suggested" fields exist for the project owner to confirm or cut, not as defaults to just build.
- Historical data (alerts, reports, net logs) is retained for a tunable period, at least one year by default, not indefinitely — see the Data Retention non-functional requirement. A deployment operator can tune this shorter or longer for their own needs.

## Accountability

- This is a single-maintainer, best-effort open source project — see the [disclaimer](disclaimer.md) for what "no guaranteed support" means for bug reports and features.
- Privacy-specific requests (e.g. "what do you have on me," a correction, a deletion request) are a different thing from general technical support. **[Contact method for privacy requests — to be filled in by the deployment operator.]** Until that's defined, treat this as a gap, not a promise.
- If a specific deployment's operator (a club, an office, etc.) is not the project's original author, privacy requests for that deployment should go to *them*, not the upstream project — they are the ones actually holding the data.

## Third-Party Services

Data passing through this app may reach the following outside services, each governed by its own privacy policy/terms — this project doesn't control their retention or use of data once it's there:

| Service | What it sees | Why |
|---|---|---|
| Google (OAuth) | Whatever your Google account shares during sign-in (per FR-20) | Authentication |
| Slack | Alerts, LSRs, and storm report links relayed by this app (FR-1, FR-32–37) | Team alerting/coordination |
| A free geocoding service (candidate: US Census Bureau geocoder, FR-25) | Addresses from the FCC ULS bulk import | Turning ULS addresses into map coordinates |
| `api.weather.gov` (NOAA/NWS) | Nothing of yours — this app only *reads* public alert/product data from it | Alerts, LSRs, forecasts |
| Map tile providers (e.g. OpenStreetMap, FR-93) | Approximate map viewport, per normal tile-server behavior | Base map rendering |
| Optional data feeds (CWOP, Blitzortung, radar sources — FR-57–61) | Nothing of yours — read-only public data pulled in | Enrich map layers |

## Children's use

Amateur radio licensing has no minimum age, and minors do participate in spotter/net programs. However, **this app is not intended for use by anyone under 13 years old**, and registration requires attesting to being 13 or older (FR-101).

This is a deliberate choice, not an oversight: rather than build COPPA-compliant data handling (parental consent flows, restricted data collection for children, etc.), this project closes the service to the population COPPA protects. Three reasons: storm spotting and net control can put an operator in or near severe weather, which isn't an activity this project wants to imply is appropriate for a young child; spotting also regularly means encountering real destruction and gravely injured people — exposure that can cause lasting psychological harm, and is a serious reason this activity is traditionally an adult one, independent of the physical risk; and COPPA compliance machinery is significant scope for a single-maintainer project to build and keep correct. If an account is found to belong to someone under 13, it's subject to removal (FR-102).

This doesn't exclude teenagers — COPPA's threshold is 13, and minors 13–17 may use the app under whatever the deployment operator's own judgment/policy allows. It also doesn't make any part of this app appropriate or safe for a child to use unsupervised — see the [disclaimer](disclaimer.md)'s "not a life-safety tool" terms, which apply to every user regardless of age.

## Agreement tracking

New users are shown this Privacy Policy, the [Disclaimer](disclaimer.md), the [Trademarks](trademarks.md) policy, and the [Code of Conduct](code-of-conduct.md), and must affirmatively agree before they can use the app (FR-103). That agreement — which document(s), and the exact date/time — is logged against their account (FR-104), the same way login events get their own record (FR-63) rather than a single overwritable field.

## Changes to this policy

This Privacy Policy, the Disclaimer, the Trademarks policy, and the Code of Conduct **may change at any time, with or without notice.** Only new users are required to agree to the current versions before using the app (FR-103/104) — an existing user is not required to re-agree, or even be notified, when these documents are updated. Continued use of the app after a change constitutes acceptance of the updated terms for existing users, the same way it does for any other software's terms of use.

As features land that touch data collection or sharing (a data export feature, for instance), this document should be updated alongside [requirements.md](requirements.md) — not treated as a one-time artifact.
