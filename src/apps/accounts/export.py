"""Download my data (privacy policy, "Individual Control").

A ZIP with:
- data.json: everything this site keeps about the person, section by section;
- files/: their uploaded profile photo and the photos they added to storm reports;
- README.txt: what's in it and what isn't.

Rules for each row:
- Times are in the person's local zone (the request's), with the offset, never Z.
- Points and shapes are GeoJSON.
- A link to another account says "you" when it's them. Otherwise it's left out: the export
  doesn't name the moderators, net control or administrators who acted on their data.
- Links to anything else (a hazard, a net, an alert) give that thing's name.
- Secrets are never included: password hashes, API and feed keys, share-link tokens,
  two-factor data.
- Notes staff wrote about the person (approval notes, suspension reasons, flag decisions,
  review notes) are left out. They can be asked for through the privacy contact.
"""

import io
import json
import logging
import zipfile
from datetime import date, datetime, time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import GEOSGeometry
from django.core.cache import cache
from django.utils import timezone

from . import privacy

log = logging.getLogger(__name__)

# Seconds between exports for one person.
COOLDOWN = 600

# Fields never exported, per model label (app_label.ModelName), on top of the general rules.
SKIP = {
    "accounts.User": {"password", "approval_note"},
    "accounts.UserSuspension": {"reason"},
    "accounts.CallsignAuthorization": {"note"},
    "accounts.DistressCall": {"slack_channel", "slack_ts"},
    "reports.SpotterReport": set(),
    "reports.ReportPhoto": {"hidden_reason", "slack_file_id", "storage", "client_key"},
    "reports.ContentFlag": {"decision_note"},
    "reports.ShareLink": {"nonce"},
    "placefiles.FeedKey": {"key"},
    "placefiles.PlaceIcon": {"data"},
    "placefiles.PlaceList": {"review_note"},
    "api.ApiKey": {"key_hash"},
    "mfa.Authenticator": {"data"},
}


# (section name, model label, how the rows point at the person, ordering).
SECTIONS = [
    ("profile", "accounts.User", "pk", None),
    ("email_addresses", "account.EmailAddress", "user", None),
    ("phones", "accounts.UserPhone", "user", None),
    ("cwas", "accounts.UserOffice", "user", None),
    ("linked_sign_ins", "socialaccount.SocialAccount", "user", None),
    ("two_factor", "mfa.Authenticator", "user", None),
    ("display_settings", "accounts.UserPreferences", "user", None),
    ("profile_photos", "accounts.Avatar", "user", None),
    ("home_and_work", "accounts.SavedPlace", "user", None),
    ("location_sharing", "accounts.UserPresence", "user", None),
    ("location_history", "accounts.LocationFix", "user", "at"),
    ("sign_ins", "accounts.LoginEvent", "user", "occurred_at"),
    ("policies_agreed", "accounts.PolicyAcceptance", "user", None),
    ("suspensions", "accounts.UserSuspension", "user", None),
    ("callsign_authorizations", "accounts.CallsignAuthorization", "user", None),
    ("distress_calls", "accounts.DistressCall", "user", None),
    ("storm_reports", "reports.SpotterReport", "submitted_by", "observed_at"),
    ("report_edits", "reports.ReportEdit", "edited_by", None),
    ("report_photos", "reports.ReportPhoto", "added_by", None),
    ("reports_flagged", "reports.ContentFlag", "flagged_by", None),
    ("report_share_links", "reports.ShareLink", "created_by", None),
    ("net_check_ins", "nets.Station", "user", None),
    ("net_control_shifts", "nets.NcsShift", "user", None),
    ("net_log_entries_written", "nets.LogEntry", "created_by", None),
    ("net_schedules_as_net_control", "nets.NetSchedule", "ncs", None),
    ("organization_roles", "nets.OrganizationRole", "user", None),
    ("district_coordinator_roles", "nets.DistrictCoordinator", "user", None),
    ("aprs_messages_received", "aprs.AprsMessage", "to_user", None),
    ("aprs_messages_sent", "aprs.AprsMessage", "from_user", None),
    ("placefiles", "placefiles.Placefile", "owner", None),
    ("placefile_feed_keys", "placefiles.FeedKey", "user", None),
    ("place_lists", "placefiles.PlaceList", "owner", None),
    ("place_list_items", "placefiles.PlaceItem", "list__owner", None),
    ("place_icons", "placefiles.PlaceIcon", "owner", None),
    ("api_keys", "api.ApiKey", "user", None),
]


def _sections(user):
    """(name, model label, queryset) for everything kept about this person."""
    from django.apps import apps

    for name, label, lookup, order in SECTIONS:
        queryset = apps.get_model(label).objects.filter(**{lookup: user.pk})
        yield name, label, queryset.order_by(order or "pk")


def _value(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return (
            timezone.localtime(value).isoformat() if timezone.is_aware(value) else value.isoformat()
        )
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, GEOSGeometry):
        return json.loads(value.json)
    if isinstance(value, (list, tuple)):
        return [_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _value(v) for k, v in value.items()}
    if isinstance(value, (bytes, memoryview)):
        return None
    return str(value)


def _rows(user, label, queryset):
    model = queryset.model
    user_model = get_user_model()
    skip = SKIP.get(label, set())
    fields = [f for f in model._meta.concrete_fields if f.name not in skip]
    others = [
        f.name
        for f in fields
        if f.is_relation and f.related_model is not user_model and f.related_model is not None
    ]
    if others:
        queryset = queryset.select_related(*others)
    out = []
    for obj in queryset.iterator(chunk_size=500):
        row = {}
        for f in fields:
            if f.is_relation:
                if f.related_model is user_model:
                    if model is user_model:
                        continue  # the profile's own audit links (who approved, created…)
                    if getattr(obj, f.attname) == user.pk:
                        row[f.name] = "you"
                    continue
                related = getattr(obj, f.name)
                row[f.name] = str(related) if related is not None else None
            else:
                row[f.name] = _value(getattr(obj, f.attname))
        out.append(row)
    return out


def _files(user):
    """(path in the ZIP, bytes) for the person's own uploaded photos."""
    from apps.reports import photos
    from apps.reports.models import ReportPhoto

    from . import avatars
    from .models import Avatar

    wanted = [
        (f"files/profile-photo-{a.pk}.jpg", avatars.read_bytes, a)
        for a in Avatar.objects.filter(user=user, source="upload")
    ] + [
        (f"files/report-{p.report_id}-photo-{p.pk}.jpg", photos.read_bytes, p)
        for p in ReportPhoto.objects.filter(added_by=user).exclude(file_name="")
    ]
    for path, read, obj in wanted:
        try:
            content = read(obj)
        except Exception:  # noqa: BLE001  a missing file shouldn't stop the export
            log.warning("Data export: couldn't read %s", path)
            continue
        yield path, content


def build(user, site_name="Storm Spotter Suite"):
    """The export ZIP as bytes."""
    now = timezone.localtime()
    data = {
        "exported_at": now.isoformat(),
        "site": site_name,
        "account": user.username,
    }
    for name, label, queryset in _sections(user):
        data[name] = _rows(user, label, queryset)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data.json", json.dumps(data, indent=2, ensure_ascii=False))
        zf.writestr("README.txt", _readme(data, now))
        for path, content in _files(user):
            zf.writestr(path, content, compress_type=zipfile.ZIP_STORED)  # already JPEG
    return buffer.getvalue()


def _readme(data, now):
    contact = privacy.contact()
    who = privacy.contact_line(contact) or "the site's administrators"
    counts = "\n".join(
        f"  {name}: {len(rows)}" for name, rows in data.items() if isinstance(rows, list)
    )
    return f"""Your data from {data["site"]}, exported {now:%Y-%m-%d %H:%M} ({now.tzname()}).

data.json holds everything this site keeps about your account, one section per kind of
record. Times are in your local time zone, with the offset. Places and shapes are GeoJSON.
files/ holds the profile photo you uploaded and the photos you added to storm reports (the
copies this site keeps, with their metadata removed).

Rows in each section:
{counts}

Not included:
- secrets: your password hash, API and placefile feed keys, report share-link tokens and
  two-factor data;
- who on the staff acted on your records (moderators, net control, administrators), and
  notes they wrote about you;
- other people's reports, net logs and messages, except where they name you as a station.

For a copy of anything left out, a correction or any other privacy request, contact
{who}.
"""


def allowed(user):
    """True, and starts the cooldown, unless this person exported in the last COOLDOWN s."""
    return cache.add(f"sss:export:{user.pk}", 1, COOLDOWN)
