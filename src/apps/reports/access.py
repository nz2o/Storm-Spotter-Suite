"""Who may see what of a storm report (owner decision 2026-12-02).

- Map points and the public list: public fields only (no names or contacts).
- Approved, signed-in users: the full report and who sent it (name, callsigns, radio IDs),
  everything except the injuries / fatalities section.
- Net control (the Net control role, administrators and whoever is acting NCS) and the
  Public safety / EMA / NWS role: also injuries / fatalities, and third parties' phones.
"""

PUBLIC_SAFETY_ROLE = "public_safety"


def can_see_details(user):
    return bool(user.is_authenticated and user.is_active and getattr(user, "is_approved", False))


def can_see_casualties(user):
    if not can_see_details(user):
        return False
    if user.groups.filter(name=PUBLIC_SAFETY_ROLE).exists():
        return True
    from apps.nets import access as net_access

    if net_access.has_role(user):
        return True
    net = net_access.active_net()
    return net is not None and net_access.is_ncs(user, net)


def reporter(report):
    """Who sent it, for people allowed to see details: the name and callsign the report
    recorded, plus the sender's current GMRS callsign and radio IDs (blank after an account
    is removed)."""
    user = report.submitted_by
    name = report.reporter_name or (user.get_full_name() if user else "")
    return {
        "name": name,
        "callsign": report.reporter_callsign or (user.callsign if user else "") or "",
        "gmrs": (user.gmrs_callsign or "") if user else "",
        "dmr_id": user.dmr_id if user else "",
        "radio_id": user.radio_id if user else "",
    }
