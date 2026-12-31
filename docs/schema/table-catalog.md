# Table catalog

Use the [data model diagrams](../data-model.md) to follow a workflow. Use this index to look up a join.
Each entry shows a source column → referenced table and column. A question mark marks a nullable
source column. A dash means the snapshot declares no outgoing foreign key. Commas in a primary key
mean the columns identify a row together.

The two schema snapshots omit framework internals and runtime partitions. References to Django
permission tables can therefore point outside this list. This index covers primary and foreign
keys only. Check the SQL for uniqueness, indexes and other constraints.

## Application

### account

| Table | Primary key | Foreign keys |
|---|---|---|
| `account_emailaddress` | `id` | `user_id` → `accounts_user.id` |
| `account_emailconfirmation` | `id` | `email_address_id` → `account_emailaddress.id` |

### accounts

| Table | Primary key | Foreign keys |
|---|---|---|
| `accounts_avatar` | `id` | `user_id` → `accounts_user.id` |
| `accounts_callsign_authority` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`trustee_id`? → `accounts_user.id` |
| `accounts_callsign_authority_backup` | `id` | `callsignauthority_id` → `accounts_callsign_authority.id`<br>`user_id` → `accounts_user.id` |
| `accounts_callsign_authorization` | `id` | `authority_id` → `accounts_callsign_authority.id`<br>`created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`user_id` → `accounts_user.id` |
| `accounts_distress_call` | `id` | `cancelled_by_id`? → `accounts_user.id`<br>`user_id` → `accounts_user.id` |
| `accounts_location_fix` | `id` | `user_id` → `accounts_user.id` |
| `accounts_login_event` | `id, occurred_at` | `user_id`? → `accounts_user.id` |
| `accounts_login_event_archive` | `id, occurred_at` | — |
| `accounts_policy_acceptance` | `id` | `document_id` → `accounts_policy_document.id`<br>`user_id` → `accounts_user.id` |
| `accounts_policy_document` | `id` | — |
| `accounts_saved_place` | `id` | `user_id` → `accounts_user.id` |
| `accounts_user` | `id` | `approval_decided_by_id`? → `accounts_user.id`<br>`created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`trained_spotter_by_id`? → `accounts_user.id` |
| `accounts_user_groups` | `id` | `group_id` → `auth_group.id`<br>`user_id` → `accounts_user.id` |
| `accounts_user_office` | `id` | `office_id` → `alerts_office.code`<br>`user_id` → `accounts_user.id` |
| `accounts_user_phone` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`user_id` → `accounts_user.id` |
| `accounts_user_preferences` | `user_id` | `user_id` → `accounts_user.id` |
| `accounts_user_presence` | `user_id` | `user_id` → `accounts_user.id` |
| `accounts_user_removal` | `id` | `removed_by_id` → `accounts_user.id` |
| `accounts_user_suspension` | `id` | `lifted_by_id`? → `accounts_user.id`<br>`suspended_by_id` → `accounts_user.id`<br>`user_id` → `accounts_user.id` |
| `accounts_user_user_permissions` | `id` | `permission_id` → `auth_permission.id`<br>`user_id` → `accounts_user.id` |

### alerts

| Table | Primary key | Foreign keys |
|---|---|---|
| `alerts_alert` | `id` | `event_type_id` → `alerts_event_type.id`<br>`latest_version_id`? → `alerts_alert_version.id`<br>`office_id`? → `alerts_office.code`<br>`test_by_id`? → `accounts_user.id` |
| `alerts_alert_version` | `id` | `alert_id` → `alerts_alert.id` |
| `alerts_event_type` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id` |
| `alerts_graphical_outlook` | `office_id` | `office_id` → `alerts_office.code` |
| `alerts_local_storm_report` | `id` | `first_text_product_id` → `alerts_text_product.id`<br>`office_id` → `alerts_office.code`<br>`text_product_id` → `alerts_text_product.id` |
| `alerts_nwr_coverage` | `id` | `transmitter_id` → `alerts_nwr_transmitter.callsign` |
| `alerts_nwr_transmitter` | `callsign` | — |
| `alerts_nwws_config` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id` |
| `alerts_office` | `code` | — |
| `alerts_river_gauge` | `lid` | — |
| `alerts_spc_product` | `id` | — |
| `alerts_surface_obs` | `station` | — |
| `alerts_text_product` | `id` | `office_id`? → `alerts_office.code` |
| `alerts_zone` | `ugc` | — |

### api

| Table | Primary key | Foreign keys |
|---|---|---|
| `api_key` | `id` | `revoked_by_id`? → `accounts_user.id`<br>`user_id` → `accounts_user.id` |

### aprs

| Table | Primary key | Foreign keys |
|---|---|---|
| `aprs_message` | `id` | `from_user_id`? → `accounts_user.id`<br>`to_user_id`? → `accounts_user.id` |

### core

| Table | Primary key | Foreign keys |
|---|---|---|
| `core_env_seen` | `name` | — |
| `core_place` | `id` | — |
| `core_rate_limit_hit` | `id` | — |
| `core_retention_policy` | `table_name` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id` |
| `core_site_setting` | `key` | `updated_by_id`? → `accounts_user.id` |
| `core_site_setting_history` | `id` | — |
| `core_zip_centroid` | `zip_code` | — |

### mfa

| Table | Primary key | Foreign keys |
|---|---|---|
| `mfa_authenticator` | `id` | `user_id` → `accounts_user.id` |

### nets

| Table | Primary key | Foreign keys |
|---|---|---|
| `nets_checklist_template` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`organization_id`? → `nets_organization.id` |
| `nets_checklist_template_item` | `id` | `template_id` → `nets_checklist_template.id` |
| `nets_disposition_reason` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id` |
| `nets_district` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`organization_id` → `nets_organization.id` |
| `nets_district_coordinator` | `id` | `county_ugc`? → `alerts_zone.ugc`<br>`district_id` → `nets_district.id`<br>`user_id`? → `accounts_user.id` |
| `nets_district_county` | `id` | `county_ugc` → `alerts_zone.ugc`<br>`district_id` → `nets_district.id`<br>`organization_id` → `nets_organization.id` |
| `nets_key_point` | `id` | `net_id` → `nets_net.id`<br>`set_by_id`? → `accounts_user.id` |
| `nets_log_entry` | `id` | `created_by_id`? → `accounts_user.id`<br>`net_id` → `nets_net.id`<br>`report_id`? → `reports_spotter_report.id` |
| `nets_ncs_shift` | `id` | `net_id` → `nets_net.id`<br>`user_id`? → `accounts_user.id` |
| `nets_net` | `id` | `activated_by_id`? → `accounts_user.id`<br>`created_by_id`? → `accounts_user.id`<br>`frequency_repeater_id`? → `nets_repeater.id`<br>`modified_by_id`? → `accounts_user.id`<br>`net_type_id`? → `nets_net_type.id`<br>`opened_under_id`? → `alerts_alert.id`<br>`organization_id`? → `nets_organization.id`<br>`schedule_id`? → `nets_schedule.id`<br>`secured_by_id`? → `accounts_user.id` |
| `nets_net_offices` | `id` | `net_id` → `nets_net.id`<br>`office_id` → `alerts_office.code` |
| `nets_net_repeaters` | `id` | `net_id` → `nets_net.id`<br>`repeater_id` → `nets_repeater.id` |
| `nets_net_report` | `id` | `added_by_id`? → `accounts_user.id`<br>`disposition_by_id`? → `accounts_user.id`<br>`net_id` → `nets_net.id`<br>`reason_id`? → `nets_disposition_reason.id`<br>`report_id` → `reports_spotter_report.id` |
| `nets_net_type` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id` |
| `nets_organization` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id` |
| `nets_organization_role` | `id` | `organization_id` → `nets_organization.id`<br>`user_id`? → `accounts_user.id` |
| `nets_repeater` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`organization_id`? → `nets_organization.id` |
| `nets_schedule` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`ncs_id`? → `accounts_user.id`<br>`net_type_id` → `nets_net_type.id`<br>`organization_id`? → `nets_organization.id`<br>`remind_stream_id`? → `slack_relay_stream.id` |
| `nets_schedule_offices` | `id` | `netschedule_id` → `nets_schedule.id`<br>`office_id` → `alerts_office.code` |
| `nets_schedule_repeaters` | `id` | `netschedule_id` → `nets_schedule.id`<br>`repeater_id` → `nets_repeater.id` |
| `nets_station` | `id` | `created_by_id`? → `accounts_user.id`<br>`net_id` → `nets_net.id`<br>`user_id`? → `accounts_user.id` |
| `nets_task` | `id` | `done_by_id`? → `accounts_user.id`<br>`net_id` → `nets_net.id` |

### placefiles

| Table | Primary key | Foreign keys |
|---|---|---|
| `placefiles_asset` | `id` | `placefile_id` → `placefiles_placefile.id` |
| `placefiles_feed_key` | `id` | `user_id` → `accounts_user.id` |
| `placefiles_place_icon` | `id` | `owner_id`? → `accounts_user.id` |
| `placefiles_place_item` | `id` | `icon_id`? → `placefiles_place_icon.id`<br>`list_id` → `placefiles_place_list.id` |
| `placefiles_place_list` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`reviewed_by_id`? → `accounts_user.id`<br>`submitted_by_id`? → `accounts_user.id`<br>`owner_id`? → `accounts_user.id` |
| `placefiles_placefile` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`owner_id`? → `accounts_user.id` |

### reports

| Table | Primary key | Foreign keys |
|---|---|---|
| `reports_casualty_report` | `report_id` | `report_id` → `reports_spotter_report.id` |
| `reports_content_flag` | `id` | `decided_by_id`? → `accounts_user.id`<br>`flagged_by_id`? → `accounts_user.id`<br>`report_id` → `reports_spotter_report.id` |
| `reports_hazard_type` | `code` | — |
| `reports_observation` | `id` | `report_id` → `reports_spotter_report.id` |
| `reports_report_edit` | `id` | `edited_by_id`? → `accounts_user.id`<br>`report_id` → `reports_spotter_report.id` |
| `reports_report_icon` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id` |
| `reports_report_photo` | `id` | `added_by_id`? → `accounts_user.id`<br>`hidden_by_id`? → `accounts_user.id`<br>`report_id` → `reports_spotter_report.id` |
| `reports_share_link` | `id` | `created_by_id`? → `accounts_user.id`<br>`report_id` → `reports_spotter_report.id`<br>`revoked_by_id`? → `accounts_user.id` |
| `reports_spotter_report` | `id` | `created_by_id`? → `accounts_user.id`<br>`hazard_id` → `reports_hazard_type.code`<br>`moderated_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`rejected_by_id`? → `accounts_user.id`<br>`submitted_by_id`? → `accounts_user.id`<br>`alert_id`? → `alerts_alert.id` |

### slack

| Table | Primary key | Foreign keys |
|---|---|---|
| `slack_config` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id` |
| `slack_post` | `id, posted_at` | `alert_id`? → `alerts_alert.id`<br>`alert_version_id`? → `alerts_alert_version.id`<br>`spc_product_id`? → `alerts_spc_product.id`<br>`spotter_report_id`? → `reports_spotter_report.id`<br>`storm_report_id`? → `alerts_local_storm_report.id`<br>`stream_id` → `slack_relay_stream.id`<br>`text_product_id`? → `alerts_text_product.id` |
| `slack_post_archive` | `id, posted_at` | — |
| `slack_relay_stream` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id` |
| `slack_relay_stream_event_type` | `id` | `event_type_id` → `alerts_event_type.id`<br>`stream_id` → `slack_relay_stream.id` |
| `slack_relay_stream_office` | `id` | `created_by_id`? → `accounts_user.id`<br>`modified_by_id`? → `accounts_user.id`<br>`office_id` → `alerts_office.code`<br>`stream_id` → `slack_relay_stream.id` |
| `slack_thread` | `id` | `alert_id` → `alerts_alert.id`<br>`stream_id` → `slack_relay_stream.id` |

### socialaccount

| Table | Primary key | Foreign keys |
|---|---|---|
| `socialaccount_socialaccount` | `id` | `user_id` → `accounts_user.id` |
| `socialaccount_socialapp` | `id` | — |
| `socialaccount_socialtoken` | `id` | `account_id` → `socialaccount_socialaccount.id`<br>`app_id`? → `socialaccount_socialapp.id` |

### uls

| Table | Primary key | Foreign keys |
|---|---|---|
| `uls_address_override` | `id` | `created_by_id`? → `accounts_user.id` |
| `uls_area` | `id` | — |
| `uls_geocode` | `norm_key` | — |
| `uls_inactive` | `id` | — |
| `uls_license` | `usi` | — |
| `uls_run` | `id` | `started_by_id`? → `accounts_user.id` |

## APRS monitor

### aprsmon

| Table | Primary key | Foreign keys |
|---|---|---|
| `aprsmon_hour_count` | `id` | `site_id`? → `aprsmon_site.id` |
| `aprsmon_message` | `id` | — |
| `aprsmon_monitor` | `id` | — |
| `aprsmon_position` | `callsign, heard_at` | — |
| `aprsmon_recent` | `id` | — |
| `aprsmon_signal` | `id` | `site_id` → `aprsmon_site.id` |
| `aprsmon_site` | `id` | — |
| `aprsmon_station` | `callsign` | — |
| `aprsmon_telemetry` | `callsign` | — |
| `aprsmon_weather` | `callsign` | — |
| `aprsmon_weather_obs` | `callsign, heard_at` | — |
