# Admin guide

Use the [configuration guide](configuration-guide.md) for initial setup. For daily
tasks, jump to [accounts](#accounts-and-roles), [Slack](#alerts-and-slack),
[report log](#report-log), or [errors](#errors-and-warnings).

## The admin site

Choose **Admin panel** from your user menu and sign in separately. Only administrators
have access.

| To do this | Open |
|---|---|
| Change settings or check service status | **Config** |
| Edit records such as users, repeaters, or checklists | **App Config → Data admin** |
| Repeat first-time setup | **App Config → Setup wizard** |

Administrators can also [moderate reports](moderator-guide.md) and [run nets](net-control-guide.md).

![Data admin](images/data-admin.png)

## Accounts and roles

![Roles](diagrams/roles.png)

**Config → Accounts.** The People menu shows a count of waiting requests.

- **Approving accounts:** every account needs approval. A sign-up creates a request with
  the person's name, phone and email. Approve or reject it here, or create an account
  yourself. Slack members of an allowed workspace can be approved automatically, and the
  public safety email domain can approve too (see the
  [Configuration guide](configuration-guide.md#6-people-and-accounts)).
- **People and roles:** search by name, callsign or email, then set:
  - **Role:** administrator, moderator or standard. You can't remove your own
    administrator role, or the last administrator's.
  - **Net control:** may start and run nets at any time and take over NCS.
  - **Public safety / EMA / NWS:** sees injuries and fatalities and senders' phones on
    reports, and gets the Report log. No other powers.
  - **Developer:** may make API keys.
- **Net Manager** (Config → Nets): keeps the net schedule; also net control.
- **Trained spotter:** mark someone trained; training dates are on their profile.

![Config → Accounts](images/config-accounts.png)

### What new members see

After manual or automatic approval, the public site walks members through
[first-sign-in setup](user-guide.md#first-sign-in). Accounts you add in Config
or Data admin start there too. Progress follows the account, so members can
sign out and finish on another device. They can skip contact details and still
view the map. Reporting and net control require a complete profile.

### Edit the privacy policy

1. Open **Config → Accounts → Privacy requests**. Save the contact name and email
   separately. They appear above the policy automatically.
2. Select **Edit privacy policy**. The editor starts with the published Markdown.
   Use `# Privacy Policy` for the title and `##` for section headings.
3. Choose **Preview** to check the formatting and links. Preview does not save a draft.
4. Choose **Publish policy** to update the footer link, signup, and agreement page
   immediately. Open **View published policy** to verify the result.

A site policy stays in place across upgrades. To follow the bundled document
again, expand **Restore the bundled policy** and choose **Restore default policy**.
Save a copy of your text first if you want to reuse it. Existing members keep
their original agreement records and are not prompted again.

### Editing someone's profile

Open the person's profile on the public site and choose **✏️ Edit profile**, or click their
name in Config → Accounts. You can change their name, callsigns and radio IDs, emergency
contact, training dates, time zone, ZIP code, phones, CWAs, who sees their profile, and
their photo.

### Suspending and banning

On a person's profile, **Account standing**: administrators suspend or ban anyone but
themselves, for a set time, until a date or with no end. A reason is always required and
every suspension notifies the administrators. Current ones are listed in
**Config → Accounts → Suspended and banned**, with *Lift*. A suspended person sees only
the generic "This account isn't active" page: never the reason or the end date. See the
[Moderator guide](moderator-guide.md#suspending-an-account).

### Removing and reactivating accounts

- **Remove account…** (Data admin → Users): type the username to confirm, and give a
  reason. For someone under 13, everything is deleted (COPPA). Otherwise, choose to delete
  everything or to erase personal details and keep their reports anonymously. Each removal
  is logged under **Accounts → User removals**, with nothing about the person.
- **Deactivated accounts:** members can deactivate their own account. Reactivate them in
  **Config → Accounts → Deactivated accounts**.

## Alerts and Slack

![How data flows through the suite](diagrams/data-flow.png)

**Config → Status** shows every feed's last poll, the outside APIs' health over the last
hour, rate limits hit, active alerts, current SPC products and the recent Slack posts.

![Config → Status](images/config-status.png)

**Re-posting:** tick active alerts or SPC products on Status and press
**Re-post selected as new**, or **Re-post all … as new**. **Slack Streams → Re-post
everything as new** does all of them at once. Each becomes a fresh Slack message, handy
when the original has scrolled away. In bot mode, later updates edit every copy.

**From the history:** **Status → Alert history** lists alerts that have ended, for your
offices, searchable by date, type, area or event ID. Tick some and press
**Re-post selected from history**: each is posted once, headed "From the alert history …
not in effect".

![Alert history](images/config-alerts-history.png)

**What the posts show:**
- a card in the alert type's color with the key facts and buttons (*Open on map*, *Who's
  inside*, *Report*, *NWS text*);
- a map: storm-relative velocity from the nearest radar for tornado alerts (redrawn from
  Level II when a fresh scan is ready), reflectivity for others, temperatures for heat
  and cold;
- links to the NWS hazard page, IEM's product text, IEM's VTEC page and, for warnings,
  IEM Cow;
- a line saying where it came from: *Via NWWS-OI, 6 s after issue* or *Via the NWS alerts
  API, 1 min 35 s after issue*.

### Testing without weather

- **Slack Streams → Test messages:** a sample of any message type (any NWS event as new,
  updated, cancelled or expired; HWO, FTM, PNS; an LSR; a spotter report; any SPC product)
  sent to its stream, built for the office you pick. Every test is marked
  **TEST MESSAGE ONLY**. Reports filed from a test post's link are test reports.
- **Slack Streams → Test warnings:** draw a test warning on the map (or let it make a storm
  shape around a spot), pick a type and length, and whether only you or everyone sees it.
  It's marked TEST everywhere. Use it to check My Alerts, direct messages and Who's inside.

![Test messages](images/config-test-messages.png)

## Report log

People with the Public safety / EMA / NWS role, net control and administrators get a
**Report log** tab on the public site: every spotter report in a date range with its
disposition, contacts and injuries / fatalities, exportable as CSV or GeoJSON.

![Report log](images/report-log.png)

## Organizations and districts

**App Config → Organizations** (Organizations & districts):

1. Add the sponsoring organizations (name, short name, notes). Hide one that's no longer
   active, or remove one nothing uses.
2. Choose one, then give it **roles** of its own with its own titles (Section Emergency
   Coordinator, say), each held by an account, a contact, or *Vacant*.
3. Add its **districts** (name, code, color), tick each district's counties, and add
   coordinators for the whole district or one county. A vacant post can name who's
   covering it.

Members see them on the maps under Layers → **Districts** and on the **Districts** page
(from the Directory). Coordinators' phones and emails show only to signed-in, approved
people.

![Organizations and districts](images/config-districts.png)

![The public Districts page](images/districts.png)

## Callsign authorities

Club and office callsigns (K4NWS, say) that people may operate as during a net: add them in
Data admin → *Callsign authorities*, or on the public site at `/net/callsigns/`, each with a
**trustee**. Each is an allow list (only the listed people, with dates) or a deny list
(anyone licensed except the listed people). Trustees and their backups manage the list
from an **Authorizations** tab.

![Callsign authorities](images/net-callsigns.png)

## Statistics

The **Statistics** tab on the public site:

| Tab | Who sees it | What it shows |
|---|---|---|
| Nets | Everyone | Nets in a date range: hours, NCS, check-ins, unique stations, repeaters, reports |
| Alert relay | Everyone | Slack posts by action and failures; delay from issue to post (median, 90th percentile, worst); the slowest posts |
| Licenses | Everyone, when the FCC data is on | Active amateur and GMRS licenses by county and district |
| User activity | Moderators, net control, administrators | Per person: reports, nets, NCS hours, sign-ins, last seen |
| Spotter training | Moderators, net control, administrators | Overdue, due soon, not recorded or current. Only administrators change how long training stays current |
| Moderation | Moderators, administrators | What's waiting, approvals and rejections, how long moderation took, flags by reason |

Each exports CSV, with times in your time zone.

![Statistics → User activity](images/stats-activity.png)

![Statistics → Alert relay](images/stats-relay.png)

## Errors and warnings

**Config → Status → Errors & warnings** lists the warnings and errors every service has
logged, newest first, with tracebacks, so you don't need shell access. Repeats are counted
on one row. Secrets are masked before anything is stored. See the
[Operations guide](operations-guide.md#monitoring).

![Errors and warnings](images/config-status-errors.png)
