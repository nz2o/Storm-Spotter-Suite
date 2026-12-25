from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default = True  # this module also holds AllauthSlackProviderConfig
    name = "apps.accounts"
    label = "accounts"

    def ready(self):
        from . import signals

        signals.connect_allauth_signals()

        from django.db.models.signals import post_delete

        from .avatars import avatar_deleted
        from .models import Avatar

        post_delete.connect(avatar_deleted, sender=Avatar, dispatch_uid="accounts_avatar_file")

        # Roles remembered for a request (apps.accounts.roles) are forgotten on any change.
        from django.contrib.auth.models import Group
        from django.db.models.signals import m2m_changed, post_save

        from apps.core import request_memo

        from . import roles
        from .models import User

        def forget_roles(**kwargs):
            request_memo.forget(roles.MEMO)

        m2m_changed.connect(
            forget_roles, sender=User.groups.through, dispatch_uid="roles_m2m", weak=False
        )
        post_save.connect(forget_roles, sender=Group, dispatch_uid="roles_group_save", weak=False)
        post_delete.connect(
            forget_roles, sender=Group, dispatch_uid="roles_group_delete", weak=False
        )


class AllauthSlackProviderConfig(AppConfig):
    """allauth's "Sign in with Slack" provider under another app label: its default label
    ("slack") clashes with our apps.slack relay app. allauth finds providers by app name."""

    name = "allauth.socialaccount.providers.slack"
    label = "allauth_slack"
    verbose_name = "Sign in with Slack"
