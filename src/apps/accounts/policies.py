"""Policy documents users agree to (FR-102/103/104).

A published site privacy policy overrides the repository default. On deployment,
`sync_policies` runs: when a document's content changes it records a new version and makes it
current. Existing users are not asked to re-agree when a policy changes; new signups agree
to whatever is current, and each acceptance row pins the exact version.
"""

import hashlib
import re

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from apps.core.models import SiteSetting

from .models import PolicyAcceptance, PolicyDocument

PRIVACY = PolicyDocument.Slug.PRIVACY_POLICY
PRIVACY_KEY = "accounts.privacy_policy"
SLUGS = [choice.value for choice in PolicyDocument.Slug]
_H1 = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)


def policy_path(slug):
    return settings.POLICY_DIR / f"{slug}.md"


def default_policy(slug):
    path = policy_path(slug)
    return path.read_text(encoding="utf-8") if path.exists() else None


def privacy_override():
    return SiteSetting.objects.filter(pk=PRIVACY_KEY).values_list("value", flat=True).first()


def read_policy(slug):
    if slug == PRIVACY and (text := privacy_override()):
        return text
    return default_policy(slug)


def _title(slug, text):
    match = _H1.search(text)
    return match.group(1) if match else PolicyDocument.Slug(slug).label


def sync_policies():
    """Record a new current version for each document whose text changed.
    Returns {slug: "created" | "unchanged" | "missing"}."""
    return {slug: sync_policy(slug) for slug in SLUGS}


def _lock_policy(slug):
    # Deployment sync and administrator edits must serialize even on the first publish.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"policy:{slug}"])


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@transaction.atomic
def publish_privacy(text, by, expected):
    """None restores the bundled policy. Reject edits based on an outdated copy."""
    _lock_policy(PRIVACY)
    if digest(read_policy(PRIVACY) or "") != expected:
        return False
    if text is None:
        if not default_policy(PRIVACY):
            raise ValueError("The bundled privacy policy is unavailable.")
        SiteSetting.objects.filter(pk=PRIVACY_KEY).delete()
    else:
        SiteSetting.objects.update_or_create(
            key=PRIVACY_KEY, defaults={"value": text, "updated_by": by}
        )
    sync_policy(PRIVACY)
    return True


@transaction.atomic
def sync_policy(slug):
    _lock_policy(slug)
    text = read_policy(slug)
    if text is None:
        return "missing"
    checksum = digest(text)
    current = PolicyDocument.objects.filter(slug=slug, is_current=True)
    if current.filter(content_sha256=checksum).exists():
        return "unchanged"
    current.update(is_current=False)
    now = timezone.now()
    doc, created = PolicyDocument.objects.get_or_create(
        slug=slug,
        content_sha256=checksum,
        defaults={
            "version": f"{now:%Y-%m-%d}-{checksum[:8]}",
            "title": _title(slug, text)[:200],
            "effective_at": now,
            "is_current": True,
        },
    )
    if not created:
        doc.is_current = True
        doc.save(update_fields=["is_current"])
    return "created"


def current_documents():
    order = {slug: i for i, slug in enumerate(SLUGS)}
    docs = list(PolicyDocument.objects.filter(is_current=True))
    return sorted(docs, key=lambda d: order.get(d.slug, 99))


def client_ip(request):
    """Client address: the X-Forwarded-For entry DJANGO_TRUSTED_PROXY_COUNT from the end
    (the one our own proxy appended; earlier entries are whatever the client sent, so
    spoofable), else the connection's address. The same rule allauth's limits use."""
    from django.conf import settings

    if request is None:
        return None
    count = getattr(settings, "TRUSTED_PROXY_COUNT", 0)
    hops = [h.strip() for h in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if h.strip()]
    ip = hops[-count] if count and len(hops) >= count else request.META.get("REMOTE_ADDR")
    try:
        from ipaddress import ip_address

        return str(ip_address(ip)) if ip else None
    except ValueError:
        return None


def user_agent(request):
    return request.META.get("HTTP_USER_AGENT", "")[:1000] if request is not None else ""


def record_acceptances(user, documents, request):
    now = timezone.now()
    for doc in documents:
        PolicyAcceptance.objects.get_or_create(
            user=user,
            document=doc,
            defaults={
                "accepted_at": now,
                "ip_address": client_ip(request),
                "user_agent": user_agent(request),
            },
        )


_REL_LINK = re.compile(r"\[([^\]]+)\]\((?!https?:|mailto:|#)([^)\s]+)\)")


def _rewrite_link(match):
    text, target = match.group(1), match.group(2)
    path, _, anchor = target.partition("#")
    slug = path.rsplit("/", 1)[-1].removesuffix(".md")
    if slug in SLUGS:
        return f"[{text}](/policies/{slug}/{'#' + anchor if anchor else ''})"
    return text  # other repo files (LICENSE, installation.md) aren't served here


def render_markdown(text):
    import markdown
    import nh3

    html = markdown.markdown(_REL_LINK.sub(_rewrite_link, text), extensions=["extra", "sane_lists"])
    return nh3.clean(
        html,
        tags=set(
            (
                "a p br hr em strong del code pre blockquote h1 h2 h3 h4 h5 h6 "
                "ul ol li table thead tbody tr th td"
            ).split()
        ),
        attributes={"a": {"href", "title"}},
        url_schemes={"https", "http", "mailto"},
        link_rel="noopener noreferrer",
    )
