from django import template

from apps.accounts import signin

register = template.Library()


@register.simple_tag(takes_context=True)
def signin_providers(context):
    """Enabled social providers in our order (Slack, Google, then Microsoft)."""
    from allauth.socialaccount.adapter import get_adapter

    order = {p.id: i for i, p in enumerate(signin.PROVIDERS)}
    providers = [
        p
        for p in get_adapter().list_providers(context["request"])
        if not (p.app and p.app.settings.get("hidden"))
    ]
    return sorted(providers, key=lambda p: order.get(p.id, 99))


@register.simple_tag
def password_signin_enabled():
    return signin.password_enabled()


@register.filter
def is_prominent(provider):
    return provider.id in {p.id for p in signin.PROVIDERS if p.prominent}


@register.simple_tag(takes_context=True)
def avatar(context, subject, size=32, shown=None):
    """A person's profile photo as a round image, else their initials (FR-94). shown: whether
    the viewer may see it (the "Profile photo" sharing line); worked out when not given."""
    from django.urls import reverse
    from django.utils.html import format_html

    from apps.accounts import avatars, sharing

    if subject is None or not getattr(subject, "pk", None):
        return ""
    request = context.get("request")
    viewer = getattr(request, "user", None)
    if shown is None:
        shown = bool(viewer and viewer.is_authenticated) and (
            viewer.pk == subject.pk or "photo" in sharing.visible(viewer, subject)
        )
    picked = None
    if shown:
        cache = context.render_context
        if "avatar_cfg" not in cache:
            cache["avatar_cfg"] = avatars.get_config()
        picked = avatars.pick(subject, cache["avatar_cfg"])
    size = int(size)
    if picked is not None:
        url = reverse("person-photo", args=[subject.pk])
        return format_html(
            '<img class="avatar" src="{}?v={}" width="{}" height="{}" alt="" loading="lazy">',
            url, picked.version, size, size,
        )  # fmt: skip
    return format_html(
        '<span class="avatar initials" style="--avatar-size:{}px;--avatar-hue:{}" '
        'aria-hidden="true">{}</span>',
        size, avatars.hue(subject), avatars.initials(subject),
    )  # fmt: skip
