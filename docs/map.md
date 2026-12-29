# Live map and radar

[Manuals](manuals/README.md) · [Installation](installation.md)

[Map controls](#map-controls) · [Layers](#layers-and-filters) · [Playback](#playback) · [Radar](#radar)

## Map controls

The home page shows a live map between the **Active alerts** and **Recent reports** panels. It draws:

- active alerts in the NWS colors and styles used on the Slack maps (Config → Map → Event types);
- storm reports colored by hazard: spotter reports as dots (🎓 for trained spotters; ✓ when net control relayed it to NWS; rejected ones aren't shown) and NWS Local Storm Reports as diamonds (official, never marked unconfirmed);
- the selected CWA outlines;
- repeaters that have a location (Data admin → Repeaters), as small **R** markers; the popup says when each was **last used**;
- optional radar, off by default (see below).

The **Recent reports** panel lists the same reports. Its **Filter** sets which reports both the list and the map show: the time window (1–48 h, default 24), spotter reports and/or NWS LSRs, hazards (LSR types that aren't one of the spotter hazards, like snow or heavy rain, are under *Other (NWS)*), trained spotters only, and whether to include test reports.

**Legend:** lists the alert types, spotter-report hazards and LSR types in the part of the map you're looking at (it updates as you pan and zoom), plus the SPC outlook's categories when that layer is on. Click a type to hide it (it's struck through), click again to show it; **Show all** brings everything back. Hidden types are remembered along with the other map choices (see *Display settings* below), on the home page and the net control map separately. Clicking a hidden item in the Active alerts or Recent reports panel shows its type again.

**Arranging the panels** (home page and net control): drag the border between two panels to resize them (or focus the border and use the arrow keys). **–** in a panel's corner minimizes it: a side panel becomes a thin labelled strip, a bottom one a title bar, and the map takes the space; click the strip (or **+**) to bring it back. **⤢** on the map fills the page with it (again, or Esc, to go back); **⟲** resets the layout. **Auto-hide** (⇤ on the left sidebar, ⇥ on the right, ⤓ on the bottom bar) hides that whole sidebar or bar and gives its room to the map; a slim tab with its name stays at that edge. Point at the tab (or tap it) and it slides out over the map; it slides away when you move off it, click elsewhere or press Esc. **📌** turns auto-hide off. Not on phones, where the panels are stacked. Each page's layout is remembered (see *Display settings* below). On phones, where the panels are stacked, minimize folds a panel to its title. Minimized panels keep updating in the background. The map's **Layers** tool (layers, radar, base map, drawing order, refresh) is its own panel at the top of the right-hand column, so it never covers the map's radar caption or legend; it starts minimized to a title bar, and click it to open. A scale in statute and nautical miles sits at the map's lower right.

**Display settings** (FR-84): map layers and style, radar choice, hidden legend types, the Recent reports filter and panel layouts are saved with the person's account, so they follow them to another phone or computer. A copy is also kept in each browser so pages draw at once. On their profile, under *Display settings*, a person can switch to keeping them on each device only, or **Reset to defaults**, which clears them on every device the next time each one loads a page. Nothing to configure.

**SPC outlook:** tick *SPC outlook* in the Layers box and pick a view: Day 1, 2 or 3 categorical; Day 1 and 2 tornado, wind and hail probabilities (Conditional Intensity Group areas are drawn as dashed outlines); Day 4 to 8; or fire weather Day 1 and 2. Colors are SPC's own, and the latest issuance is shown as soon as SPC publishes it. *SPC mesoscale discussions* adds the MDs in effect, with a link to each. Both are fetched only while ticked. The Layers box scrolls when it's taller than the map.

**Alerts beyond your CWAs** (Config → CWAs, *Alerts on the live map*): the map can also show alerts from outside your selected CWAs, for context:
- *Selected CWAs only* (default): as before.
- *Everything in your CWAs' states*: no extra download (the NWS query is already by state).
- *Nationwide*: one bigger request every poll (1 to 20 MB on busy days).

Only your selected CWAs' alerts are posted to Slack, listed on Status or kept in history; the others are drawn on the map only (their popup says so), and each browser gets just the part of the country in view. Zone-based alerts (watches, advisories) need zone shapes, fetched about 60 per poll, so after switching to *Nationwide* the full picture takes roughly 15 minutes the first time; shapes are kept after that.

## Layers and filters

**Layers:** the map's **☰ Layers** button (top right) holds the layer, radar and display choices. It starts collapsed and glows briefly when the page loads so it's easy to find; open, its list scrolls inside the map.

**Layer filters** (FR-12): some layers have filters under their checkbox while they're on. All are saved with the person's display settings.
- **Alerts:** *Warnings*, *Watches*, *Advisories* and *Statements & other*. They come from the alert's VTEC significance, else its event type, else the end of its name. They also apply to the legend and to playback. The Active alerts panel still lists everything.
- **APRS stations:** *Heard within* (15 min, 30 min, 1 hour or 2 hours, or everything the server sends) and *Heard on RF only*, which hides stations heard only over the internet. Stations sending a Mic-E emergency or priority always show.
- **Storm reports:** filtered on *Recent reports*, as before.

**Placefiles** (FR-149): GR-style placefiles, the `.txt` files GR2Analyst, GRLevel3 and other GRLevelX programs read (spec: grlevelx.com/manuals/gis/files_places.htm), show in the Layers tool under *Placefiles*, each with its own on/off.
- **Site-wide (Config → Polling → Placefiles):** add a **live URL** (the server fetches it and its icon/image files, then again at the file's `Refresh`/`RefreshSeconds` or the interval you set, **but only while someone has it switched on** or it's on Slack maps: with nobody looking it's idle and not polled, and the first person to turn it on gets the last copy at once and a fresh one a few seconds later; the check runs as the *placefiles* feed on Config → Polling, every 30 s by default) or **upload a file** (static: landmarks, outlines) with its icon/image files. Per placefile: *Offer in Layers*, *On by default*, *On Slack maps* (drawn on Slack alert map images: lines, shapes, icons, text; not image textures), and for URLs *Send lat/lon* (GR-style `?version=1.2&lat=…&lon=…`, the primary CWA's center). The page shows each one's item count, skipped lines, last fetch and any error; a failed fetch keeps the last good copy.
- **Private networks:** by default the server only fetches placefile URLs (and their icons) from public internet addresses on the standard web ports, so a URL can't be used to reach the server's own network. To use, say, a GRLevelX placefile server on your LAN, tick *Allow live URLs on private networks* in Config → Polling → Placefiles.
- **Each user (Places → My placefiles):** upload placefiles from their own computer, with the icon/image files they use (matched by file name). Only they see them. Nothing in a user's placefile is fetched from the internet: icons it references by URL simply aren't drawn, and the page lists them. The per-user limit (default 10, or 0 to turn this off) is in Config → Polling → Placefiles.
- **What's drawn:** `Line`, `Polygon`, `Triangles`, `Image` (as an overlay on the textured points' bounds: right for georeferenced rectangles), `IconFile`/`Icon` (rotated, hover text), `Font`/`Text`, `Object` (pixel offsets), the old `Place:`, `Color`, `Threshold` (an item shows only while the map's visible height is within its threshold in nautical miles) and `TimeRange` (items whose range holds now, plus the newest frame that has started even after its range closed: a loop such as CIMSS ProbSevere runs a few minutes behind real time; the map is sent only that frame, not the whole loop), plus `Title`. Lines that can't be understood are skipped and counted, as GR programs do. Limits: the largest placefile is a Config → Polling → Placefiles setting (2–50 MB, default 10 MB), 50,000 items, 1 MB per icon/image file.
- **This site's data for GR2Analyst** (FR-79): each topic is its own placefile, so people add only what they want: **storm reports** (spotter reports and NWS LSRs from the last 3 hours, without test reports; add `?hours=12` to a link for another window), **repeaters**, **net stations** (checked in to open nets, where the net map shows them), **net notes and traffic** (pinned in open nets), **organizations** (each one's area, labelled, with its organization-level roles), **coordination districts** (outlines and names, the district's coordinators) and **district counties** (each county's outline and name with its county coordinators, or the district's when it has none: best zoomed in); names only, no contact details, and each also one organization per link (`?org=`) and **my place lists** (the person's own place lists and the public ones, or one list per link: points as their uploaded icon or a dot in the list's color, since GR programs can't draw emoji; areas as filled outlines; the icon sheet is at the person's private link too, since their icons can be private). Each approved user makes their own private links on **Places → Placefiles for GR2Analyst** and pastes them into GR2Analyst (*Windows → Placefile Manager → +*). A link shows what its owner may see; **Make new links** replaces them (the old ones stop working), and they stop working if the account is suspended, deactivated or removed. On **Config → GR Placefile Streams** (its own tab), choose which topics are offered, who may use them (private links only, the default, or also plain links for storm reports and repeaters, which the public map shows anyway; net stations and notes always need a private link since they show where people are), the report window and how often GR refetches. Icons and labels are generated; links use the address the program asked for, so give out links from the public site's address.

## Distress calls

**Distress calls** (FR-163 to FR-166). Signed-in, approved people can raise a distress call from **🆘** in the top bar: **PAN-PAN** (urgent: they need help, no immediate danger to life) or **MAYDAY** (grave and imminent danger to life), with an optional reason. The dialog tells them to call 911 first if life is at risk: this isn't a life-safety system. While it's open:
- they're on the home and net maps with a pulsing SOS (red) or PAN (amber) marker above every other layer, at their live position (recorded whatever the site's record mode, so it follows them), else their Home place or ZIP center;
- it's posted to Slack, with their updates, moves, an upgrade to MAYDAY and the closing in the message's thread;
- the top bar shows it, with *Send an update*, *Upgrade to MAYDAY* and *Close my distress call* (a reason is required).

**Config → People → Distress calls** (the People menu counts open ones): open calls (an administrator can close one for the person, with a reason, e.g. after reaching them by phone), the record of past calls, and settings: on or off, who sees others' calls (everyone signed in and approved, the default, or only net control, public safety and administrators), the Slack channel for the bot (threaded) or a webhook (each message on its own), and how often moves are posted (default at most every 5 minutes, after 500 m).

## Playback

**Playback** (FR-98 to FR-100). Signed-in people can replay the map over a past window: **▶ Playback** in the map's header opens a bar along the bottom of the map. Choose the last 1, 3, 6, 12 or 24 hours (or a custom start and end), **Load**, then play, pause, step or drag the slider (times in local time), at 1, 2 or 4 frames a second, looping or not. Radar, alerts and storm reports show as they were at each frame; the other layers stay live, and the live refresh leaves radar, alerts and reports alone until **Back to live**.
- **Alerts** are what was actually in effect at that moment, from the alert history: each message from when it was sent until the next one or its expiry; a cancellation or expiry ends it. Alerts beyond your CWAs (the map's wider reach) are a live snapshot only, so they aren't in playback.
- **Storm reports** (spotter reports and NWS LSRs, filtered like Recent reports) stay on screen for at least 5 seconds of playback after their time, or build up with *Keep earlier reports*.
- **Radar** follows the Layers panel's product and site: the national mosaic from the Iowa Environmental Mesonet's archive (frames every 5 minutes, years back); a single radar from IEM's archive of its scans (reflectivity and velocities), else from NOAA's Level II archive on AWS, which this site decodes itself (slower, one volume per 10 minutes at most; also correlation coefficient and ZDR). NOAA's GeoServer keeps no history, so it isn't used.
- **Config → Map → Playback**: the longest window (6, 12, 24 or 48 hours; default 24), how far back (7, 30 or 90 days, or no limit; default 30), where past radar comes from (IEM then Level II, the default; either alone; or no radar), and the mosaic's frame step (5 or 10 minutes).

**Drawing order** (FR-150): which layer draws on top of which. **Config → Map → Map layers** sets the site default (top of the list = on top): radar, SPC outlook and mesoscale discussions, CWAs, alerts, storm reports, repeaters, My places, place lists, the net map's reports and stations, and placefiles. Each site-wide placefile can be placed on its own; *Placefiles (any not placed on their own…)* holds the rest, including users' own. Each person can reorder their own map in the Layers tool under **Drawing order** (▲▼), kept with their display settings, and **Reset to site order** to go back. A layer someone hasn't placed themselves (a new placefile, say) goes where the site order puts it.

## Weather layers

**Outlooks (HWO and flood discussions):** the home page's left pane lists, under Active alerts, each selected office's **Hazardous Weather Outlook**: the risks in the next three days from weather.gov's **Graphical HWO** ("Sun: Lightning 1 · Mon: Extreme Cold 1"), plus the spotter statement from a text HWO where the office still issues one (many, BMX among them, now publish only the graphical one). **Read…** opens the 7-day risk table (click a square for that day's county risk map from weather.gov), what the levels mean, and the text HWO. Any **Area Hydrologic Discussion** from the NWS National Water Center that names the office shows for 12 hours. The map's **Outlooks** layer puts an HWO badge inside each office's area, colored by the highest risk in the next three days, and an AHD badge beside it. All of this is fetched with the text products (Config → Polling, every 15 minutes by default) whether or not HWO is ticked for Slack; Status shows a `ghwo:<office>` feed per office (an office with no graphical outlook says so). The server needs outbound access to `www.weather.gov` (`NWS_WEB_BASE`), and viewers' browsers load the risk maps from it. AHDs are national and experimental, and have no area shape in the API, so they're tied to offices by the offices they name.

**Surface observations and river gauges:** the map's **Surface observations** layer (off by default) plots each ASOS/AWOS station inside your selected CWAs (temperature over dew point, a wind arrow with knots and gusts; click for visibility, weather, sky and the METAR), and **River gauges** (on by default) shows every river gauge there, colored by flood category, larger when at or above action stage; click one for its forecast, flood stages and hydrograph. In **Config → Map → Surface observations and river gauges**, choose where observations come from: the Iowa Environmental Mesonet (one request per state, the default) or api.weather.gov (one request per station), and the fallback used when that fails. **Config → Polling** sets how often each is fetched (10 and 15 minutes by default), but only while someone has that layer on: with nobody using it, the poll is skipped (Status shows "Idle: no one has the layer on"), and the first person to turn it on starts a fetch straight away. The server needs outbound access to `mesonet.agron.iastate.edu` (`IEM_API_BASE`) and `api.water.noaa.gov` (`NWPS_API_BASE`); viewers' browsers load hydrographs from `water.noaa.gov` (`NWPS_WEB_BASE`).

**NOAA Weather Radio coverage:** the map's **NOAA Weather Radio coverage** layer (off by default) colors each county in your selected CWAs by its NWR coverage (covered, partly covered, transmitter degraded or out of service, none listed) and marks the transmitter sites. Click a county for its SAME code and the frequencies that serve it; click a site for its frequency, power, status and the counties it broadcasts for. The data is NWS's county coverage listing from `www.weather.gov` (`NWS_WEB_BASE`, already needed for the graphical HWO), checked daily by default (Config → Polling → *NOAA Weather Radio*, up to a week) and downloaded only when it has changed, and like observations and gauges only while someone has the layer on.

## Base maps

**Base map:** *Roads*, *Satellite* or *Topographic* in the map's Layers box (each viewer's choice is kept). Roads is `MAP_TILE_URL`. In **Config → Map → Base maps**, pick a preferred source and a fallback for Satellite and for Topographic, or turn either off:
- **USGS The National Map** imagery and topo (the defaults): public domain, United States only, detail to zoom 16 (enlarged past that).
- **Esri World Imagery** (the default satellite fallback): worldwide; free use is under Esri's terms, with their credit shown.
- **OpenTopoMap** (the default topo fallback): worldwide, CC-BY-SA, a volunteer server meant for light use.
- **Custom:** any https tile URL with `{z}`, `{x}` and `{y}`, and its credit line. Check the provider's terms.

The map switches to the fallback when the preferred source's first tiles all fail to load.

**Hybrids:** *Satellite with roads* and *Topographic with roads* are the same sources (and fallbacks) with Esri's road and place-name tiles (`server.arcgisonline.com`, credited on the map) drawn over them, above the base map and under every data layer. Each is offered unless its box (*Also offer … with roads*) is unticked in Config → Map → Base maps; turning Satellite or Topographic off removes its hybrid too.

**Maidenhead grid squares:** a layer in the Layers box (off by default, each viewer's choice is kept), drawn in the browser with nothing fetched. The zoom picks the size: fields (`EM`) when zoomed out, squares (`EM63`) from zoom 6, subsquares (`EM63om`) from 11 and extended squares (`EM63om44`) from 15, each labeled, with the next size up drawn bolder. Its place in *Drawing order* is set like any other layer's.

**Map style:** *Dark* or *Light* in the map's Layers box. Dark mode uses `MAP_TILE_URL_DARK` if you set one (with `MAP_TILE_ATTRIBUTION_DARK`), and otherwise darkens the normal `MAP_TILE_URL` tiles in the browser, so it works with no extra tile service.

## Radar

**Radar:** tick *Radar* and choose a product, a **Source** and the **Opacity** (10–100 %):
- *Reflectivity (national mosaic)*: all sites;
- *Reflectivity (single site)*, *Base velocity*, *Correlation coefficient* and *Differential reflectivity (ZDR)*: one radar, lowest tilt;
- *Storm-relative velocity*: one radar (a Level III product only).

### Automatic radar

For single-site products, **Pick on map** selects a station until you choose
**Automatic**. Press **Esc** to cancel a selection. Picking a station on the
national mosaic switches to that station’s reflectivity.

```mermaid
flowchart TD
    A[Automatic] --> B{Home radar set?}
    B -->|Yes| C[Use the saved station]
    B -->|No| D[Try recent live or APRS position]
    D -->|Unavailable| E[Try Home or ZIP code]
    E -->|Unavailable| F[Try your primary forecast area]
    F -->|Unavailable| G[Try the site forecast area]
```

At each step the app tries the nearest radar. It skips missing locations and
duplicate stations. The caption explains the selection. Set **Home radar** in
your profile to override location-based selection. In **Config → Map → Automatic
radar**, administrators can set the position age limit to 2, 3 (default), or 4 hours.

### Reading the display

In clear air, CC is mostly noise (insects, ground clutter); it matters inside storms, where a drop in a hook or velocity couplet can mean lofted debris.

**Radar colors** (FR-89): for single-site products this site draws itself, **Colors** in the radar controls picks the color table. That covers Level II reflectivity, velocity, CC and ZDR, and the Level III CC and ZDR images. The choice is per product and is saved with the person's display settings.
- **Built in:** reflectivity uses the NWS table from radar.weather.gov. Velocity, CC and ZDR use this site's own *Classic* tables, because no freely licensed NWS table for them was found.
- **Config → Map → Radar colors** sets the default for everyone per product and adds palettes in **GR2Analyst `.pal` format**, uploaded or pasted (20 KB at most). The file's `Product:` line (BR, BV, SRV, CC or ZDR) says which product it's for; if it has none, choose one. Velocity palettes in `KTS` or `MPH` are converted from the radar's m/s unless the file gives its own `Scale:`. The parts used are `Color`, `Color4`, `SolidColor`, `SolidColor4`, `Scale`, `Offset` and `Units`. Values under the first entry are left clear.
- **Removing a palette** moves anyone using it back to the site default.
- **Sources that send their own colors:** the national mosaic and tiles from IEM or the NOAA GeoServer come already colored, so the map's source line adds "its own colors" for them.

### Radar sources

**Where the radar comes from:** *Best available* (the default) prefers **Level II**, the radar's full-resolution data, and falls back to **Level III**:
1. **Level II, NOAA real-time** (`LEVEL2_CHUNKS_BASE`): the server reads NOAA's real-time Level II feed on AWS, which has a volume's lowest tilt about a minute after the scan starts, decodes the tilt and serves it to the map as its own tiles, with a color bar. If the real-time feed has nothing current, it uses the newest complete volume file (`LEVEL2_ARCHIVE_BASE`). A decoded tilt is cached for an hour, so each radar is fetched once per scan however many people are watching.
2. **Level III, Iowa Environmental Mesonet** (`RADAR_TILE_BASE`, `RADAR_INFO_BASE`): the first choice for the mosaic and storm-relative velocity.
3. **Level III, NOAA / NWS** (`RADAR_NOAA_WMS_BASE`, the NWS GeoServer): the MRMS mosaic and each radar's reflectivity and base velocity. It has no storm-relative velocity, so that product shows base velocity, and the caption says so. CC and ZDR come from the site's latest Level III file in NOAA's archive (`LEVEL3_ARCHIVE_BASE`), drawn as one image.

The map tries your preferred source first. If its newest scan is at least seven
minutes old, the map checks the other sources. When none has a fresh scan, the
map can show the newest available scan up to 30 minutes old.

| Caption | What it means |
|---|---|
| Station, product, time, level, and source | Identifies the displayed scan. |
| Red scan age | The scan is over five minutes old. |
| No newer scan | The displayed scan is the newest available across sources. |
| Next scan | Estimated from scan mode, recent intervals, and delivery delay. Late scans are checked every 20 seconds. |

The station list comes from IEM with a built-in fallback.

## Map updates

The map's status line shows when it was last updated and counts down to the next refresh (alerts, reports and radar update together); with radar on, the radar caption shows the same countdown. The **Active alerts** and **Recent reports** panels (every 60 s) and the home page's net log (every 30 s) show their own ↻ countdowns.

Clicking an alert or report in a side panel zooms to it. Each alert in **Active alerts** is tagged with the feed that brought it (*NWS API* or *NWWS-OI*; hover for how long after issue) and has **Full text…** (also in the alert's map pop-up): headline, description, instructions, the original NWWS-OI product text when there is one, and every message for the alert with its feed and arrival time. NWS Local Storm Reports link to their point in Google Maps (new window) from the map pop-up (clicking one in Recent reports opens it), the LSR detail and the LSR posts in Slack. Each viewer's filter, layer choices, map style, radar product, site, source and opacity, and refresh interval (30 s to 5 min) are remembered in their browser.

The visitor's browser loads the base map from `MAP_TILE_URL` (credit text in `MAP_TILE_ATTRIBUTION`; `MAP_TILE_URL_DARK` if set), Level III radar tiles from IEM (`RADAR_TILE_BASE`) and the NWS GeoServer (`RADAR_NOAA_WMS_BASE`); Level II tiles and CC/ZDR images come from this site. Satellite and topographic tiles come from the hosts chosen in Config → Map → Base maps (by default `basemap.nationalmap.gov`, `server.arcgisonline.com` and `tile.opentopomap.org`). The hybrids add Esri's road and place-name tiles (`server.arcgisonline.com`). The map images on Slack alert posts use the style chosen there under *Slack alert maps* (Roads light or dark, Topographic with roads, Satellite with roads); the server then fetches those tiles itself, plus Esri's road and place-name tiles (`server.arcgisonline.com`) for the hybrids. It keeps those base map and road tiles in Redis for a week, since each update to an alert draws the same area again; radar tiles are always fetched fresh. If you put a Content Security Policy in front of the site, allow images from those hosts. The server needs outbound access to IEM, the NWS GeoServer and NOAA's AWS buckets (`LEVEL2_CHUNKS_BASE`, `LEVEL2_ARCHIVE_BASE`, `LEVEL3_ARCHIVE_BASE`).
