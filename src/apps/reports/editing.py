"""Spotters editing their own storm reports (FR-66; owner decisions 2026-12-04).

- Only the sender, and only while the edit window (Config → Reports, default 2 hours after
  sending) is open. A report in a net also locks when that net is secured.
- Once net control has relayed, not relayed or rejected it: locked by default; Config can
  allow edits instead, and the net queue then shows it was edited after.
- Rejected / hidden reports can't be edited. Nobody can delete their own report (FR-118).
- Each edit is recorded (reports_report_edit) with what changed. The Slack post is redrawn
  with an "edited" mark plus a threaded note of the changes (bot mode), or a short
  correction post (webhook mode). Only public parts go to Slack: never sources' contacts or
  injuries / fatalities.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from . import config
from . import observations as O
from .models import CasualtyReport, Observation, ReportEdit, SpotterReport
from .validation import Invalid, clean_report

# Fields the edit form can change (everything about what, where and when; not who sent it,
# the alert it was filed from, or whether it's a test).
EDITABLE = (
    "source", "source_name", "source_callsign", "source_phone", "source_url", "source_comment",
    "location_mode", "location_street1", "location_street2", "location_landmark",
    "location_city", "location_state", "location_comment", "location_text",
    "location", "location_source", "location_accuracy_m", "location_approximate",
    "observed_at", "observed_tz", "category", "notes",
)  # fmt: skip
TYPED_PLACE = (
    "location_mode", "location_street1", "location_street2", "location_landmark",
    "location_city", "location_state",
)  # fmt: skip


@dataclass
class EditStatus:
    ok: bool
    why: str = ""  # why not, for the sender
    until: datetime | None = None  # when the window closes (while ok)


def edit_status(report, user, now=None):
    """Whether `user` may edit `report` now, and until when."""
    now = now or timezone.now()
    if not getattr(user, "is_authenticated", False) or report.submitted_by_id != user.pk:
        return EditStatus(False, "Only the person who sent a report can edit it.")
    if report.rejected_at:
        return EditStatus(False, "This report was removed, so it can't be edited.")
    if report.moderation_status not in ("published", "approved"):
        return EditStatus(False, "This report can't be edited.")
    cfg = config.get()
    if not cfg["edit_minutes"]:
        return EditStatus(False, "Editing reports is turned off on this site.")
    until = report.created_at + timedelta(minutes=cfg["edit_minutes"])
    if now >= until:
        return EditStatus(False, "The time to edit this report is over.")
    from apps.nets.models import Net, NetReport

    rows = NetReport.objects.filter(report=report).select_related("net")
    if any(r.net.status == Net.Status.SECURED for r in rows):
        return EditStatus(False, "The net this report was part of has been secured.")
    if cfg["edit_after_disposition"] == "lock" and any(r.disposition for r in rows):
        return EditStatus(False, "Net control has already acted on this report.")
    return EditStatus(True, until=until)


def _num(value):
    return None if value is None else f"{value.normalize():f}"


def item_for(report):
    """The report in the shape the report form sends (validation.clean_report's input), so
    the form can be filled in with it."""
    zone = report.observed_tz or config.get()["default_tz"]
    local = report.observed_at.astimezone(ZoneInfo(zone))
    if report.location_mode in ("device", "map_tap"):
        point = report.location
        location = {
            "mode": report.location_mode,
            "lat": point.y if point else None,
            "lon": point.x if point else None,
            "accuracy_m": report.location_accuracy_m,
            "comment": report.location_comment,
        }
    else:
        location = {
            "mode": report.location_mode,
            "street1": report.location_street1,
            "street2": report.location_street2,
            "landmark": report.location_landmark,
            "city": report.location_city,
            "state": report.location_state,
            "comment": report.location_comment,
        }
        if report.location is not None:  # where it's drawn: the geocoder's, or their pin
            location["point"] = {
                "lat": report.location.y,
                "lon": report.location.x,
                "how": "pinned" if report.location_source == "map_tap" else "found",
            }
    observations = []
    for o in report.observations.all():
        item = {"kind": o.kind}
        for field in ("method", "detail", "qualifier", "description"):
            if getattr(o, field):
                item[field] = getattr(o, field)
        for field in ("value", "value2"):
            if getattr(o, field) is not None:
                item[field] = _num(getattr(o, field))
        if o.beaufort is not None:
            item["beaufort"] = o.beaufort
        observations.append(item)
    item = {
        "v": 2,
        "client_id": str(report.client_submission_id or report.public_id),
        "acknowledged": True,
        "source": {
            "type": report.source,
            "name": report.source_name,
            "callsign": report.source_callsign,
            "phone": report.source_phone,
            "url": report.source_url,
            "comment": report.source_comment,
        },
        "location": location,
        "observed_local": f"{local:%Y-%m-%dT%H:%M}",
        "time_zone": zone,
        "category": report.category,
        "observations": observations,
        "notes": report.notes,
        "photos": {
            "status": report.photo_status,
            "urls": [p.link_url for p in report.photos.all() if p.kind == "link"],
        },
    }
    casualties = CasualtyReport.objects.filter(report=report).first()
    if casualties:
        item["casualties"] = {
            "injuries": casualties.injuries,
            "fatalities": casualties.fatalities,
            "notes": casualties.notes,
        }
    return item


def snapshot(report):
    """What a person reads in the report, field by field, to say what an edit changed.
    {label: (text, public)}."""
    zone = report.observed_tz or "UTC"
    local = report.observed_at.astimezone(ZoneInfo(zone))
    where = report.location_text or ""
    if report.location is not None and report.location_mode in ("device", "map_tap"):
        where = (
            where + " " if where else ""
        ) + f"({report.location.y:.4f}, {report.location.x:.4f})"
    obs = list(report.observations.all())
    what = "; ".join(O.describe(o) for o in obs)
    source = O.SOURCES.get(report.source, (report.source,))[0]
    extra = [report.source_name, report.source_callsign, report.source_phone, report.source_url,
             report.source_comment]  # fmt: skip
    source = " · ".join([source] + [x for x in extra if x])
    cas = CasualtyReport.objects.filter(report=report).first()
    casualties = (
        f"{cas.injuries} injured, {cas.fatalities} killed" + (f"; {cas.notes}" if cas.notes else "")
        if cas
        else "none"
    )
    from .photos import summary as photo_summary

    photo_rows = list(report.photos.all())
    pictures = photo_summary(report, photo_rows)
    links = [p.link_url for p in photo_rows if p.kind == "link"]
    if links:
        pictures += ": " + " ".join(links)
    return {
        "Location": (where, True),
        "Time": (f"{local:%Y-%m-%d %H:%M %Z}", True),
        "Category": (O.CATEGORIES.get(report.category, report.category), True),
        "What": (what, True),
        "Notes": (report.notes, True),
        "Photos": (pictures, True),
        "Source": (source, False),
        "Injuries / fatalities": (casualties, False),
    }


def _diff(before, after):
    return [
        {"field": label, "before": before[label][0], "after": text, "public": public}
        for label, (text, public) in after.items()
        if before.get(label, ("", public))[0] != text
    ]


def _prepare_photos(report, user, cleaned, files, now):
    """Check and store the edit's new photos before the database work; returns their
    ReportPhoto fields. Raises Invalid / PermissionError."""
    from . import photo_config, photos

    status = edit_status(report, user, now)
    if not status.ok:
        raise PermissionError(status.why)
    if not files:
        return []
    if cleaned["photos"] is None:
        raise Invalid({"photos": "Malformed photos."})
    cfg = photo_config.get()
    if not cfg["enabled"]:
        raise Invalid({"photos": "Photos are turned off on this site."})
    keep = photos.upload_count(report, exclude=cleaned["photos"]["remove"])
    if keep + len(files) > cfg["max_photos"]:
        raise Invalid({"photos": f"A report can have up to {cfg['max_photos']} photos."})
    prepared = []
    try:
        for upload in files:
            data = photos.read_upload(upload, cfg)
            meta = getattr(upload, "photo_meta", None)
            prepared.append(photos.prepare(report, data, cfg, meta))
    except photos.PhotoError as exc:
        _discard(prepared)
        raise Invalid({"photos": f"{getattr(upload, 'name', 'A photo')}: {exc}"}) from exc
    return prepared


def _discard(prepared):
    from .photos import _delete_files

    for fields in prepared:
        _delete_files(
            fields["storage"], [fields["file_name"], fields["thumb_name"], fields["original_name"]]
        )


def _apply_photos(report, user, cleaned, prepared, now):
    from . import photos
    from .models import ReportPhoto

    wanted = cleaned["photos"]
    if wanted is None:
        return report.photo_status, 0, 0  # the edit didn't touch photos
    status = cleaned["fields"]["photo_status"]
    uploads = report.photos.filter(kind="upload")
    if status in ("slack", "on_request", "none"):
        gone = uploads  # a no-photo answer replaces what was attached
    else:
        gone = uploads.filter(pk__in=wanted["remove"])
    removed = 0
    for photo in gone:
        photo.delete()  # files go once committed (photos.photo_deleted)
        removed += 1
    photos.set_links(report, wanted["links"], user, now)
    sort = photos._next_sort(report)
    for i, fields in enumerate(prepared):
        ReportPhoto.objects.create(
            report=report, kind="upload", sort=sort + i, added_at=now, added_by=user, **fields
        )
    if report.photos.exists():
        return "attached", len(prepared), removed
    return ("" if status == "attached" else status), len(prepared), removed


def apply_edit(report, user, data, now=None, files=()):
    """Validate and save the sender's edit, with any photos added (`files`, uploaded files)
    or removed. Returns the ReportEdit, or None when nothing changed. Raises Invalid (field
    errors) or PermissionError (window closed / locked)."""
    now = now or timezone.now()
    if not isinstance(data, dict):
        raise Invalid({"__all__": "Malformed report."})
    data = dict(data)
    data.update(client_id=str(uuid.uuid4()), acknowledged=True, alert_id=None, test_event=None)
    # Times are judged against when it was sent, as they were then.
    cleaned = clean_report(data, user=user, now=report.created_at)
    prepared = _prepare_photos(report, user, cleaned, list(files), now)
    try:
        edit = _save_edit(report, user, cleaned, prepared, now)
    except BaseException:
        _discard(prepared)
        raise
    if edit is None:
        _discard(prepared)
    return edit


def _save_edit(report, user, cleaned, prepared, now):
    from .observations import headline

    fields = cleaned["fields"]
    with transaction.atomic():
        report = (
            SpotterReport.objects.select_for_update().select_related("hazard").get(pk=report.pk)
        )
        status = edit_status(report, user, now)
        if not status.ok:
            raise PermissionError(status.why)
        before = snapshot(report)
        same_place = all(getattr(report, f) == fields[f] for f in TYPED_PLACE)
        # The same typed place and no pin sent with it: keep what the geocoder found.
        keep_point = (
            same_place
            and report.location_mode in ("cross_streets", "landmark")
            and fields["location"] is None
        )
        point_fields = (
            "location",
            "location_source",
            "location_accuracy_m",
            "location_approximate",
        )
        for name in EDITABLE:
            if keep_point and name in point_fields:
                continue
            setattr(report, name, fields[name])
        if not keep_point:
            report.geocode_status = fields["geocode_status"]
        report.photo_status, added, removed = _apply_photos(report, user, cleaned, prepared, now)
        observations = [Observation(**o) for o in cleaned["observations"]]
        code, magnitude, _title = headline(fields["category"], observations)
        report.hazard_id, report.magnitude = code, magnitude
        report.modified_by = user
        report.save()
        report.observations.all().delete()
        for o in observations:
            o.report = report
        Observation.objects.bulk_create(observations)
        if cleaned["casualties"]:
            CasualtyReport.objects.update_or_create(report=report, defaults=cleaned["casualties"])
        else:
            CasualtyReport.objects.filter(report=report).delete()
        fresh = SpotterReport.objects.prefetch_related("observations").get(pk=report.pk)
        changes = _diff(before, snapshot(fresh))
        if (added or removed) and not any(c["field"] == "Photos" for c in changes):
            # Swapped one photo for another: the count alone doesn't show it.
            text = before["Photos"][0]
            what = ", ".join(
                f"{n} {word}" for n, word in ((added, "added"), (removed, "removed")) if n
            )
            changes.append({"field": "Photos", "before": text, "after": f"{text} ({what})",
                            "public": True})  # fmt: skip
        if not changes:
            transaction.set_rollback(True)
            return None
        edit = ReportEdit.objects.create(
            report=report, edited_at=now, edited_by=user, changes=changes
        )
        transaction.on_commit(lambda: _after(report.pk, edit.pk))
    return edit


def _after(report_id, edit_id):
    from .tasks import after_edit

    after_edit.delay(report_id, edit_id)


def summary(changes, public_only=False):
    """ "Time 19:30 CDT → 19:35 CDT; What … → …" """
    parts = []
    for c in changes:
        if public_only and not c.get("public"):
            continue
        before, after = c["before"] or "(blank)", c["after"] or "(blank)"
        parts.append(f"{c['field']}: {before} → {after}")
    return "; ".join(parts)
