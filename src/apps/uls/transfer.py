"""Exporting and importing address fixes between sites (owner request 2026-12-17): JSON by
default (typed values, no quoting or spreadsheet-formula concerns, a format version), CSV for
editing in a spreadsheet. The import tells them apart by content.

Neither is loaded into PostgreSQL directly: every row is read and checked here, then saved
through the ORM (parameterized queries), so a bad file only fails validation.

A fix is keyed by address_key: the MD5 of the address exactly as filed with the FCC
(normalize.raw_key). Every site computes the same key from the same FCC record, so a fix
exported here lands on the same licences anywhere. Hand-made rows may give a callsign instead:
that licence's filed address is used.

On import, a fix that exists on both sides is settled by the chosen policy:
- "newer": the more recently changed one wins (the file's "updated" time is kept);
- "keep": this site's stays;
- "file": the file's replaces it.
"""

import csv
import io
import json
import uuid
from datetime import datetime

from django.contrib.gis.geos import Point
from django.db import transaction
from django.utils import timezone

from apps.reports.log import safe_cell

from .models import AddressOverride, License

FIELDS = [
    "address_key", "callsign", "address_as_filed", "fix", "corrected_address", "latitude",
    "longitude", "note", "by", "updated",
]  # fmt: skip
ACTIONS = {a.value: a.value for a in AddressOverride.Action}
ACTIONS.update({a.label.lower(): a.value for a in AddressOverride.Action})
POLICIES = {
    "newer": "The more recently changed fix wins (recommended)",
    "keep": "Keep this site's fix",
    "file": "Use the file's fix",
}
MAX_BYTES = 10 * 1024 * 1024
FORMAT = "storm-spotter-suite/uls-address-fixes"
VERSION = 1
MAX_ROWS = 50000


def _records():
    calls = {}
    for key, call in License.objects.filter(
        raw_key__in=AddressOverride.objects.values("raw_key")
    ).values_list("raw_key", "callsign"):
        calls.setdefault(key, call)
    for fix in AddressOverride.objects.select_related("created_by").order_by("address"):
        yield {
            "address_key": str(fix.raw_key),
            "callsign": calls.get(fix.raw_key, ""),
            "address_as_filed": fix.address,
            "fix": fix.action,
            "corrected_address": fix.corrected,
            "latitude": round(fix.location.y, 6) if fix.location else None,
            "longitude": round(fix.location.x, 6) if fix.location else None,
            "note": fix.note,
            "by": fix.created_by.username if fix.created_by else "",
            "updated": timezone.localtime(fix.updated_at).isoformat(timespec="seconds"),
        }


def export_json():
    return json.dumps(
        {
            "format": FORMAT,
            "version": VERSION,
            "exported": timezone.localtime().isoformat(timespec="seconds"),
            "fixes": list(_records()),
        },
        indent=1,
        ensure_ascii=False,
    )


def export_csv():
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(FIELDS)
    for row in _records():
        cells = []
        for f in FIELDS:
            value = row[f]
            if f in ("latitude", "longitude"):
                value = f"{value:.6f}" if value is not None else ""
            cells.append(safe_cell(value))
        writer.writerow(cells)
    return out.getvalue()


def _text_of(value, guarded=False):
    """A value as text. From CSV (guarded), undo the export's spreadsheet guard (a leading '
    before = + - @); JSON values are taken as they are."""
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip()
    if guarded and len(text) > 1 and text[0] == "'" and text[1] in "=+-@":
        text = text[1:]
    return text


def _when(text):
    try:
        when = datetime.fromisoformat(text) if text else None
    except ValueError:
        return None
    if when is not None and timezone.is_naive(when):
        when = timezone.make_aware(when)
    return when


def _row(rec, guarded):
    """(raw_key, values) for one row, or raises ValueError with the reason."""

    def _text(value):
        return _text_of(value, guarded)

    key_text, call = _text(rec.get("address_key")), _text(rec.get("callsign")).upper()
    lic = None
    if key_text:
        try:
            raw_key = uuid.UUID(key_text)
        except ValueError as exc:
            raise ValueError("address_key isn't a valid key") from exc
    elif call:
        lic = License.objects.filter(callsign=call).first()
        if lic is None:
            raise ValueError(f"no active licence for {call}")
        raw_key = lic.raw_key
    else:
        raise ValueError("needs an address_key or a callsign")
    action = ACTIONS.get(_text(rec.get("fix")).lower())
    if action is None:
        raise ValueError("fix must be correct, pin, zip, hide or ignore")
    corrected = _text(rec.get("corrected_address"))[:250]
    location = None
    if action == "pin":
        try:
            lat, lon = float(_text(rec.get("latitude"))), float(_text(rec.get("longitude")))
        except ValueError as exc:
            raise ValueError("a pin needs latitude and longitude") from exc
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("latitude or longitude out of range")
        location = Point(lon, lat, srid=4326)
    if action == "correct" and not corrected:
        raise ValueError("a correction needs corrected_address")
    address = _text(rec.get("address_as_filed"))
    if not address:
        lic = lic or License.objects.filter(raw_key=raw_key).first()
        address = lic.address_text if lic else ""
    return raw_key, {
        "address": address[:250],
        "action": action,
        "corrected": corrected if action == "correct" else "",
        "location": location,
        "note": _text(rec.get("note"))[:200],
        "updated": _when(_text(rec.get("updated"))) or timezone.now(),
    }


def _same(fix, values):
    here = (fix.location.x, fix.location.y) if fix.location else None
    there = (values["location"].x, values["location"].y) if values["location"] else None
    near = here == there or (
        here and there and abs(here[0] - there[0]) < 1e-6 and abs(here[1] - there[1]) < 1e-6
    )
    return (
        fix.action == values["action"]
        and fix.corrected == values["corrected"]
        and fix.note == values["note"]
        and near
    )


def _rows(data, report):
    """(row number, dict, guarded) for each record of a JSON or CSV file; problems with the
    file as a whole go into report["errors"]."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        report["errors"].append((0, "the file isn't UTF-8 text"))
        return
    if text.lstrip()[:1] in ("{", "["):
        try:
            doc = json.loads(text)
        except ValueError as exc:
            report["errors"].append((0, f"not valid JSON ({exc.msg}, line {exc.lineno})"))
            return
        fixes = doc.get("fixes") if isinstance(doc, dict) else doc
        if isinstance(doc, dict) and doc.get("format") not in (None, FORMAT):
            report["errors"].append((0, "that JSON isn't an address fixes export"))
            return
        if (
            isinstance(doc, dict)
            and isinstance(doc.get("version"), int)
            and doc["version"] > VERSION
        ):
            report["errors"].append((0, "that export is from a newer version of this app"))
            return
        if not isinstance(fixes, list):
            report["errors"].append((0, 'needs a "fixes" list'))
            return
        for n, rec in enumerate(fixes, start=1):
            if not isinstance(rec, dict):
                report["errors"].append((n, "not an object"))
                continue
            yield n, {str(k).strip().lower(): v for k, v in rec.items()}, False
        return
    reader = csv.DictReader(io.StringIO(text))
    headers = {h.strip().lower() for h in (reader.fieldnames or [])}
    if "fix" not in headers or not headers & {"address_key", "callsign"}:
        report["errors"].append((1, "needs a fix column, and address_key or callsign"))
        return
    for n, rec in enumerate(reader, start=2):
        yield n, {(k or "").strip().lower(): v for k, v in rec.items()}, True


def import_file(data, policy="newer", by=None):
    """Apply a fixes file (JSON or CSV). Returns {"added", "updated", "unchanged", "skipped",
    "errors": [(row, reason)], "keys": {raw keys changed}}. Rows are numbered from 1 in JSON
    (the fix's position) and by line in CSV (the header is line 1)."""
    if policy not in POLICIES:
        policy = "newer"
    report = {"added": 0, "updated": 0, "unchanged": 0, "skipped": 0, "errors": [], "keys": set()}
    if len(data) > MAX_BYTES:
        report["errors"].append((0, "the file is larger than 10 MB"))
        return report
    with transaction.atomic():
        for count, (n, rec, guarded) in enumerate(_rows(data, report), start=1):
            if count > MAX_ROWS:
                report["errors"].append((n, f"stopped: more than {MAX_ROWS:,} fixes"))
                break
            try:
                raw_key, values = _row(rec, guarded)
            except ValueError as exc:
                report["errors"].append((n, str(exc)))
                continue
            updated = values.pop("updated")
            fix = AddressOverride.objects.filter(raw_key=raw_key).first()
            if fix is not None:
                if _same(fix, values):
                    report["unchanged"] += 1
                    continue
                if policy == "keep" or (policy == "newer" and fix.updated_at >= updated):
                    report["skipped"] += 1
                    continue
                for field, value in values.items():
                    setattr(fix, field, value)
                fix.created_by = by
                fix.save()
                report["updated"] += 1
            else:
                fix = AddressOverride.objects.create(raw_key=raw_key, created_by=by, **values)
                report["added"] += 1
            # Keep when it was really changed, so "newer wins" means the same everywhere.
            AddressOverride.objects.filter(pk=fix.pk).update(updated_at=updated)
            report["keys"].add(raw_key)
    if report["keys"]:
        License.objects.filter(raw_key__in=report["keys"]).update(geocode_due=timezone.now())
    return report
