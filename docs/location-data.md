# APRS, FCC data, geocoding, and people positions

[Manuals](manuals/README.md) · [Installation](installation.md)

[APRS setup](#running-the-monitor) · [FCC downloads](#license-downloads) · [Address fixes](#address-corrections) · [People positions](#people-positions)

## APRS

APRS station positions (FR-9, FR-167 to FR-173) come from APRS-IS through an **APRS monitor**: a separate service, from the same image, with **its own database**. The app never stores raw APRS data; it asks the monitor for the stations in view.

**Receive-only.** The monitor logs in to APRS-IS with the read-only passcode (`-1`) and only ever sends its login line and `#filter` updates (server commands). It never transmits, acknowledges or replies to anything. APRS is public and unauthenticated (anyone can send packets as any callsign over the internet), so the map labels stations "via APRS" and marks positions only heard over the internet.

### Running the monitor

Two ways; the app talks to it over HTTP with a site key either way.

**In the stack** (simplest). Add one line to the env file and deploy:

```
COMPOSE_PROFILES=aprs
```

That's all: `aprs-migrate` creates a database named `aprs` (`APRS_DB_NAME`) on the stack's Postgres server, with PostGIS, and its tables; `aprs-listen` and `aprs-api` start. The app finds the monitor at `http://aprs-api:8000`, and both sides work out the same site key from `DJANGO_SECRET_KEY` (a one-way hash of it, registered as site `this-stack` on every deploy, so changing the secret key just works). Nothing to copy between them.

**On a separate server**, for when APRS data should live on a bigger machine: copy `docker-compose.aprs.yml` there, put an `.env` beside it with `APP_IMAGE` (the app's image) and `APRS_DB_PASSWORD`, then `docker compose -p aprs-monitor -f docker-compose.aprs.yml up -d --wait`. It runs its own PostGIS (tuned for disposable, write-heavy data) and publishes the API on `APRS_BIND:APRS_PORT` (default `127.0.0.1:8090`); put your reverse proxy with HTTPS in front. Create a key there with `docker compose -p aprs-monitor -f docker-compose.aprs.yml exec aprs-api python manage.py aprs_add_site <site name>` (it prints `APRS_MONITOR_KEY=aprs_…` once) and set the app's `APRS_MONITOR_URL=https://<your monitor>` and `APRS_MONITOR_KEY`; these always win over the in-stack defaults.

**Several sites, one monitor.** Run `aprs_add_site` once per site (e.g. dev and prod); each sends its own area and settings and only ever gets stations inside its own area. `aprs_sites` lists them, `aprs_add_site <name> --rotate` replaces a key, `aprs_remove_site <name>` removes one.

**The monitor owner's limits** (in the monitor's env, no site can go past them): `APRS_MAX_RETENTION_HOURS` (default and most 72), `APRS_SIZE_CAP_GB` (default 5), `APRS_MAX_AREA_KM2` (default 3,000,000), `APRS_IS_SERVER` (default `rotate.aprs2.net:14580`), `APRS_IS_CALLSIGN` (**required**: your callsign, the login name; any real callsign works for a read-only login. APRS-IS servers refuse `N0CALL`, so until it's set the listener waits and Config → APRS says so; change it, then recreate only `aprs-listen`).

### Setting it up

**Config → Map → APRS** (admin site):

1. Tick **Use APRS**, leaving **Measure only** on, and save. The monitor notices within seconds: while no site has sent it an area it checks every 10 seconds (*Check for new settings while idle*, 5 to 300 seconds; with several sites the shortest wins, and `APRS_IDLE_SECONDS` in the monitor's env is used until any site sets it). The app sends the monitor your area (the selected CWAs plus the margin, default 150 km) and the monitor starts listening. This also happens every 5 minutes (Config → Polling → *APRS monitor sync*), so a restarted monitor catches up; the **Monitor** section says whether it's *In sync*.
2. After a while (an hour is plenty), **What's in the feed** shows packets per hour by kind of station and packet type, how many history rows full history would write, and an estimate of the space 72 hours would take.
3. Choose what to keep for each kind (full history, last position only, or nothing), the history mode and how long to keep it, then turn **Measure only** off. While it's on, the map's APRS stations layer stays empty and says why under it in Layers.
4. Under **Map**, choose **Who shows** (everyone; everyone except weather stations, digipeaters and gateways, the default; registered users; or net participants) and whether the **APRS stations** layer is on by default. With *registered users* or *net participants* the layer is shown only to people who are signed in, since it would otherwise tell anyone which callsigns belong to this site.

The map then shows stations by kind (🚗 moving, 🏠 fixed, 📡 iGate, 📶 digipeater, 🌡 weather, 🔷 object, and more by symbol), with the callsign beside them when zoomed in. A Mic-E **emergency** pulses red (priority: amber). Each popup gives the symbol, Mic-E status, frequency, tone and offset, comment, when and how it was heard (on RF via which iGate, or internet only), the radio or software, an aprs.fi link and **Trail**.

### Live location and messages

**APRS as live location (FR-174).** While APRS is on, each person can tick *Use my APRS position as my live location* in Places → Location tracking, for their own callsign: any SSID, or the ones they list (e.g. `9, 7`). The app sends the list of followed callsigns to the monitor with its settings (at once when someone changes theirs), and the monitor always keeps those stations' last positions inside your area, whatever the store choices and even with Measure only on; outside the area they aren't heard, so tracking by APRS stops there. Every 20 seconds (Config → Polling → *APRS live locations*, at least 15) the worker asks the monitor for them and records each person's newest position into their live dot and location history, signed in or not, with the usual record mode, age colors, retention and visibility; their popups and trails say *via APRS*. Positions heard on RF are preferred over internet-only ones (an RF position up to 2 minutes older wins), and **Config → APRS → Live location** can ignore internet-only positions altogether. Deliberately vague positions (APRS position ambiguity of 10 minutes or more) aren't used. A position from the person's device in the last 2 minutes wins over APRS, Home and Work keep them at their saved place, and Offline becomes Mobile when they're heard. Profile callsigns are unique per account but not verified against the FCC (that comes with the ULS sync), as with net check-ins.

**APRS messages and bulletins (FR-175 to FR-177).** Receive-only like everything else: nothing is answered or acknowledged, so senders' radios report messages as not delivered. Set them up in **Config → APRS → Messages and bulletins**:

- **Watched callsigns** (e.g. the club call): messages addressed to them, sent from anywhere, exact SSID or any. Each has *who sees them* (administrators; net managers; net control; or all registered users) and an optional Slack channel.
- **Personal messages:** each person can choose *APRS messages: to me / from me / both* in Places → Location tracking, for their own callsign and the same SSIDs as live location. Only they see them; messages to them also come as a Slack direct message from the app when they've linked Slack.
- **Bulletins** (`BLN0`–`BLN9`, `BLNA`–`BLNZ`, groups like `BLN1ARES`) from senders last heard in your area, or watched; optionally only some groups, or ignoring some; shown to all registered users and/or posted to a Slack channel. NWS bulletins relayed over APRS are skipped (the app gets NWS directly).
- **Retention:** the app keeps its copy 30 days by default (1 to 365), deleted nightly; the monitor keeps them for its retention (at most 72 hours).
- **Mic-E emergencies:** *Highlight on the map and post to Slack* posts once an hour per station reporting Emergency or Priority, to the channel you choose.

The monitor's APRS-IS filter grows to ask for these from anywhere: `g/` (messages addressed to watched or opted-in callsigns, and `BLN*` when bulletins are on) and `b/` (what opted-in people send). Every 30 seconds (Config → Polling → *APRS messages and bulletins*) the worker files what the monitor kept. They're on the **APRS msgs** page (top bar, for people with something to see) and, while a net is open, in the net page's checklist panel (last 2 hours). Slack channels take a channel ID (`C0123ABCD`) or `#name`, and need the Slack bot (Config → Slack); webhook delivery can't choose channels or send direct messages.

### Weather and coverage

**APRS weather and telemetry (FR-178).** APRS weather stations, CWOP included, report wind, gusts, temperature, rain (last hour, 24 hours, since midnight), humidity and pressure. **Config → APRS → Weather and telemetry**: *latest reading only* (default; one row per station), *with history* (a row per station at most every 10 minutes, for 24-hour charts in the popups) or off. The **APRS weather** map layer shows a temperature label and a wind arrow (pointing where the wind blows) for each, readings in its popup; off by default, or on by default if you choose. *Keep telemetry* stores each station's latest telemetry (mostly digipeater and iGate battery voltage and solar charge), decoded with its own PARM / UNIT / EQNS / BITS definitions, shown under the station's popup once *Trail* is clicked.

**APRS power and coverage (FR-179).** Signs of *possible* power outages and lost APRS coverage, never confirmed. The monitor learns each station's usual time between packets and its supply voltage (telemetry, or "13.8V" in a comment), and every 5 minutes works out: **low voltage** (at least the drop, default 1 V, below its normal; by time of day for solar sites), **on battery** (a telemetry bit named AC / MAINS / PWR / GRID / POWER off, or a keyword such as ON BATTERY in a comment or status), **silent** (a home, weather, digipeater or iGate station, or one you always watch, not heard for 3 times its usual interval and at least 30 minutes), **possible outage** (3 or more silent stations within 15 km, at least 40% of the usual stations there) and **iGate silent** (the RF stations it passed on lose coverage). If stations stop everywhere at once, or nothing is heard for 5 minutes, it's our feed: Status → *aprs_coverage* says so and nothing is reported. Shown on the **APRS power and coverage** map layer; new possible outages and silent iGates are posted once to the Slack channel you choose (again after 6 hours if still there). **Config → APRS → Power and coverage** chooses the signals, the drop, the cluster size, the silence multiple, the keywords and stations to always watch. What it learns is kept in the listener's memory, so after a restart it needs about a day to learn each station's normal again.

### Disk and backups

The monitor keeps at most 72 hours. History is kept in hourly partitions dropped whole as they age out; a station gets a history row only when it moves more than 50 m or every 10 minutes. Raw packets are never stored (the last 500 are held in memory for *Recent packets*). Rough sizes for 72 hours of full history: one CWA about 100 MB, a busy severe-weather day about 450 MB, several CWAs about 1.8 GB, the whole US 5 to 9 GB. Over `APRS_SIZE_CAP_GB` the monitor drops the history and keeps last positions only for 24 hours, and Config → APRS says so.

The APRS tables are **unlogged** (no write-ahead log, so they don't add WAL churn to a shared Postgres): after a crash, though not a normal restart, they come back empty and refill within minutes. Everything can be rebuilt by listening again, so **leave the `aprs` database (or the separate server's volume) out of backups**; back up only the app's database.

## FCC ULS data (amateur and GMRS)

Amateur radio licenses, and GMRS licenses if you choose, come from the FCC's Universal Licensing System (FR-24 to FR-26, FR-10): callsign, licensee, operator class (amateur), expiry and mailing address. They're public FCC records. It's **off by default**; turn it on in **Config → Map → FCC ULS Data**, then tick amateur, GMRS or both.

### License downloads

**What it downloads.** The FCC only publishes national files:
- **The full file** (`l_amat.zip`, about 190 MB) is loaded weekly by default, and only when the FCC has a newer one.
- **Daily change files** (a few KB each) are applied in between.

Every active license in the country is kept: about 820,000 rows, roughly 300 MB in the database.

**GMRS** works the same way, with its own files (`l_gmrs.zip`, about 57 MB, and daily `l_gm_<day>.zip`). That's about 490,000 more licenses, roughly 175 MB more. Turning a service off removes its licenses at the next hourly run. Changing which states are mapped never needs another download. A full load takes under a minute.

The FCC publishes once a day and rate-limits its file server, so the job asks it **once a day**: it runs hourly (Celery beat), but asks the FCC only at the first run after 16:00 UTC, when that day's files are out. Each check is one request per new file. The day's new daily file is worked out from the date and downloaded directly. The full file's date is checked only when it's due (weekly). That's one request a day per service, plus two a week for the full file. More than 6 days behind, it loads the full file instead. Every run does up to 20 minutes of geocoding, showing its progress on the Jobs panel as it goes. Addresses with a fix aren't geocoded: their fix is applied directly. If the worker is restarted mid-run (a deploy does that), the run is marked *Interrupted* and the next one carries on; the job lock frees itself within 30 minutes. *Stop* on the Jobs panel ends a run after its current batch, and *Release a stuck job* frees one at once. How long a geocoding run may take is a setting (default 20 minutes).

The **ZIP code centers**, the fallback location for anything not found and for PO boxes, are Census data, loaded by their own hourly Census job if they're missing (status in Config → Reports).

Requests to the FCC are spaced a second apart. If the FCC answers "too many requests", nothing more is asked until its cooldown ends; Config → Status shows it under *FCC ULS files*. *Run now* always asks, unless a cooldown is running. `manage.py uls_sync` runs the same by hand (`--full`, `--daily`, `--geocode`, or `--file l_amat.zip` for a file you've downloaded; the service and kind follow the FCC's file name, or give `--service gmrs` / `--daily-file`). `ULS_BASE_URL` points at the FCC's files.

**If the FCC refuses your server (HTTP 403).** The FCC's file server sits behind Akamai, which turns away some hosting providers' address ranges; the run then says *The FCC is refusing this server's address*, and the app stops asking for a while (30 minutes, doubling up to 4 hours). Load the files by hand instead: download `l_amat.zip` (and `l_gmrs.zip` if you keep GMRS) on another computer from `https://data.fcc.gov/download/pub/uls/complete/`, then upload it in **Config → FCC ULS Data → Load a file by hand**. It goes up in small pieces, so your reverse proxy's request size limit needn't change, is checked and loaded in the background, and shows under Jobs. Daily change files (`uls/daily/l_am_mon.zip` …) can follow, oldest first. Set *Get the files* to **By hand only** so the hourly job stops asking the FCC; it keeps geocoding. Uploads are kept in the media volume until loaded (unfinished ones are deleted after 6 hours). You can also ask the FCC to unblock your address, quoting the *Reference #18…* from its Access Denied page.

### Geocoding

**Geocoding.** Only the states you choose are placed on the map. The default is your NWS offices' states; you can also choose every state. Addresses are looked up in this order:
1. an administrator's fix;
2. the cache: an address is looked up once, whatever its spelling, so a refresh only looks up new and changed addresses;
3. the US Census batch geocoder;
4. OpenStreetMap Nominatim for Census misses, if you turn it on (at most 300 an hour, since its policy discourages bulk use);
5. the ZIP code center, marked approximate. **Load the ZIP code centers** in Config → Reports first.

PO boxes, however they're written (PO Box, P.O. Box, P O Box, P. O. Box, Post Office Box, POB), are never sent to a geocoder. They go straight to their ZIP code center.

A typical state takes a few minutes the first time.

### Address corrections

**Address problems** (Config → Map → Address problems) lists addresses the geocoders couldn't place, and PO boxes whose ZIP has no center, one row per address, filterable, with CSV export. For each you can:
- correct the address (it's looked up and shown on a map before saving);
- pin it on the map: click the spot, or paste coordinates copied from Google Maps (right-click the spot there and click the numbers to copy them);
- accept the ZIP center;
- leave it off the map.

A fix is kept by the address as filed with the FCC, so it comes back on every refresh until the licensee corrects it there. The list sorts by any column and comes in pages (50, 100, 200 or 500 addresses a page; *All on this page* ticks a page's worth). You can tick rows to **ignore** them (off the list, nothing else changes; *Show ignored* brings them back) or to **pin them all to one place**, such as a post office, found by typing its address or clicking the map.

**Looking addresses up with another geocoder.** On Address problems, tick addresses and choose *Look up ticked with*: Geocodio, Geoapify, the US Census, **Photon** (OpenStreetMap data like Nominatim, but forgiving of typos and loose spellings; no key or account), OpenStreetMap Nominatim (Photon and Nominatim at most 100 a time, as they allow one request a second) or the local TIGER geocoder (when loaded). Up to 500 at once, in the background; the result is under Jobs (*Manual lookup*). What's found goes into the geocode cache like any other answer, so it's never asked again, and those licensees move on the map and leave the list; a miss changes nothing. Addresses with a fix and PO boxes aren't sent. **Geocodio** (US addresses, rooftop-level) is free for 2,500 lookups a day, and its terms let you keep the results: make an account at geocod.io, create an API key, and paste it under Geocoding in Config → FCC ULS Data (stored encrypted). Lookups stop at the daily limit set there (2,500 by default; 100, 500 or 1,000 to keep some back), counted per UTC day. **Geoapify** (OpenStreetMap plus other address data) is free for 3,000 lookups a day, commercial use included, with credit: make an account at geoapify.com, create an API key, and paste it beside Geocodio's (limit 3,000 by default, or 500 or 1,000). The map's operator pop-ups say *Powered by Geoapify* for addresses it found. Only building-level matches with confidence 0.8 or better, near the filed ZIP, are kept. `GEOCODER_GEOAPIFY_URL` points at its API (default `https://api.geoapify.com/v1`). `GEOCODER_GEOCODIO_URL` points at its API (default `https://api.geocod.io/v2.2`), and `GEOCODER_PHOTON_URL` at a Photon server (default komoot's public one, `https://photon.komoot.io`, which asks for fair use; you can run your own). Photon answers are kept only at house level, in the US and near the filed ZIP code.

**Moving fixes between sites:** *Export all fixes* on the Address problems page (JSON, or CSV for editing in a spreadsheet), then *Import fixes* on the other site; it takes either. Fixes are matched by the address exactly as filed with the FCC, which every site sees the same. Choose what happens when a fix exists on both: newer wins (recommended), keep this site's, or use the file's. Rows written by hand (CSV rows, or JSON objects in a `fixes` list) can give `callsign` instead of `address_key`, with `fix` (correct, pin, zip, hide or ignore), and `corrected_address` or `latitude` and `longitude`. To fix an address that was found but put in the wrong place, open the license by callsign there, or use *Correct location* in the map popup (administrators, when `ADMIN_BASE_URL` is set).

### Callsign checks and map layers

**Callsign checks.** With the FCC data loaded, every callsign the app shows (profiles and the directory, net rosters, storm reports and the report log, and map pop-ups) gets a mark, for everyone who sees it: ✅ an active license, ❌ canceled, expired, terminated or no license on record, ‼️ pending legal status or termination pending (the nearest the FCC data comes to a suspension; enforcement actions aren't in it), and ⏳ in place of ✅ for a license expiring soon (within 30 days by default; *Callsign checks* in Config → FCC ULS Data sets 60, 90 or off). Hover for details. On the map, APRS stations, storm reports and net stations whose callsign is ❌ or ‼️ carry it as a small badge on the marker. A service you don't keep gives no mark. The newest inactive license per callsign is kept alongside the active ones, so the first full load after upgrading adds them. When the first or last name on a member's FCC license isn't in the name they registered with, their profile shows the FCC's name under theirs, for a person to judge.

**The map layer**, *Amateur operators (FCC)* (*Radio operators* with GMRS, with Amateur and GMRS filters; GMRS markers are teal), shows licensees from the zoom level Config sets (5 to 12, default 9, or any zoom). Zoomed out, or where a view holds more than 3,000 operators, they're grouped into count bubbles; click one to zoom in. That works even with every state geocoded. Popups show the mailing address with a Google Maps link. For a PO box, the link is *Find the post office*, a search for "City, ST ZIP Post Office"; it's on Address problems, the fix page and the pin-several page too. Zoomed out, operators are grouped as Config chooses:
- **Shaded areas** (default): counties, then ZIP codes from a zoom you set, shaded by how many operators each holds, then single markers from another zoom you set. Click *Load the boundaries* once first. That's the Census county and ZIP code files, about 80 MB downloaded and about 115 MB stored; `ULS_COUNTY_URL` and `ULS_ZCTA_URL` point at them. Until they're loaded, count bubbles are used.
- **Show as** (administrators only, on the map): under the layer in the map's Layers panel, administrators can override the zoom rules: *Counties*, *ZIP codes* or *Single operators* at any zoom (up to 25,000 a view). Each administrator's choice is kept in their browser.
- **License counts** (public site, Statistics → Licenses; public whenever the FCC data is on; the tables sort by any column): active amateur and GMRS licenses by county and by district, with a CSV download. It needs the county boundaries loaded, and counts only the geocoded states.
- **Count bubbles.**
- **Off:** single markers, at most 3,000 per view. Config also sets:
- who sees it (signed-in users by default, everyone, or administrators only);
- whether it's on by default;
- whether ZIP-center-only operators show.

**Job monitoring** is on the same Config page:
- every run's duration, result and counts, including geocoding errors and what's still waiting;
- a per-state table;
- *Run now* buttons.

### Local TIGER geocoder (optional)

For a server with room to spare (each state's data takes about 1–3 GB, the biggest 5–8 GB), addresses can be looked up locally instead of by the US Census service: no outside calls, no rate limits, and it keeps going when Census is slow. Leave it out on small servers; nothing changes there.

1. Add `tiger` to `COMPOSE_PROFILES` in the env file (e.g. `COMPOSE_PROFILES=tiger`, or `aprs,tiger`) and deploy. The `tiger-setup` service creates a database named `tiger` (`TIGER_DB_NAME`) on the stack's Postgres server with the TIGER geocoder extension (in the database image, `docker/db`; pinned to 2025.2). It sets that database's search path to include the geocoder's schema, and runs again harmlessly on every deploy.
2. **Config → FCC ULS Data → Local TIGER geocoder → Load**: downloads and loads the TIGER/Line data for the states chosen under Geocoding (the nation tables first), one state at a time, in the background. Progress is under Jobs; Stop takes effect after the state it's on, and the next Load carries on from there. Each state's downloads (under `TIGER_STAGING`, the container's temporary folder by default) are deleted once it's loaded. From the command line: `docker compose exec worker entrypoint manage tiger_load` (or name states: `… tiger_load TN KY`).
3. Under **Geocoding**, pick **Local TIGER geocoder, then US Census for its misses** and save. Addresses already placed at a ZIP code center in a newly loaded state are looked up again.

Census publishes new TIGER/Line files each year; when a PostGIS upgrade moves the TIGER year on, the panel says so and **Reload everything** brings the data up to date. To take the component out, remove `tiger` from `COMPOSE_PROFILES` (the geocoder setting goes back to US Census) and drop the `tiger` database if you want the space back.

## People positions

Config → Map → **People positions** turns on a map layer and GR placefile of where people probably are (FR-183): each person's newest APRS, Spotter Network or app position from the last 2 hours (1–3 in Config), else their Home (members who allow it in Places → Home & Work), else their FCC license address. The layer's Show choice defaults to *Everyone* (licensed or not: the newest of Spotter Network, APRS and the app, else Home, else their callsign's FCC address), *Everyone heard from in the last 24 hours*, or one group: licensed, amateur, GMRS or no license. Everyone shows FCC addresses at any zoom (at most 100,000 a view by default; Config can set no limit, which is slow with over a million licenses), and its placefile has no distance limit. A member whose app status is Home or Work counts as there as of when the app last saw them. It's off by default, and for administrators only unless you widen it.

- **Spotter Network:** add Spotter Network's GR placefile as a live URL placefile (Config → Placefiles), with your Spotter Network application ID if you have one: that feed includes spotters' email, phone and callsign when they share them, which is how they're matched to members (callsign, then email, phone, name). The layer only reads the site's stored copy; it's refreshed at the placefile's own refresh time while anyone uses it.
- **APRS** needs the APRS monitor (above); **FCC addresses** need the FCC ULS data; licensees whose address isn't located (states not geocoded, or not yet) are placed at their ZIP code center, which needs the ZIP code centers loaded (Config → Reports).
- **Placefile links** are in each allowed person's Places → Placefiles for GR2Analyst, one for everyone, one for the last 24 hours, and one per group (licensed, amateur, GMRS, no license). Home and FCC addresses are included only near where GR2Analyst is looking (50 miles by default, at most 5,000 people).

**Who's inside an alert** (FR-184): every active alert's pop-up lists the people (from this layer, when it's on), members' Home and Work (those who allow their Home here) and place-list places inside its area. Include a public place list in Config → Place lists (*Include in alerts*); members include their own lists on each list's page. To list them in the Slack alert posts too, tick *Alert lists → List them in the Slack alert posts* on the People positions page (off by default: everyone in the channel sees the names). **My Alerts** on the home page shows the alerts and outlooks where the app thinks each signed-in person is (their newest position; after an hour, or their own limit, their FCC license address, else their Home or Work). Members choose in Places → Location tracking which alert types send them a Slack direct message when they're inside one (Tornado Warning by default; needs bot delivery and a linked Slack account), and can turn on pop-up notices for new My Alerts and APRS messages. To try all of this, make a **test warning** in Config → Slack Streams → *Test warnings*: center the map on an address, a member's callsign or coordinates and click the corners of the area (or leave it undrawn for a storm shape around that spot), then pick an alert type and length, and whether only you or everyone signed in sees it; it's marked TEST everywhere and can optionally be posted once to the alert channel. The list beside it says whether you're inside and will get the direct message and pop-up, or why not. Direct messages land in the Slack app's Messages tab: if your app was made from an older manifest, download it again (Config → Slack Streams → Delivery) and paste it into the app's settings to turn that tab on.

**Slack alert cards** (FR-185): alert posts come as a card with a bar in the alert type's color, the key facts in two columns and buttons (*Open on map*, *Who's inside*, *Report*, *NWS text*). The map buttons link to `PUBLIC_BASE_URL/?alert=<id>`, so set `PUBLIC_BASE_URL`. In Config → Slack Streams → *Alert cards* you can go back to the **Classic** layout, show watches and advisories with a thumbnail map, allow members to be @-mentioned when they're inside (each member opts in under Places → Location tracking), and start chosen alert types with @here. The buttons only open links, so the Slack app needs no interactivity set up. A card's map can't be an uploaded Slack file (Slack doesn't show those inside the colored bar), so with the card layout alert maps are published at `PUBLIC_BASE_URL/relay-maps/…`, as webhook posts' are, and Slack must be able to reach that address; they're deleted after 60 days. Who's inside comes last on a card, so a long list folds under Slack's *Show more*.
