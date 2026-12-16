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


class AllauthSlackProviderConfig(AppConfig):
    """allauth's "Sign in with Slack" provider under another app label: its default label
    ("slack") clashes with our apps.slack relay app. allauth finds providers by app name."""

    name = "allauth.socialaccount.providers.slack"
    label = "allauth_slack"
    verbose_name = "Sign in with Slack"
