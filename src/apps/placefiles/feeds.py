"""The site's own data as GR placefiles (FR-79; owner request 2026-12-11): one file per
topic, each at its own URL, for GR2Analyst, GRLevel3 and other programs that read the
GRLevelX placefile format (version 1.2).

- **Storm reports**: spotter reports and NWS LSRs from the last few hours, as the public map
  shows them (test reports left out): LSRs as dots coloured by hazard, spotter reports with
  their report-type icon (Config → Report icons) ringed in the hazard colour.
- **Repeaters**: active repeaters with a location, labelled with their callsign.
- **Net stations**: stations checked in to open nets, where the net map puts them (the
  person's live position while they share it, else where net control put them).
- **Net notes and traffic**: log notes and traffic pinned to the map in open nets.
- **My place lists** (FR-90/91, owner request 2026-12-16): the person's own place lists and
  the public ones (or one list, ?list=<id>): points as their uploaded icon, else a dot in the
  list's colour (GR programs can't draw emoji), labelled while zoomed in; areas as a filled
  outline in the list's colour. Its icon sheet is the person's own (their icons can be
  private), at their private link too.

Who sees what follows the maps: storm reports and repeaters are public; net stations and
notes need a person's private link (apps.placefiles.models.FeedKey) and an approved account.
Hover text is plain; quotes are swapped for apostrophes (the format has no escape).
"""

import io
from functools import lru_cache
from zoneinfo import ZoneInfo

from django.utils import timezone

from . import config

ICON = 22  # pixels per icon cell
STATION_COLORS = {
    "mobile": "#7cc4fa",
    "fixed": "#e5e7eb",
    "standby": "#f0a830",
    "portable": "#c4a5fa",
    "short": "#86efac",
}
NOTE_COLORS = {"note": "#fde047", "traffic": "#fb923c"}
REPEATER_COLOR = "#a78bfa"


def _report_colors():
    from apps.reports.feed import OTHER_COLOR
    from apps.reports.models import HAZARD_PIN_COLORS

    out = []
    for c in [*HAZARD_PIN_COLORS.values(), OTHER_COLOR, "#FF00FF"]:
        if c.upper() not in out:
            out.append(c.upper())
    return out


def _hover(*parts):
    text = "\\n".join(str(p).strip() for p in parts if p and str(p).strip())
    return text.replace('"', "'").replace("\r", " ").replace("\n", " ")


def _q(text):
    return '"' + str(text).replace('"', "'").replace("\n", " ") + '"'


def _ll(point):
    return f"{point.y:.5f}, {point.x:.5f}"


def _when(value, zone):
    if not value:
        return ""
    return value.astimezone(zone).strftime("%Y-%m-%d %H:%M %Z")


# --- icon sheets ----------------------------------------------------------------------------


def icon_colors(topic):
    if topic == "reports":
        return _report_colors()
    if topic == "stations":
        return list(STATION_COLORS.values())
    if topic == "notes":
        return list(NOTE_COLORS.values())
    if topic == "repeaters":
        return [REPEATER_COLOR]
    if topic in ("organizations", "districts", "counties"):
        return ["#E5E7EB"]  # no icons; the file still names a sheet
    if topic == "people":
        from apps.whereabouts.views import COLORS

        return list(COLORS.values())
    return None


def icon_sheet(topic):
    """One row of icons: circles for reports (NWS LSRs), then each report-type icon
    (Config → Report icons) for spotter reports; squares for stations, a diamond for
    repeaters, a folded note for notes; black outline, transparent background."""
    from apps.reports import icons

    return _icon_sheet(topic, icons.signature() if topic == "reports" else ())


def _report_icons():
    from apps.reports import icons

    return icons.every_entry()


@lru_cache(maxsize=16)
def _icon_sheet(topic, signature):
    from PIL import Image, ImageDraw

    colors = icon_colors(topic)
    scale = 4  # drawn large, then shrunk, for smooth edges
    big = ICON * scale
    sheet = Image.new("RGBA", (big * len(colors), big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(sheet)
    pad, line = 4 * scale, 2 * scale
    for i, color in enumerate(colors):
        x0, y0, x1, y1 = i * big + pad, pad, (i + 1) * big - pad, big - pad
        if topic in ("reports", "people"):
            draw.ellipse((x0, y0, x1, y1), fill=color, outline="#000000", width=line)
        elif topic == "stations":
            draw.rectangle((x0, y0, x1, y1), fill=color, outline="#000000", width=line)
        elif topic == "repeaters":
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            r = (x1 - x0) / 2 + scale
            points = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
            draw.polygon(points, fill=color, outline="#000000", width=line)
        else:
            fold = (x1 - x0) / 3
            points = [(x0, y0), (x1 - fold, y0), (x1, y0 + fold), (x1, y1), (x0, y1)]
            draw.polygon(points, fill=color, outline="#000000", width=line)
    sheet = sheet.resize((ICON * len(colors), ICON), Image.LANCZOS)
    if topic == "reports":
        sheet = _with_report_icons(sheet)
    out = io.BytesIO()
    sheet.save(out, "PNG", optimize=True)
    return out.getvalue()


def _with_report_icons(sheet):
    from PIL import Image

    from apps.reports import icons
    from apps.reports.models import hazard_color

    entries = _report_icons()
    out = Image.new("RGBA", (sheet.width + ICON * len(entries), ICON), (0, 0, 0, 0))
    out.paste(sheet, (0, 0))
    for i, entry in enumerate(entries):
        badge = icons.badge(entry, ICON, ring=hazard_color(icons.hazard_of(entry)))
        out.alpha_composite(badge, (sheet.width + i * ICON, 0))
    return out


def icon_count(topic):
    colors = icon_colors(topic)
    if colors is None:
        return None
    return len(colors) + (len(_report_icons()) if topic == "reports" else 0)


# --- the files ------------------------------------------------------------------------------


def _header(topic, icon_url, settings_, note=""):
    label = config.FEED_LABELS[topic]
    lines = [
        f"; Storm Spotter Suite: {label}. Generated {timezone.now():%Y-%m-%dT%H:%MZ}.",
        "; Spotter reports are unofficial. Not a life-safety tool.",
    ]
    if note:
        lines.append(f"; {note}")
    lines += [
        f"Title: Storm Spotter Suite: {label}",
        f"RefreshSeconds: {settings_['feed_refresh']}",
        "Threshold: 999",
        "Color: 255 255 255",
        'Font: 1, 11, 1, "Arial"',
        f"IconFile: 1, {ICON}, {ICON}, {ICON // 2}, {ICON // 2}, {_q(icon_url)}",
        "",
    ]
    return lines


def _labelled(point, icon, hover, label=None, label_threshold=60):
    """An icon, and its label just below it while zoomed in (Threshold in nm)."""
    lines = [f"Icon: {_ll(point)}, 0, 1, {icon}, {_q(hover)}"]
    if label:
        lines += [
            f"Threshold: {label_threshold}",
            f"Object: {_ll(point)}",
            f"  Text: 0, -{ICON // 2 + 7}, 1, {_q(label)}",
            "End:",
            "Threshold: 999",
        ]
    return lines


def reports(icon_url, zone, hours=None):
    from apps.reports.feed import ReportFilter, items

    settings_ = config.get()
    hours = hours or settings_["feed_hours"]
    colors = _report_colors()
    icon_keys = [e["key"] for e in _report_icons()]
    lines = _header("reports", icon_url, settings_, f"The last {hours} hours.")
    from django.contrib.gis.geos import Point

    for item in items(ReportFilter(hours=hours, tests=False)):
        if item["lat"] is None:
            continue
        icon = item.get("icon")
        if icon and icon["key"] in icon_keys:
            index = len(colors) + icon_keys.index(icon["key"]) + 1
        else:
            index = (
                colors.index(item["color"].upper()) + 1
                if item["color"].upper() in colors
                else len(colors)
            )
        what = item["label"] + (f" {item['magnitude']}" if item.get("magnitude") else "")
        if item["kind"] == "lsr":
            source = f"NWS local storm report ({item.get('office') or 'NWS'})"
        else:
            source = "Spotter report (unofficial)" + (
                ", relayed to NWS" if item.get("relayed") else ""
            )
        hover = _hover(
            what,
            item.get("place") or "",
            _when(item["when"], zone),
            " · ".join(x for x in (item.get("callsign"), item.get("source")) if x),
            source,
            "(location approximate)" if item.get("approximate") else "",
        )
        lines += _labelled(Point(item["lon"], item["lat"], srid=4326), index, hover)
    return "\n".join(lines) + "\n"


def repeaters(icon_url, zone):
    from apps.nets.models import Repeater

    settings_ = config.get()
    lines = _header("repeaters", icon_url, settings_)
    rows = Repeater.objects.filter(is_active=True, location__isnull=False).select_related(
        "organization"
    )
    for r in rows:
        where = ", ".join(x for x in (r.city, r.state) if x)
        hover = _hover(r.summary, where, str(r.organization or ""), r.notes[:200])
        lines += _labelled(r.location, 1, hover, label=r.callsign)
    return "\n".join(lines) + "\n"


def stations(icon_url, zone):
    from apps.accounts.presence import for_net
    from apps.nets import access

    settings_ = config.get()
    lines = _header("stations", icon_url, settings_)
    kinds = list(STATION_COLORS)
    for net in access.open_nets():
        rows = list(net.stations.filter(checked_out_at__isnull=True).order_by("checked_in_at"))
        live = for_net([s.user_id for s in rows])
        for s in rows:
            me = live.get(s.user_id) or {}
            dot = me.get("live")
            where = dot["location"] if dot else s.location
            if where is None:
                continue
            if dot and dot.get("at"):
                located = f"Live position {_when(dot['at'], zone)}"
            elif dot:
                located = f"At their saved place ({me.get('label', '')})"
            else:
                located = s.get_location_source_display() if s.location_source else ""
            en_route = ""
            if s.en_route_to:
                eta = f", ETA {s.en_route_eta.astimezone(zone):%H:%M}" if s.en_route_eta else ""
                en_route = f"En route to {s.en_route_to}{eta}"
            hover = _hover(
                f"{s.label} ({s.kind_label})" + (f" · {s.name}" if s.callsign and s.name else ""),
                f"Net: {net.name}",
                s.location_text,
                me.get("label", ""),
                en_route,
                located,
                f"Checked in {_when(s.checked_in_at, zone)}",
            )
            icon = kinds.index(s.status) + 1 if s.status in kinds else 1
            lines += _labelled(where, icon, hover, label=s.label)
    return "\n".join(lines) + "\n"


def notes(icon_url, zone):
    from apps.nets import access, service

    settings_ = config.get()
    lines = _header("notes", icon_url, settings_)
    kinds = list(NOTE_COLORS)
    for net in access.open_nets():
        entries = net.log.filter(kind__in=service.NOTE_KINDS, location__isnull=False)[:500]
        for e in entries:
            who = e.station_callsign + (f" -> {e.to_station}" if e.to_station else "")
            hover = _hover(
                ("Traffic" if e.kind == "traffic" else "Note") + (f": {who}" if who else ""),
                e.text[:300],
                e.location_text,
                _when(e.at, zone),
                f"Net: {net.name}",
            )
            icon = kinds.index(e.kind) + 1 if e.kind in kinds else 1
            lines += _labelled(e.location, icon, hover)
    return "\n".join(lines) + "\n"


# --- place lists ----------------------------------------------------------------------------

PLACE_ICON = 28  # pixels per cell: room for an uploaded icon (stored at up to 64 px)


def _place_lists(user, list_id=None):
    from . import lists

    rows = lists.visible(user).order_by("status", "sort", "name", "id")
    if list_id:
        rows = rows.filter(pk=list_id)
    return list(rows)


def _place_colors():
    from .lists import COLOR_CHOICES

    return [c for c, _ in COLOR_CHOICES]


def place_icons(user, list_id=None):
    """The icons the person's feed uses, in sheet order (after one dot per list colour)."""
    from .models import PlaceIcon

    ids = PlaceIcon.objects.filter(items__list__in=_place_lists(user, list_id)).distinct()
    return list(ids.order_by("id").only("id", "sha256"))


def place_icon_sheet(user, list_id=None):
    icons = place_icons(user, list_id)
    return _place_sheet(tuple((i.pk, i.sha256) for i in icons))


@lru_cache(maxsize=64)
def _place_sheet(icons):
    from PIL import Image, ImageDraw

    from .models import PlaceIcon

    colors = _place_colors()
    cell, scale = PLACE_ICON, 4
    sheet = Image.new("RGBA", (cell * (len(colors) + len(icons)), cell), (0, 0, 0, 0))
    dot = Image.new("RGBA", (cell * scale * len(colors), cell * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(dot)
    pad = 8 * scale
    for i, color in enumerate(colors):
        x0, x1 = i * cell * scale + pad, (i + 1) * cell * scale - pad
        draw.ellipse((x0, pad, x1, cell * scale - pad), fill=color, outline="#000000",
                     width=2 * scale)  # fmt: skip
    sheet.paste(dot.resize((cell * len(colors), cell), Image.LANCZOS), (0, 0))
    data = {i.pk: bytes(i.data) for i in PlaceIcon.objects.filter(pk__in=[pk for pk, _ in icons])}
    for n, (pk, _) in enumerate(icons):
        if pk not in data:
            continue
        image = Image.open(io.BytesIO(data[pk])).convert("RGBA")
        image.thumbnail((cell, cell), Image.LANCZOS)
        x = cell * (len(colors) + n) + (cell - image.width) // 2
        sheet.alpha_composite(image, (x, (cell - image.height) // 2))
    out = io.BytesIO()
    sheet.save(out, "PNG", optimize=True)
    return out.getvalue()


def _rgb(color, alpha=None):
    c = color.lstrip("#")
    parts = [str(int(c[i : i + 2], 16)) for i in (0, 2, 4)]
    return " ".join(parts + ([str(alpha)] if alpha is not None else []))


def places(icon_url, zone, user, list_id=None):
    settings_ = config.get()
    label = config.FEED_LABELS["places"]
    lists_ = _place_lists(user, list_id)
    one = lists_[0].name if (list_id and lists_) else ""
    lines = [
        f"; Storm Spotter Suite: {one or label}. Generated {timezone.now():%Y-%m-%dT%H:%MZ}.",
        "; Your own place lists are private: don't share this link.",
        f"Title: Storm Spotter Suite: {one or 'My place lists'}",
        f"RefreshSeconds: {max(settings_['feed_refresh'], 300)}",
        "Threshold: 999",
        'Font: 1, 11, 1, "Arial"',
        f"IconFile: 1, {PLACE_ICON}, {PLACE_ICON}, {PLACE_ICON // 2}, {PLACE_ICON // 2}, "
        f"{_q(icon_url)}",
        "",
    ]
    colors = _place_colors()
    icon_index = {i.pk: len(colors) + n + 1 for n, i in enumerate(place_icons(user, list_id))}
    for lst in lists_:
        dot = colors.index(lst.color) + 1 if lst.color in colors else 1
        lines.append(f"; {lst.name}")
        for item in lst.items.all():
            hover = _hover(
                item.name,
                item.comments[:300],
                f"{lst.name} ({'public list' if lst.is_public else 'only you see this'})",
            )
            icon = icon_index.get(item.icon_id, dot)
            if item.geom.geom_type == "Polygon":
                ring = item.geom.coords[0]
                lines.append(f"Color: {_rgb(lst.color)}")
                lines.append("Polygon:")
                fill = _rgb(lst.color, 50).replace(" ", ", ")  # vertex colours are comma-separated
                lines.append(f"  {ring[0][1]:.5f}, {ring[0][0]:.5f}, {fill}")
                lines += [f"  {lat:.5f}, {lon:.5f}" for lon, lat in ring[1:]]
                lines.append("End:")
                lines.append(f"Line: 2, 0, {_q(hover)}")
                lines += [f"  {lat:.5f}, {lon:.5f}" for lon, lat in ring]
                lines.append("End:")
                point = item.geom.point_on_surface
                if item.icon_id:
                    lines.append(f"Icon: {_ll(point)}, 0, 1, {icon}, {_q(hover)}")
                lines += [
                    "Threshold: 60",
                    f"Text: {_ll(point)}, 1, {_q(item.name)}, {_q(hover)}",
                    "Threshold: 999",
                ]
            else:
                lines += _labelled(item.geom, icon, hover, label=item.name)
    return "\n".join(lines) + "\n"


# --- organizations, districts and counties (FR-76 to FR-79) --------------------------------


def _orgs(org_id=None):
    from apps.nets.districts import organizations_with_districts

    rows = organizations_with_districts()
    return rows.filter(pk=org_id) if org_id else rows


def _rgb_text(hex_colour):
    return " ".join(str(int(hex_colour[i : i + 2], 16)) for i in (1, 3, 5))


def _outline(geom, hover, width=3, tolerance=0.003):
    lines = []
    shape = geom.simplify(tolerance, preserve_topology=True)
    for poly in shape if shape.geom_type == "MultiPolygon" else [shape]:
        lines.append(f"Line: {width}, 0, {_q(hover)}")
        lines += [f"  {lat:.5f}, {lon:.5f}" for lon, lat in poly.exterior_ring.coords]
        lines.append("End:")
    return lines


def _who(rows, prefix=""):
    """Hover lines for coordinators or roles: "Title: Name", vacant ones with their contact."""
    return [f"{prefix}{c.title}: {c.display_name}" for c in rows]


def _label(point, text, hover, threshold):
    return [f"Threshold: {threshold}", f"Text: {_ll(point)}, 1, {_q(text)}, {_q(hover)}",
            "Threshold: 999"]  # fmt: skip


def organizations(icon_url, zone, org_id=None):
    """Each organization's area (all its districts), labelled with its short name; its
    organization-level roles (custom titles) in the hover text. Names only."""
    from django.contrib.gis.db.models import Union

    lines = _header("organizations", icon_url, config.get())
    for org in _orgs(org_id):
        area = org.districts.filter(is_active=True, geom__isnull=False).aggregate(u=Union("geom"))[
            "u"
        ]
        if area is None:
            continue
        hover = _hover(org.name, *_who(org.roles.select_related("user")))
        lines += ["Color: 255 255 255", *_outline(area, hover, width=4, tolerance=0.005)]
        lines += _label(area.point_on_surface, str(org), hover, 400)
    return "\n".join(lines) + "\n"


def districts(icon_url, zone, org_id=None):
    """Each organization's district outlines in the district's colour, labelled while zoomed
    in; the district's own coordinators in the hover text (no phone numbers or emails: the
    plain link may be open)."""
    from apps.nets.districts import coordinators_in_order

    lines = _header("districts", icon_url, config.get())
    for org in _orgs(org_id):
        lines.append(f"; {org}")
        for d in org.districts.filter(is_active=True, geom__isnull=False):
            own = [c for c in coordinators_in_order(d) if not c.county_id]
            hover = _hover(f"{d.name}" + (f" ({d.code})" if d.code else ""), str(org), *_who(own))
            lines.append(f"Color: {_rgb_text(d.color)}")
            lines += _outline(d.geom, hover)
            lines += _label(d.geom.point_on_surface, d.code or d.name, hover, 150)
    lines.append("Color: 255 255 255")
    return "\n".join(lines) + "\n"


def counties(icon_url, zone, org_id=None):
    """Each district county's outline and name, in its district's colour; its county
    coordinators in the hover text, else the district's (better for zoomed-in maps)."""
    from apps.nets.districts import coordinators_in_order

    lines = _header("counties", icon_url, config.get())
    for org in _orgs(org_id):
        lines.append(f"; {org}")
        for d in org.districts.filter(is_active=True):
            everyone = coordinators_in_order(d)
            district_level = [c for c in everyone if not c.county_id]
            lines.append(f"Color: {_rgb_text(d.color)}")
            for link in d.counties.select_related("county").order_by("county__name"):
                z = link.county
                if z.geom is None:
                    continue
                here = [c for c in everyone if c.county_id == z.ugc]
                who = (
                    _who(here)
                    if here
                    else ["No county coordinator"] + _who(district_level, "District ")
                )
                hover = _hover(f"{z.name} County, {z.state}", f"{d.name}, {org}", *who)
                lines += _outline(z.geom, hover, width=2, tolerance=0.002)
                lines += _label(z.geom.point_on_surface, z.name or z.ugc, hover, 80)
    lines.append("Color: 255 255 255")
    return "\n".join(lines) + "\n"


BUILDERS = {
    "reports": reports, "repeaters": repeaters, "stations": stations, "notes": notes,
    "organizations": organizations, "districts": districts, "counties": counties,
}  # fmt: skip


def people(icon_url, zone, user, show="everyone", lat=None, lon=None):
    """People positions (owner request 2026-12-18): apps.whereabouts."""
    from apps.whereabouts import resolve
    from apps.whereabouts.views import feed_lines

    note = f"{resolve.SHOWS[show]}. Where people probably are: some of it is guesswork."
    lines = _header("people", icon_url, config.get(), note=note)
    lines += feed_lines(user, show, lat, lon, zone)
    return "\n".join(lines) + "\n"


def build(topic, icon_url, zone_name, hours=None, user=None, list_id=None, **extra):
    zone = ZoneInfo(zone_name)
    if topic == "people":
        return people(icon_url, zone, user, **extra)
    if topic == "reports":
        return reports(icon_url, zone, hours)
    if topic == "places":
        return places(icon_url, zone, user, list_id)
    if topic in ("organizations", "districts", "counties"):
        return BUILDERS[topic](icon_url, zone, org_id=list_id)
    return BUILDERS[topic](icon_url, zone)
