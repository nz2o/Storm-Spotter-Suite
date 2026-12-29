# User guide

[Send a report](#sending-a-storm-report) · [Share your location](#your-status-and-location) · [Change your profile](#your-profile) · [Distress calls](#distress-calls)

> Storm Spotter Suite is not a life-safety tool. In an emergency, call 911 first. Follow
> official NWS warnings and local emergency management.
>
> Read the full [Disclaimer, Safety & Support](../disclaimer.md) for safety guidance,
> warranty and support terms, and the photo and media release.

## Signing in

Choose a sign-in method offered by your site. You may see Slack, Google, Microsoft,
email and password, or a passkey. You can add a passkey or an authenticator app
under **Two-factor & passkeys**.

Open **Privacy Policy**, **Disclaimer**, or **Code of Conduct** from the footer.
During signup, you can also select the policy title beside its checkbox.
Choose **Close** or press **Esc** to return. The **GitHub** link at the bottom
right opens the project repository in a new tab.
Opening a policy leaves the agreement checkbox unchanged.

New members confirm they are at least 13 and accept the site policies. If you see
**Waiting for approval**, your request is already in. Your site may approve it
automatically. Otherwise, an administrator reviews it.

### First sign-in

The next time you open the public site after approval, select **Continue** on the
welcome screen. The wizard saves each completed step to your account. If you
leave halfway through, sign in on any device to resume at the first unfinished step.

```mermaid
flowchart TD
    A[Account approved] --> B[Welcome]
    B --> C{Any agreements missing?}
    C -->|Yes| D[Read and accept outstanding policies]
    C -->|No| E[Review optional settings]
    D --> E
    E --> F[Review and finish setup]
    F --> G[Open the site]
```

| Step | What to do |
|---|---|
| 1. Welcome | Confirm you’re signed in to the right account. |
| 2. Site agreements | Confirm your age if asked. Read the policies and check any outstanding boxes. You won’t need to agree twice. |
| 3. Contact information | Check your name and phone. Add an emergency contact before reporting or running a net. Callsigns are optional. |
| 4. Your area | Choose a time zone and primary NWS office. Optionally add a ZIP code and set Home, Work, or both on the map. |
| 5. Privacy and tracking | Choose who sees each part of your profile and whether live tracking starts, asks, or stays off at sign-in. |
| 6. Live map | Choose a Home radar or leave it on Automatic. If display syncing is on, choose a map style and whether to show radar. |
| 7. Review | Check your settings and choose **Finish setup**. |

On step 4, select **Home** or **Work**. Type an address and choose **Find** to
check the pin, tap the map directly, or choose **Use my location**. Drag the pin
to adjust it. **Enter coordinates** also accepts latitude and longitude in
decimal degrees. Repeat for the other place if you like.

To remove a saved pin, check **Clear Home** or **Clear Work**. Choose **Save
and continue** to apply changes. **Skip for now** keeps both saved places.
You can edit these same pins later in **Places → Home & Work** or by replaying setup.

On step 5, expand **Choose who sees each profile detail** to review who can
see your phone number, emergency contact, location history, and other information.

![First sign-in privacy and tracking options](images/onboarding-privacy.png)

Use **Save and continue** on steps 3–6 to keep your changes. **Skip for now**
keeps the previous values. **Back** returns to the preceding step without saving
the current form. After you finish, use [Profile](#your-profile), [Places](#places),
and the [map](#the-live-map) to make changes.

## The live map

The home page is a live map between two panels:

- **My Alerts** and **Active alerts** on the left: the alerts and outlooks where the app
  thinks you are, every active alert for the site's offices, and each office's Hazardous
  Weather Outlook.
- **Recent reports** on the right, with **Send a report**.
- The **Net log** along the bottom while a net is open.

![The live map](images/home-map.png)

Signed out, visitors see the public map: alerts, and a public summary of reports.

![Signed out](images/home-signed-out.png)

On a phone, the panels stack and fold away:

![The live map on a phone](images/home-phone.png)

**Panels:** drag the border between two panels to resize them, or press **–** to fold one
into a thin strip. The map takes the space.

**Legend:** lists what's in view. Click a type to hide it, click again to show it.

**Popups:** click an alert for its text and the distance and direction from you
("12.4 nm NE", or "you're inside"); click a report for who sent it and **Full report…**.

### Layers and radar

The map's **Layers** panel holds:

- **Radar** shows a national mosaic or one station’s products. Choose **Pick on map**
  to select a station, **Automatic** to let the app choose, or **Home radar** in
  your profile to save a preference. See [how automatic selection works](../map.md#automatic-radar).

- **Alerts,** with filters for warnings, watches, advisories and statements.
- **SPC outlook:** Day 1–3 categorical and probabilities, Day 4–8, fire weather.
- **Surface observations, river gauges, NOAA Weather Radio coverage.**
- **APRS stations** (if your site runs the monitor), **repeaters**, **FCC operators** and
  **people positions** (if your site turns them on for you), **districts**, **place
  lists** and **placefiles**.
- **Maidenhead grid squares,** labeled by zoom.
- **Base map:** Roads, Satellite or Topographic (and the hybrids with roads), Dark or
  Light.

### Playback

**▶ Playback** in the map's header opens a bar along the bottom. Pick the last 1, 3, 6, 12
or 24 hours (or a custom window), **Load**, then play, pause, step or drag the slider, at
1, 2 or 4 frames a second. Radar, the alerts that were actually in effect at each moment,
and storm reports are replayed; other layers stay live. **Back to live** ends it.

### Display settings

Your layers, radar, hidden legend types, the Recent reports filter and panel layouts are
saved with your account, so they follow you to another phone or computer. Manage them on
your profile under *Display settings*.

## Sending a storm report

Press **Send a report** on the home page, or **📝 Report what you see** on an alert post in
Slack (the report is then tied to that warning).

![The report form](images/report-form.png)

1. **Report source:** *Self* (you saw it), a third party (by amateur radio, a member of
   the public or a trained spotter), or something heard (EMA, radio, TV, social media).
   Third parties' names and phones are kept for follow-up, never posted.
2. **Location:** *Use my location* or tap the map, *Cross streets*, or a *Landmark*. Typed
   places are looked up as you go, with a pin you can drag if it's wrong.
3. **When:** the time it happened, in your time zone; defaults to now.
4. **What happened:** severe (tornado or funnel, rotating wall cloud, hail by size, wind by
   Beaufort scale or measured, flooding, damage, injuries or fatalities), non-severe (rain,
   snow, sleet, freezing rain, lightning and more) or other, with notes.
5. **Photos** (optional): from the phone or links, or *Sent via Slack*, *Available on
   request* or *No photos*. Before uploading, review the
   [photo and media release](../disclaimer.md#photo-and-media-release).

Confirm the report is accurate, then **Send report**. **No signal?** The report is kept on
the phone as *Not sent yet* and sent, exactly once, when the connection returns.

What happens next:

![Report lifecycle](diagrams/report-flow.png)

Your report appears on the map and in Slack as a *spotter report, not an official NWS
report*. If a net is open, net control sees it in their queue and marks it relayed to the
NWS, or not.

**Flagging a report:** if someone else's report breaks the Code of Conduct, use *🚩 Report a
problem…* in its popup. A moderator looks at it.

**Share links:** *🔗 Share link…* in a report's popup gives a link that shows that one
report (without contacts or injuries) to someone who isn't signed in.

### My reports

**My reports** lists what you sent. You can correct a report for a while after sending it
(2 hours by default), or until net control secures the net it's in.

![My reports](images/my-reports.png)

## Your status and location

The **My status** menu in the top bar (left of your name) sets what net control and others
see:

| Status | Means |
|---|---|
| Offline | Not shown |
| In service | You can choose whether to start live tracking |
| Responding, On site, Mobile | Starts live tracking |
| Home, Work | You're at your saved place |

- **Live tracking** follows your device and records your position at most once a minute.
  The browser's permission prompt is your consent. Stop it any time.
- **Your dot** is colored by age: green under 5 minutes, yellow under 15, red under an hour,
  then gray until it ages out (your choice, 15 minutes to 24 hours).
- **History:** kept for the number of days you choose (up to your site's limit), then
  deleted. *Delete my location history* on your profile clears it.
- **During a net:** a *Net* section lets you tell net control you're departing for a place,
  with a status and ETA, and that you've arrived.

## Places

The **Places** tab holds your own map places, each on its own page:

- **My place lists:** lists of points and areas (shelters, staging areas, repeaters), with
  a color and icons. Ask for a list to be made public, with a note.
- **Home & Work:** shown on your own maps, used for My Alerts, and (if you allow it) for
  where you probably are.
- **Location tracking:** when to start tracking at sign-in, how long your dot shows, how
  long history is kept, which alerts send you a Slack direct message when you're inside
  one (Tornado Warning by default), and pop-up notices.
- **My placefiles:** upload GR-style placefiles that only you see on the map.
- **Placefiles for GR2Analyst:** links to this site's data for GR2Analyst and GRLevel3.

![My place lists](images/places.png)

![Home & Work](images/places-home-work.png)

![Location tracking](images/places-tracking.png)

![Placefiles for GR2Analyst](images/places-placefiles.png)

## Your profile

Select **Replay account setup** at the top of Profile to walk through the
[first-sign-in steps](#first-sign-in) again. Your saved settings are prefilled.
**Save and continue** applies changes immediately. **Skip for now** keeps that
step unchanged. **Return to Profile** ends the walkthrough without undoing saved
changes. You can reread policies without accepting them again.

Your **Profile** (from your menu) holds your name, callsigns (amateur and GMRS), DMR and
public safety radio IDs, spotter training dates, emergency contact, phone numbers, time
zone, ZIP code, CWAs and photo.

**Who sees what:** your name and amateur callsign are always shown, as on your reports.
For the rest, choose *Other spotters* or *Officials only* (administrators, moderators,
public safety and, during nets, net control). Phone numbers, email and emergency contact
default to officials only. Turn off *Show my profile to other spotters* to leave the
directory.

**Your data:** download everything the site holds about you, or deactivate your account.
The privacy contact is shown on your profile.

![Profile](images/profile.png)

## The directory

The **Directory** tab lists members who show their profile, searchable by name, callsign
or CWA. It links to the **Districts** page: organizations' districts and coordinators.

![Directory](images/directory.png)

## Distress calls

**🆘** in the top bar raises a distress call: **PAN-PAN** (you need help, no immediate danger
to life) or **MAYDAY** (grave and imminent danger to life), with an optional reason. Call
911 first if life is at risk: this isn't a replacement.

While it's open, you show on the home and net maps with a pulsing marker at your live
position (else your Home or ZIP code), it's posted to Slack, and the top bar lets you send
updates, upgrade to MAYDAY, or close it (with a reason).

## API keys

If your site allows it and you have the Developer role, **API keys** in your menu makes
keys for the read-only API: storm reports and nets, as JSON, CSV or GeoJSON. A key is shown
once. The documentation is at `/api/` on the public site.

![API keys](images/api-keys.png)

![The API documentation](images/api-docs.png)

## Times

Every time is shown in your profile's time zone (else the site's), labeled with the zone,
for example `19:34 CST`. Hover the clock in the top bar for UTC.
