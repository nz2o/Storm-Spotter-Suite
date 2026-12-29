# Read-only API

[Manuals](manuals/README.md) · [Installation](installation.md)

Scripts and other systems can read **storm reports** (e.g. into a county EOC's dispatch system or a spreadsheet) and **nets with their rosters and logs** (e.g. for ARES reporting) over a read-only JSON/CSV API (FR-123, FR-124). It's **off** until an administrator turns it on in **Config → People → API**:
- **Who can use it**: off, administrators only, or people with the **Developer** role and administrators. Give the role in Config → Accounts → People and roles.
- **Limits**: requests a minute (default 60) and a day (default 5,000; 0 for none) per key; over that the answer is `429` with `Retry-After`. Refusals are counted on Config → Status like the site's other limits.
- **Keys per person** (default 5) and **the longest a key may last** (no limit by default).
- **Key in the address**: also accept `?key=…`, for tools that can't send headers (Google Sheets' IMPORTDATA). Off by default, since addresses end up in logs and browser history.

The page lists everyone's keys (name, the first characters, what it may read, made, last used, expires, whether it works now) and an administrator can revoke any of them.

People make their own keys from their menu → **API keys**: a name, what it may read (storm reports, nets) and when it expires. The key (`sss_…`) is shown **once**; only a hash is stored. A key reads **as its owner**: storm reports with contacts, dispositions and injuries / fatalities for people who can open the Report log (the same rules), what members see on the map for others; nets for any approved member. It stops working at once if the API is turned off or narrowed, the person loses the Developer role, is suspended or deactivated, or the key expires or is revoked. Nothing can be changed through it.

Requests send `Authorization: Bearer sss_…` to `/api/v1/` (the key's details), `/api/v1/reports` (also `.csv`, `.geojson`; `from`/`to` local dates, or `since` an ISO time for picking up new reports), `/api/v1/reports/<id>`, `/api/v1/nets` (`from`/`to`, or `status=open`), `/api/v1/nets/<id>` (shifts, roster, reports, log), `/api/v1/nets/<id>/roster.csv` and `/log.csv`. Times are in the key owner's time zone with the offset. The full documentation is on the public site at `/api/`.
