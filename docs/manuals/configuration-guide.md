# Configuration guide

For administrators setting the site up. It follows the setup wizard's order: the essential
settings first, then the rest of Config, one area at a time. Every section here is also a
section of a Config page on the admin site, and the wizard shows the same sections inside
its steps. Each setting's fine print is in [installation.md](../installation.md).

![Setup wizard steps](diagrams/setup-flow.png)

## Finding your way around Config

The admin site's top bar groups the Config pages:

| Menu | Pages |
|---|---|
| **Status** | Overview (feeds, outside APIs, rate limits, active alerts, SPC products, recent Slack posts), Errors & warnings |
| **Alerts** | Slack Streams, CWAs, Polling |
| **People** | Accounts, Sign-in, Distress calls, API |
| **Reports** | Reports, Report icons, Photos |
| **Nets** | Net settings and roles |
| **Map** | Map, GR Placefile Streams, APRS, FCC ULS Data, People positions, Place lists |
| **App Config** | Site settings and Setup wizard (superusers), Data admin, Organizations |

A link to a section (`/config/map/#playback`, say) opens that section, even when it's
folded away.

## Settings and the env file

- **Config → Site settings** (App Config menu, superusers only) holds the site's
  addresses, security options, email and data-source URLs. Values are stored in the
  database and apply within a few seconds in every service, with no restart.
- **The env file** holds only what's needed before the database can be reached: ports,
  binds, process counts, Postgres upgrade switches, and the database logins and keys if you
  don't use generated ones.
- **Which value counts:** for a setting in both, the one changed last. Each setting on the
  page says where its value comes from.
- **Secrets** (the SMTP password, Slack tokens, client secrets) are stored encrypted and
  never shown again. Leave the field blank to keep the stored one.

![Site settings](images/config-site-settings.png)

## 1–5. The essentials

The wizard's first five steps (site addresses, first administrator, database
administrator, email, NWS contact) are covered in the
[Install guide](install-guide.md#first-time-setup). Change them later by rerunning the
wizard or in Site settings.

## 6. People and accounts

**Config → Accounts.**

- **Privacy requests:** the person or role, and the email address, that handles privacy
  requests. Shown on the privacy policy, everyone's profile and data downloads.
- **Profile photos:** whether photos from people's sign-in provider (Slack, Google,
  Microsoft) are used, and fetching them for everyone now.
- **Tell administrators in Slack:** a channel that gets a short notice when someone joins
  or asks for an account (name and a link, never their phone or email).
- **Public safety role by email domain:** people with a verified address in these domains
  get the Public safety / EMA / NWS role. The default is `.gov`. Choose whether it only
  gives the role (the account still waits for approval), also approves the account, or is
  off.

![Config → Accounts](images/config-accounts.png)

The same step in the setup wizard:

![Setup wizard: People and accounts](images/setup-people.png)

## 7. Your NWS offices

**Config → CWAs.**

- **CWA selection:** add each office by its three-letter code. The app checks it against
  api.weather.gov and loads its counties and zones. Turn on the offices to poll and relay,
  and make one primary. **Pause** stops one for now. **Remove** deletes an unused office,
  or takes a used one off the list with its history kept.
- **Alerts on the live map:** how far the map's alerts reach: your offices only (default),
  everything in your offices' states, or nationwide. Alerts outside your offices are only
  drawn, never posted.

![Config → CWAs](images/config-cwas.png)

## 8. Weather data

**Config → Polling.**

- **Polling:** how often each feed is checked (alerts 30 s, storm reports and MDs 120 s,
  outlooks 120 s, HWO/FTM/PNS 900 s by default), within per-feed minimums. **Fetch now**
  runs a feed at once.
- **SPC outlooks and Mesoscale Discussions:** a preferred source and a fallback. The
  default is the Iowa Environmental Mesonet, then SPC. SPC's CDN blocks servers that ask
  too often, so SPC is asked only around its scheduled issuances.
- **NWWS-OI:** tick *Use NWWS-OI* and enter the account's username and password (apply at
  weather.gov/nwws). Warnings, watches and advisories with a VTEC code, storm reports, HWO,
  FTM, PNS, AHDs and SPC MDs then arrive within seconds. The API keeps polling as the
  fallback. The page shows whether the listener is connected and how much sooner each
  warning came.
- **Site-wide placefiles:** GR-style placefiles from other sites (Spotter Network, a
  GRLevelX server) on everyone's map. A live URL is fetched only while someone has it on.

![Config → Polling](images/config-polling.png)

![NWWS-OI settings](images/config-nwws.png)

![Site-wide placefiles](images/config-placefiles.png)

The same step in the setup wizard:

![Setup wizard: Weather data](images/setup-data.png)

## 9. Slack alerts

**Config → Slack Streams.**

1. **Delivery configuration:** choose **Bot token** (recommended: posts are edited in place
   as alerts change, maps are uploaded) or **Incoming webhooks** (fallback: updates are new
   posts, and maps need `PUBLIC_BASE_URL` to be reachable from the internet). Download the
   app manifest, create the app at api.slack.com/apps → *From a manifest*, install it, then
   paste the `xoxb-` token and press **Verify**.
2. **CWA streams:** NWS alerts (with HWO, FTM and PNS if ticked), Local Storm Reports and
   unconfirmed spotter reports. Set each stream's channel (or webhook) and which alert
   types it carries. **Split by CWA** gives each office its own channel.
3. **National streams:** SPC outlooks (Day 1–3, Day 4–8, fire weather) and Mesoscale
   Discussions that overlap your offices, with the lowest risk worth posting.
4. **Alert cards:** the card layout (default) or classic. Thumbnails for watches and
   advisories, opt-in @-mentions for members inside an alert, @here for chosen alert types.

Turning a stream on doesn't post alerts already in effect, only changes from then on. Use
**Post all active now** to post them anyway.

![Config → Slack Streams → Delivery](images/config-slack.png)

![Config → Slack Streams](images/config-streams.png)

The same step in the setup wizard:

![Setup wizard: Slack alerts](images/setup-slack.png)

## 10. Sign-in

**Config → Sign-in.** Slack works best at this time: names, photos and callsigns come with
it, and Slack members can be approved automatically.

- **Slack:** reuse the relay's Slack app. Download a fresh manifest from Slack Streams →
  Delivery (it adds the sign-in scopes and callback URLs), update the app, then paste its
  client ID and secret here, and add the workspaces allowed to sign in.
- **Google, Microsoft:** create an OAuth client with the callback URLs this page lists for
  both the public and admin hosts.
- **Email and password:** on by default. Staff can always sign in with a password, so you
  can't lock yourself out.

![Config → Sign-in](images/config-signin.png)

The same step in the setup wizard:

![Setup wizard: Sign-in](images/setup-signin.png)

## 11. Distress calls and the API

- **Config → Distress calls** (People menu): on or off, who sees others' calls (everyone
  approved, by default, or only net control, public safety and administrators), the Slack
  channel or webhook calls go to, and how often position updates are posted.
- **Config → API** (People menu): who may make keys (off, administrators only, or Developers
  and administrators), requests per minute and per day, keys per person, the longest a key
  may last, and whether a key may be given in the address (`?key=`, off by default).

![Config → Distress calls](images/config-distress.png)

![Config → API](images/config-api.png)

The same step in the setup wizard:

![Setup wizard: Distress calls and the API](images/setup-safety.png)

## 12. Storm reports and photos

- **Config → Reports:** the geocoders for typed locations, the default time zone, how long
  a sender may edit a report, and per-person limits (look-ups per minute, reports per
  hour). **Load the ZIP code centers** once: it's the fallback location for people and
  addresses without a better one.
- **Config → Reports → Report icons:** the emoji and color for each hazard on maps and
  placefiles.
- **Config → Photos:** store photos on this server's disk (the `media` volume) or
  S3-compatible storage, how big to keep them, the largest upload, photos per report,
  whether photo links are copied, whether photos go to Slack, and how long share links
  last.

![Config → Reports](images/config-reports.png)

![Config → Photos](images/config-photos.png)

The same step in the setup wizard:

![Setup wizard: Storm reports and photos](images/setup-reports.png)

## 13. Organizations and nets

- **App Config → Organizations** (Organizations & districts): your clubs, ARES groups and
  county nets; each one's own roles and titles; its districts, each a set of counties with
  a color, and coordinators for a district or one county. See the
  [Admin guide](admin-guide.md#organizations-and-districts).
- **Config → Nets:** who may start a net without the Net control role, how often net
  screens refresh, how many checked-out stations are listed, station ID reminders (amateur
  every 10 minutes by default, GMRS every 15), how long a regular stays on the Regulars
  list (default 90 days), where net notices go in Slack, and who has the **Net control**
  and **Net Manager** roles.
- **Data admin:** net types, repeaters, activation checklists and disposition reasons,
  before the first net. See the [Net control guide](net-control-guide.md#before-the-first-net).

![Config → Organizations](images/config-districts.png)

![Config → Nets](images/config-nets.png)

The same step in the setup wizard:

![Setup wizard: Organizations and nets](images/setup-orgs.png)

## 14. The map

The defaults work. Go through these when you have time.

**Config → Map**, one section each:
- **Event types:** each alert type's emoji, map color and whether the map shows it.
- **Map layers:** the site's default drawing order.
- **Base maps:** a preferred source and fallback for satellite and topographic, and
  whether the hybrids with roads are offered.
- **Surface observations and river gauges:** where observations come from (IEM, falling
  back to NWS).
- **Automatic radar:** how recent a position must be to choose the radar.
- **Playback:** the longest window (default 24 h), how far back (default 30 days), where
  past radar comes from (IEM, then NOAA Level II), and the mosaic's frame step.
- **Radar colors:** the color tables for radar drawn here.
- **Location tracking:** record positions whenever live tracking is on, or only while
  checked in to a net, and the history limit (default 30 days).

![Config → Map](images/config-map.png)

![Config → Map → Map layers](images/config-map-layers.png)

![Config → Map → Event types](images/config-event-types.png)

**Other map pages:**
- **GR Placefile Streams:** this site's own data (storm reports, repeaters, net stations,
  districts, people positions) as placefiles for GR2Analyst and GRLevel3.
- **APRS:** the APRS monitor, if you run it (`COMPOSE_PROFILES=aprs`): what's collected,
  what the map shows, messages, and repeaters' *last used* from APRS.
- **FCC ULS Data:** amateur and GMRS licenses from the FCC, off by default. Tick the
  services and the states to geocode, then let the daily job load them (or upload the
  files by hand if the FCC refuses your server). **Address problems** lists addresses
  that couldn't be placed, so you can correct, pin or hide them. Fixes survive the weekly
  refresh.
- **People positions:** a layer of where people probably are (APRS, Spotter Network, the
  app, Home, FCC address), and who's inside each alert. Off by default, for administrators
  only until you widen it.

![Config → GR Placefile Streams](images/config-gr-streams.png)

![Config → APRS](images/config-aprs.png)

![Config → FCC ULS Data](images/config-uls.png)

![Address problems](images/config-uls-problems.png)

![Config → People positions](images/config-people.png)

The same step in the setup wizard:

![Setup wizard: The map](images/setup-map.png)

## 15. Place lists

**Config → Map → Place lists.** Members can ask for their lists (shelters, EOCs,
repeaters) to be made public. Review each request: *Look at it*, then **Approve**
(optionally on by default, with an order) or **Decline** with a note. Settings: lists per
person, places per list, icons, and the Slack channel told about new requests.

![Config → Place lists](images/config-place-lists.png)

The same step in the setup wizard:

![Setup wizard: Place lists](images/setup-place-lists.png)

## 16. Open the site

The wizard's last step retires the setup code and opens the public site. Everything above
can be changed at any time afterwards.
