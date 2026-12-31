# Offline operations

**Proposed design · FR-203 through FR-205 · Not started.** The current installer targets
[Linux x86-64](manuals/install-guide.md). These are design and test requirements for a
future offline edition. There is no Raspberry Pi installation command yet.

Offline mode is only for a Raspberry Pi or similar small field host paired with a
central server. The field host runs the app and serves preloaded maps over a local
network. Operators can start nets, check in stations, plot reports and keep logs
without internet access.

The host periodically goes online for a short time to sync with the central server.
If the connection drops, the host keeps pending changes and resumes at the next
opportunity. The existing browser retry feature (FR-132) only handles delivery
from a device to its own host.

## Two network modes

Offline means the internet is unavailable. The Pi still serves browsers on the local
network. Select the mode explicitly based on the path traffic takes. A Wi-Fi client
can reach a server through an amateur radio hop even if its first hop is ordinary Wi-Fi.

| Mode | How operators connect | Proposed access |
|---|---|---|
| Normal LAN | Ethernet or ordinary Wi-Fi with no amateur radio hop | Serve the full field interface over HTTPS with locally trusted certificates. Allow enrolled users to sign in, manage nets and submit reports. |
| Licensed amateur radio (AREDN) | A path that includes a US Part 97 radio transmission | Serve a separate, lightweight HTTP view of approved public data. Start with CWA outlines, local tiles and public net status. Keep editing and administration on the Pi or a separate trusted LAN. |

- [ ] Show the actual IP address, port and a QR code on the host. A local DNS name
  is optional. Support direct IP access for pages, tiles and API calls without
  redirects to a hostname. For normal LAN use, provision client trust before
  deployment and include the intended IP address in the certificate.
- [ ] Bind the radio view to its designated interface. Expose only approved fields
  and routes. Exclude private locations, contact and casualty details, raw logs,
  uploads, login pages, credentials and session cookies. Avoid automatic tile
  downloads beyond the visible map to conserve airtime.
- [ ] Keep the radio view separate when a trusted network is also connected.
  Never forward internet traffic or central sync over the amateur link.

**Field test** — Turn off internet access and DNS. Load each view by IP from a second
device. Verify normal sign-in works on the trusted LAN and the radio interface cannot
reach private data or administrative routes. Repeat with local DNS enabled. Confirm
that reconnecting for sync leaves the radio view unchanged.

### US amateur radio rules and authentication

[47 CFR § 97.113(a)(4)](https://www.law.cornell.edu/cfr/text/47/97.113) prohibits
encoding messages to hide their meaning unless Part 97 provides an exception.
Ordinary HTTPS encrypts application content, so this design excludes HTTPS over
amateur RF. The FCC [denied a proposed broader encryption exception for emergency
communications](https://docs.fcc.gov/public/attachments/DA-13-1918A1_Rcd.pdf).
[AREDN's service guidance](https://docs.arednmesh.org/en/4.26.10.0/arednServicesGuide/services_overview.html)
also advises avoiding encryption. The control operator must evaluate the traffic
and other Part 97 obligations for the deployment.

The rule does not expressly ban authentication. Verifying who sent a readable
message is a separate question from concealing the message. No blanket approval
for a particular login protocol is assumed. Ordinary HTTP exposes
[reusable session credentials](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html).

- [ ] Before enabling radio-side submissions, evaluate individually signed,
  readable reports with pre-enrolled public keys and replay protection. Keep private
  keys on the operator's device. Review the protocol with the control operator and
  obtain regulatory guidance before deployment. Treat received content as untrusted
  and never rely on a callsign alone for authentication.

## Preloaded maps

Plan for local storage, reliable power and a stable LAN address. Verify ARM64
builds and test memory and storage use with the app and tile server running
together under net traffic.

1. **Prepare the area while connected.** Draw a coverage box with a margin for neighboring
   response areas. Choose zoom levels and a source licensed for offline use. Start with
   a raster MBTiles archive and a local tile service. Raster tiles include labels and
   avoid separate font and style downloads. Measure the archive before deployment.
   Allow space for a replacement copy, reports, photos, logs and backups.
2. **Package boundaries separately.** Include selected National Weather Service offices,
   their County Warning Area (CWA) polygons, county and forecast zone shapes and codes.
   Keep whole polygons even when the tile area covers only part of a CWA. Include the
   source, attribution, coverage, zoom range, date and checksums with each package.
3. **Load before departure.** Support import from removable storage. Verify the package,
   retain the previous working copy, and refresh the outline cache after replacing
   geometry. Bundle the map library, icons and other browser assets locally. Provide
   local name resolution, clock setup and browser trust for the LAN site.
4. **Keep office selection active.** The [map](../src/apps/core/mapdata.py) reads
   selected offices' `alerts_office.boundary` geometry from PostGIS. Disable outbound
   polling independently. Clearing office selection would also remove the outlines.

**Field test** — Disconnect the WAN before boot. With an empty browser cache, open the
map from two LAN devices, pan across a CWA line, zoom to street level within coverage
and plot a report. Verify the other device sees it. Outside coverage, show a clear
message and keep the overlays usable. Check for zero external requests from both
browsers and the server.

### What runs offline

| Decision | Services and behavior |
|---|---|
| Keep | PostgreSQL/PostGIS, Redis, web, restricted admin access, local media and the tile server. Run key generation and migrations locally at setup. Preload images and reference data so a cold start needs no downloads. |
| Keep with a local job list | Worker and beat handle net schedules, partitions, retention, location cleanup and suspension expiry. Disable external jobs at scheduling and dispatch, including work triggered by saving a record. Protect unsynced records from cleanup. |
| Omit APRS entirely | Leave out `aprs-migrate`, `aprs-api`, `aprs-listen`, the monitor database, message jobs and APRS controls. |
| Omit live weather | Leave out `nwws`, NWS and SPC polling, remote radar, observations and river feeds. Show “Live weather unavailable” so an empty map cannot be mistaken for an all-clear. Keep local hazard choices and manual reports. |
| Omit remote integrations | Disable Slack delivery and sign-in, other external sign-ins, outbound email, webhooks, remote avatars and external geocoders. Keep manual pins and coordinates. Never replay stale notifications on reconnect. |
| Optional local data | Skip TIGER setup and automatic Census and FCC refreshes. Offer preloaded local address or callsign lookup only where needed. Map tiles alone cannot search for an address. |

## Sync after reconnection

- [ ] Enroll the field host with its central server and assign a stable site ID.
  Start sync over HTTPS only through an approved non-amateur internet connection.
  If the route is uncertain, keep changes queued. Keep live feeds
  disabled during sync. Show pending, accepted and conflicted counts so operators
  know when they can disconnect.
- [ ] Save each change and its outgoing record together. Give records stable IDs across
  hosts. Include the originating site, change ID, revision, actor and original event time.
  Local database IDs can collide across installations.
- [ ] Transfer nets before shifts, check-ins and logs. Transfer reports before photos
  and [net dispositions](data-model.md#net-logs). Include corrections and deletions.
  Limit transfer to authorized data and exclude credentials and unrelated location history.
- [ ] Acknowledge committed changes, resume interrupted batches and ignore duplicate
  change IDs. Preserve competing edits for review. Record who resolved each conflict.

**Field test** — Log a net offline, interrupt a photo upload, then reconnect twice.
Verify one central copy of each record, correct attribution and links, and a visible
conflict when two operators independently edited the same entry.

## Offline sign-in

These steps apply to the trusted LAN or host console only.

- [ ] While connected, enroll each operator against a stable central account ID. Verify
  the linked Slack workspace and user ID during enrollment. Provision a local credential
  and approved roles for the field host. Never copy Slack tokens or passwords.
- [ ] Evaluate a device passkey and a local password option on the actual LAN clients.
  Define how long central roles stay valid offline, how local administrators suspend
  access and how permissions refresh on reconnect. Include recovery after clock loss.
- [ ] For a new operator without enrollment, allow a local administrator to assign a
  provisional account. Require review before linking it centrally. Preserve original
  authorship. Never merge accounts automatically by name, email or callsign.

**Field test** — Sign in without Slack, record a shift and sync it to the original
[account](data-model.md#accounts-and-locations). Test duplicate names, an unknown
operator, expired access and a central suspension received on reconnect.
