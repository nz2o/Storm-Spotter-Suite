"""Config → Report icons: the map icon for each kind of observation, and for combinations."""

import base64

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.db import transaction
from django.shortcuts import redirect, render

from . import icons
from .models import ReportIcon
from .observations import CATEGORIES, KINDS


def _preview(entry):
    """An <img> src for the admin page: a data URI, since the picture's own URL is on the
    public site."""
    if not entry["hash"]:
        return ""
    data = ReportIcon.objects.filter(pk=entry["id"]).values_list("image", flat=True).first()
    return "data:image/png;base64," + base64.b64encode(bytes(data)).decode() if data else ""


def _upload(request, name, problems, what):
    upload = request.FILES.get(name)
    if not upload:
        return None
    try:
        return icons.clean_png(upload.read(icons.MAX_UPLOAD_BYTES + 1))
    except icons.IconError as exc:
        problems.append(f"{what}: {exc}")
        return None


def _set(row, kinds, emoji, picture, by):
    """Save one icon. A new picture wins; a changed emoji replaces a picture."""
    row = row or ReportIcon(kinds=list(kinds), created_by=by)
    if picture:
        row.image, row.image_hash = picture
    elif emoji is not None:
        row.image, row.image_hash = None, ""
    if emoji is not None:
        row.emoji = emoji
    row.modified_by = by
    row.save()


def _save(request):
    post, problems, changed = request.POST, [], 0
    saved = {tuple(r.kinds): r for r in ReportIcon.objects.all()}
    for kind, label, _cat, entry, _is_saved in icons.kind_rows():
        row = saved.get((kind,))
        if post.get(f"reset_{kind}"):
            if row:
                row.delete()
                changed += 1
            continue
        picture = _upload(request, f"png_{kind}", problems, label)
        typed = post.get(f"emoji_{kind}", "").strip()
        emoji = None
        if typed and typed != entry["emoji"]:
            try:
                emoji = icons.clean_emoji(typed)
            except icons.IconError as exc:
                problems.append(f"{label}: {exc}")
        if picture or emoji is not None:
            if emoji is None and not (row and row.emoji):
                emoji = entry["emoji"]  # keep the default as the fallback
            _set(row, (kind,), emoji, picture, request.user)
            changed += 1
    for row in [r for kinds, r in saved.items() if len(kinds) > 1]:
        what = icons.label(row.kinds)
        if post.get(f"delete_c{row.pk}"):
            row.delete()
            changed += 1
            continue
        picture = _upload(request, f"png_c{row.pk}", problems, what)
        typed = post.get(f"emoji_c{row.pk}", "").strip()
        emoji = None
        if typed and typed != row.emoji:
            try:
                emoji = icons.clean_emoji(typed)
            except icons.IconError as exc:
                problems.append(f"{what}: {exc}")
        if picture or emoji is not None:
            _set(row, row.kinds, emoji, picture, request.user)
            changed += 1
    new = sorted({k for k in post.getlist("new_kinds") if k in KINDS})
    picture = _upload(request, "new_png", problems, "New combination")
    typed = post.get("new_emoji", "").strip()
    if new or typed or picture:
        what = icons.label(new) or "New combination"
        emoji = None
        if typed:
            try:
                emoji = icons.clean_emoji(typed)
            except icons.IconError as exc:
                problems.append(f"{what}: {exc}")
        if len(new) < 2:
            problems.append("New combination: tick at least two kinds.")
        elif tuple(new) in saved:
            problems.append(f"{what} already has an icon; change it in the list.")
        elif not (emoji or picture):
            if typed:
                pass  # the emoji problem is already listed
            else:
                problems.append(f"{what}: type an emoji or choose a PNG.")
        else:
            _set(None, new, emoji or "", picture, request.user)
            changed += 1
    return problems, changed


@staff_member_required
def page(request):
    if request.method == "POST":
        with transaction.atomic():
            problems, changed = _save(request)
        icons.clear()
        for p in problems:
            messages.error(request, p)
        if changed:
            messages.success(request, "Report icons saved. Maps pick them up within a minute.")
        elif not problems:
            messages.info(request, "Nothing changed.")
        return redirect("console:report-icons")
    groups = []
    rows = icons.kind_rows()
    for code, name in CATEGORIES.items():
        groups.append(
            (
                name,
                [
                    {"kind": k, "label": label, "entry": e, "saved": is_saved,
                     "default": icons.DEFAULT_EMOJI.get(k, "📍"), "preview": _preview(e)}
                    for k, label, cat, e, is_saved in rows
                    if cat == code
                ],
            )
        )  # fmt: skip
    combos = [{"entry": e, "preview": _preview(e)} for e in icons.combo_rows()]
    return render(
        request,
        "console/report_icons.html",
        {
            "groups": groups,
            "combos": combos,
            "kinds": [(k, KINDS[k][1]) for k in KINDS],
            "icon_px": icons.ICON_PX,
            "max_px": icons.MAX_UPLOAD_PX,
            "max_kb": icons.MAX_UPLOAD_BYTES // 1024,
        },
    )
