from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def api_keys_allowed(context):
    """Whether the signed-in person gets the API keys menu entry."""
    request = context.get("request")
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return False
    from apps.api import keys

    return keys.may_use(user)
