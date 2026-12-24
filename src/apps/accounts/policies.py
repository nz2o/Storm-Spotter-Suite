"""Policy documents users agree to (FR-102/103/104).

The text lives in the repo (docs/<slug>.md, copied into the image). `sync_policies` runs
on every deploy: when a document's content changes it records a new version and makes it
current. Existing users are not asked to re-agree when a policy changes; new signups agree
to whatever is current, and each acceptance row pins the exact version.
"""

import hashlib
import re

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import PolicyAcceptance, PolicyDocument

SLUGS = [choice.value for choice in PolicyDocument.Slug]
_H1 = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)


def policy_path(slug):
    return settings.POLICY_DIR / f"{slug}.md"


def read_policy(slug):
    path = policy_path(slug)
    return path.read_text(encoding="utf-8") if path.exists() else None


def _title(slug, text):
    match = _H1.search(text)
    return match.group(1) if match else PolicyDocument.Slug(slug).label


def sync_policies():
    """Record a new current version for each document whose text changed.
    Returns {slug: "created" | "unchanged" | "missing"}."""
    results = {}
    for slug in SLUGS:
        text = read_policy(slug)
        if text is None:
            results[slug] = "missing"
            continue
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        current = PolicyDocument.objects.filter(slug=slug, is_current=True).first()
        if current and current.content_sha256 == digest:
            results[slug] = "unchanged"
            continue
        now = timezone.now()
        with transaction.atomic():
            PolicyDocument.objects.filter(slug=slug, is_current=True).update(is_current=False)
            existing = PolicyDocument.objects.filter(slug=slug, content_sha256=digest).first()
            if existing:  # reverted to an earlier text: make that version current again
                existing.is_current = True
                existing.save(update_fields=["is_current"])
            else:
                PolicyDocument.objects.create(
                    slug=slug,
                    version=f"{now:%Y-%m-%d}-{digest[:8]}",
                    title=_title(slug, text),
                    content_sha256=digest,
                    effective_at=now,
                    is_current=True,
                )
        results[slug] = "created"
    return results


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

    # Our own repo documents (trusted), not user input. Links between the policies point
    # at their pages here; links to other repo files become plain text.
    return markdown.markdown(_REL_LINK.sub(_rewrite_link, text), extensions=["extra", "sane_lists"])
