# Terminology

How Storm Spotter Suite names things, following FEMA Incident Command System (ICS) common terminology where it applies (FR-48) and National Weather Service (NWS) usage for weather terms. Use these words in the interface, Slack messages and documentation. When code, settings or the database use a different internal name, the user-facing name here still applies.

## Rules

ICS common terminology rests on a few principles, which we apply everywhere:

1. **Plain language.** No ten-codes ("10-4"), agency jargon or internal codes in what people read. Say "received", "on scene", "out of service".
2. **Spell out abbreviations** the first time they appear on a page or in a message, then use the short form: "NWS Local Storm Report (LSR)", "County Warning Area (CWA)", "Emergency Management Agency (EMA)". Well-known abbreviations are the exception: NWS, UTC, mph.
3. **One name per thing.** Use the names below every time; don't mix synonyms (for example, use "check in", never "log on" or "sign in to the net").
4. **24-hour clock.** Times use the 24-hour clock in local time, with the zone abbreviation (e.g. `19:34 CST`). Slack posts use the site's default zone (`19:34 CST Dec 02`; owner request 2026-12-19, they used to add UTC). UTC (`HH:MMZ`) appears only as a hint on the clock, and in Slack posts if no site zone is set.
5. **Times are local, and always labelled.** The zone is the person's profile zone, else the site default (owner decision 2026-12-03: Z time is hard to work with).

## Reports and weather products

| Term | Meaning | Notes |
|---|---|---|
| **Storm report** | Any report of observed weather or its effects. | The general term (the "Send a storm report" page). |
| **Spotter report** | A storm report sent through this app by a spotter. Labelled "not an official NWS report"; marked **relayed to NWS** once net control passes it on. | Never call it an LSR or "official". |
| **NWS Local Storm Report (LSR)** | An official NWS product listing reports the office has received and verified enough to publish. | Shown as "NWS LSR". |
| **Test report** | A storm report filed from a test alert's link. Labelled TEST everywhere. | |
| **Report source** | Who saw it and how the reporter knows: self, a 3rd party (via amateur radio, a member of the public, or a trained spotter), or heard from emergency management (EMA), radio, TV or social media. | |
| **Trained spotter** | A person an administrator has marked as having completed spotter training (e.g. NWS SKYWARN®). | Their self-entered training dates alone don't count. |
| **Severe / Non-severe / Misc** | The three report groups. Severe follows NWS SKYWARN reporting criteria. | |
| **Warning, watch, advisory** | NWS alert types, named exactly as NWS issues them (e.g. "Tornado Warning"). | Don't shorten to "TOR" or "SVR" in text people read. |
| **Warning ID** | The NWS VTEC event identifier without the year, e.g. `KBMX.TO.W.0042`. | |
| **County Warning Area (CWA)** | The area an NWS forecast office is responsible for. | Shown on the map as "NWS office areas (CWA)". |

## People and roles

| Term | Meaning | Notes |
|---|---|---|
| **Administrator** | Manages the site, accounts and settings. | App role. |
| **Moderator** | Reviews and flags content. | App role. |
| **Standard user** / **spotter** | An approved account that can send storm reports. | |
| **Net control station (NCS)** | The station running a weather net. Use the callsign. | Shown in the net header. |
| **Net control operator** | The person operating as NCS. | |
| **Net control role** | An account an administrator has allowed to start a net at any time and take over as NCS. | Config → Accounts. |
| **Liaison** | The station or person passing information between the net and the NWS office or emergency management. | ICS term. |

## Nets

Used on the Net pages and in the net log:

| Term | Meaning | ICS reference |
|---|---|---|
| **Net** | A scheduled or activated amateur radio weather net, with its sponsoring organization, repeater(s) and time period. | |
| **Activate / secure the net** | Open / close the net. Use these words, not "start/stop" (the index page's heading "Start a net" is the one plain-language exception). | Plain-language net practice. |
| **Check in / check out** | A station joining or leaving the net. The roster shows who is checked in. | ICS check-in. |
| **Net log** | The timestamped, chronological record of everything in a net: check-ins and check-outs, storm reports, traffic passed, notes. | Equivalent to the ICS 214 *Activity Log*. |
| **Traffic** | A message passed through the net. Formal written traffic follows the ICS 213 *General Message* form. | ICS 213. |
| **Reject** | Net control throws a report out (low quality, false report, safety concern, spam, other). It's hidden from the map, lists and Slack; *Undo* restores it. | Not "delete": the record stays. |
| **QSY** | Move the net to another frequency. Logged "QSY from … to …". | |
| **Relayed to NWS / not relayed** | A storm report's disposition after net control acts on it. Not relayed always has a reason. | |
| **Station status: mobile / fixed / standby** | Moving, at a fixed location, or standing by (checked in and waiting until net control calls them). Standby rows are highlighted. | |
| **Situation report** | A periodic summary of conditions during an active net. Write it out; don't use "SITREP" alone. | ICS situation report. |
| **After-action report** | The review written after the net is secured. | ICS after-action report (AAR). |
| **Operational period** | The time span a net covers. | ICS operational period. |

## Not used

| Avoid | Use instead |
|---|---|
| Ten-codes (10-4, 10-20…) | Plain language ("received", "location") |
| "Official report" for spotter reports | "Spotter report" |
| "Incident" for ordinary weather events | "Event" or the NWS product name. "Incident" is reserved for an ICS incident that emergency management has declared. |
| 12-hour times (9:02 PM) in operational displays | `21:02 CST`, `03:02Z` |
