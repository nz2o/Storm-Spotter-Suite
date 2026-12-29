"""The wizard's guide steps (owner request 2026-12-27): walk the administrator through the
rest of Config in a sensible order. Each item explains what to set and shows the Config
section that sets it, forms and all, in the wizard (apps.core.setup_embed); some say what's
set now. Saving goes through Config's own code, then back to the step.

An item names its Config page (URL name, query) and the section's id on it (anchor); no
anchor means the page's whole content.
"""

from dataclasses import dataclass, field

from django.urls import NoReverseMatch, reverse


@dataclass(frozen=True)
class Item:
    label: str
    text: str
    url_name: str
    anchor: str = ""
    query: str = ""
    status: str = ""  # name of a function below that says what's set now


@dataclass(frozen=True)
class Step:
    slug: str
    title: str
    intro: str
    items: list = field(default_factory=list)


GUIDE = [
    Step(
        "people",
        "People and accounts",
        "Who's in charge of privacy, how profile photos work, who hears about new accounts, "
        "and who gets the public safety role without asking.",
        [
            Item(
                "Privacy requests",
                'Who people contact for privacy requests ("what do you have on me", '
                "corrections). Set the contact and review or edit the site privacy policy.",
                "console:accounts",
                "privacy",
            ),
            Item(
                "Profile photos",
                "Profile photos: whether people's photos from their sign-in (Slack, "
                "Google, Microsoft) are used, and fetching them for everyone now.",
                "console:accounts",
                "photos",
            ),
            Item(
                "Tell administrators in Slack",
                "Post a short notice in a Slack channel when someone joins or asks for an "
                "account (name and a link, never their phone or email). Needs Slack "
                "delivery, a few steps on; come back to it then if it isn't set up yet.",
                "console:accounts",
                "notify",
            ),
            Item(
                "Public safety role by email domain",
                "People who sign in with an email address at these domains (a county's "
                "emergency management, say) get the public safety role automatically.",
                "console:accounts",
                "public-safety-auto",
            ),
        ],
    ),
    Step(
        "cwas",
        "Your NWS offices",
        "The National Weather Service offices (CWAs) whose alerts this site follows. Only "
        "selected offices' alerts are posted to Slack, listed on Status and kept.",
        [
            Item(
                "CWA selection",
                "Add your office and any neighbors, select the ones to follow, and mark "
                "one as primary.",
                "console:cwas",
                "cwas",
                status="cwas",
            ),
            Item(
                "Alerts on the live map",
                "How far the map's alerts reach: just your offices, or wider. Wider "
                "alerts are drawn on the map only, never posted.",
                "console:cwas",
                "map-reach",
            ),
        ],
    ),
    Step(
        "data",
        "Weather data",
        "Where the site's weather data comes from and how often it's checked. The "
        "defaults are polite to NOAA's servers; change them only if you need to.",
        [
            Item(
                "Polling",
                "How often each feed is checked (alerts, outlooks, observations, radio "
                "lists). Each can be run now from here.",
                "console:polling",
                "feeds",
            ),
            Item(
                "SPC outlooks and Mesoscale Discussions",
                "Where they come from: the Iowa Environmental Mesonet first, the Storm "
                "Prediction Center as the fallback, or one of them only.",
                "console:polling",
                "spc-source",
            ),
            Item(
                "NWWS-OI",
                "Warnings pushed within seconds instead of polled, plus products (watches, "
                "HWO, PNS) that otherwise need extra requests. Needs a free NWWS-OI "
                "account from the NWS; worth it.",
                "console:polling",
                "nwws",
                "nwws=open",
                status="nwws",
            ),
            Item(
                "Site-wide GR-style placefiles",
                "Overlays from other sites (Spotter Network and the like) shown on everyone's map.",
                "console:polling",
                "placefiles",
                "placefiles=open",
            ),
        ],
    ),
    Step(
        "slack",
        "Slack alerts",
        "Posting NWS alerts and SPC products to Slack. Set up delivery first: the streams use it.",
        [
            Item(
                "Delivery configuration",
                "Connect Slack: a bot token (recommended: edits and threads work) or "
                "webhooks. The page walks you through creating the Slack app.",
                "console:streams",
                "delivery",
                "open=delivery",
                status="slack",
            ),
            Item(
                "CWA streams",
                "Alerts for your selected offices: which channel, which event types, "
                "and whether each office gets its own channel.",
                "console:streams",
                "cwa-streams",
                "open=cwa-streams",
                status="streams",
            ),
            Item(
                "National streams",
                "Nationwide products: SPC outlooks, watches and Mesoscale Discussions, "
                "with the lowest outlook category worth posting.",
                "console:streams",
                "national-streams",
                "open=national-streams",
            ),
            Item(
                "Alert cards",
                "How alert posts look in Slack. The defaults are fine; send a test "
                "message from the same page to see them.",
                "console:streams",
                "alert-cards",
                "open=alert-cards",
            ),
        ],
    ),
    Step(
        "signin",
        "Sign-in",
        "How people sign in. Slack works best at this time: names, photos and callsigns "
        "come across, and you can limit sign-in to your own workspace. Google and "
        "Microsoft work too; email and password is the fallback.",
        [
            Item(
                "Sign-in options",
                "Turn on Slack sign-in (with your Slack app's client ID and secret), and "
                "add the Slack workspaces allowed to sign in. The page shows the callback "
                "URL to register with each provider.",
                "console:signin",
                status="signin",
            ),
        ],
    ),
    Step(
        "safety",
        "Distress calls and the API",
        "Two things that are off or narrow until you decide.",
        [
            Item(
                "Distress call options",
                "Who sees others' calls on the map, the Slack channel or webhook calls are "
                "posted to, and how often position updates are posted.",
                "console:distress",
                "settings",
            ),
            Item(
                "API",
                "Whether people can make API keys for their own programs, and who.",
                "console:api",
                "settings",
            ),
        ],
    ),
    Step(
        "reports",
        "Storm reports and photos",
        "Spotter reports: how they're located, and where their photos are kept.",
        [
            Item(
                "Report settings",
                "Geocoders for typed locations and the report options.",
                "console:reports",
                "report-settings",
            ),
            Item(
                "Preload ZIP code centers",
                "Load the Census ZIP code centers (one click, a minute in the "
                "background). People whose device location isn't available are placed at "
                "their ZIP code's center.",
                "console:reports",
                "zip-centres",
                status="zips",
            ),
            Item(
                "Photo storage",
                "Where report photos are kept: on this server's disk, or S3-compatible "
                "storage. Check the storage works from the same page.",
                "console:photos",
            ),
        ],
    ),
    Step(
        "orgs",
        "Organizations and nets",
        "Your organizations (ARES groups, SKYWARN teams, counties), then how nets run.",
        [
            Item(
                "Organizations",
                "Add your organizations, their roles and districts. Nets and people "
                "belong to them.",
                "console:districts",
                "organizations",
                status="orgs",
            ),
            Item(
                "Net configuration",
                "Net settings, who may run net control, and the Net Manager role.",
                "console:nets",
            ),
        ],
    ),
    Step(
        "map",
        "The map",
        "Everything about the live map. The defaults work; go through them when you have time.",
        [
            Item(
                "Event types",
                "Each alert type's emoji, map color and whether the map shows it.",
                "console:map",
                "event-types",
                "open=event-types",
            ),
            Item(
                "Map layers",
                "The site's default drawing order of layers.",
                "console:map",
                "map-layers",
                "open=map-layers",
            ),
            Item(
                "Base maps",
                "Which base maps people can pick, and the default.",
                "console:map",
                "base-maps",
                "open=base-maps",
            ),
            Item(
                "Surface observations and river gauges",
                "Station observations and gauges on the map.",
                "console:map",
                "observations",
                "open=observations",
            ),
            Item(
                "Automatic radar",
                "Which radar the map picks for where you're looking.",
                "console:map",
                "auto-radar",
                "open=auto-radar",
            ),
            Item(
                "Playback",
                "Replaying radar, alerts and reports: the longest window, how far back, "
                "and where past radar comes from.",
                "console:map",
                "playback",
                "open=playback",
            ),
            Item(
                "Radar colors",
                "The radar color tables.",
                "console:map",
                "radar-colours",
                "open=radar-colours",
            ),
            Item(
                "GR Placefile Streams",
                "This site's own data as GR placefiles, for GR2Analyst and GRLevel3.",
                "console:gr-streams",
            ),
            Item(
                "APRS",
                "The APRS monitor: what's collected, what the map shows, messages and "
                "live location.",
                "console:aprs",
            ),
            Item(
                "FCC ULS data",
                "Amateur radio and GMRS licenses from the FCC, for callsign checks and "
                "the licensee map layer. Pick the states to geocode.",
                "console:uls",
            ),
            Item(
                "People positions",
                "A layer of where people probably are. Off by default, administrators "
                "only until you widen it.",
                "console:people",
            ),
        ],
    ),
    Step(
        "place-lists",
        "Place lists",
        "People can ask for their place lists (shelters, EOCs, repeaters) to be made public.",
        [
            Item(
                "Place list requests",
                "Requests to make a list public, waiting for review.",
                "console:place-lists",
                "waiting",
            ),
            Item(
                "Place list settings",
                "Limits (lists per person, places per list, icons) and the Slack channel "
                "told about new requests.",
                "console:place-lists",
                "settings",
            ),
        ],
    ),
]

SLUGS = [s.slug for s in GUIDE]
BY_SLUG = {s.slug: s for s in GUIDE}


def link(item):
    try:
        url = reverse(item.url_name)
    except NoReverseMatch:
        return ""
    if item.query:
        url += "?" + item.query
    if item.anchor:
        url += "#" + item.anchor
    return url


def rows(step, request):
    from . import setup_embed

    wanted = []
    for item in step.items:
        try:
            path = reverse(item.url_name)
        except NoReverseMatch:
            path = ""
        wanted.append((item, path, item.query))
    found, head, scripts = setup_embed.sections(request, step.slug, [w for w in wanted if w[1]])
    html = {id(item): fragment for item, fragment in found}
    out = []
    for item, _path, _query in wanted:
        status = ""
        if item.status:
            try:
                status = STATUS[item.status]()
            except Exception:  # noqa: BLE001  a hint only; never break the wizard over it
                status = ""
        out.append(
            {"item": item, "url": link(item), "status": status, "html": html.get(id(item), "")}
        )
    return out, head, scripts


# --- what's set now -----------------------------------------------------------------------


def _cwas():
    from apps.alerts.models import Office

    codes = list(
        Office.objects.filter(is_selected=True)
        .order_by("-is_primary", "code")
        .values_list("code", flat=True)
    )
    return f"Selected: {', '.join(codes)}" if codes else "None selected yet"


def _nwws():
    from apps.alerts.models import NwwsConfig

    cfg = NwwsConfig.objects.first()
    if cfg is None or not cfg.username:
        return "Not set up"
    return "On" if cfg.is_enabled else "Account set, turned off"


def _slack():
    from apps.slack.models import SlackConfig

    cfg = SlackConfig.objects.filter(pk=1).first()
    if cfg is None:
        return "Not set up"
    if cfg.delivery_method == "bot":
        return f"Bot, workspace {cfg.team_name}" if cfg.bot_token_encrypted else "Bot, no token"
    return f"Method: {cfg.get_delivery_method_display()}"


def _streams():
    from apps.slack.models import RelayStream

    on = RelayStream.objects.filter(is_enabled=True).count()
    return f"{on} stream{'s' if on != 1 else ''} on" if on else "No streams on"


def _signin():
    from apps.accounts import signin

    on = [p.label for p in signin.PROVIDERS if signin.provider_enabled(p.id)]
    if signin.password_enabled():
        on.append("email and password")
    return "On: " + ", ".join(on) if on else "Nothing on"


def _zips():
    from apps.core.models import ZipCentroid

    n = ZipCentroid.objects.count()
    return f"{n:,} loaded" if n else "Not loaded yet"


def _orgs():
    from apps.nets.models import Organization

    n = Organization.objects.count()
    return f"{n} organization{'s' if n != 1 else ''}" if n else "None yet"


STATUS = {
    "cwas": _cwas,
    "nwws": _nwws,
    "slack": _slack,
    "streams": _streams,
    "signin": _signin,
    "zips": _zips,
    "orgs": _orgs,
}
