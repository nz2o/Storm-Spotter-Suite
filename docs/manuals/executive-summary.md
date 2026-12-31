# Executive summary

Storm Spotter Suite helps spotters, amateur radio operators, and emergency managers
coordinate during severe weather. A spotter can send a report from a phone, net
control can relay it to the National Weather Service (NWS), and the team can
review the event afterward.

The suite runs on your own server under the [Apache 2.0 license](../../LICENSE).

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

The same map shows warnings, radar, spotters, and field reports. Net control
can see which reports still need attention and record what went to the NWS.
Afterward, the team can replay the map and review the net log.

The suite can receive warnings directly through NWWS-OI and fall back to the
NWS web service. Members choose who sees their contact details. Access to
sensitive report details depends on each person’s role.

## How it works

![How data flows through the suite](diagrams/data-flow.png)

For server components and optional services, see the [architecture diagram](operations-guide.md#architecture).

## What it takes to run

- **Server capacity** — With the APRS worker enabled, plan for at least 8 GB of RAM
  for the whole stack. We recommend 12 GB or more and 4 to 6 CPU cores for a regional group.
- **Software:** Docker with Compose. Everything else is in the stack. TLS comes from the
  reverse proxy you already run.
- **Accounts:** an NWS contact address (required by api.weather.gov), a Slack workspace
  (a bot token, or incoming webhooks as the simpler fallback), and optionally NWWS-OI,
  Google or Microsoft sign-in, SMTP email and S3 photo storage.
- **People:** one administrator to run the setup wizard. Day to day, moderators and net
  control run their parts without the admin panel.
- **Cost:** no software license fee. Budget for hosting, backups, and any paid services you choose.

## Safety notice

Storm Spotter Suite is not a life-safety system. Follow official NWS warnings and local
emergency management. See the [Disclaimer](../disclaimer.md). SKYWARN® is a registered
trademark of NOAA's National Weather Service, which doesn't endorse this project (see
[Trademarks](../trademarks.md)).
