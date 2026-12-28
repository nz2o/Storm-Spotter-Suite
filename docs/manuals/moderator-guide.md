# Moderator guide

For people with the **moderator** role. Moderators keep storm reports trustworthy and
deal with people who break the [Code of Conduct](../code-of-conduct.md). Administrators can
do everything here too.

## The Moderation tab

Moderators get a **Moderation** tab in the top bar of the public site. It has three parts:

- **Flags:** storm reports someone flagged as breaking the Code of Conduct, each with the
  reason and note.
- **Suspended accounts:** current suspensions, with *Lift*.
- **Hidden by moderation:** reports you or others hid.

![The Moderation tab](images/moderation.png)

## Flagged reports

Any approved member can flag someone else's report from its popup (*🚩 Report a
problem…*): false or misleading; showing injured or deceased people or other objectionable
content; personal or casualty details that shouldn't be shared; illegal; harassment; or
something else.

For each flag:

- **Hide** takes the report off the map and the lists, and replaces its Slack post with
  "removed by net control/admin".
- **Dismiss** closes the flags and leaves the report as it is.

Only administrators can delete a report or remove an account.

## Where reports come from

Storm reports come from signed-in, approved members, and publish straight away. That's why
moderation works after the fact, through flags. (The database and the Moderation
statistics already allow for reports sent without an account, which would wait for a
moderator, but the report form doesn't offer that today.)

![Report lifecycle](diagrams/report-flow.png)

## Suspending an account

On a person's profile page (the sender's name on the Moderation tab links there),
moderators get an **Account standing** section.

- Moderators suspend for **1, 6, 12, 24 or 48 hours**, never longer. The account comes
  back by itself when the time is up.
- Moderators can't suspend administrators or other moderators, and can't change or lift an
  administrator's suspension or ban.
- **A reason is always required.** Every suspension notifies the administrators, in Slack
  and by email.
- The suspended person is signed out and can't sign in. They see only the generic
  "This account isn't active" page. **They never see the reason or the end date**, so
  don't send them the reason through the app either.
- Longer suspensions and bans are for administrators.

![A person's profile, as a moderator sees it](images/person-moderator.png)

## What moderators can see

Moderators count as **officials** for profiles: they see what members share with
officials (phone numbers, email, emergency contact), and the phone numbers on reports,
which they need to verify reports.

## Statistics

Moderators see these Statistics tabs on the public site, besides the public ones:

- **Moderation:** what's waiting now (flags, and reports without an account if those
  are ever offered, with the oldest's age); for a date range, how many were approved or rejected and how long it
  took; rejected reports by reason; flags by reason with how many were hidden, dismissed
  or still open.
- **User activity:** reports, nets, sign-ins and last seen, per person.
- **Spotter training:** who's overdue, due soon, not recorded or current.

![Statistics → Moderation](images/stats-moderation.png)

![Statistics → Spotter training](images/stats-training.png)
