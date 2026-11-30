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
