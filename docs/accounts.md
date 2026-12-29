# Accounts, privacy, and roles

[Manuals](manuals/README.md) · [Installation](installation.md)

## Sign-in

People can sign in with **Slack**, **Google**, **Microsoft**, an **email + password**, or a **passkey**, shown side by side on the sign-in page (Slack and Google first). Two-factor (authenticator app plus recovery codes) and passkeys are optional for everyone, from *Two-factor & passkeys* in the user menu. There are no emailed sign-in links.

Turn each option on in the admin panel: **Config → Sign-in**. Client secrets are encrypted with `FIELD_ENCRYPTION_KEY`. The page lists the exact callback URLs to register for both the public and admin hosts:

- **Slack:** reuse the relay's Slack app. Download a fresh manifest from Config → Slack Streams → Delivery Configuration (it adds the `openid email profile` user scopes and the callback URLs) and update the app with it, then copy *Client ID* and *Client Secret* from the app's Basic Information page. Sign in with Slack only accepts people from the relay bot's workspace plus any **trusted workspaces** you add on the Sign-in page. For other workspaces, turn on *Manage Distribution* in the Slack app.
- **Google:** Google Cloud → APIs & Services → Credentials → *OAuth client ID* (Web application), with the redirect URIs from the Sign-in page.
- **Microsoft:** Microsoft Entra → App registrations (Web platform), with the redirect URIs from the Sign-in page and a client secret. Set *Tenant* to `common` (any Microsoft account), `organizations` (work/school only) or your tenant ID.
- **Email + password:** on by default. If you turn it off, staff can still sign in with a password, so the admin panel can't lock you out.

## Account approval

Members can request an account with email, Slack, Google, or Microsoft. They
confirm they are at least 13 and accept the [Privacy Policy](privacy-policy.md),
[Disclaimer](disclaimer.md), [Trademarks policy](trademarks.md), and
[Code of Conduct](code-of-conduct.md). The app records the version, time, and
IP address. Members who have never agreed see a [one-time prompt](manuals/user-guide.md#signing-in).

In **Config → Accounts**, review requests or choose **Add a person**. Members
can sign in with a verified matching email or use **Forgot password** to set a password.

- **Automatic approval** can cover approved Slack workspaces, the site’s own workspace,
  or neither. Pending members can qualify on their next Slack sign-in. Also check
  the [public safety domain rules](#roles-and-permissions).
- **Slack notifications** include the applicant’s name and a link. Contact details stay on the site.
- **Trained spotter** is an administrator’s designation. Set it during approval,
  under **Trained spotters**, or in Data admin. Self-reported training dates alone
  do not add the graduation cap to reports.
- **Before reporting or running a net**, members need a name, phone number, and
  emergency contact. They can also add amateur and GMRS callsigns, a DMR ID, and a public safety radio ID.

### After approval

The next public visit opens [first-sign-in setup](manuals/user-guide.md#first-sign-in).
Members who signed up themselves can review the documents they already accepted.
Accounts created by an administrator may still need to confirm their age and
agree to the policies. An administrator can use Config independently of the
personal wizard on the public site.

## Site privacy policy

The public address is `/policies/privacy-policy/`. The [bundled policy](privacy-policy.md)
is the default. An administrator can [publish a site policy](manuals/admin-guide.md#edit-the-privacy-policy).
The app stores the Markdown in `accounts.privacy_policy` in the existing site settings
table. Deployment sync uses this text until an administrator restores the default.

Publishing changed text selects a version by content. Earlier agreements stay
linked to the version accepted. If the policy changes while a signup or agreement
form is open, reload the form and review the current text before submitting.

## Profile settings

**Profile photos (FR-94, FR-180).** People's photos show in the top bar, the spotter directory and profile pages, and as their icon wherever their location is on a map: their own marker, their station on a net map, and an APRS station with their callsign (signed-in viewers only). Without one, their initials show (and maps keep the usual icon). Each person can upload a photo (Profile → *Profile photo*), and the photo from their Slack or Google sign-in is copied when they sign in with it (refreshed at each sign-in; Microsoft sign-in carries none). Every photo is cropped to a square, re-saved without its metadata, and kept in the `media` volume (`media/avatars`), so pages never load images from Slack or Google. **Config → Accounts → Profile photos** turns uploads on or off, picks which sign-in photos are used and in what order (default Slack, then Google), sets the largest upload (default 5 MB), and has *Fetch sign-in photos for everyone now* for people who haven't signed in since. Each person chooses which photo shows (automatic: their upload first), or none, and who sees it is the *Profile photo* line of *Who sees my profile* (default: other spotters). A suspended, banned or deactivated person's photo isn't shown to others; removing an account deletes its photos.

**Privacy contact and data downloads (FR-187, FR-188).** Set **Config → Accounts → Privacy requests** to the person or role, and the email address, that handles privacy requests for your site. It's shown at the top of the privacy policy page, on everyone's profile page and in their data download. Until it's set, those say the site hasn't named one yet. Each person can download a ZIP of their own data from Profile → *My data* → **Download my data**, once every 10 minutes. It covers their profile, sign-ins, places, location history, storm reports and photos, net check-ins, messages and settings. It leaves out secrets, which staff acted on their records, and staff notes about them; those go through the privacy contact.

**Editing someone's profile.** Administrators can edit anyone's profile from **✏️ Edit profile** on their profile page, or by clicking their name in Config → Accounts: name, callsigns and radio IDs, emergency contact, training dates, time zone, ZIP code, phone numbers, CWAs, *Who sees my profile*, and their photo (choose which shows, upload one, or remove an uploaded or copied one). The change is recorded as made by the administrator. Their email, password, linked sign-ins, two-factor, places and location tracking stay theirs to change.

The admin panel uses the same sign-in page and options, with its own session (signing in on the public site doesn't sign you in to the admin). Only administrators get in. Make someone an administrator from the admin panel's Users list (*Set role* action), where you can also suspend and reinstate accounts.

### Removing an account

Open the person in the admin panel's Users list and choose **Remove account…**. Only administrators can do this, and you type the username to confirm. Staff accounts must have their admin role taken away first.

- **Under 13 (COPPA):** the account and everything it submitted are deleted:
  - sign-in links, emails, phones and emergency contact;
  - passkeys and 2FA;
  - policy agreements and login history;
  - spotter reports and the bot's Slack posts of them.

  This follows COPPA: once you know you hold a child's personal information without parental consent, delete it.
- **Other reason:** you choose either:
  - **delete everything** (as above), or
  - **erase personal details**: sign-in is blocked and the account becomes `removed-<id>`, but its reports stay, with no name or callsign.

  A reason is required.

Slack posts sent by webhook, or that Slack refuses to delete, can't be removed automatically. The result message gives the count, and you delete those by hand in the spotter channel.

Every removal is logged under **Accounts → User removals**: who removed the account, when, why, and what was deleted. The log keeps nothing about the person, so don't put their details in the reason.

The generic Django delete for users is turned off; use Remove account instead.

## Times and time zones

Times are stored in UTC but always **shown in local time**, marked with the zone (`14:05 CDT`): the zone on the person's profile, or else the site's **Default time zone** (Config → Reports), which signed-out visitors see too. That covers the top-bar clock (hover it for UTC), the map, report lists and popups, net pages and logs, and the admin console. Slack posts, which have no single viewer, show the site's default zone: `19:34 CST Dec 02` (UTC only if no default zone is set), plus the reporter's own zone on a spotter report when it's a different one.

## Roles and permissions

**Roles** are set on **Config → Accounts → People and roles** (search by name, callsign or email):
- **Role**: administrator (the admin panel, with every permission in Data admin as a superuser has, and every Config page), moderator or standard. You can't remove your own administrator role, or the last administrator's;
- **Net control** ([net control guide](manuals/net-control-guide.md));
- **Public safety / EMA / NWS**: for emergency management, public safety and NWS staff. They, net control and administrators see the *injuries and fatalities* section and the sender's phone on a storm report, and get a **Report log** tab: every spotter report in a date range, with dispositions, contacts and injuries / fatalities, exportable as CSV or GeoJSON. The role adds no moderation, net control or admin powers.
- **Developer**: may make API keys for the read-only API (see [Read-only API](api.md) below). It gives no other powers.

**Public safety role by email domain** (Config → Accounts). People with a *verified* email address in a trusted domain get the Public safety role automatically: when Google, Microsoft or Slack vouches for the address at sign-in, when they confirm an address by email, or when you approve them. The default domain is `.gov` (any address ending in .gov). Add full domains such as `ema.example.org` for agencies that aren't on .gov. Choose whether that only gives the role (the account still waits for approval; the default), gives the role and approves the account, or is off. A waiting request with such an address shows a **Public safety** chip. The role is never removed automatically.

## Directory visibility

**Profiles and the spotter directory (FR-96).** Every approved user has a profile page, seen only by people signed in with an approved account (never by the public). Names on report popups and the net roster link to it, and the **Directory** tab lists everyone who shows their profile, searchable by name, callsign or CWA. On **Profile → Who sees my profile**, each person chooses, per item, **Other spotters** or **Officials only**:
- GMRS callsign, DMR / public safety radio IDs, training dates and CWAs default to *Other spotters*; phone numbers, email and emergency contact default to *Officials only*. Name and amateur callsign are always shown, as on reports.
- *Show my profile to other spotters* off: spotters see only the name and callsign, and the person isn't in the directory.
- **Officials** are administrators, moderators and the Public safety / EMA / NWS role, always. The **Net control** role counts while any net is active, and between nets only for people who took part in a net they ran (checked in, or had a report in its queue). Someone who opened a net without the role counts only while they're its acting NCS, and loses it when someone takes over or the net is secured.
- The choices also apply to report popups (GMRS and radio IDs kept for officials aren't shown to others). Phone numbers on reports (the reporter's, and a third-party source's) go to administrators, public safety and moderators (who verify reports) always (FR-97), and to net control on the same timing as above: the Net control role while a net is active or for reports in or from people in nets they ran, an acting NCS only while acting. That applies to the report popup, the report log and its exports. Moderators also have the **Report log** (and its CSV / GeoJSON exports), without the injuries / fatalities.

## Deactivation and suspensions

**Deactivating an account (FR-119, FR-120).** Nobody can delete their own account; on Profile → *Deactivate my account…* they can deactivate it. They're signed out and can't sign in again until an administrator reactivates them in **Config → Accounts → Deactivated accounts**. Meanwhile their phone numbers, emails and emergency contact are kept but shown to administrators only (not moderators, net control or public safety); name and callsign stay on their past reports and net logs; they're left out of the directory. Accounts with administrator access can't deactivate themselves: take the role away first.

**Suspensions and bans (FR-109).** On a person's profile page (the sender's name on the Moderation tab links there), moderators and administrators get an **Account standing** section:
- **Moderators** suspend for 1, 6, 12, 24 or 48 hours, never longer. The account comes back on its own when the time is up (checked every minute). They can't suspend administrators or other moderators, and can't change or lift an administrator's suspension or ban.
- **Administrators** suspend or **ban / lock** anyone but themselves, moderators included, for a set time, until a date, or with no end. A new one replaces the current one.
- A reason is always required. **Every suspension or ban notifies the administrators**: a notice in the Slack channel set under Config → Accounts → *Tell administrators in Slack*, and an email to each administrator when the site sends email.
- A suspended person can't sign in (and is signed out). Current suspensions are listed on the Moderation tab and in **Config → Accounts → Suspended and banned**, with *Lift*. The data admin's *Suspend selected users* (no end) and *Lift suspension* actions do the same. Lifting doesn't undo a person's own deactivation, and reactivating doesn't undo an open suspension.
