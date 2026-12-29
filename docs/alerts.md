# NWS alerts and Slack relay

[Manuals](manuals/README.md) · [Installation](installation.md)

For a walkthrough with screenshots, see [Slack alerts](manuals/configuration-guide.md#9-slack-alerts).
Use the steps below to choose offices, delivery methods, and channels in **Config**.

## Set up delivery

1. **CWAs:** add each NWS office by its 3-letter code. The app checks the code against api.weather.gov and loads its counties and zones. Turn on the offices to poll and relay, and make one primary. **Pause** an office to stop it for now, or **Remove** it: an office nothing has used yet is deleted; one with alerts, products or reports on record is taken off the list with its history kept, and adding the code again brings it back. Either way its still-active alerts leave the map and home page right away and nothing new is posted for it (existing Slack posts still get marked when they expire). Removing the primary office makes the next one primary.
2. **Slack Streams → Delivery Configuration:** choose the delivery method:
   - **Bot token (recommended):** posts are edited in place when alerts are updated, canceled or expire, with a threaded reply. Map images are uploaded to Slack.
   - **Incoming webhooks (fallback):** for workspaces that can't install an app. Updates become new posts. Map images only appear if `PUBLIC_BASE_URL` is reachable from the internet.

   Download the app manifest from that section, create the app at `api.slack.com/apps` → **Create New App → From a manifest**, and install it. Then paste the `xoxb-` token and press **Verify**.
3. **Slack Streams → CWA Streams:** **NWS alerts** (plus HWO/FTM/PNS if ticked), **Local Storm Reports**, and **unconfirmed spotter reports**. Streams can share a channel or use separate ones.
   - For each stream, set the channel ID (bot mode) or webhook URL (webhook mode), and optionally which alert types to include.
   - **Split by CWA** (FR-151): tick it on a stream to give each selected CWA its own channel (or webhook) for that stream, e.g. `#bmx-warnings` and `#hun-warnings`. A CWA left blank uses the stream's channel, so you can split just one office out. Alerts and text products go by their issuing office, LSRs by the reporting office, and spotter reports by the alert they were filed from, else the CWA their location is in. Updates and cancellations always edit the post where it was first made.
   - **Send test** checks the connection: on a split stream it posts to the stream's channel and to each CWA's own.
   - **Links on each alert post:** the NWS hazard page (while the alert is live), IEM's copy of the product text, IEM's VTEC event page, and for tornado, severe thunderstorm, flash flood, marine and dust storm warnings **IEM Cow** (how the office's warnings verified against storm reports over the warning's hours).
4. **Slack Streams → National Streams: SPC outlooks & discussions** (FR-57). It posts any SPC Day 1–3, Day 4–8 or fire weather outlook, and any Mesoscale Discussion, that **overlaps a selected CWA**.
   - Each outlook day is one post with a map of the risk areas over your CWA. Later issuances edit that post, with a thread reply only when the risk over your CWA changes.
   - Tick which products to include, and optionally raise the minimum Day 1–3 risk; the default "General thunderstorms" posts any overlap.
   - SPC watches already arrive on the alerts stream, through your local office.
5. **Re-posting:**
   - On **Status**, tick active NWS alerts or current SPC outlooks/discussions and press **Re-post selected as new**, or use the **Re-post all … as new** buttons.
   - **Slack Streams → Re-post everything as new** does all active NWS alerts and all current SPC products over your CWAs in one go.
   - Each becomes a fresh Slack message, handy when the original has scrolled away.
   - In bot mode, later updates, reissues, cancellations and expiries edit **every** copy, and the threaded reply goes on the newest.
   - If a closing edit (EXPIRED/CANCELLED) fails, the minute-by-minute sweep retries it, at most every 10 minutes, for up to 6 hours.
   - **From the history:** Status → **Alert history** lists alerts that have ended, for your selected CWAs (search by date, type, area or event ID). Tick some and press **Re-post selected from history**. Each goes out once, headed "📜 From the alert history … not in effect" with when it ended. It carries the alert's last full text and a map of its area without radar (which would be today's). Nothing later edits it.
6. **Turning a stream on baselines it:** alerts that are already active are *not* posted, only changes from then on. To post the current ones anyway, use **Post all active now**. If alert polling is down for longer than `RELAY_DOWNTIME_MINUTES`, enabled streams are re-baselined in the same way, and it is recorded under Events on *Status → Errors & warnings*.

## NWWS-OI coverage

**NWWS-OI (faster warnings):** api.weather.gov usually shows a warning a minute or more after the office issues it (one to three minutes measured on QA, 2026-12-06). NWWS-OI, the NWS's real-time wire, pushes it within seconds. In **Config → Polling**, open the **NWWS-OI** section, tick *Use NWWS-OI*, enter your NWWS-OI username and password (stored encrypted, like the Slack token) and save. The `nwws` service picks the change up within a minute; the same page shows whether it's connected and, for recent warnings, how much sooner they came than the API's copy.
- **What comes from NWWS-OI:** your CWAs' warnings, watches and advisories: every product that carries a VTEC code. That's the short-duration warnings (tornado, severe thunderstorm, flash flood, extreme wind, snow squall, dust storm, special marine) and the statements that update or cancel them; tornado and severe thunderstorm watches (from the office's watch county notification); and the winter, wind, heat, cold, fog, smoke, flood, fire weather, coastal, beach, marine and tropical products. Alerts without a VTEC code, such as Special Weather Statements and Air Quality Alerts, stay on the API.
- **Alerts in several parts:** a product often splits one advisory into parts, one per group of zones with the same wording, and the API publishes each part separately. The app now treats the parts as one alert: its area on the map and in Slack is all of them together, and it ends only when every part has ended. Its text is every part's from NWWS-OI, and the latest part's once the API's copy has arrived. That applies whichever feed brings it.
- **Text products from NWWS-OI too:** your CWAs' Local Storm Reports, Hazardous Weather Outlooks, Free Text Messages and Public Information Statements, the National Water Center's Area Hydrologic Discussions, and SPC's Mesoscale Discussions. Each is stored and relayed as soon as it's issued, exactly as a polled copy would be. While NWWS-OI is connected, their API polls only run as a backstop: storm reports and MDs every 10 minutes, the rest hourly. A copy the poll finds that NWWS-OI already gave (same product, office and issue time) isn't fetched or stored again. The graphical HWOs aren't on NWWS-OI and keep their usual poll.
- **The API is the fallback.** It keeps polling either way. When it brings a message NWWS-OI already posted, that post is edited in place with the API's fuller text: no second post, no thread reply (with webhooks, which can't edit, the first post just stands). Anything NWWS-OI misses, and everything while it's off, down, or the login doesn't work, is posted from the API as before.
- **Accounts:** apply on the NWS's NWWS-OI page (weather.gov/nwws). An account unused for a long time can expire; the page then says *login rejected* and the listener tries again every 15 minutes, or straight away when you save a new password. Ask the NWS to renew it.
- **Straight to Slack:** the `nwws` service posts these itself instead of queueing them behind the worker's polls; a post that fails (Slack down, rate limit) goes to the worker's queue, which retries it. From arrival to Slack takes about 2–3 s, nearly all of it drawing the map with radar.
- **Post the text first, add the map a few seconds later** (off by default, bot delivery only): a new warning posts the moment it arrives and the map is edited in after. Updates still wait for their map, so an existing post's map never blinks out. Webhooks can't edit, so they always wait.
- **Where each post came from:** every alert post (and update reply) has a line such as *📡 Via NWWS-OI, 6 s after issue* or *📡 Via the NWS alerts API, 1 min 35 s after issue*, so a late post explains itself. Once the API's copy has edited an NWWS-OI post, the line credits both.
- Only the selected CWAs' products are used; the server can be left at `nwws-oi.weather.gov`.

## Test delivery

**Test messages:** **Config → Slack Streams → Test messages** sends a sample of any message type to its stream (or another you choose), built for the CWA you pick (default: the primary) and sent to that CWA's channel when the stream is split, for checking layout, maps, radar and destinations without waiting for real weather:
- any NWS event type, shown as new, updated, canceled or expired;
- HWO/FTM/PNS text products (HWOs, and the National Water Center's AHDs, are always fetched for the home page and map; only ticked types go to Slack);
- an LSR, including a correction;
- an unconfirmed spotter report;
- any SPC outlook or Mesoscale Discussion.

Every test is marked **TEST MESSAGE ONLY**: a large header, a bold footer, the notification text, and a red banner on the map.

Test alert posts carry the *📝 Report what you see* link too (unless it's turned off on the alerts stream). A report filed from that link is a **test report**: the page says so, and the report is saved but labelled **TEST** in the recent-reports list, on the map, in *My reports* and in the admin panel. It is posted to the spotter stream marked TEST MESSAGE ONLY. Filter them in Django admin → Spotter reports with *Is test*.

## Products and alert maps

**Radar status (FTM) and Public Information Statements (PNS):** tick them on the alerts stream to relay NWS radar outage/return-to-service notices and PNS products for your CWAs. Both are off by default.

**Alert maps:**
- Tornado-related alerts show storm-relative velocity from the nearest radar under the polygon. The post goes out at once with Level III; right after (bot delivery), a background job redraws the map with the nearest radar's newest **Level II** velocity, made storm-relative with the warning's own storm motion (*TIME...MOT...LOC*), and edits it into the post (no reply). It retries every 45 s, up to 4 times, while no Level II scan under 7 minutes old is available, then leaves the Level III map.
- Other alerts show base reflectivity: the nearest radar's for storm-based warnings, the national mosaic for watches and county/zone products.
- Extreme heat/cold alerts show no radar; instead, major cities are labelled with current and forecast temperatures (°F).
- Radar imagery comes from the Iowa Environmental Mesonet (`RADAR_TILE_BASE`, `RADAR_INFO_BASE`) while its newest image is under 7 minutes old; when IEM falls behind or its tiles can't be fetched, from the NWS GeoServer (`RADAR_NOAA_WMS_BASE`), which has no storm-relative velocity, so tornado maps then show base velocity. The caption names the source. The worker needs outbound access to both. If no radar can be fetched, the map goes out without it.

## Polling and rate limits

**Poll intervals:** **Config → Polling** shows how often each feed is checked (NWS alerts 30 s, LSRs and SPC MDs 120 s, SPC outlooks 120 s, HWO/FTM/PNS 900 s, expiry check 60 s by default) and lets you change them live, within per-feed minimums. **Fetch now** starts a feed at once, whatever its interval (surface observations and river gauges too, even if no one has their map layer on), e.g. to pick up a fix straight after a deploy. The `*_POLL_SECONDS` env values are only the defaults. Map images use OpenStreetMap tiles (`MAP_TILE_URL`), so the worker needs outbound access to the tile server.

**Rate limiting / upstream health:**
- **Status → Upstream APIs** shows, per API (NWS, SPC, IEM radar, Slack, the geocoders, and any other API called in the last hour), the last hour's calls, OK and not-modified responses, **429 rate limits**, server errors, other errors and timeouts.
- A 429 pauses calls to that API for its `Retry-After` (60 s if none is given, at most 15 minutes), and the scheduler skips the feeds that use it until the pause ends.
- Each pause is written to Events on *Status → Errors & warnings* and to the worker log.
- An **HTTP 403** from a public data feed means the source's CDN is refusing this server's address (SPC's has done this to some hosting providers' addresses). Retrying would only keep the block going, so the API is paused for 30 minutes, then 1, 2 and up to 4 hours for each block in a row. A successful call resets the count. Status → Upstream APIs counts these as *Refused (403)*, and Config → Polling shows the pause.
- **Status → Rate limits hit** keeps count for about a year: for the last 24 hours, 7 days and 30 days, how many times each outside API answered 429 (including the geocoders, placefile servers and photo links), and how many times this site turned a person away over one of its own limits. Those limits are each person's report-form location look-ups and My places look-ups per minute, and reports sent per hour, set in **Config → Reports** (defaults 30, 30 and 30). Each row shows when the last hit was and its detail: the API call, or the user name of the person turned away. A site limit that's never been hit still shows, with 0.
- The expiry check calls no outside API.

## SPC outlooks and discussions

**Where SPC outlooks and MDs come from:** **Config → Polling → SPC outlooks and Mesoscale Discussions** sets a preferred source and a fallback: the Iowa Environmental Mesonet (IEM), then SPC itself (spc.noaa.gov), by default. IEM republishes the same outlooks and MDs. SPC's CDN refuses servers that ask it too often, so SPC is asked as little as possible: its outlook files are checked every poll from 15 minutes before to 45 minutes after each scheduled issuance, and otherwise once an hour per outlook (for an unscheduled update). With NWWS-OI connected (above), each MD arrives from it within seconds (product SWOMCD), and the MD poll runs only every 10 minutes as a backstop; while NWWS-OI is down, it runs every poll. The fallback is used only when the preferred source fails, for example while SPC refuses this server (above), and a feed whose sources are all paused waits. Each outlook's or MD's links still go to SPC's pages. From IEM, outlooks arrive a few minutes after issuance, have no forecaster name, and are drawn in SPC's usual colors. IEM is asked for outlooks at most every 5 minutes, and only when SPC's schedule says a new one is due. Config → Status shows which source the last poll used.

**SPC outlooks in Slack:**
- **One post per Valid period:** an issuance with a new Valid time (e.g. the 01Z Day 1 after the 20Z) is a new post, and older posts are left as they were.
- **Updates:** if SPC re-sends or corrects a product for the same Valid period, that post is edited and gets a "🔄 Updated by SPC" thread reply. The reply is also shown in the channel when the risk over your CWAs changed.
