"""Config → Map → People positions (owner request 2026-12-18)."""

from datetime import timedelta

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import redirect, render
from django.utils import timezone

from . import config, resolve, spotternet


def _int(value, choices, default):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return value if value in choices else default


def summary(cfg):
    """What the layer has to go on right now (for the page)."""
    from apps.placefiles.models import Placefile

    since = timezone.now() - timedelta(minutes=cfg["window"])
    pf = spotternet.placefile(cfg)
    sn = spotternet.spotters(cfg, since) if pf else []
    people = resolve.gather().values()
    counts = dict.fromkeys(resolve.SOURCES, 0)
    matched = 0
    for p in people:
        if p.user_id and any(x[1] == "sn" for x in p.positions):
            matched += 1
        found = resolve.best(p, "everyone")
        if found:
            counts[found[0]] += 1
    return {
        "placefile": pf,
        "placefiles": Placefile.objects.filter(owner__isnull=True, kind="url").order_by("name"),
        "sn": len(sn),
        "sn_detail": sum(1 for s in sn if s["email"] or s["phone"] or s["callsign"]),
        "sn_matched": matched,
        "by_source": [
            (resolve.SOURCES[k], n) for k, n in counts.items() if k not in ("uls", "ulszip")
        ],
        "opted_in": _opted_in(),
    }


def _opted_in():
    from apps.accounts.models import User

    return User.objects.filter(is_active=True, home_in_positions=True).count()


@staff_member_required
def page(request):
    cfg = config.get()
    if request.method == "POST":
        p = request.POST
        sn = p.get("sn_placefile", "")
        config.save(
            request.user,
            enabled=bool(p.get("enabled")),
            audience=p.get("audience") if p.get("audience") in config.AUDIENCES else "admins",
            window=_int(p.get("window"), config.WINDOWS, cfg["window"]),
            sn_placefile=int(sn) if sn.isdigit() else None,
            feed_fallbacks=bool(p.get("feed_fallbacks")),
            feed_radius=_int(p.get("feed_radius"), config.RADII, cfg["feed_radius"]),
            feed_max=_int(p.get("feed_max"), config.FEED_MAX, cfg["feed_max"]),
            map_max=_int(p.get("map_max"), config.MAP_MAX, cfg["map_max"]),
            alert_slack=bool(p.get("alert_slack")),
            alert_slack_max=_int(p.get("alert_slack_max"), config.ALERT_SLACK_MAX,
                                 cfg["alert_slack_max"]),
        )  # fmt: skip
        from django.core.cache import cache

        cache.delete_many([f"whereabouts:gather:{w}:{cfg.get('sn_placefile')}"
                           for w in [*config.WINDOWS, resolve.RECENT_MINUTES]])  # fmt: skip
        messages.success(request, "People positions settings saved.")
        return redirect("console:people")
    return render(request, "console/people.html", {
        "cfg": cfg, "audiences": config.AUDIENCES.items(), "windows": config.WINDOWS.items(),
        "radii": config.RADII.items(), "feed_maxes": config.FEED_MAX.items(),
        "map_maxes": config.MAP_MAX.items(), "alert_maxes": config.ALERT_SLACK_MAX.items(),
        "shows": resolve.SHOWS.items(), "sources": resolve.SOURCES.items(),
        **(summary(cfg) if cfg["enabled"] else {"placefile": spotternet.placefile(cfg)}),
    })  # fmt: skip
