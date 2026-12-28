# Executive summary

Storm Spotter Suite is one web application for SKYWARN® spotter groups, amateur radio
emergency groups (ARES, RACES) and the emergency managers they support. It brings into one
place what these groups otherwise piece together from a chat app, a radar program,
spreadsheets and paper logs:

- the National Weather Service's official warnings, relayed to Slack within seconds;
- storm reports from trained spotters, sent from a phone;
- a live map of warnings, radar, reports, spotters and repeaters;
- a net control console for running weather and emergency nets on the air, with check-ins,
  logs and after-action reports.

It's self-hosted, open source (Apache 2.0) and runs on one small server.

![The live map on the home page](images/home-map.png)

## Who it serves

| Who | What they get |
|---|---|
| **Spotters and members** | A phone-friendly report form that works without a signal, a live map with their own alerts and places, and a profile that controls who sees what |
| **Net control stations** | A keyboard-driven console: check stations in, work the report queue (relay to NWS, not relayed, reject), keep the net log and checklist, mark ICS key points, then print an after-action report |
| **Emergency managers, public safety, NWS** | A report log with injuries, contacts and dispositions, exportable as CSV or GeoJSON, plus a read-only API for their own systems |
| **Moderators** | A queue of flagged reports, and short suspensions for bad actors |
| **Administrators** | A guided first-time setup, then every setting on web pages, with no shell needed |

## Why it matters

- **Faster warnings.** Through NWWS-OI, the NWS's real-time feed, warnings reach Slack in
  a few seconds instead of the one to three minutes the public API takes (measured
  2026-12-06). The public API stays on as the fallback.
- **Better reports reach the NWS.** Reports carry a precise location, time, hazard and
  magnitude, photos, and the warning they answer. Net control sees each one and marks it
  relayed or not, with a reason, so nothing gets lost and duplicates are caught.
- **A record of every event.** Every alert message, report, check-in and log line is
  kept. The map can replay past events, and statistics show how nets, relays and
  moderation performed.
- **Privacy by design.** Members choose who sees their contact details. Injuries and
  phone numbers go only to roles that need them. Suspended members see only a generic
  "This account isn't active" page.
- **Light on outside services.** The suite caches what it can, uses conditional requests,
  and asks rate-limited sources (SPC, the FCC) as little as possible, so it isn't blocked
  when it's needed most.

## How it works

![How data flows through the suite](diagrams/data-flow.png)

Official data comes in from NWWS-OI, api.weather.gov, the Iowa Environmental Mesonet and
SPC. Spotters add their reports. Everything is stored in one PostgreSQL/PostGIS database,
then relayed to Slack, drawn on the maps, published as GR2Analyst placefiles and offered
through a read-only API.

![Services in the stack](diagrams/architecture.png)

## What it takes to run

- **A server:** about 6 GB of memory and a few CPU cores serve a regional group, APRS
  monitor included. The database settings are tuned for that size by default.
- **Software:** Docker with Compose. Everything else is in the stack. TLS comes from the
  reverse proxy you already run.
- **Accounts:** an NWS contact address (required by api.weather.gov), a Slack workspace
  (a bot token, or incoming webhooks as the simpler fallback), and optionally NWWS-OI,
  Google or Microsoft sign-in, SMTP email and S3 photo storage.
- **People:** one administrator to run the setup wizard. Day to day, moderators and net
  control run their parts without the admin panel.
- **Cost:** no license fees. The outside data services it uses are free public services.

## Safety notice

Storm Spotter Suite is not a life-safety system. Follow official NWS warnings and local
emergency management. See the [Disclaimer](../disclaimer.md). SKYWARN® is a registered
trademark of NOAA's National Weather Service, which doesn't endorse this project (see
[Trademarks](../trademarks.md)).
