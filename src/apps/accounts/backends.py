"""Permissions for the administrator role (owner report 2026-12-16).


The role makes an account staff (Config and the admin panel), but Django's admin also checks
per-model permissions, which only superusers had: an administrator who isn't a superuser (e.g.
one who signs in with Slack) got 403 in Data admin. This backend gives an active, staff
member of the "administrator" group every permission, like a superuser, including for models
added later. It never authenticates anyone (authenticate returns None)."""

from .roles import in_role

ROLE = "administrator"


class AdministratorRoleBackend:
    def authenticate(self, request, **credentials):
        return None

    def _is_admin(self, user):
        if not (user.is_active and user.is_staff):
            return False
        cached = getattr(user, "_sss_admin_role", None)
        if cached is None:
            cached = in_role(user, ROLE)
            user._sss_admin_role = cached
        return cached

    def has_perm(self, user, perm, obj=None):
        return self._is_admin(user)

    def has_module_perms(self, user, app_label):
        return self._is_admin(user)

    def get_user_permissions(self, user, obj=None):
        return set()

    def get_group_permissions(self, user, obj=None):
        return set()

    def get_all_permissions(self, user, obj=None):
        return set()
