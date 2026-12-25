"""Someone's roles (auth groups), read once per web request (apps.core.request_memo).
Adding or removing a role, or changing a group, forgets them at once (AccountsConfig)."""

from apps.core import request_memo

MEMO = "roles"


def names(user):
    if user is None or not getattr(user, "is_authenticated", False) or user.pk is None:
        return frozenset()
    return request_memo.get(
        MEMO, user.pk, lambda: frozenset(user.groups.values_list("name", flat=True))
    )


def in_role(user, *roles):
    """Whether user has any of these roles (group names)."""
    return not names(user).isdisjoint(roles)
