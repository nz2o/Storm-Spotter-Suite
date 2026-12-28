# Net control guide

For net control stations (NCS), people with the **Net control** role, and Net Managers.
The net pages are under **Net** in the top bar of the public site. A dot on it means a net
is open (gray while on standby).

![Net lifecycle](diagrams/net-flow.png)

## Who can start a net

- People with the **Net control** role can start a net at any time, and **Take over NCS**
  from whoever is acting. Administrators always can.
- By default, while a watch or warning is in effect for one of the site's offices and no
  net is open, any approved member can start one. Administrators can change that in
  Config → Nets (approved members during a watch or warning, any approved member, or the
  role only).
- The NCS needs a complete profile, and a callsign they may use: their own amateur
  callsign, a club or office callsign they're authorized for, or a GMRS callsign for a
  GMRS net.
- Several nets can be open at once: one per sponsoring organization, and one with none.

## Before the first net

An administrator sets these up in Data admin:

- **Net types:** Check-in, Weather / SKYWARN, Training, Emergency (ARES / RACES), Traffic,
  NTS traffic, Public service event, Tactical, Rag chew, Swap / trade, Other.
- **Sponsoring organizations** (optional; also App Config → Organizations).
- **Repeaters:** callsign, frequency, offset, tone and location. Each one's *last used*
  time fills in by itself from nets and APRS.
- **Activation checklists:** a default one is seeded (announce the net, assign a backup
  NCS, read the active warnings, confirm liaison to the NWS office, closing
  announcement). An organization can have its own.
- **Disposition reasons** for *Not relayed* and *Rejected*.
- **Callsign authorities:** club and office callsigns, with a trustee (see the
  [Admin guide](admin-guide.md#callsign-authorities)).

## Starting a net

On the **Nets** page, open **Start a net** (or **Start another net**). Choose:

- the **name**;
- the **service:** Amateur radio, GMRS or Chat (a net held in text, with no callsigns);
- the **type** and the **sponsoring organization**;
- the callsign to **operate as**, when you have a choice;
- **Active** (running now) or **On standby** (open, not running yet, during a watch say:
  stations can check in and reports still join it);
- the **repeaters** (on GMRS, a channel) and the **area**: the offices whose alerts and
  reports belong to it.

![The Nets page](images/nets-index.png)

![Starting a net](images/nets-start.png)

## The net control screen

![The net control screen](images/net-screen.png)

The header shows the NCS, the frequency, active warnings in the area, station and report
counts, elapsed time, the station ID countdown, and the buttons: *Stand by* / *Activate*,
*Secure net*, *Check-in link*, *Report* and *All nets*.

Arrange the panels as you like: drag the borders, or press **–** to fold one away. The
layout is saved with your account.

### Checking stations in

The station box is made for the keyboard:

1. Type a callsign.
2. **Tab** to the type buttons and pick one with the arrow keys or **1**–**7**:
   Mobile, Mobile + APRS, Mobile + SpotterNetwork, Fixed, Standby, Portable, Short time.
3. **Tab** to the place (optional), then **Enter**.

The box clears, the cursor goes back to the callsign, and the type stays chosen for the
next station. Several at once work too:

```
KD4ABC, N4XYZ ma, W4QRS f Pelham City Hall
```

Keys after a callsign set its type: `m` Mobile, `ma` Mobile + APRS, `ms` Mobile +
SpotterNetwork, `f` Fixed, `s` Standby, `p` Portable, `sh` Short time. Words after that
are its place.

**Places:** type an address or place, or press **📍 Pin** and click the map. A place
looked up once is remembered, and a pin replaces the geocoder's guess for that text. A
fixed station checked in with no place goes where that callsign last checked in from.

Each roster row has the type buttons, **📍** to pin it, **📻** for off-frequency, and
**Out**. Recent check-outs are listed below. Signed-in members show their status and live
position, and a *trail* link draws where they've been.

### Regulars

Under the roster, **Regulars** lists people who checked in to earlier nets of the same
kind and aren't checked in now. "The same kind" means the same net type and sponsoring
organization, held in the same place (amateur radio: a repeater in common, else the same
frequency; GMRS: the same channel), whatever the net was called.

- Sort **A–Z** or **By county** (where they last checked in from, else their FCC license
  address).
- One click checks someone in as **F**ixed, **M**obile, **P**ortable, **S**hort **T**ime or
  **S**tand**b**y, with Mobile + APRS and Mobile + SpotterNetwork under **⋯**. The type
  they used last is highlighted.
- Someone who hasn't checked in for 90 days drops off. Change it for your kind of net from
  the list (30 days to a year). Administrators set the default in Config → Nets.
- The list remembers whether it's open and how it's sorted.

![Regulars, A–Z](images/net-regulars.png)

![Regulars by county](images/net-regulars-county.png)

### The report queue

Storm reports sent while the net is active from inside its area join it by themselves
(so do reports whose typed place couldn't be found). Reports from the 30 minutes before
activation are brought in too, and you can add any report by its number.

![Report lifecycle](diagrams/report-flow.png)

For each report:

- **Relayed to NWS:** its Slack post is edited to say so, and it gets a ✓ on the map.
- **Not relayed…** with a reason: duplicate, couldn't verify, below criteria, outside the
  area, retracted, no time, couldn't reach NWS, or other (with a note).
- **Reject…** with a reason (low quality, false report, safety concern, spam, other):
  hides it from the map, the lists and Slack.
- **Undo** puts it back to new.
- **Details** shows everything: observations, notes, time, place, source, the alert it was
  filed from. Injuries and fatalities and the sender's phone show to net control and the
  Public safety role.

### Frequency and station ID

- **Frequency:** activation sets it to the first repeater. Type a frequency in MHz (or pick
  a repeater) and press **QSY** to move the net, which logs "QSY from … to …", or **Mark**
  to correct it without a QSY. Typing a GMRS channel (`ch 7`, `GMRS 18`) marks its
  frequency.
- **Station ID:** a countdown to the next identification (amateur every 10 minutes by
  default, GMRS 15). **✓ ID given** logs it with the NCS callsign and restarts the
  countdown. It turns amber in the last minute and red, counting up as *OVERDUE*, once due.
- **Off frequency:** a station can tell you it's moving off the net frequency, from the
  net page. The roster shows "📻 Off net frequency → … since …" until they're back. You can
  log the same for any station with **📻**.

### Log, checklist and key points

- **Net log:** every check-in and out, status change, note, traffic (tick *Traffic*),
  report and checklist step, newest first, in local time. Type a station (optional) and
  the entry, then Enter.
- **Checklist:** the activation checklist, with progress.
- **Key points:** mark ICS sites on the net map: Incident Command Post, Staging Area, Base,
  Camp, Helibase, Helispot, EOC, Shelter, Medical / triage, Rally point or Other, each with
  a name and notes. Place one by address, a pin, or an area drawn on the map. Move,
  change or remove it later; each change is a log line.

### The net map

Tabs for Warnings, Reports (circles), Stations (squares), Notes and Key points, plus the
usual radar, offices and repeaters. Distress calls show above everything else.

## What members see

Approved members can open the net page read-only, check themselves in by name through the
**check-in link** (🔗 on the net screen, also in the Slack net notice), and tell you they're
departing, arriving or moving off frequency.

![A member's view of the net](images/net-viewer.png)

On a phone the net screen stacks its panels:

![The net screen on a phone](images/net-phone.png)

## Scheduled nets

**Nets → Net schedule** lists scheduled and recurring nets. Administrators and Net Managers
keep it (while no one has the Net Manager role, members of the Net control role do).

- Add a net with its name, service, type, organization, area, repeaters, planned NCS and
  operating callsign, first date and time, length, and how it repeats (once, daily, weekly
  on chosen days, monthly on a date, or "2nd Thursday" style).
- At the start time it can **open waiting for an NCS** (the default: anyone who may start
  a net presses **Take NCS**; if no one does by the end, it cancels itself), **open on
  standby** with the planned NCS, or **only be listed** with an **Open…** button.
- **Slack reminder:** minutes before, and the stream whose channel gets it, with a *Join
  the net* link.
- The Nets page's Upcoming list has **Cancel** for one coming net, and **Put back on**.

![Net schedule](images/net-schedule.png)

![Adding a scheduled net](images/net-schedule-new.png)

## After the net

**Secure net** checks everyone out and ends it. The log stays readable, and reports can
still be dispositioned by role holders and anyone who was NCS on it.

**📄 Report** (in the header, and beside each past net) opens the after-action report: the
net's facts, a summary, NCS shifts, stations, storm reports and what became of them,
traffic, the checklist and the full log, in your time zone. **Print / Save as PDF**,
**Download text** (for email) or **Download log (CSV)**.

![After-action report](images/net-report.png)

**Statistics → Nets** totals nets over a date range: hours, NCS, check-ins, unique
stations, repeaters and reports.

![Statistics → Nets](images/stats-nets.png)
