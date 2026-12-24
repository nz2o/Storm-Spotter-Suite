# Privacy Policy

This document is not part of the [Apache License 2.0](../LICENSE) and is not legal advice — see the [disclaimer](disclaimer.md) for the project's general no-warranty terms, which apply here too. It describes how Storm Spotter Suite is *designed* to collect, use, and share data.

**A note on self-hosting:** this software is open source and self-hostable (see [Installation](installation.md)). Whoever actually operates a given deployment — a club, a net, an NWS office, an individual — is the real data controller for that deployment, and may adopt, extend, or override this policy for their instance. This document describes the software's intended default behavior, modeled after the principles of the 2012 U.S. **Consumer Privacy Bill of Rights** — not a specific statutory framework. It does not claim formal compliance with GDPR, CCPA, or any other specific privacy law; a deployment operator with obligations under those laws is responsible for meeting them.

## The one thing to know before anything else

**Your phone number is always visible to the government-user role (FR-97), regardless of your public/private profile settings.** This is a deliberate design decision — real-time coordination with NWS during severe weather is the point of this app — but it means the phone number field is *not* subject to the individual-control principle below the way other fields are. Everything else on your profile, you control (FR-96).

## Individual Control

- You choose, per field, who sees each part of your profile (FR-96) — with the phone-number exception above. Profiles are never public on the internet: only people signed in with an approved account see them. For each item (GMRS callsign, radio IDs, training dates, CWAs, phone numbers, email, emergency contact) you pick **Other spotters** (every approved user) or **Officials only**: administrators, moderators and the Public safety / EMA / NWS role; the Net control role while a net is running, and afterwards only for people who took part in a net they ran; and someone who opened a net without that role, only while they're its acting net control. Phone numbers, email and emergency contact start as *Officials only*. Your name and amateur callsign are always shown, as on your reports. You can also turn your profile off: other spotters then see only your name and callsign, and you're not listed in the spotter directory. Phone numbers on the storm reports you send follow the same net control timing: public safety, moderators (who verify reports) and administrators always see them, net control only while a net is running or for reports connected to a net they ran.
- Your custom private map overlays (e.g. addresses of loved ones, FR-90/91) are visible only to you. They are never included in reports, exports, or any other user's view.
- **Display settings.** Your map layers and theme, legend choices, report filter and panel sizes are saved with your account so they follow you between devices (FR-84), with a copy in each browser. They're only display choices, seen by nobody else. On your profile you can keep them on each device only (which deletes the account's copy) or reset them. They're deleted when your account is removed.
- **Home and Work.** If you put your Home and Work on your map (Places → Home & Work), they appear only on your own map, as a layer you can turn on or off. Nobody else sees them, including administrators in the app (they can technically reach the database, as with any data), except that you can allow the **People positions** layer to use your Home (below). They are never put in reports, exports or Slack. An address you look up to place them is sent to the site's address lookup service (see Third-Party Services) but isn't saved anywhere except as your place. If your account is deactivated they're kept but hidden: they stop appearing anywhere, and come back if the account is reactivated. They're deleted when an administrator removes your account, and you can clear them any time.
- **Place lists.** Lists of places you make (names, comments, points or areas, and any icons you upload) are seen only by you, and by administrators when you ask for a list to be made public or when they remove an inappropriate icon. They're never put in reports, exports or Slack. If you ask for a list to be made public and an administrator approves it, everything in it (and the icons it uses) becomes visible to everyone using the map, credited to you; the site keeps it even if your account is later removed. Your private lists and icons are deleted when your account is removed.
- **Distress calls.** If you raise a distress call (PAN-PAN or MAYDAY), your name, callsign, reason, updates and position (your live position, followed while it's open and recorded whatever the site's tracking setting, else your Home place or ZIP code centre) are shown on the map to the people the administrators chose (everyone signed in and approved, or only net control, public safety and administrators), and posted to the site's Slack channel. Each call, and when and why it was closed, is kept as a record that administrators can see.
- **District coordinators.** If an administrator lists you as a coordinator of a coordination district, your name, callsign and the title they gave you are shown with the district (on the map, the Districts page and the site's GR placefile), and your phone number and email address (from your profile) are shown to signed-in, approved people only.
- **Your location, status and location history (FR-85/86/87).** You choose a status on the map, and you start and stop **live tracking** yourself (or choose, in Places → Location tracking, to start it, not start it, or be asked when you sign in). Your browser asks your permission before the site can use your device's location. While live tracking is on, your position is sent to the server **at most once a minute** (the site operator may limit this to times you're checked in to an active net) and kept as your **location history**: for 5 days up to the site's limit (30 days by default), as you choose on your profile, then deleted automatically. Stopping tracking doesn't delete it; you can delete it yourself at any time, and it's deleted if your account is removed. **Who can see it:** you; administrators; the public safety / EMA / NWS role; net control, for the time you were checked in to their net (they also see your status and latest position while you're checked in); and other spotters only if you choose to share it. If you set your status to **Home** or **Work**, your position is your saved Home or Work place (or your ZIP code's centre if you haven't saved one), and net control sees it while you're checked in to their net. Otherwise your Home, Work and ZIP code are never shown to anyone else, unless you allow the People positions layer to use your Home (below). The ZIP code also places you on your own map when your device can't, and if it isn't in the Census list it's looked up with the site's address lookup service (see Third-Party Services).
- **People positions (best known position).** If the site operator turns it on, a map layer and GR2Analyst placefile show where people probably are: each person's newest position from the last hour or two from **APRS** (their own callsign), **Spotter Network** (from the site's copy of Spotter Network's feed) or **this app's live tracking**; else, **only if you allow it** (Places → Home & Work), your Home place or ZIP code centre; else the address on your FCC license (public FCC data). To recognise you in Spotter Network's feed, your callsigns, email address, phone numbers and name are compared with the details Spotter Network publishes there; nothing is sent to Spotter Network. **Who can see it:** administrators, unless they allow Net Managers or everyone signed in. Nothing extra is stored: it's worked out from the data above each time.
- **Your APRS position as your live location (FR-174), only if you turn it on.** In Places → Location tracking you can choose to have the positions your own amateur radio callsign sends over APRS (all your SSIDs, or the ones you list) used as your live location. APRS positions are already public: anyone listening to APRS, and public sites such as aprs.fi, can see them. With this on, the site's APRS monitor keeps your stations' last positions heard in the site's area, and the site records them into your live position and location history exactly like your device's, **even while you're not signed in**, with the same retention, deletion and who-can-see-it rules; they're marked *via APRS*. If your status is Offline when you're heard, it becomes Mobile. Turn it off at any time on your profile; positions already recorded stay in your history until they age out or you delete them.
- **APRS messages (FR-175 to FR-177).** APRS messages and bulletins are public radio traffic, sent without encryption, and anyone can see them on public sites such as aprs.fi. This site never sends, answers or acknowledges APRS messages. **If you turn on APRS messages** on your profile, the site keeps a copy of messages to and/or from your own callsign's stations, from anywhere, **even while you're not signed in**, for the site's retention (30 days by default), and **only you** see them in the app (and as a Slack direct message, for messages to you, if you've linked Slack). Turning it off stops new ones; what's kept stays until it ages out, and it's deleted if your account is removed. Separately, the site operator can **watch** callsigns such as a club call: messages addressed to them are kept and shown to the people the operator chooses (administrators, net managers, net control, or all registered users), and may be posted to a Slack channel; a message you send to a watched callsign is seen by them. **Bulletins** from senders in the area may be shown to all registered users and posted to Slack. A station's Mic-E emergency status may be posted to a Slack channel with its position.
- **APRS weather, telemetry and power signs (FR-178, FR-179).** These use public data that APRS stations broadcast about themselves (weather readings, battery voltage, when they're heard), not information about you. Possible power-outage signs are worked out from stations going quiet and may be shown on the map and posted to a Slack channel; they're never presented as confirmed.
- You can edit your own submitted storm reports for a while after sending them: 2 hours by default, set by the site operator (FR-66). A report that's part of a weather net also locks when that net is secured, whichever comes first. After that it's read-only for you.
- **There is no self-service deletion**, for either a storm report or an account, by design. You can't delete your own submitted report — only an administrator can (FR-118); moderators can flag or hide one (FR-68/107), not delete it. You can't delete your own account either — you can deactivate it (FR-119) from your profile, which signs you out and turns off your access; only an administrator can reactivate it. Your contact details (phone numbers, emails, emergency contact) are **kept but hidden**: once deactivated, only administrators can see them, and they're never shown publicly, to other users, or to moderators or net control. Your name and callsign stay on your past reports and net logs so the record stays intact. See the User Profile Data table's "On Deactivation" column. **Data export** (downloading a copy of your own data) is a separate, still-unaddressed question — see Open Questions in [requirements.md](requirements.md).

## Transparency

- This app's behavior is defined in public documentation ([requirements.md](requirements.md), this file, [trademarks.md](trademarks.md), [disclaimer.md](disclaimer.md)) alongside the open source code itself — nothing about data handling is hidden in fine print.
- **Government-role users (FR-80) get read access to verified/dispositioned storm reports and exports across all districts/CWAs** (FR-81), not just their own net or organization — broader than a standard user's own scope. This is by design, to make the app useful to NWS, not an accident.
- **FCC ULS data about non-users:** the weekly ULS import (FR-24/25) geocodes and maps home locations for *all* licensed amateur radio operators in scope, not just people who've signed up for this app. That location data is already a public FCC record — but plotting it on a shared map is a real change in how easily accessible it is, and that's worth stating plainly rather than hiding behind "it was already public."
- See "Third-Party Services" below for exactly who else sees data that passes through this app.

## Respect for Context

- Data is collected to run storm-spotting and net-control operations — not sold, not used for advertising, and not fed to ad-tech trackers.
- Location data (FR-85/86/87) is used to show distance to map items, in the context you gave it for — not for background tracking, except your APRS position when you turn that on (FR-174). See the open question in [requirements.md](requirements.md) on whether it persists server-side.
- Login/activity data (FR-63/64) is used for rosters, audit trails, and account security — not behavioral profiling.

## Photos and share links

Photos are optional. On the storm report form you can attach photos, give links to photos hosted elsewhere, or answer *Sent via Slack*, *Available on request*, or *No photos* instead (FR-56). Photos you attach are released for use under the [disclaimer](disclaimer.md)'s photo terms (FR-108); if you don't want that, choose *Available on request* and share them yourself.

**What happens to a photo you attach:**

- **Metadata is removed from the image.** Phone photos usually carry hidden details: the exact GPS position where the photo was taken, the date and time, the camera or phone model, and sometimes a device serial number. The server re-saves every photo without any of it. Unless the operator has chosen full size, photos are also shrunk on your phone before sending, so less leaves your phone in the first place.
- **The photo's time and position are kept separately, for net control only.** Before that metadata is removed, the time the photo was taken and its GPS position (if the photo has them) are saved with the report, so net control can check a photo matches the report. They are shown only to net control, the Public safety / EMA / NWS role (FR-80), and moderators. They aren't in the image file, aren't posted to Slack, and aren't shown on share links.
- **The file exactly as you sent it is kept only if the operator turns that on.** If they do, that copy still has all its metadata, and only net control, the Public safety role and moderators can download it.
- **Where photos are stored is the operator's choice:** on the deployment's own server, or with an S3-compatible storage provider they pick (see Third-Party Services). Either way, photos aren't public files; the app checks who's asking before handing one out.

**Who can see photos (FR-105):**

- Signed-in users whose accounts have been approved, in the report's details.
- Anyone holding a share link to that report (below).
- Members of the deployment's Slack channel for spotter reports: by default, uploaded photos are posted with the report there (the operator can switch this to just a count). With the Slack bot, the photos are uploaded to Slack; otherwise Slack shows them from an unlisted link that only works while the photo isn't hidden. Links you give to photos hosted elsewhere are posted to Slack too.
- Not anonymous visitors otherwise, and not search engines.

A moderator can hide one photo, or the whole report, for breaking the [Code of Conduct](code-of-conduct.md) (FR-106/107). You can remove your own photos while your report can still be edited. Hiding or removing a photo also takes the app's copy out of Slack. Only an administrator can delete a photo for good, which also deletes its files.

**Photo links.** By default, links you give are only shown as links; the app never opens them. An operator can choose to have the app download one copy of each linked image, so it survives if the original is taken down. The copy is processed exactly like an uploaded photo: metadata removed, same visibility rules. In that case the site hosting the image sees a request from the deployment's server (not from you).

**Share links (FR-117).** Any approved user can make a link that shows one storm report, with its photos, to someone who isn't signed in. Anyone the link is passed to can open it, so treat it like the report itself. What a share link shows and leaves out:

- **Shows:** what was seen, when and where (including the map position), any notes, the photos, and the sender's name and callsign, the same attribution the Slack post carries.
- **Leaves out:** phone numbers, email, third parties' contact details, injury and fatality details, and the photos' own time and position.
- **Ends when:**
  - it expires (the operator sets 7, 30 or 90 days, or never; the default is 30);
  - the sender, a moderator or an administrator revokes it;
  - the report is hidden or removed.

  Share pages ask search engines not to index them. The app counts how often a link is opened and when it was last used; it doesn't record who opened it.

## Profile photos

A profile photo is optional (FR-94, FR-180). It can be a photo you upload, or the photo your Slack or Google account shows, which the site copies when you sign in with that account (an administrator chooses whether sign-in photos are used). Either way the site keeps its own copy, cropped to a square and re-saved without the image's metadata, and refreshes a sign-in photo each time you sign in. You choose which photo shows, or none (your initials show instead), and who sees it: other spotters or officials only, under Who sees my profile. Only signed-in, approved users ever see it, and a suspended, banned or deactivated account's photo isn't shown to others. Removing your uploaded photo deletes it; removing your account deletes all of them.

## Security

- Every account requires an individual login — no shared credentials (FR-19); authentication supports Google OAuth and database accounts (FR-20/21); access is role-based (FR-23/80).
- Login and logout events are recorded in their own audit table (FR-63), and key records carry created-by/modified-by tracking (FR-65).
- Database design (schema, indexing, partitioning) is held to DBA standards, not left to defaults (see [requirements.md](requirements.md), Non-Functional Requirements).
- None of the above is a guarantee against breach. Security is best-effort, same as everything else in this project — see the [disclaimer](disclaimer.md)'s no-warranty terms, which govern here too.

## Access and Accuracy

- You can view and edit your own profile information.
- You can edit your own storm reports for a limited time after sending them, as described under Individual Control (FR-66).
- **Download your data.** Your profile page has **Download my data**: a ZIP file with everything this site keeps about your account. That covers your profile, email addresses, phones, linked sign-ins, sign-in history, policies you agreed to, places, location history and sharing settings, storm reports, your edits to them and their photos, reports you flagged, net check-ins and net control shifts, APRS messages kept for you, your placefiles and place lists, and your display settings. Times are in your local time zone. It leaves out secrets (your password hash, API and placefile feed keys, share-link tokens, two-factor data), who on the staff acted on your records, and notes the staff wrote about you (such as a suspension reason). You can ask the privacy contact below for a copy of those. One download every 10 minutes.
- For a correction you can't make yourself, write to the privacy contact (see Accountability).

## Focused Collection

- The [User Profile Data](requirements.md#user-profile-data) table in the requirements doc marks each field **Required**, **Requested**, or **Suggested** specifically so collection stays deliberate — "Suggested" fields exist for the project owner to confirm or cut, not as defaults to just build.
- **Storm reports, nets and net logs, and alerts are kept indefinitely.** They're the historical record of each event, so they aren't deleted on a schedule. Only an administrator can delete a storm report (FR-118).
- The admin Status page keeps the most recent service warnings and errors (default 500 rows) for administrators to troubleshoot. Secrets are masked, but a row may include a user name or the address of a page that failed. Older rows drop off as new ones arrive, and an administrator can clear the list at any time.
- Sign-in history and the Slack relay log are kept for a set time and then removed: by default each month moves to an archive after 12 months and is deleted 24 months after that. A site operator can change both periods in the admin panel. See the Data Retention non-functional requirement.

## Accountability

- This is a single-maintainer, best-effort open source project — see the [disclaimer](disclaimer.md) for what "no guaranteed support" means for bug reports and features.
- Privacy-specific requests (e.g. "what do you have on me," a correction, a deletion request) are a different thing from general technical support. Send them to **this site's privacy contact**: the operator names a person or role and an email address in the admin panel (Config → Accounts → Privacy requests), and it's shown at the top of this page in the app, on your profile page and in your data export. If a site hasn't named one yet, the page says so; ask an administrator.
- If a specific deployment's operator (a club, an office, etc.) is not the project's original author, privacy requests for that deployment should go to *them*, not the upstream project — they are the ones actually holding the data.

## Third-Party Services

Data passing through this app may reach the following outside services, each governed by its own privacy policy/terms — this project doesn't control their retention or use of data once it's there:

| Service | What it sees | Why |
|---|---|---|
| Google (OAuth) | Whatever your Google account shares during sign-in (per FR-20); if the operator uses sign-in photos, the site downloads your Google profile photo from Google | Authentication; profile photo |
| Slack | Alerts, LSRs, and storm reports relayed by this app (FR-1, FR-32–37), including their photos (metadata removed) unless the operator chooses a count only, and any photo links the sender gave. If you sign in with Slack and the operator uses sign-in photos, the site downloads your Slack profile photo from Slack | Team alerting/coordination; sign-in; profile photo |
| S3-compatible storage provider (only if the operator chooses it instead of the server's own disk) | Storm report photos, with their metadata removed, and the file exactly as sent if the operator keeps those | Photo storage |
| Sites hosting linked photos (only if the operator turns on copying links) | A request from the deployment's server for the image at the link the sender gave | Keeping a copy of the linked photo |
| Address lookup services: US Census Bureau geocoder and/or OpenStreetMap Nominatim, as the operator chooses (Config → Reports) | Places typed into a storm report (cross streets, landmarks), net check-in locations, addresses you look up for your Home / Work, and (planned) addresses from the FCC ULS import (FR-25). The request comes from the deployment's server, not from you | Turning addresses into map coordinates |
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

As features land that touch data collection or sharing, this document should be updated alongside [requirements.md](requirements.md) — not treated as a one-time artifact.
