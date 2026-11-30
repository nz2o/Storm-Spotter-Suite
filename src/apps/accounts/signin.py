"""Sign-in methods, configured in Config -> Sign-in (admin service).

Stored in core_site_setting:
  signin.<provider>         {"enabled", "client_id", "secret" (Fernet-encrypted), "tenant"}
  signin.password           {"enabled"}          email + password accounts
  signin.slack_workspaces   [{"team_id", "label"}] trusted Slack workspaces besides ours

Provider secrets never go into allauth's plaintext socialaccount_socialapp table; the
social account adapter builds its apps from here (see adapters.SocialAccountAdapter).
"""

import re
from dataclasses import dataclass

from apps.core.crypto import SecretUnavailable, decrypt, encrypt
from apps.core.models import SiteSetting


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    prominent: bool
    console_url: str  # where the operator registers the OAuth app


PROVIDERS = [
    Provider("slack", "Slack", True, "https://api.slack.com/apps"),
    Provider("google", "Google", True, "https://console.cloud.google.com/apis/credentials"),
    Provider(
        "microsoft",
        "Microsoft",
        False,
        "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
    ),
]
PROVIDERS_BY_ID = {p.id: p for p in PROVIDERS}
TEAM_ID_RE = re.compile(r"^[TE][A-Z0-9]{6,15}$")


def _get(key, default):
    row = SiteSetting.objects.filter(key=key).first()
    return row.value if row is not None else default


def _put(key, value, user, *, secret=False):
    SiteSetting.objects.update_or_create(
        key=key, defaults={"value": value, "is_secret": secret, "updated_by": user}
    )


@dataclass
class ProviderConfig:
    provider: Provider
    enabled: bool = False
    client_id: str = ""
    secret_encrypted: str = ""
    tenant: str = "common"

    @property
    def has_secret(self):
        return bool(self.secret_encrypted)

    @property
    def ready(self):
        """Enabled and complete enough to show a sign-in button."""
        return self.enabled and bool(self.client_id) and self.has_secret

    def secret(self):
        return decrypt(self.secret_encrypted)


def provider_config(provider_id) -> ProviderConfig:
    provider = PROVIDERS_BY_ID[provider_id]
    data = _get(f"signin.{provider_id}", {}) or {}
    return ProviderConfig(
        provider=provider,
        enabled=bool(data.get("enabled")),
        client_id=data.get("client_id", ""),
        secret_encrypted=data.get("secret", ""),
        tenant=data.get("tenant") or "common",
    )


def save_provider(provider_id, *, enabled, client_id, secret, tenant, user):
    """Save a provider's settings; a blank secret keeps the stored one."""
    current = provider_config(provider_id)
    value = {
        "enabled": bool(enabled),
        "client_id": client_id.strip(),
        "secret": encrypt(secret.strip()) if secret.strip() else current.secret_encrypted,
        "tenant": (tenant or "common").strip(),
    }
    _put(f"signin.{provider_id}", value, user, secret=True)


def provider_enabled(provider_id) -> bool:
    return provider_config(provider_id).ready


def configured_apps():
    """(ProviderConfig, plaintext secret) for every provider with credentials, enabled or
    not. A secret that can't be decrypted (key changed) leaves that provider out."""
    out = []
    for provider in PROVIDERS:
        cfg = provider_config(provider.id)
        if not (cfg.client_id and cfg.has_secret):
            continue
        try:
            out.append((cfg, cfg.secret()))
        except SecretUnavailable:
            continue
    return out


def password_enabled() -> bool:
    return bool((_get("signin.password", {}) or {}).get("enabled", True))


def set_password_enabled(enabled, user):
    _put("signin.password", {"enabled": bool(enabled)}, user)


# --- Slack workspaces ---------------------------------------------------------------------


def our_slack_team():
    """(team_id, team_name) of the workspace the relay bot is connected to, if verified."""
    from apps.slack.models import SlackConfig

    config = SlackConfig.objects.filter(pk=1).first()
    if config is None or not config.team_id:
        return "", ""
    return config.team_id, config.team_name


def trusted_workspaces():
    return list(_get("signin.slack_workspaces", []) or [])


def add_trusted_workspace(team_id, label, user):
    team_id = team_id.strip().upper()
    rows = [w for w in trusted_workspaces() if w.get("team_id") != team_id]
    rows.append({"team_id": team_id, "label": label.strip()})
    _put("signin.slack_workspaces", rows, user)


def remove_trusted_workspace(team_id, user):
    rows = [w for w in trusted_workspaces() if w.get("team_id") != team_id]
    _put("signin.slack_workspaces", rows, user)


def allowed_slack_teams() -> set[str]:
    """Our bot's workspace (always) plus the admin's trusted list."""
    allowed = {w["team_id"] for w in trusted_workspaces() if w.get("team_id")}
    ours, _ = our_slack_team()
    if ours:
        allowed.add(ours)
    return allowed


def slack_ids(extra_data, uid=""):
    """(team_id, user_id) from a Sign in with Slack (OpenID Connect) identity."""
    team = extra_data.get("https://slack.com/team_id") or ""
    user = extra_data.get("https://slack.com/user_id") or ""
    if (not team or not user) and "_" in uid:
        team, _, user = uid.partition("_")
    return team, user
