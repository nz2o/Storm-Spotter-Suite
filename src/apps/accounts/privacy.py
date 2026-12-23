"""This site's privacy contact (Config → Accounts → Privacy requests).

The privacy policy sends "what do you have on me", correction and other privacy requests to
whoever operates the deployment; this is where the operator names them. Shown on the privacy
policy page, the profile page and in a data export.
"""

from apps.core.models import SiteSetting

KEY = "accounts.privacy_contact"
NAME_MAX = 100


def contact():
    """{"name", "email"}; empty strings when not set."""
    row = SiteSetting.objects.filter(key=KEY).first()
    saved = row.value if row and isinstance(row.value, dict) else {}
    return {"name": str(saved.get("name") or ""), "email": str(saved.get("email") or "")}


def save(name, email, by=None):
    value = {"name": (name or "").strip()[:NAME_MAX], "email": (email or "").strip()}
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
    return contact()


def contact_line(value=None):
    """ "Name <email>", either alone, or "" when nothing is set."""
    value = value or contact()
    name, email = value["name"], value["email"]
    if name and email:
        return f"{name} <{email}>"
    return name or email
