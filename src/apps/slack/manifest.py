"""Slack app manifests for the admin "Download manifest" button (FR-33)."""

APP_NAME = "Storm Spotter Suite"


def app_manifest(delivery_method, redirect_urls=None):
    """Bot scopes for the relay, plus the OpenID scopes and callback URLs for "Sign in with
    Slack" so one app does both (Config -> Sign-in uses its client ID/secret)."""
    if delivery_method == "webhook":
        scopes = ["incoming-webhook"]
    else:
        scopes = ["chat:write", "chat:write.public", "files:write"]
    return {
        "display_information": {
            "name": APP_NAME,
            "description": "Relays NWS alerts, Local Storm Reports and spotter reports.",
            "background_color": "#0b0f16",
        },
        "features": {
            "bot_user": {"display_name": APP_NAME, "always_online": True},
            # Direct messages (APRS messages, alerts you're inside) land in the app's
            # Messages tab; read only, since the app doesn't take replies.
            "app_home": {"messages_tab_enabled": True, "messages_tab_read_only_enabled": True},
        },
        "oauth_config": {
            "scopes": {"bot": scopes, "user": ["openid", "email", "profile"]},
            **({"redirect_urls": list(redirect_urls)} if redirect_urls else {}),
        },
        "settings": {
            "org_deploy_enabled": False,
            "socket_mode_enabled": False,
            "token_rotation_enabled": False,
        },
    }
