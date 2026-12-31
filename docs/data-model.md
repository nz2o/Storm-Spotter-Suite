# Public data model

A spotter can submit a report without an active net. A net controller can then attach that
report to one or more nets. Each net records its own disposition while everyone refers to
the same original observation. Start with [reports](#spotter-reports) and [net logs](#net-logs)
to trace that path.

The application database holds accounts, weather products, reports and operations.
The optional APRS monitor uses a separate database. This guide describes structure only.
Use the application's permission-checked views or API for access to records.

## Reading the diagrams

Each box is a table. Read a line from the parent to the child. Its label names the foreign
key on the child. At either end, two bars mean exactly one, a circle and bar mean zero
or one, and a circle and fork mean zero or more. For example, a user can have many saved
places and each saved place belongs to one user.

The diagrams select relationships for each workflow. The [table catalog](schema/table-catalog.md)
lists every primary and foreign key in the [application](schema/mvp1-ddl.sql) and
[APRS](schema/aprs-monitor-ddl.sql) schema snapshots, including audit fields.

## Accounts and locations

```mermaid
erDiagram
    accounts_user ||--o{ socialaccount_socialaccount : "user_id"
    accounts_user ||--o| accounts_user_preferences : "user_id"
    accounts_user ||--o{ accounts_saved_place : "user_id"
    accounts_user ||--o{ accounts_location_fix : "user_id"
    accounts_user ||--o{ accounts_policy_acceptance : "user_id"
    accounts_policy_document ||--o{ accounts_policy_acceptance : "document_id"
```

Use `accounts_user.id` for attribution within this installation. A provider and its
`uid` identify a linked sign-in account. The Slack ID used for workspace mentions has
a separate purpose. [Offline identity](offline.md#offline-sign-in) is still planned.

Saved places keep one row per user and kind, such as home or work. Location fixes record
positions separately. A policy acceptance is unique to a user and document.

## Alerts and delivery

```mermaid
erDiagram
    alerts_office |o--o{ alerts_alert : "office_id"
    alerts_event_type ||--o{ alerts_alert : "event_type_id"
    alerts_alert ||--o{ alerts_alert_version : "alert_id"
    alerts_alert_version |o--o{ alerts_alert : "latest_version_id"
    alerts_alert ||--o{ slack_thread : "alert_id"
    slack_relay_stream ||--o{ slack_thread : "stream_id"
    slack_relay_stream ||--o{ slack_post : "stream_id"
    alerts_alert_version |o--o{ slack_post : "alert_version_id"
```

An alert groups revisions. Follow `latest_version_id` for the current revision when
present, or query versions by `alert_id` for history. A thread connects an alert to a
relay stream. Posts record individual deliveries and can also refer to other products.
For example, an office's local storm report lives in `alerts_local_storm_report`.

## Spotter reports

```mermaid
erDiagram
    accounts_user |o--o{ reports_spotter_report : "submitted_by_id"
    reports_hazard_type ||--o{ reports_spotter_report : "hazard_id"
    alerts_alert |o--o{ reports_spotter_report : "alert_id"
    reports_spotter_report ||--o{ reports_observation : "report_id"
    reports_spotter_report ||--o{ reports_report_photo : "report_id"
    reports_spotter_report ||--o{ reports_report_edit : "report_id"
    reports_spotter_report ||--o| reports_casualty_report : "report_id"
```

A hazard is required. The submitting account and alert are optional. Use the report
ID to retrieve observations, photos and edits. Fetch each collection separately when
counting records. Joining two photos and three observations directly produces six rows
for one report. Casualty details have at most one row per report.

## Net logs

```mermaid
erDiagram
    nets_net ||--o{ nets_station : "net_id"
    accounts_user |o--o{ nets_station : "user_id"
    nets_net ||--o{ nets_ncs_shift : "net_id"
    accounts_user |o--o{ nets_ncs_shift : "user_id"
    nets_net ||--o{ nets_net_report : "net_id"
    reports_spotter_report ||--o{ nets_net_report : "report_id"
    nets_net ||--o{ nets_log_entry : "net_id"
    reports_spotter_report |o--o{ nets_log_entry : "report_id"
```

Start with `nets_net.id`. Read the roster from `nets_station`, control assignments
from `nets_ncs_shift` and the operating log from `nets_log_entry`. A station can check
in without a linked account. A log entry can stand alone.

To find the reports handled by the net, follow `nets_net_report.report_id` to
`reports_spotter_report.id`. The unique net and report pair prevents duplicate
associations. Preserve both the association and the log when designing
[disconnected operations](offline.md#sync-after-reconnection).

## Organizations and scheduling

```mermaid
erDiagram
    nets_organization ||--o{ nets_district : "organization_id"
    nets_district ||--o{ nets_district_county : "district_id"
    nets_organization |o--o{ nets_schedule : "organization_id"
    nets_net_type ||--o{ nets_schedule : "net_type_id"
    nets_schedule |o--o{ nets_net : "schedule_id"
    nets_organization |o--o{ nets_net : "organization_id"
    nets_net ||--o{ nets_net_repeaters : "net_id"
    nets_repeater ||--o{ nets_net_repeaters : "repeater_id"
```

A district groups counties within an organization. A schedule describes planned
activity. A net records an actual operation and can exist without a schedule.
Use the net's repeater links to see which repeaters belong to that operation.

## APRS monitor

```mermaid
erDiagram
    aprsmon_site ||--o{ aprsmon_signal : "site_id"
    aprsmon_site |o--o{ aprsmon_hour_count : "site_id"
```

Signals require a receiving site. An hourly count can exist without a site.
`aprsmon_station` uses a callsign as its key. Position and weather observation
history use the pair `(callsign, heard_at)`. These are observations of radio stations.
A matching callsign alone does not establish account ownership.

The listener manages hourly position partitions at runtime. The application keeps
`aprs_message` in its own database with optional sender and recipient account links.
There is no cross-database foreign key to a monitor station.

## Keeping this reference current

After schema changes, follow the [schema review](schema/mvp1-schema-review.md) to
refresh the affected snapshot, then compare the catalog and diagrams against the
new keys and nullability. Check migrations for changes newer than a snapshot.
