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

Members’ reports appear immediately. An approved member can flag another person’s
report with **Report a problem**. Open the report and review the flag, notes, and
photos against the [Code of Conduct](../code-of-conduct.md). You can also open
**Moderation** directly on a report without waiting for a flag.

```mermaid
flowchart TD
    A[Review the report] --> B{What breaks the rules?}
    B -->|Nothing| C[Dismiss open flags]
    B -->|One photo| D[Hide the photo]
    B -->|The report| E[Choose a reason and hide the report]
```

**Dismiss** closes the flags and leaves the report visible. **Hide** removes the
report from maps and lists and closes its flags. With Slack bot delivery, the bot
also deletes its post, replies, and photo uploads. Webhook posts remain in Slack.

**Unhide** restores a report hidden by moderation and posts it again to Slack.
Net control handles rejected reports separately. Only administrators can delete
reports or remove accounts.

## Where reports come from

The report form requires an approved account. The diagram shows where moderation
fits into the reporting process.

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

- **Moderation** shows open flags, the oldest waiting item, review times, and outcomes by reason.

- **User activity:** reports, nets, sign-ins and last seen, per person.
- **Spotter training:** who's overdue, due soon, not recorded or current.

![Statistics → Moderation](images/stats-moderation.png)

![Statistics → Spotter training](images/stats-training.png)
