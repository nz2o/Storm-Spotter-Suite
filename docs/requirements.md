# Requirements Document

This is an attempt at an all-in-one application for amateur radio and storm spotter groups, integrated.

## Overview

_Integrated storm spotter suite._

## Goals

- _Relay storm alerts and storm reports from NWS data to Slack — official watches/warnings/advisories/outlooks, Local Storm Reports, and unconfirmed spotter reports — via a Slack app (bot token), with incoming webhooks as a simpler fallback. Maybe support other chats like Discord, etc later on, but not now._
- _Provide an easy way for storm spotters, net control to make storm reports, documenting it to a database and rebroadcasting them_
- _Provide a filterable map dashboard for net control operators to see a radar, with storm alerts overlayed, APRS and/or spotter network locations of spotters, home locations registered in the FCC ULS for amateur radio operators, repeater locations, put storm reports from spotters on that map too._
- _Provide a dashboard view for net control operators to include storm reports received, mark where assets/key points (FEMA ICS locations) are, track who is checked in and out of the net, make notes with timestamps during the net, and assists with creating after-action reporting as time passes._
- _Make configuration / new installs easy. .env file, OR override with GUI - use the .env file last modified date to determine which wins, if possible._

## Non-Goals

- Winlink integration — out of scope for now.
- _Other things explicitly out of scope? Who knows_

## Technology Stack

- **Language/runtime:** Python 3.13
- **Web framework:** Django 5.2 LTS (GeoDjango), with htmx for interactivity and Leaflet for maps — server-rendered, no JavaScript build step. Chosen over FastAPI because the feature set is mostly forms, records, roles, and history, which Django's auth, permissions, and admin cover out of the box.
- **Background jobs:** Celery (worker + beat) with Redis as the broker — NWS polling, alert-expiry sweeps, and later the ULS refresh job
- **Database:** PostgreSQL 17 with the PostGIS extension (spatial queries for map data, ULS locations, repeater/report positions, etc.)
- **Migrations:** Django migrations (replaces the earlier Alembic choice — running two migration systems over one schema would conflict). The DBA reviews the exact DDL via `manage.py sqlmigrate`; partitioning, custom indexes, and anything else the ORM can't express are hand-written `RunSQL` migrations.
- **Packaging/deployment:** Docker / Docker Compose, built and deployed via GitLab CI/CD — to a dev server first
- **Reverse proxy / TLS:** external to this stack (the deployment operator's existing reverse proxy). The Compose stack only publishes ports: the public app on a configurable bind address/port, and the admin service bound to `127.0.0.1` by default (FR-111).
- **Target platforms:** anywhere Docker runs — Linux, Windows, macOS
- **Service topology:** the admin control panel (FR-111) is a separate service/port from the public-facing map app, not a route namespace within it — two services in the Docker stack, not one
- **Secrets:** no secrets (Slack tokens, OAuth client secrets, DB credentials, geocoding/API keys, etc.) are ever committed to the git repo. Docker config is supplied via `.env` files, git-ignored by default, with a checked-in `.env.example` documenting the expected variables without real values.

## Functional Requirements

Grouped into modules for readability. FR IDs are assigned in the order requirements were captured, not per-module — so numbering isn't contiguous within a module, and every ID stays stable so cross-references elsewhere in this document (Constraints, Open Questions, User Profile Data) keep working. A given requirement lives in exactly one module even when it touches another (e.g. a repeater's map pin is owned by Net Control, not Mapping — the Mapping module cross-references it instead of duplicating it).

### 1. Alerting

The primary reason this project exists: pull alerts/LSRs from `api.weather.gov` and relay them to Slack, governed by an instance-level, admin-only control panel.

| ID | Requirement | Priority | Status | Iteration |
|---|---|---|---|---|
| FR-1 | Relay NWS storm alerts and storm reports to Slack, using the delivery method the operator chooses (FR-134): a Slack app bot token (preferred) or incoming webhooks (fallback). See FR-133 for the three relay streams. | Must | Implemented | MVP1 |
| FR-2 | Support additional chat platforms (e.g. Discord) for alert relay | Could (later) | Not Started | Backlog |
| FR-4 | Submitted storm reports are rebroadcast (e.g. to Slack). The rebroadcast includes who submitted it, the date/time of the event, a conspicuous **"Spotter report — not an official NWS report"** tag distinguishing it from an official NWS/LSR product (was "UNCONFIRMED"; changed by owner decision 2026-12-02), marked **"relayed to NWS"** (the post is edited) when net control relays it and replaced by a short *removed by net control/admin* notice (no who or why; bot mode only) when net control rejects it, and a map image of the reported location (from the cross-street/location description, per FR-115). Built; to verify on dev with real Slack/Google credentials. | Must | In Progress | MVP1 |
| FR-32 | Admin control panel to configure the Slack integration (no manual file/config editing required), including a per-stream "send test message" action | Must | Implemented | MVP1 |
| FR-33 | Control panel generates a Slack app manifest (bot scopes `chat:write`, `chat:write.public`, `files:write`), so the user can create and install the Slack app from it directly rather than configuring one by hand. Not needed in webhook mode. | Must | Implemented | MVP1 |
| FR-34 | Control panel accepts and stores Slack credentials for the chosen delivery method — the bot token in bot mode, or one incoming-webhook URL per relay stream (FR-133) in webhook mode — encrypted at rest (both are bearer credentials) | Must | Implemented | MVP1 |
| FR-35 | Control panel lets the user filter what gets pushed to Slack on two axes: which product/document types (alerts, LSRs, MCDs, etc.) and, within alerts, which specific alert/event types (e.g. Tornado Warning, Severe Thunderstorm Warning, Flash Flood Warning) — `api.weather.gov` returns everything by default, and both axes must be filterable | Must | Implemented | MVP1 |
| FR-36 | Control panel lets the user select which NWS office(s)/CWA(s) to push alerts for and to poll `api.weather.gov` against — more than one CWA can be selected, but exactly one must be designated the primary CWA. Scoping to selected CWAs, rather than pulling everything, is what keeps the app from hammering the API. | Must | Implemented | MVP1 |
| FR-37 | Relay Local Storm Reports (LSRs) to Slack, sourced from `api.weather.gov`'s text products endpoint (product type `LSR`, per office) | Must | Implemented | MVP1 |
| FR-38 | Store alert history in Postgres/PostGIS, including the alert's geometry/polygon, so each version of an alert can be compared to the last | Must | Implemented | MVP1 |
| FR-39 | Do not repost an alert to Slack unless it is new, updated, cancelled, or expired — no duplicate posts for unchanged alerts | Must | Implemented | MVP1 |
| FR-40 | When a previously-posted alert is updated: **bot mode** — edit the original Slack post to carry a conspicuous **UPDATED** banner and post the details as a threaded reply under it; **webhook mode** — post a new follow-up message tagged **UPDATED** that identifies the original alert | Must | Implemented | MVP1 |
| FR-41 | When a previously-posted alert is cancelled: **bot mode** — edit the original post to a conspicuous **CANCELLED** state (e.g. struck-through title) and post a threaded reply that is also broadcast to the channel (`reply_broadcast`), so a cancellation isn't buried in a thread; **webhook mode** — post a new follow-up message tagged **CANCELLED** identifying the original alert | Must | Implemented | MVP1 |
| FR-42 | When a previously-posted alert expires: **bot mode** — edit the original post to a conspicuous **EXPIRED** state and add a threaded reply (not broadcast); **webhook mode** — post a new follow-up message tagged **EXPIRED** identifying the original alert | Must | Implemented | MVP1 |
| FR-43 | Slack alert post includes a rendered map image showing the alert's polygon/warning shape, rendered by the app as a PNG. **Bot mode** uploads the image to Slack directly. **Webhook mode** can't upload files, so the image is served from a publicly reachable URL under `PUBLIC_BASE_URL`; if no public URL is configured, webhook posts omit the image and link to the alert instead. | Must | Implemented | MVP1 |
| FR-44 | Slack alert post title includes a short description of the alert and its location | Must | Implemented | MVP1 |
| FR-45 | Slack alert post includes a link to a UI for submitting a storm report tied to that specific alert. Built; to verify on dev with real Slack/Google credentials. | Must | In Progress | MVP1 |
| FR-110 | Admin control panel lets an admin manually pick an alert — from the live `api.weather.gov` feed or from stored alert history (FR-38) in the database — and manually trigger its (re)transmission to Slack, outside the normal automatic relay pipeline. Implemented for active alerts on Config → Status ("Re-post selected / all active as new"): each becomes a new Slack message; later updates edit every copy and reply on the newest. Re-posting from stored history is still to do. | Must | Implemented | MVP2 |
| FR-112 | Slack alert posts include unicode emoji indicating the weather phenomenon and severity/urgency level (e.g. 🌪️🔭 Tornado Watch, 🌪️⚠️ Tornado Warning, 🌪️🚨 Tornado Emergency), for at-a-glance visibility alongside the title (FR-44). The phenomenon × severity → emoji mapping is admin-editable through the control panel (FR-32), not hardcoded, and ships pre-seeded with a best-effort default set covering the common alert types. | Must | Implemented | MVP2 |
| FR-113 | Slack alert post includes links to: the NWS full-text product for the alert, the equivalent Iowa Environmental Mesonet (IEM) VTEC event page, and IEM's storm-based warning verification tool ("IEM Cow"), where applicable to that alert type. Done: product text, VTEC event page, NWS hazard page and alert data links. Still to do: the IEM Cow link. | Must | In Progress | MVP2 |
| FR-133 | Slack relay is organized into three independently configurable streams, each with its own destination (a channel in bot mode, a webhook URL in webhook mode — same or different channels) and its own filters (FR-35): (1) NWS watches/warnings/advisories/outlooks (including HWO, FR-121), (2) Local Storm Reports (FR-37), and (3) unconfirmed spotter reports (FR-4) | Must | Implemented | MVP1 |
| FR-134 | Admin chooses the Slack delivery method in the control panel: **bot token** (preferred — supports editing and threading earlier posts and direct image upload) or **incoming webhooks** (fallback — for groups that can't get a Slack app approved/installed in their workspace). Switching methods requires no reinstall or file editing. The control panel shows which capabilities the chosen method lacks. | Must | Implemented | MVP1 |
| FR-135 | In bot mode, store a reference to every Slack post (channel ID + message `ts`) against the alert/report it represents, so later updates, cancellations, and expirations can edit or thread under the correct original post | Must | Implemented | MVP1 |
| FR-136 | Slack alert maps show live radar under the alert polygon: storm-relative velocity (NEXRAD Level III N0S, nearest radar) for tornado-related alerts (warnings, watches, emergencies); base reflectivity otherwise (nearest radar's super-res N0B for storm-based warnings, the national N0Q mosaic for watches incl. SPC-issued, and county/zone products). The polygon is drawn on top with a light fill and the radar product/scan time is captioned. Not for HWO, SPC outlooks, LSRs or MDs. Source: Iowa Environmental Mesonet NEXRAD tiles (NWS RIDGE2 has no storm-relative product). | Should | Implemented | MVP1 |
| FR-137 | For heat/cold alerts (by default Extreme Heat/Cold Warning & Watch, Heat Advisory, Cold Weather Advisory, Freeze Warning/Watch, Frost Advisory, legacy Excessive Heat/Wind Chill; per event type in Config → Event types "Map shows": radar / heat temps / cold temps / plain), the Slack map shows no radar but labels the major cities in the area (airport stations for the alert's zones) with the current temperature, heat index or wind chill, and the forecast high (heat) or low (cold), in °F; the post lists the same under "Current conditions". | Should | Implemented | MVP1 |
| FR-138 | Admin console page "Test messages" sends a sample of any Slack message type: NWS alerts of any event type (shown as new, updated, cancelled or expired), HWO/FTM/PNS text products, Local Storm Reports (incl. corrections), unconfirmed spotter reports, and SPC outlooks/Mesoscale Discussions. Each is built like the real message (map, radar, temperatures, links) and marked **TEST MESSAGE ONLY**: a large header block, a bold footer, the notification text, and a red banner on the map image. Only a `slack_post` log row (`action='test'`) is stored. | Must | Implemented | MVP1 |
| FR-139 | Relay NWS Free Text Messages (FTM, e.g. radar outage / return-to-service notices) and Public Information Statements (PNS) for the selected CWAs on the alerts stream, each optional (off by default); every new product from the last 24 h is posted, oldest first. | Should | Implemented | MVP1 |
| FR-140 | Poll intervals for every ingest feed (NWS alerts, expiry check, LSRs, SPC outlooks, SPC MDs, HWO/FTM/PNS) are editable in Config → Polling and take effect without a redeploy; env values are the defaults; per-feed minimums protect NWS/SPC. SPC outlooks default to 120 s. | Should | Implemented | MVP1 |
| FR-141 | SPC outlooks post once per Valid period: each issuance with a new Valid time (e.g. the 01Z Day 1 after the 20Z) is a new Slack post, and older posts are not edited. A re-sent or corrected product for the same Valid period edits that post and always replies in its thread ("🔄 Updated by SPC …"), broadcast to the channel when the risk over the CWAs changed. SPC titles include the issuance time. | Should | Implemented | MVP1 |
| FR-142 | Detect and log upstream API pushback: every call to NWS, SPC, IEM and Slack records its outcome; HTTP 429 honours Retry-After, pauses calls to that API (and the poll feeds that use it) for the cooldown, logs a warning and a Status event; Status → Upstream APIs shows per-API counts for the last hour (OK, not modified, rate-limited, server errors, other errors, timeouts), last rate limit and active cooldown. | Must | Implemented | MVP1 |
| FR-114 | Support iNWWS (NWS's XMPP-based real-time alert feed) as a lower-latency alternative to polling `api.weather.gov`, with the `api.weather.gov` pipeline remaining as the fallback for instances that don't have iNWWS access. Not started first because iNWWS access must be individually requested from NWS and isn't guaranteed. | Should (later) | Not Started | Backlog |

### 2. User Profile & Accounts

Identity, authentication, roles, preferences, and the signup/compliance gates every account passes through.

| ID | Requirement | Priority | Status | Iteration |
|---|---|---|---|---|
| FR-19 | Individual user logins (no shared/anonymous accounts) | Must | Implemented | MVP1 |
| FR-20 | Authentication via Google OAuth Built alongside Sign in with Slack and Microsoft; each is switched on in Config → Sign-in. Built; to verify on dev with real Slack/Google credentials. | Must | In Progress | MVP1 |
| FR-21 | Authentication via local database accounts Email + password, can be switched off in Config → Sign-in (staff keep password sign-in). | Must | Implemented | MVP1 |
| FR-22 | Authentication is pluggable to support additional OAuth providers later Providers are django-allauth providers; credentials are encrypted in core_site_setting. | Should | In Progress | MVP2 |
| FR-23 | Role-based access: administrator, moderator, standard user, and NWS employee/official government user (FR-80) Roles are the seeded groups; set from Config → Accounts → People and roles or the admin Users list (administrator also grants admin panel access; you can't remove your own administrator role or the last administrator). A **Public safety / EMA / NWS** role (group `public_safety`, owner decision 2026-12-02) sees the injuries and fatalities section of storm reports, as net control does; FR-80's automatic `.gov` grant is still to do. | Must | Implemented | MVP1 |
| FR-51 | Maintain a user database capturing, at minimum: full name, amateur radio callsign, GMRS callsign, storm spotter training date (first and most recent), phone number(s), email(s), and linked Slack user identity Profile page; required before submitting reports or using net control: name, a phone and an emergency contact. Slack user ID is linked when signing in with Slack from the site's own workspace. Also optional numeric **DMR ID** and **public safety radio ID** (owner decision 2026-12-02); name, callsigns and radio IDs show with the person's storm reports to signed-in, approved users. | Must | Implemented | MVP1 |
| FR-63 | Maintain a login event table recording both login and logout events per user (timestamp, event type, auth method used) — not just a "last login" field on the user record Signals write login, logout and failed-login rows with the method (password, slack, google, microsoft, passkey, +2fa). | Must | Implemented | MVP1 |
| FR-64 | Track user "last seen" / presence, based on an activity timeout, for use in net rosters and admin views Written at most every 5 minutes per user. | Must | Implemented | MVP1 |
| FR-80 | Add a fourth role, "government user" (e.g. NWS/NOAA employee), distinct from administrator/moderator/standard user. Granted automatically to accounts with a verified `.gov` email address; anyone without a `.gov` email must be granted the role manually by an administrator. | Must | Not Started | MVP2 |
| FR-81 | NWS employee role has read access to verified/dispositioned storm reports and exports (FR-75) across all districts/CWAs — not scoped to a single org or net, unlike a standard user | Must | Not Started | MVP2 |
| FR-82 | NWS employee role has no moderation or admin permissions, and cannot post/relay anything on the app's behalf (e.g. to Slack) — read/export access only | Must | Not Started | MVP2 |
| FR-83 | Dark mode is the default UI theme; light mode is available as a user-selectable alternative. Done for the live map (Dark/Light in its Layers box); the rest of the site is dark only. | Must | In Progress | MVP2 |
| FR-84 | User's theme preference (and other UI preferences) persist server-side, tied to their account — not just local browser storage | Must | Not Started | MVP2 |
| FR-85 | With the user's explicit consent, use browser geolocation to place them on the map | Must | Not Started | MVP2 |
| FR-86 | If geolocation isn't available or consent is declined, fall back to a pin at the centroid of the user's registered zip code | Must | Not Started | MVP2 |
| FR-94 | Users can upload a small photo as their profile avatar | Must | Not Started | MVP3 |
| FR-95 | Uploaded avatar photos are resized down, preserving aspect ratio; if the source image isn't already in the target aspect ratio, crop it to fit rather than distort it | Must | Not Started | MVP3 |
| FR-96 | Users can enable a public profile and choose, per field, which profile elements are visible publicly vs. kept private | Must | Not Started | MVP2 |
| FR-97 | Certain profile fields (at minimum phone number) are always visible to the government-user role (FR-80), regardless of the user's public/private profile settings | Must | Not Started | MVP2 |
| FR-101 | Registration requires self-attesting to being 13 years of age or older (the COPPA threshold) — no parental-consent/COPPA-compliance flow is built; the service is closed to users who self-attest as under 13 instead | Must | Implemented | MVP1 |
| FR-102 | An account discovered or reported to belong to someone under 13 is subject to removal. Done: Users → user → "Remove account…" (administrators). Under 13 always deletes the account and everything it sent, including the bot's Slack posts of its reports (COPPA: delete a child's personal information once known); webhook posts are counted for manual deletion. A removal log (accounts_user_removal) keeps who/when/why and nothing about the person. | Must | Implemented | MVP1 |
| FR-103 | New users are presented with the current Privacy Policy, Disclaimer, Trademarks policy, and Code of Conduct, and must affirmatively agree before they can use the app Gate: new signups agree on the signup form; existing accounts with no agreement are asked once. | Must | Implemented | MVP1 |
| FR-104 | Each user's policy agreement is logged in its own record (which document(s), and the exact date/time agreed) tied to their account — not a single overwritable field on the profile | Must | Implemented | MVP1 |
| FR-109 | Administrators can suspend or revoke any user's access at any time, at their sole discretion, without being limited to a fixed list of causes (per docs/code-of-conduct.md, "Access is a privilege, not a right") Admin action with a required reason; history in accounts_user_suspension. Also "Remove account…" for any reason, with the administrator choosing to delete everything or erase personal details and keep reports unnamed. | Must | Implemented | MVP1 |
| FR-119 | Users cannot delete their own account. They can deactivate it instead (the existing Active/inactive status field in User Profile Data becomes the mechanism) | Must | Not Started | MVP2 |
| FR-120 | On account deactivation, sensitive/private profile data (at minimum phone number(s), email(s), and emergency contact info) is purged. Public-facing attribution data that appears on the user's historical storm reports and net records — at minimum full name and amateur radio callsign — is retained, so past reports and net logs keep their attribution. | Must | Not Started | MVP2 |

### 3. Storm Spotter Reports

Report submission, its lifecycle (edit window, disposition, quality/conduct flags), and the criteria spotters see while reporting.

| ID | Requirement | Priority | Status | Iteration |
|---|---|---|---|---|
| FR-3 | Storm spotters / net control can submit storm reports, saved to the database | Must | Implemented | MVP1 |
| FR-46 | Storm reports submitted by a registered, logged-in user are published directly (no moderation delay) | Must | Implemented | MVP1 |
| FR-47 | Storm reports require a signed-in, **administrator-approved** account; reports from people without an account are not accepted. Accounts are requested with name, phone and email and must be approved by an administrator (or created by one) — human in the loop. Admins are notified by a queue page with a count badge and, optionally, a Slack channel post (no contact details in Slack). Owner decision 2026-11-30; replaces the earlier anonymous-report moderation queue. | Must | Implemented | MVP1 |
| FR-49 | Spotter report interface displays the applicable spotter reporting criteria to the user while they compose a report **Not planned (owner decision 2026-12-01):** spotter reporting criteria are universal (NWS SKYWARN); the report form's groups and hints already follow them. | Won't | Not Started | MVP2 |
| FR-50 | Spotter reporting criteria are configurable per NWS office/CWA, not a single hardcoded national threshold set (e.g. NWS Birmingham wants *all* hail reported, not just severe/≥1") **Not planned (owner decision 2026-12-01):** criteria are universal, not per office. | Won't | Not Started | MVP2 |
| FR-56 | Storm report form supports photo evidence via: direct image upload, one or more image URLs (max 5), or one of three status checkboxes — "Sent via Slack", "Available on request — contact me", or "No photos" | Must | Not Started | MVP2 |
| FR-66 | Spotters can edit their own submitted storm report until its associated net event concludes. Once the net event ends, all storm reports logged during that net event become read-only. | Must | Not Started | MVP2 |
| FR-67 | Net control can disposition a storm report as "relayed to NWS" or "not relayed"; marking it "not relayed" requires selecting a reason code Each queue item has **Details** (the full report, with injuries and fatalities for net control). Verify first, then Relayed to NWS or Not relayed with a reason (administrators edit the reasons; "Other" needs a note). Still possible after the net is secured. | Must | Implemented | MVP2 |
| FR-68 | Moderators/net control can flag a storm report as problematic, selecting one of: "False report", "Incomplete/unusable", or "Low quality" | Must | Not Started | MVP2 |
| FR-105 | Storm report photos are visible only to logged-in users, or to an unauthenticated visitor holding that specific report's share link (FR-117) — not exposed to anonymous/public visitors otherwise. No blur/content-warning mechanism; access control is the gate, not obscuring. | Must | Not Started | MVP2 |
| FR-106 | Any user (not just moderators) can report a storm report/photo as violating the Code of Conduct (docs/code-of-conduct.md) | Must | Not Started | MVP2 |
| FR-107 | Moderators can flag/hide content that violates the Code of Conduct, but cannot delete it outright — only an administrator can delete content (see FR-118). Repeat or severe violations are grounds for account suspension or removal (an administrator action, per FR-109). | Must | Not Started | MVP2 |
| FR-108 | Submitting a photo with a storm report grants the deployment operator a non-exclusive license to use, reproduce, and distribute it — including media release and release to government partners — with credit to the submitter. Covered by the standing Disclaimer agreement (FR-103/104), not a separate per-upload consent step. | Must | Not Started | MVP2 |
| FR-115 | Report submission screen geocodes the cross-street/location description the user typed and shows a pin on a map for where it thinks that location is. The user can click elsewhere on the map to override it — that click's lat/lon becomes the report's actual location instead of the geocoded guess. MVP1 part done: the reporter chooses ONE method (pin/device, cross streets, or landmark, with city and state); typed places are geocoded after submission (US Census and/or OpenStreetMap Nominatim, order set in Config → Reports) and drawn as approximate; if nothing matches, the report still goes out with the place as typed but isn't drawn. Still to do (MVP2): showing the geocoded pin before sending so the reporter can confirm or move it. | Must | In Progress | MVP2 |
| FR-116 | The storm report submission screen (and the report UI generally) is usable on a mobile device, not just a desktop browser | Must | Implemented | MVP1 |
| FR-117 | Provide a share link/icon on a storm report so it can be shared with an unauthenticated viewer, without requiring them to log in. The link grants access to that specific report only (including its photos, per FR-105) — not general access to other reports. | Must | Not Started | MVP2 |
| FR-118 | A report's own submitter has no ability to delete it, at any time — not before, and not after, the net event concludes (FR-66). Only an administrator can delete a storm report outright; moderators can flag (FR-68) or hide (FR-107) but not delete. | Must | Implemented | MVP1 |
| FR-131 | Mobile report screen (see UI Layout). Revised 2026-11-30: report source (Self default; 3rd party via amateur radio [callsign required], public or trained spotter [name required], phone optional; listening to EMA / radio / TV / social media [link required]); the callsign comes from the profile and isn't shown. Then collapsible sections: **Location** (one method: my location / map pin, cross streets, or landmark, plus city and state; optional location comment); **When** (event time in the reporter's local time zone from their profile, default now, converted to UTC; opens once the location is given); **What happened** (one group: Severe — tornado / funnel / can't tell (one at most), rotating wall cloud, hail by NWS chart or measured, damaging wind by Beaufort 10–12 or measured ≥58 mph, flooding, damage indications with required descriptions, injuries/fatalities kept private; Non-severe — rain, snow, sleet, freezing rain, lightning, lightning damage, wind below severe by Beaufort 6–9 or measured, temperature, dense fog; Misc — power outage, safety concern, wreck, road blocked, other; notes per group). An accuracy acknowledgement sits above the single Send button. | Must | Implemented | MVP1 |
| FR-132 | Offline-resilient report submission: if a report can't be delivered (no signal, server unreachable), it is kept on the device and retried automatically until the server accepts it, with a visible "Not sent yet — saved on this screen until it goes through" status. A report is never silently lost. | Must | Implemented | MVP1 |

### 4. Net Control

Net events, their logs, rosters, repeaters, and the district/coordinator structure a net operates within.

| ID | Requirement | Priority | Status | Iteration |
|---|---|---|---|---|
| FR-11 | Repeater locations, sourced from a maintained repeater table in the database (the same repeater records referenced by net events, FR-52) — rendered on the map, see Mapping module Repeaters are kept in Data admin (callsign, frequency, offset, tone, location, organization) and drawn on the home and net maps (Repeaters layer). | Should | Implemented | MVP2 |
| FR-13 | Event chronology view: chronological list of net/storm events Each net's log is its chronology; past nets and their logs are listed on the Net page. | Must | Implemented | MVP2 |
| FR-14 | Net control dashboard: incoming storm reports feed See FR-127. | Must | Implemented | MVP2 |
| FR-15 | Net control dashboard: check-in / check-out roster for the net See FR-126. | Must | Implemented | MVP2 |
| FR-16 | Net control dashboard: timestamped operator notes during the net See FR-129. | Must | Implemented | MVP2 |
| FR-17 | Net control dashboard: mark assets / key points (e.g. FEMA ICS locations) | Should | Not Started | MVP3 |
| FR-18 | Net control dashboard: assist with after-action report generation | Should | Not Started | MVP3 |
| FR-52 | Track amateur radio weather net events as records: sponsoring organization, time period (start/end), and associated repeater(s) — a net may use one repeater or roam across several (e.g. a Central Net) Net records with organization, area (CWAs), repeaters, activated/secured times and NCS history. One net is active at a time. Who may start one (owner decision 2026-12-01): anyone approved with a callsign while a watch or warning is in effect for the site's CWAs and no net is active (the first to start it is NCS); holders of the Net control role any time, and they can take over NCS. Config → Nets can change the rule. | Must | Implemented | MVP2 |
| FR-53 | Each net event has its own chronological log of entries — storm reports, operator notes, traffic passed, check-ins/check-outs, etc. — each timestamped and tied back to that net event Every net action writes a timestamped net log line. | Must | Implemented | MVP2 |
| FR-62 | Repeater table tracks last-used timestamp (derived from net event association, FR-52), shown on the map/repeater view | Could | Not Started | Backlog |
| FR-76 | Maintain a generic coordination-districts table (not named/modeled after one specific org like ARES) covering a geography of counties, each district belonging to a sponsoring organization | Must | Not Started | MVP3 |
| FR-77 | Multiple organizations can each define their own district structure over the same geography — e.g. two orgs can carve up the same counties differently | Must | Not Started | MVP3 |
| FR-78 | Each district can have one or more coordinators, and a coordinator can be either a linked user account or a standalone contact entry (name/phone/email) not tied to a user account | Must | Not Started | MVP3 |
| FR-125 | Net control view header: net name, ACTIVE status badge, net control station (NCS) callsign, count of active warnings for the net's area, elapsed net time, and a *Close net* action (closing the net triggers FR-66's report lockout) Take over NCS for role holders; Secure net ("close") checks everyone out. FR-66's lockout waits for report editing, which doesn't exist yet. | Must | Implemented | MVP2 |
| FR-126 | Station roster panel: quick check-in by typing a callsign and pressing Enter; per-station status (Mobile / Fixed / Standby); one-click *Out* to check a station out; recently checked-out stations listed with their check-out time. Every check-in/out is written to the net log (FR-53). Refines FR-15. Owner decisions 2026-12-02: the type is a row of buttons (Mobile, Mobile + APRS, Mobile + SpotterNetwork, Fixed, Standby; APRS / SpotterNetwork record that the station sends its position) that stays chosen for the next check-in; the whole form works from the keyboard; several stations at once (`KD4ABC, N4XYZ ma, W4QRS f Pelham`); a location is typed (address or place) or pinned on the map; places are remembered (`core_place`) so each is geocoded once, a pin overriding the geocoder; a fixed station with no place reuses where it last checked in from. | Must | Implemented | MVP2 |
| FR-127 | Report queue panel: incoming storm reports for the net listed newest first, each NEW until net control marks it **Relayed to NWS**, **Not relayed** (with a reason) or **Rejected** (with a reason; hides it from the map, lists and Slack), with *Undo* (FR-67). The earlier separate *Verify* step was dropped (owner decision 2026-12-02). Refines FR-14. Reports join by area and time (inside the net's CWAs, or with no map point) or are added by number. | Must | Implemented | MVP2 |
| FR-128 | Activation checklist panel: a per-net checklist (e.g. announce net open, assign backup NCS, read active warnings, confirm liaison to the weather office, 10-minute station ID, closing announcement) instantiated from a template configurable per sponsoring organization, with completion progress (e.g. "3 of 6") and each completion timestamped in the net log Templates in Data admin: one default, optionally one per organization. Station ID is a repeating **✓ ID given** button with a countdown in the net header (interval in Config → Nets, default 10 min); each press is logged (owner decision 2026-12-02). | Should | Implemented | MVP2 |
| FR-129 | Net log panel with quick entry: station callsign + free text, submitted with Enter, timestamped in UTC and shown newest first with check-ins/outs, notes, and report events interleaved. Refines FR-16/FR-53. A Traffic tick marks traffic passed. The net screen refreshes every few seconds (Config → Nets). | Must | Implemented | MVP2 |
| FR-130 | Net control map panel has quick layer tabs — Warnings / Reports / Stations — distinguishing reports (circles) from stations (squares), with warning polygons drawn per FR-88. Builds on FR-12. Plus the main map's radar, CWA outlines and repeaters. | Must | Implemented | MVP2 |

### 5. Mapping / Live Map View

The map itself — layers, overlays, base maps, playback, and the personalization (distance, custom pins) built on top of it.

| ID | Requirement | Priority | Status | Iteration |
|---|---|---|---|---|
| FR-5 | Map dashboard: refresh interval is user-configurable, in seconds. Done on the home page map: 30 s / 1 / 2 / 5 min, default 1 min, remembered per browser; refreshes pause while the tab is hidden. | Must | Implemented | MVP1 |
| FR-6 | Map dashboard: radar overlay. Done: national base reflectivity mosaic (IEM NEXRAD N0Q tiles), refreshed every 5 minutes. | Must | Implemented | MVP1 |
| FR-7 | Map dashboard: active storm alerts overlay | Must | Implemented | MVP1 |
| FR-8 | Map dashboard: submitted storm reports plotted. Done: last 1–48 h (default 24 h), coloured by hazard, marked when relayed to NWS, rejected ones left out; same public fields as the Recent reports panel (no notes, names or contact details). | Must | Implemented | MVP1 |
| FR-9 | Map dashboard: APRS and/or spotter network operator locations | Should | Not Started | MVP3 |
| FR-10 | Map dashboard: amateur radio operator home locations from FCC ULS | Should | Not Started | MVP3 |
| FR-12 | Map dashboard: filterable layers. Started: layer on/off and report time window; more filters come with later layers. | Should | In Progress | MVP3 |
| FR-27 | Radar layer: user can opt in to display radar on the map. Done: off by default, a Layers checkbox, remembered per browser. | Must | Implemented | MVP1 |
| FR-28 | Radar layer: user selects a single radar site to view (one site at a time). "Pick on map" shows the NEXRAD sites; the default is the one nearest the map centre. | Must | Implemented | MVP2 |
| FR-29 | Radar layer: reflectivity (Level 3) product. Super-resolution N0B per site (IEM tiles), plus the national N0Q mosaic. | Must | Implemented | MVP2 |
| FR-30 | Radar layer: velocity (Level 3) product. Storm-relative velocity (N0S, IEM tiles); IEM doesn't carry base velocity. | Must | Implemented | MVP2 |
| FR-31 | Radar layer: correlation coefficient (Level 3) product. N0C from NOAA's public Level III archive, decoded and drawn by the server (no tile service offers it). | Must | Implemented | MVP2 |
| FR-54 | Map dashboard: optional overlay showing NOAA Weather Radio (NWR) transmitter coverage by county | Must | Not Started | MVP3 |
| FR-55 | Map dashboard: overlay outlining CWA (County Warning Area) boundaries. Done for the selected CWAs. | Should | Implemented | MVP1 |
| FR-57 | Map/dashboard: SPC Convective Outlooks and Mesoscale Discussions. **Not** sourced from `api.weather.gov` — confirmed against the live API that SPC only issues "Alert Administrative Message" and "Watch Status Report" through that endpoint, not outlooks/discussions. Must be pulled from SPC's own feed (`spc.noaa.gov`) instead, a separate data source from the rest of this app's `api.weather.gov` pipeline. Implemented as a fourth Slack stream: any Day 1–3 / Day 4–8 / fire weather outlook or Mesoscale Discussion overlapping a selected CWA is posted, with a configurable minimum Day 1–3 risk (default: any). SPC watches already arrive through the local office's alerts. | Should | Implemented | MVP1 |
| FR-121 | Map/dashboard: Hazardous Weather Outlook (HWO), sourced from `api.weather.gov` products (product type `HWO`, per office — same mechanism as LSR, FR-37) | Should | Not Started | MVP3 |
| FR-122 | Map/dashboard: Area Hydrologic Discussion (AHD) — hydrology/flooding discussion — sourced from `api.weather.gov` products (product type `AHD`, per office — same mechanism as LSR, FR-37) | Should | Not Started | MVP3 |
| FR-58 | Map: live surface observations (temp/dewpoint/wind) from nearby ASOS/AWOS stations via `api.weather.gov` | Should | Not Started | MVP3 |
| FR-59 | Map: river/flood gauge stage data, sourced from NOAA's National Water Prediction Service API, to support flash-flood spotting criteria (FR-49/50) | Should | Not Started | MVP3 |
| FR-60 | Map: hyperlocal weather station overlay from CWOP (Citizen Weather Observer Program), a free public feed | Could | Not Started | Backlog |
| FR-61 | Map: community lightning strike overlay from a free source (e.g. Blitzortung.org), clearly labeled as non-official/crowd-sourced data, not an NWS product | Could | Not Started | Backlog |
| FR-79 | Generate GR2Analyst/GRLevel3-compatible placefiles (served via URL) for map data — e.g. storm reports, spotter/operator locations, repeaters, district boundaries — for direct use in that desktop radar software | Should | Not Started | Backlog |
| FR-87 | User's location (FR-85/86) is used to show distance, in nautical miles, from the user to items on the map | Must | Not Started | MVP2 |
| FR-88 | Alert/warning/watch polygons use standard NWS color coding, as practicable. Source: NWS hazard map colours (weather.gov/help-map, 111 hazards with display priority), kept in `src/apps/alerts/data/nws_hazard_colors.json`. Styling: storm-based warnings = bold outline + light fill; watches = dashed outline + medium fill; county/zone-based products = shaded area + thin outline. Colours are editable per event type in Config → Event types (seeded from NWS, resettable). Done for Slack map images and the home page map (same colours and styling). | Should | Implemented | MVP3 |
| FR-89 | Radar layer supports standard NWS/NEXRAD color tables for reflectivity/velocity/correlation coefficient, where practicable — optional/toggleable | Should | Not Started | MVP3 |
| FR-90 | Users can create custom, private map overlays of named locations (e.g. addresses of loved ones), visible only to themselves and tied to their own profile | Must | Not Started | MVP3 |
| FR-91 | Both the overlay itself and each location within it are user-nameable | Must | Not Started | MVP3 |
| FR-93 | Map base layer selector: roads at minimum; satellite and topographic layers where practicable (e.g. via OpenStreetMap tile sources). Roads (MAP_TILE_URL) done; satellite/topo not yet. | Must (roads) / Should (satellite, topo) | In Progress | MVP2 |
| FR-98 | Map provides an animated time slider to play back historical radar, alerts, and events over a selected time window | Must | Not Started | MVP3 |
| FR-99 | During playback, alert/warning polygons shown reflect what was actually active at the displayed time (using the alert history from FR-38–42) | Must | Not Started | MVP3 |
| FR-100 | During playback, point-in-time events (storm reports/LSRs recorded as a single instant rather than a start/end period) render as icons that stay visible for a minimum of 5 seconds of playback time, even though the underlying data has no duration | Must | Not Started | MVP3 |

### 6. Reporting (Analytics)

Aggregate/operational reports built on top of the other modules' data — not to be confused with a "storm report."

| ID | Requirement | Priority | Status | Iteration |
|---|---|---|---|---|
| FR-69 | User activity report: per-user report counts, quality metrics (flag rate per FR-68, relay rate per FR-67), last login/last seen (FR-63/64), and cumulative logged-in time | Must | Not Started | MVP3 |
| FR-70 | Net report: aggregate stats across nets over a selectable period — net count, duration, check-in counts, repeaters used | Must | Not Started | MVP3 |
| FR-71 | Net event log report: formatted, exportable report of a single net event's full log (check-ins/outs, notes, traffic passed, storm reports) — the formal shape of the after-action assist in FR-18 | Must | Not Started | MVP3 |
| FR-72 | Spotter training compliance report: flags users whose spotter training is stale/overdue | Should | Not Started | Backlog |
| FR-73 | Report-quality/moderation report: pending moderation queue count, average time-to-moderate, flagged-report breakdown by category (FR-68) | Should | Not Started | Backlog |
| FR-74 | Alert relay operational report: counts of alerts posted/updated/cancelled/expired, and latency from NWS issuance to Slack post | Should | Not Started | Backlog |
| FR-75 | Reports (FR-69–74) are exportable (CSV/GeoJSON as applicable), not just viewable on-screen | Should | Not Started | MVP3 |

### 7. Reference Data & Background Jobs

The FCC ULS import pipeline that feeds operator locations (Mapping) and license info (User Profile) elsewhere in the app.

| ID | Requirement | Priority | Status | Iteration |
|---|---|---|---|---|
| FR-24 | Automated weekly refresh of the FCC ULS amateur radio operator database | Must | Not Started | MVP3 |
| FR-25 | Geocode refreshed ULS operator addresses to lat/long locally, using a free geocoding source | Must | Not Started | MVP3 |
| FR-26 | Job monitoring for the ULS refresh/geocode job: run duration, success/failure status, and count of geocoding exceptions/issues | Must | Not Started | MVP3 |

### 8. Administration

The admin-only surface that ties the other modules' admin functions together in one place.

| ID | Requirement | Priority | Status | Iteration |
|---|---|---|---|---|
| FR-92 | Provide a unified admin dashboard consolidating admin-only functions: user/role management (incl. government-role approval, FR-80), the Slack control panel (FR-32–36, FR-110, FR-112), ULS job monitoring (FR-26), the moderation queue (FR-47), districts/coordinators (FR-76–78), repeater table management, disposition/flag reason-code configuration (FR-67/68), and API key/client credential management (FR-123/124) | Must | Not Started | MVP2 |
| FR-111 | The admin control panel runs as a separate web service/port from the public-facing map app — not just a gated set of routes within the same app — so it can be network-isolated and hardened independently. Done: separate `admin` service and port (urls_admin), its own session cookie. | Must | Implemented | MVP1 |
| FR-123 | Support API key / client ID-based authentication for programmatic access to the app's internal API, for scripts/integrations/external tooling — a separate auth mechanism from user login (Google OAuth/DB auth, FR-20/21), which is for people, not machines | Should | Not Started | Backlog |
| FR-124 | Admins can create, view, and revoke API keys/client credentials through the admin control panel (FR-92) | Should | Not Started | Backlog |

### 9. Platform / Cross-Cutting

Requirements that apply across every module rather than belonging to one.

| ID | Requirement | Priority | Status | Iteration |
|---|---|---|---|---|
| FR-48 | App terminology follows FEMA ICS common terminology where applicable (net control, roles, incident-related language). See [Terminology](terminology.md): plain language, abbreviations spelled out on first use, 24-hour clock, one name per thing; net control terms (NCS, check in/out, net log ≈ ICS 214, traffic ≈ ICS 213, situation and after-action reports) fixed ahead of MVP2. | Must | Implemented | MVP1 |
| FR-65 | Key records (storm reports, net events, net log entries, user accounts, etc.) capture created-by/created-at and last-modified-by/modified-at. User accounts record created_by/modified_by too. | Must | Implemented | MVP1 |

## UI Layout

The visual model is a live-operations "situation room" layout in the style of [worldmonitor.app](https://worldmonitor.app): a dark, map-centric screen surrounded by dense information panels. We borrow the *layout*, not the scale — a handful of Leaflet layers, not a WebGL globe with dozens of layer types.

- **Dark by default** (FR-83), high-contrast accent colors reserved for meaning: warning/report severity, status badges (ACTIVE, NEW, Verified), primary actions.
- **Panels on a CSS grid** around a central map. Each panel is an independently refreshing htmx fragment, refreshed at the user's configured interval (FR-5), so one slow panel never blocks the rest.
- **Monospace for clocks, timers, and UTC timestamps.** All operational times are shown in UTC with a `Z` suffix.
- **Net name is data, not branding.** Screens show the configured net's name; "SKYWARN" or any other organization's mark is never hardcoded into the UI (see [trademarks.md](trademarks.md)).

### Net control view (MVP2)

```
+--------------------------------------------------------------+
| Net: <name>  ACTIVE   NCS: <call>   Warnings: 2   00:42:10   |   FR-125
+-------------+----------------------------+-------------------+
| STATIONS    |                            | REPORTS (queue)   |   FR-126 / FR-127
| check in    |          MAP               | new / relayed     |
| check out   |  warnings, reports,        +-------------------+
| status      |  station locations         | TASKS / CHECKLIST |   FR-130 / FR-128
+-------------+----------------------------+-------------------+
| NET LOG: time | station | entry               [quick entry]  |   FR-129
+--------------------------------------------------------------+
```

- **Header:** net name, ACTIVE badge, NCS callsign, active-warning count, elapsed timer, *Close net*.
- **Stations (left):** callsign + Enter to check in; type per station (Mobile, Mobile + APRS, Mobile + SpotterNetwork, Fixed, Standby); *Out* button per row; recent check-outs beneath.
- **Map (center):** tabs for Warnings / Reports / Stations; warning polygons tinted by type; reports as labeled circles colored by hazard; stations as squares.
- **Report queue (upper right):** newest first, hazard + magnitude, reporter callsign, time seen, state (NEW / Relayed to NWS / Not relayed / Rejected), with Relayed, Not relayed… and Reject… buttons.
- **Activation checklist (lower right):** template-driven steps with progress count.
- **Net log (bottom):** UTC time / station / entry table, with a station + text quick-entry row.

### Mobile report screen (MVP1)

A single-column, thumb-friendly form (FR-116, FR-131): title and alert/net context at top; report source; collapsible **Location** (pin / my location, cross streets or landmark), **When** (local time zone, default now) and **What happened** (Severe / Non-severe / Misc with structured fields) sections; the accuracy acknowledgement; **Cancel** and a full-width **Send report** button; and an unsent-status line when offline (FR-132).

## User Profile Data

Fields explicitly requested, plus candidates worth considering — final field list to be confirmed by the project owner (DBA) before schema is cut.

"Required" = mandatory on the user profile (form won't save without it). "Requested" = owner asked for it to be captured, but not necessarily mandatory. "Suggested" = candidate added for the owner to confirm or cut.

"On Deactivation" (per FR-120) marks whether a field is purged or retained when a user deactivates their account (FR-119 — there is no self-service account deletion). Entries marked "needs confirmation" are this author's best-guess classification, not a decision the project owner has made — flag any that should move columns.

| Field | Status | On Deactivation |
|---|---|---|
| Full name | **Required** | Retained — explicit; needed for attribution on past reports/net logs |
| Phone number(s) — supports multiple, at least one required | **Required** | Purged |
| Email(s) — supports multiple, at least one required | **Required** | Purged |
| Emergency contact name and phone | **Required** | Purged |
| Amateur radio callsign | Requested | Retained — explicit; needed for attribution on past reports/net logs |
| GMRS callsign | Requested | Retained (needs confirmation) — inferred by analogy to ham callsign as a public FCC-adjacent identifier |
| Storm spotter training date — first | Requested | Retained (needs confirmation) — low sensitivity |
| Storm spotter training date — most recent | Requested | Retained (needs confirmation) — low sensitivity |
| Slack user (linked identity) | Requested | Purged/unlinked (needs confirmation) — an active credential-like link, not needed once inactive |
| Home CWA(s) — a user can belong to several NWS offices/CWAs, one marked primary (DBA decision 2026-11-29) | Suggested — ties to FR-50 | Needs confirmation — more personal than callsign/name, less sensitive than phone/email |
| Affiliation(s) — e.g. ARES, RACES, SKYWARN, EMA, Public Safety, other agency/org, with an ID number where applicable. Informational metadata, not a permission role. | Suggested | Retained (needs confirmation) — reads more like a title than private data |
| FCC ULS license class and expiration (cross-referenced from FR-24/25 ULS import) | Suggested | Retained — already public FCC record |
| Active/inactive status | **Required** — this is the FR-119 deactivation mechanism itself | N/A — this field *is* the switch |
| Role (administrator / moderator / standard user / government user, per FR-23/80) | Required by FR-23, listed here for completeness | Becomes inert (no access) while inactive, not purged |
| Avatar photo (per FR-94/95) | Requested | Purged (needs confirmation) — leans toward purge as a personal photo |
| Notes (free text, moderator-visible) | Suggested | Retained (needs confirmation) — operational/moderation record |
| Last seen (activity timeout, per FR-64) | Required by FR-64 | Retained — just a timestamp |

Login/logout history itself lives in its own event table (FR-63), not as columns on the user profile — "last login" is derivable from that table rather than stored redundantly on the user record. That event table's own retention on deactivation isn't decided — see Open Questions.

## Non-Functional Requirements

- **Performance:** Cache `api.weather.gov` responses and minimize external calls — the API is rate-limited. Prefer serving rendered/aggregated data from PostgreSQL over hitting upstream APIs directly wherever practical.
- **Reliability:**
- **Security:** Every user has an individual login; no shared credentials. Multiple authentication methods are supported side by side (Google OAuth, database auth), with room to add more providers later. Access is role-based (administrator, moderator, standard user). The admin control panel is a network-isolated separate service (FR-111), not just an app-level permission check — it can be bound to an internal network, VPN, or reverse-proxy rule the public map app isn't subject to. No secrets are ever committed to the git repository — Docker/runtime configuration is supplied via git-ignored `.env` files (see `.gitignore` and Technology Stack), and the repo's `.gitignore` is kept current as new tooling/config is added, not written once and forgotten.
- **Compatibility:** Runs anywhere Docker runs — Linux, Windows, macOS — via a Docker/Docker Compose stack.
- **Scalability:** Must support up to ~300 concurrently active users within a single CWA (County Warning Area) without degraded performance.
- **Data retention:** Historical data (alerts, reports, net logs, etc.) is retained for a tunable period, at least one year by default. Large append-only tables are partitioned by month. For the partitioned logs (login events, Slack relay log), each month moves to an archive table after `archive_after_months` (default 12) and is dropped after a further `archive_keep_months` (default 24), both configurable per table in the admin panel; see [schema/mvp1-schema-review.md](schema/mvp1-schema-review.md) §4. Retention for alerts and reports is still to be designed.
- **Database engineering:** Schema is to be designed, indexed, partitioned, and maintained to DBA standards — not just "whatever the ORM generates." Partitioning, indexing, and query plans are expected to be reviewed and tuned, not left to defaults.
- **Deployability:** Ships as a Docker stack, built and deployed through GitLab CI/CD.
- **Observability:** Background jobs (starting with the weekly FCC ULS refresh/geocode job) must be monitorable — run duration, success/failure, and error/exception counts, at minimum.
- **Cost:** Geocoding of ULS addresses must use a free service or dataset — no paid geocoding API.
- **Privacy:** Data collection, sharing, and user rights follow [docs/privacy-policy.md](privacy-policy.md), modeled on the Consumer Privacy Bill of Rights principles. FR-96 (public/private profile fields) and FR-97 (phone number always shared with government users) are the two FRs that directly implement it; any new feature that collects or shares user data should be checked against it.

## Constraints & Assumptions

- Database schema, partitioning, and indexing decisions are to be reviewed by the project owner, who is a professional DBA — do not treat schema design as an implementation detail to be decided unilaterally.
- Baseline spotter reporting criteria (FR-49) are sourced from the NWS spotter guide: https://www.weather.gov/spotterguide/reports — covering tornado/funnel cloud, hail size, wind, flash flooding, winter weather, and marine/visibility events. That page itself states criteria should follow the local NWS office's own instructions, confirming FR-50's need for per-office overrides (e.g. NWS Birmingham reporting all hail, not just severe).
- Repeater table (FR-11/FR-52): needs to carry more than just a lat/long pin — at minimum call sign, frequency, offset, tone (PL/CTCSS or DCS), and sponsoring club/organization, since the same record is referenced both for map display and for net-event association. Exact field list still to be confirmed (DBA review, per the note above).
- Net events (FR-52) relate to repeaters many-to-many — a single-repeater net links to one, a roaming net (e.g. Central Net) links to several over its duration. The net log (FR-53) generalizes FR-15/16 (check-in/out, timestamped notes) and FR-13 (event chronology) into one per-net-event timeline that a report, note, or traffic-passed entry all feed into.
- FEMA ICS terminology (FR-48) should be applied consistently — e.g. net control / incident command language — across the UI and documentation, not just internally.
- Storm report moderation (FR-46/FR-47): interpreted as — registered users' reports publish immediately; anyone else can still submit a report, but it sits in a moderation queue until a moderator approves it. Flag if the intent was actually "only registered users may submit at all."
- `api.weather.gov` serves LSRs through its text-products endpoint (`/products/types/LSR/locations/{officeId}`), not the `/alerts` endpoint — confirmed against the live API. The Slack product filter (FR-35/FR-37) needs to handle both the alerts endpoint and the products/LSR endpoint as separate data sources feeding the same relay.
- Geocoding runs locally and must be free — no paid geocoding API budget. Candidate free sources to evaluate: the US Census Bureau's geocoder (free, no key, no rate limit, good US address coverage) or a locally-hosted geocoder built on free reference data (e.g. TIGER/Line). Final choice is still open — see Open Questions.
- Radar (Level 3 reflectivity/velocity/correlation coefficient) data source is assumed to come from a free public feed (e.g. NOAA/NWS or a public mirror) — specific source still to be selected.
- SPC Mesoscale Discussion/Convective Outlook (FR-57): confirmed directly against the live API that these are **not** available through `api.weather.gov` — SPC's own product-types list (`/products/locations/SPC/types`) only contains "Alert Administrative Message" (ADM) and "Watch Status Report" (WWA), no outlooks or discussions. This makes sense architecturally: SPC is a national center (NCEP), not a local WFO, and its outlook/discussion products aren't distributed through the WFO-oriented text-products mechanism the rest of this app's alerting (FR-1, FR-37, FR-121, FR-122) relies on. FR-57 needs its own SPC-specific ingestion path, not a reuse of the `api.weather.gov` products pipeline — worth deciding whether that's SPC's website, an SPC-specific feed/API, or something else.
- NWSChat is effectively retired — NWS partner/media coordination has largely moved to Slack, which reinforces why this project's Slack-first approach (FR-1, FR-32–37) already covers that use case. No separate NWSChat integration is planned.
- Audit fields (FR-65) are a cross-cutting schema requirement, not a single feature — every table holding user-editable records needs created/modified tracking, which the DBA review (see above) should account for from the start rather than retrofit later.
- Report edit lockout (FR-66): the trigger is the parent net event (FR-52/53) concluding — reports are read-only for everyone (including net control's own edits, if any) once their net event ends. Disposition (FR-67) is a separate, net-control-only action and can still be set after that read-only point.
- Disposition reason codes (FR-67): no fixed list yet. Candidates to consider — duplicate report, unverifiable/insufficient detail, below local reporting threshold (ties to FR-50's per-office criteria), outside the office's CWA, spotter later retracted, other (free text). Final list needs the project owner's sign-off before it's built as an enum.
- Placefiles (FR-79) are plain-text files in Gibson Ridge's format (title/refresh header, then per-object icon/color/popup-text entries); GR2Analyst/GRLevel3 polls a URL for them at a self-declared refresh interval. Generating them straight from Postgres queries fits the existing "prefer serving from Postgres over re-hitting upstream APIs" performance NFR — worth picking which layers (storm reports, operator locations, repeaters, districts) get a placefile endpoint first rather than building all of them at once.
- Districts (FR-76–78) belong to an organization and cover a set of counties — a district-to-county relationship needs to be many-to-many, since a district spans multiple counties and, with multiple orgs each drawing their own boundaries, a given county can fall inside several different orgs' districts simultaneously. Coordinator (FR-78) needs a nullable link to a user account plus fallback name/phone/email columns for the standalone-contact case, rather than forcing every coordinator to be a registered user.
- Government user role (FR-80): auto-granted on a verified `.gov` email domain (relies on the app's own auth flow actually verifying email ownership, per FR-19–22 — a domain check is only as good as the email verification behind it); everyone else requires manual admin approval. No PIV/CAC or login.gov-grade identity proofing is in scope. "Public Safety" and "EMA" are affiliations (metadata on the user profile), not separate RBAC roles — someone can be a standard user *and* affiliated with EMA, or a government user *and* affiliated with Public Safety; affiliation and role are independent axes.
- Custom private location overlays (FR-90/91) hold sensitive personal data — home addresses of a user's family/loved ones. This data must never appear in any report, export (FR-75), or other user's view; it should be treated as more sensitive than an ordinary map pin (access-controlled to the owning user only, worth considering encryption at rest) given the personal-safety stakes if it leaked.
- Geolocation (FR-85/86): unclear whether the resolved location should persist server-side like theme preference (FR-84), or be re-requested each session. Leaning toward persisting the zip-centroid fallback (it's already low-precision and profile-derived) while treating live browser geolocation as session-only, but that's a judgment call worth confirming.
- NWS color coding (FR-88): source picked — NWS's published hazard map colours (weather.gov/help-map, list version March 10th, 2025), stored as data. NWS/NEXRAD radar color tables (FR-89): no canonical reference picked yet.
- The 5-second minimum visibility for point-in-time events (FR-100) is a playback/rendering rule only — it does not change what's stored (a single timestamp stays a single timestamp in Postgres); it's purely about how long the animation keeps the icon on screen so it isn't a one-frame flash. Actual on-screen duration also depends on playback speed, which isn't specified yet — worth deciding whether "5 seconds" is wall-clock (regardless of speed) or a fixed frame count.
- Age gate (FR-101/102): self-attestation only — there's no age-verification service in scope, just a checkbox/field at registration. This is the standard approach most US services use to sidestep COPPA rather than build compliance machinery for a population they've chosen not to serve; it's not foolproof against a minor lying about their age, only a good-faith gate plus a removal policy for accounts later found to violate it.
- Policy agreement (FR-103/104) is modeled the same way as login events (FR-63) — its own append-only record per acceptance, not a mutable field — so history is preserved if policies change and a user re-agrees later.
- Photo/media release (FR-108): assumed covered by the standing Disclaimer agreement (FR-103/104) rather than a separate explicit checkbox at each photo upload — flag if a distinct, per-upload consent is wanted instead, since media/press release is a more consequential grant than most of what the Disclaimer otherwise covers.
- Photo visibility (FR-105): the mechanism is authentication, not content moderation — logged-in users see storm report photos, anonymous/public visitors don't. This doesn't replace the Code of Conduct's photo rules (docs/code-of-conduct.md — no injured/deceased/victim/gore/violence content, damage-only photos are fine); it's an access gate, and prohibited content is still reported (FR-106) and removed (FR-107) regardless of who can view it.
- Map base layers (FR-93): roads via OpenStreetMap tiles is the easy/free baseline (already used for other map data — see docs/trademarks.md's OSM/ODbL attribution note, which applies here too). Satellite and topo layers typically come from other providers (e.g. Esri World Imagery, USGS topo) with their own usage terms/attribution requirements — treated as "Should," not "Must," until a specific free-to-use source is picked for each.
- Avatar crop strategy (FR-95): assumed to be a center crop when the source image isn't in the target aspect ratio, since that's the common default — flag if a different crop anchor (e.g. face-detection-based) is wanted.
- Always-shared profile fields (FR-97): phone number is confirmed. Unclear whether other fields (e.g. full name, callsign, email) should also always be visible to the government-user role, or if phone number is the only carve-out — needs confirmation.
- Database engine (evaluated per the project owner's request): PostgreSQL + PostGIS remains the right choice over MongoDB or other options, holistically — on the technical merits, not on staffing (the project owner is a SQL Server DBA by trade who's also certified in MongoDB and has used Postgres, so this isn't a skills-limitation call either way). The deciding factors are the app's own shape: the core workload is polygon-heavy geospatial querying (alert/CWA/district/NWR boundaries) where PostGIS is the most mature option available, the data model is relational with real many-to-many relationships and RBAC/audit needs that benefit from enforced foreign keys and constraints, monthly partitioning (already an NFR) is a native Postgres feature rather than what Mongo's sharding is built for, and the migration tooling (Django migrations, which replaced the original Alembic choice) is built for a relational schema. Where a document store's flexible-schema pitch would normally apply, Postgres's `JSONB` columns cover that without giving up relational integrity elsewhere. No architecture change from what's already in the Technology Stack section.
- Alert relay latency: "as fast as possible" isn't quantified yet — no target number (e.g. under N seconds from NWS issuance to Slack post) has been set. FR-74's operational report already measures this latency, so a target could be set once real numbers exist, or set now as a goal — not yet decided which.
- Report rebroadcast (FR-4): "user submitted" tag and the map-image are new since FR-43 already does something similar for official alerts (a rendered polygon map) — FR-4's map image is simpler (a point/pin from FR-115's geocoded or click-overridden location), not a polygon.
- Report location capture (FR-115): the geocoded pin needs the same free/local geocoding approach as FR-25 (ULS addresses) — worth reusing the same geocoding service/pipeline rather than standing up a second one, though cross-street geocoding (as opposed to structured mailing addresses) may need a different free source or fallback than what works for ULS addresses.
- Share links (FR-117) grant access to that one specific report, photos included — resolving the earlier open question about whether FR-105's login-wall applies to share-link viewers. A share link is scoped per-report (presumably an unguessable token/URL, not just the report's numeric ID), which needs to hold up as the actual access-control mechanism, not just an obscurity convenience.
- Storm spotter report history: already covered by FR-3 (reports saved to the database) plus the Data Retention NFR (≥1 year, tunable, monthly-partitioned) — no separate FR needed for "store report history," it's the same data.
- IEM links (FR-113): confirmed against the live site that Iowa Environmental Mesonet hosts a VTEC event browser at `mesonet.agron.iastate.edu/vtec/` and a storm-based warning verification tool called "IEM Cow" at `mesonet.agron.iastate.edu/cow/` — both keyed by an alert's VTEC identifier (WFO, phenomena, significance, event number, year), which is present in `api.weather.gov`'s alert data. The exact query-parameter format for deep-linking a specific event wasn't confirmed and needs checking at implementation time, same caveat as the SPC product codes above. SBW verification only applies to storm-based (polygon) warning types — not every alert has one, so that link should only appear when applicable, not for every alert type.
- Emoji mapping (FR-112) needs an actual phenomenon × severity lookup table (e.g. event type "Tornado" + level "Watch"/"Warning"/"Emergency" → an emoji pair), not a one-off if/else — NWS has dozens of alert event types (severe thunderstorm, flash flood, winter storm, high wind, etc.) plus their own severity ladders that don't all map cleanly to watch/warning/emergency. It's admin-editable through the control panel (FR-32) rather than hardcoded, ships pre-seeded with a best-effort default covering the common types, and needs a sensible generic fallback (e.g. a plain ⚠️) for whatever the seed data doesn't cover.
- Admin panel as a separate service (FR-111): both services still share the same Postgres database and user/role table (FR-23) — "separate" means network topology and deployment surface, not a second copy of the data. Docker Compose needs two service definitions instead of one, and the admin service is the one a deployment operator would reasonably bind to localhost/an internal network/VPN rather than exposing publicly — that's a deployment choice the software should allow, not force.
- CWA scoping (FR-36) is also the answer to the earlier "Performance" NFR concern about `api.weather.gov` rate limits — the app only polls the CWAs an instance is actually configured for, not every office nationwide. The primary CWA is understood to be the default/anchor context for the rest of the app (e.g. default map center, default spotter-criteria office per FR-50) — but exactly which app behaviors key off "primary" versus "any selected" CWA isn't enumerated yet; see Open Questions.
- API key auth (FR-123/124) is a machine-to-machine credential, orthogonal to the user RBAC roles (FR-23/80) — it authenticates a script/integration, not a person, so "which role does an API key have" isn't quite the right question; it more likely needs its own scope/permission model (e.g. read-only vs. read-write, which endpoints), not yet designed. Also unclear whether this secures the public map app's API, the separate admin service's API (FR-111), or both — likely both, but scope isn't decided.
- A repo-root `.gitignore` now exists, covering secrets/`.env` files, Python artifacts, Docker overrides, local database files, editor/OS noise, and logs. A checked-in `.env.example` (documenting expected variable names with no real values) should be added once actual implementation starts and there are real config variables (Slack tokens, DB connection string, geocoding key if any, etc.) to document — premature to write now with no code behind it.
- Deletion policy resolved: neither storm reports nor user accounts are ever user-deletable. A submitter can't delete their own report (FR-118, admin-only); a user can't delete their own account (FR-119, deactivation only, with the selective purge in FR-120). This replaces the earlier open question about deletion scope — what's still open is *export* (a data-portability request), which wasn't addressed and remains a separate, unresolved question.
- Account approval resolved (FR-47): every account needs a human's approval. Self-service signups (email or Slack/Google/Microsoft) become *requests* (name, phone, email) that an administrator approves or rejects in Config → Accounts; administrators can also create accounts directly. An optional, off-by-default setting auto-approves people signing in with Slack from the site's own workspace. Pending accounts can sign in but only reach their own account pages. Reports also need a complete profile (name, a phone, an emergency contact).
- Admin sign-in resolved: the admin service (FR-111) offers the same sign-in options as the public app (Slack, Google, Microsoft, email + password, passkeys, optional 2FA) but keeps its **own session**: signing in on the public site does not sign you in to the admin panel. Only staff (administrator role) get past sign-in there. Accounts are created on the public site only.
- Sign-in options resolved: offered side by side, Slack and Google most prominent, then Microsoft and email + password; no emailed magic links or sign-in codes. Passkeys and two-factor (authenticator app, recovery codes) are optional for everyone, including administrators. Sign in with Slack accepts only the site's own workspace (the relay bot's) plus an admin-maintained list of trusted workspaces.
- Policy re-agreement resolved: only new users are gated by FR-103/104's agreement requirement. An existing user does **not** need to re-agree when the Privacy Policy, Disclaimer, Trademarks policy, or Code of Conduct materially changes. These documents may change with or without notice — see each document's own "Changes" language, which now states this explicitly (docs/privacy-policy.md).
- Slack delivery supports two methods, chosen by the admin (FR-134). **Bot token (preferred):** a Slack app posts through the Web API (`chat.postMessage`), which returns the message's `ts`; storing that (FR-135) is what makes editing (`chat.update`), threading (`thread_ts`, optionally `reply_broadcast`), and direct image upload possible. A bot can only edit messages it posted itself, and installing the app may need a Slack workspace admin's approval. **Incoming webhooks (fallback):** simpler to set up — no app install — but a webhook post returns only `ok`, not the message `ts`, so it can't edit, delete, or thread under an earlier post, and it can't upload files. In webhook mode, UPDATED/CANCELLED/EXPIRED are new follow-up posts, and map images need a publicly reachable `PUBLIC_BASE_URL` (or are omitted). The relay logic decides *what* happened to an alert once; a per-method delivery adapter decides *how* to show it in Slack, so the two methods don't fork the pipeline.
- Three relay streams (FR-133) — official alerts/outlooks, LSRs, and unconfirmed spotter reports — are separate on purpose, so an instance can route unconfirmed spotter traffic to a different channel from official NWS products, or turn it off, without touching the others.
- Migration tooling changed from Alembic to Django migrations along with the move to Django (see Technology Stack). DBA review works from `sqlmigrate` output; monthly partitioning is implemented in hand-written `RunSQL` migrations (optionally with pg_partman), since the ORM doesn't model partitioned tables.
- `api.weather.gov`'s alerts endpoint can't be filtered by CWA/office directly. Ingest queries by the state(s) covering the configured CWAs (FR-36) and filters to the selected offices by VTEC office code / sender before storing or relaying.

## Open Questions

- Whether/how net control stations need to be designated or access-controlled distinctly from moderators — not yet decided.
- Which additional OAuth providers (beyond Google) to support, and when.
- Which free geocoding source/method to use for ULS addresses (Census Bureau geocoder vs. a locally-hosted option).
- Which source/feed to pull Level 3 radar products (reflectivity, velocity, correlation coefficient) from.
- Which source/dataset to use for NWR transmitter coverage-by-county (FR-54) — NWS publishes an NWR transmitter site list and a public coverage viewer, but the exact data source/format to ingest still needs to be picked.
- What a problem flag (FR-68) actually does beyond labeling — does a flagged report stay visible on the map/dashboard with a badge, get hidden from public/spotter-facing views, or something else? Also unclear whether flagging is exclusive (one category at a time) or a report can carry more than one flag.
- Data *export* mechanism for user data rights (docs/privacy-policy.md, "Individual Control") — deletion is resolved (see Constraints — neither reports nor accounts are user-deletable), but whether users can export/download their own data is still unaddressed.
- Who/what serves as the privacy-request contact point for a given deployment (docs/privacy-policy.md, "Accountability") — currently a placeholder in that document.
- Several User Profile Data fields' deactivation handling (FR-120) are marked "needs confirmation" rather than decided — see the "On Deactivation" column in the User Profile Data table (GMRS callsign, training dates, Slack identity, home CWA/county, affiliations, avatar photo, moderator notes).
- ~~Which SPC data source/format to ingest for FR-57~~ — resolved: SPC's GeoJSON outlook layers (`*.lyr.geojson`) and its MD RSS feed + MD pages.
- Whether the login/logout event table (FR-63) is purged or retained when an account deactivates (FR-119/120) — not yet decided; security audit trails often warrant retention regardless of account status, but that's not been confirmed for this project.
- Whether to set a concrete latency target for alert relay (FR-1/FR-4) now, or wait until FR-74's operational report has real numbers to set a target against.
- Exactly which app behaviors are driven by the *primary* CWA (FR-36) versus apply to *any* of an instance's selected CWAs — e.g. does the map default-center on the primary CWA, does FR-50's spotter criteria default to the primary office, do districts (FR-76) need their own CWA scoping independent of this — not yet spelled out.
- _Unresolved decision_
