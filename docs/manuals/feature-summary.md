# Feature summary

[Alerts](#alerts-and-slack-relay) · [Reports](#storm-reports) · [Map](#live-map) · [Nets](#nets) · [Accounts](#people-and-security) · [Operations](#administration-and-operations)

Use the **Guide** column for instructions. FR numbers link features to the [requirements](../requirements.md).

## Alerts and Slack relay

| Feature | Notes | Guide |
|---|---|---|
| NWS alerts for your offices | Choose your NWS offices (CWAs) and a primary; pause or remove any | [Configuration](configuration-guide.md#7-your-nws-offices) |
| NWWS-OI real-time feed | Warnings, watches and advisories with VTEC, storm reports, HWO/FTM/PNS, AHDs and SPC mesoscale discussions within seconds; api.weather.gov as the fallback | [Configuration](configuration-guide.md#8-weather-data) |
| Slack relay, bot or webhook | Bot token (recommended: edits posts in place, uploads maps) or incoming webhooks (fallback) | [Configuration](configuration-guide.md#9-slack-alerts) |
| Streams | NWS alerts, Local Storm Reports and spotter reports per CWA, optionally split into a channel per office; SPC outlooks and MDs nationally | [Admin](admin-guide.md#alerts-and-slack) |
| Alert cards | Colored card layout with key facts and buttons (open on map, who's inside, report, NWS text), or the classic layout | [Configuration](configuration-guide.md#9-slack-alerts) |
| Alert maps | Radar under the polygon (storm-relative velocity for tornado alerts, redrawn from Level II), temperatures for heat and cold | [Admin](admin-guide.md#alerts-and-slack) |
| Re-posting | Re-post active alerts, SPC products, or ended alerts from the history | [Admin](admin-guide.md#alerts-and-slack) |
| Test messages and test warnings | Samples of every message type, and drawn test warnings, marked TEST everywhere | [Admin](admin-guide.md#testing-without-weather) |
| Where each post came from | "Via NWWS-OI, 6 s after issue" on every post | [Admin](admin-guide.md#alerts-and-slack) |

## Storm reports

| Feature | Notes | Guide |
|---|---|---|
| Phone report form | Self, third party or heard-from source; location by GPS, pin, cross streets or landmark; hazard with NWS magnitudes; photos and links | [User](user-guide.md#sending-a-storm-report) |
| Works without signal | Kept on the phone and sent exactly once when the signal returns | [User](user-guide.md#sending-a-storm-report) |
| Report from a Slack alert | The *Report what you see* link ties the report to the warning | [User](user-guide.md#sending-a-storm-report) |
| Editing | The sender can correct a report for a set time (default 2 hours) | [User](user-guide.md#my-reports) |
| Photos | Shrunk on the phone; stored on disk or S3; share links for outsiders | [Configuration](configuration-guide.md#12-storm-reports-and-photos) |
| Moderation | Any member can flag a report; moderators hide it or dismiss the flag | [Moderator](moderator-guide.md) |
| Report log | Every report with dispositions, contacts, injuries; CSV and GeoJSON | [Admin](admin-guide.md#report-log) |

![Report lifecycle](diagrams/report-flow.png)

## Live map

| Feature | Notes | Guide |
|---|---|---|
| Alerts, reports, CWAs, repeaters | NWS colors; spotter reports by hazard icon; LSRs as diamonds | [User](user-guide.md#the-live-map) |
| Radar | National mosaic or a single site; reflectivity, velocity, CC, ZDR, storm-relative velocity; the nearest radar picked per person | [User](user-guide.md#layers-and-radar) |
| Playback | Replays radar, the alerts actually in effect and reports over a past window | [User](user-guide.md#playback) |
| SPC outlooks, observations, river gauges, NOAA Weather Radio coverage | Optional layers | [User](user-guide.md#layers-and-radar) |
| Base maps | Roads, satellite, topographic, and hybrids with roads; dark or light | [Configuration](configuration-guide.md#14-the-map) |
| Maidenhead grid squares | Drawn in the browser | [User](user-guide.md#layers-and-radar) |
| Placefiles | GR-style placefiles site-wide or per person; this site's own data as GR2Analyst placefiles | [Configuration](configuration-guide.md#14-the-map) |
| APRS | Optional receive-only APRS-IS monitor: stations, weather, messages | [Configuration](configuration-guide.md#14-the-map) |
| FCC ULS operators | Amateur and GMRS licensees by mailing address; callsign checks; license counts | [Configuration](configuration-guide.md#14-the-map) |
| People positions | Where people probably are; who's inside an alert | [Configuration](configuration-guide.md#14-the-map) |
| Coordination districts | Organizations' districts and coordinators on the map | [Admin](admin-guide.md#organizations-and-districts) |
| Display settings | Layers, filters and panel layout follow the person between devices | [User](user-guide.md#display-settings) |

## Nets

| Feature | Notes | Guide |
|---|---|---|
| Amateur radio, GMRS and chat nets | Net types, sponsoring organizations, repeaters, operating callsigns with trustee-managed authorizations | [Net control](net-control-guide.md) |
| Keyboard check-ins | Seven station types (Mobile, Mobile + APRS, Mobile + SpotterNetwork, Fixed, Standby, Portable, Short time), several at once | [Net control](net-control-guide.md#checking-stations-in) |
| Regulars | People who checked in to earlier nets of the same kind, one click to check in | [Net control](net-control-guide.md#regulars) |
| Report queue | Relayed to NWS, not relayed (reason), reject (reason) | [Net control](net-control-guide.md#the-report-queue) |
| Net log, checklist, key points | ICS sites on the net map | [Net control](net-control-guide.md#log-checklist-and-key-points) |
| Frequency, QSY, station ID | Station ID countdown, off-frequency tracking, GMRS channels | [Net control](net-control-guide.md#frequency-and-station-id) |
| Schedules | Recurring nets that open themselves, with Slack reminders | [Net control](net-control-guide.md#scheduled-nets) |
| After-action report | Print, plain text, CSV log | [Net control](net-control-guide.md#after-the-net) |

## People and security

| Feature | Notes | Guide |
|---|---|---|
| Sign-in | Slack, Google, Microsoft, email and password, passkeys; optional two-factor | [Configuration](configuration-guide.md#10-sign-in) |
| First sign-in | Review agreements and set up contact details, forecast area, privacy, tracking, and live map defaults | [User](user-guide.md#first-sign-in) |
| Account approval | Every account needs approval; Slack members can be approved automatically | [Admin](admin-guide.md#accounts-and-roles) |
| Roles | Administrator, moderator, standard; plus Net control, Net Manager, Public safety / EMA / NWS, Developer | [Admin](admin-guide.md#accounts-and-roles) |
| Profiles and directory | Each member chooses who sees each part of their profile | [User](user-guide.md#your-profile) |
| Location status and tracking | Offline, In service, Responding, On site, Mobile, Home, Work; history kept for the member's choice | [User](user-guide.md#your-status-and-location) |
| Distress calls | PAN-PAN or MAYDAY, on the map and in Slack | [User](user-guide.md#distress-calls) |
| Suspensions and bans | Moderators up to 48 hours; administrators any length | [Moderator](moderator-guide.md#suspending-an-account) |
| Site privacy policy | Read the policy in a popup. Administrators can preview, publish, and restore Markdown. | [Admin](admin-guide.md#edit-the-privacy-policy) |
| Privacy | Data download, deactivation, privacy contact, COPPA removal | [Admin](admin-guide.md#removing-and-reactivating-accounts) |
| Read-only API | Keys per person, scoped to reports or nets, rate-limited | [Configuration](configuration-guide.md#11-distress-calls-and-the-api) |

![Roles](diagrams/roles.png)

## Administration and operations

| Feature | Notes | Guide |
|---|---|---|
| First-time setup wizard | A one-time code, the essential settings, then a guided tour of Config | [Install](install-guide.md#first-time-setup) |
| Settings in the database | Every setting on a web page; the env file only for what's needed before the database is up | [Configuration](configuration-guide.md#settings-and-the-env-file) |
| Status and errors | Feeds, upstream API health, rate limits, an errors and warnings list with secrets masked | [Operations](operations-guide.md#monitoring) |
| Generated keys and passwords | Secret key, encryption key, database and Redis passwords made by the stack | [Operations](operations-guide.md#keys-and-passwords) |
| Separate database logins | The app runs as `sss_app`, not a superuser; a DBA login from the wizard | [Operations](operations-guide.md#database-logins) |
| Automatic upgrades | Application migrations run at startup | [Operations](operations-guide.md#upgrades) |
| Statistics | Nets, user activity, alert relay, moderation, spotter training, licenses | [Admin](admin-guide.md#statistics) |
