"""Who may see what of a storm report (owner decision 2026-12-02).

- Map points and the public list: public fields only (no names or contacts).
- Approved, signed-in users: the full report and who sent it (name, callsigns, radio IDs),
  everything except the injuries / fatalities section.
- Net control (the Net control role, administrators and whoever is acting NCS) and the
  Public safety / EMA / NWS role: also injuries / fatalities, and the report log with
  exports (FR-81). Administrators count as net control.
- Moderators (they verify reports; owner decision 2026-12-07): the report log and its
  exports too, without injuries / fatalities.
- Phone numbers (the sender's and third parties'): administrators, public safety,
  moderators and the acting NCS; the Net control role only while a net is active or for
  reports tied to a net they ran (FR-97; owner decision 2026-12-07;
  apps.accounts.sharing.Viewer.report_phones).
"""

PUBLIC_SAFETY_ROLE = "public_safety"


def can_see_details(user):
    return bool(user.is_authenticated and user.is_active and getattr(user, "is_approved", False))


def can_see_log(user):
    """The report log and its exports (FR-81): net control, public safety, administrators,
    the acting NCS, and moderators (without injuries / fatalities)."""
    if can_see_casualties(user):
        return True
    from . import moderation

    return can_see_details(user) and moderation.can_moderate(user)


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


def reporter(report, privileged=False, viewer=None):
    """Who sent it, for people allowed to see details: the name and callsign the report
    recorded, plus the sender's current GMRS callsign and radio IDs (blank after an account
    is removed). privileged (net control, public safety, administrators) adds the sender's
    phone numbers, primary first (FR-97).

    viewer (an apps.accounts.sharing.Viewer): the sender's profile sharing applies (FR-96):
    GMRS and radio IDs they keep for officials are left out for others. A deactivated
    sender's phones are shown to administrators only (FR-120), and the Net control role
    sees phones only while a net is active or for its own nets (Viewer.report_phones)."""
    user = report.submitted_by
    name = report.reporter_name or (user.get_full_name() if user else "")
    who = {
        "name": name,
        "callsign": report.reporter_callsign or (user.callsign if user else "") or "",
        "gmrs": (user.gmrs_callsign or "") if user else "",
        "dmr_id": user.dmr_id if user else "",
        "radio_id": user.radio_id if user else "",
        "profile_id": user.pk if user is not None and user.is_active else None,
    }
    if user is not None and viewer is not None:
        shown = viewer.visible(user)
        if "gmrs" not in shown:
            who["gmrs"] = ""
        if "radio_ids" not in shown:
            who["dmr_id"] = who["radio_id"] = ""
    if privileged:
        phones = user.phones.all() if user is not None else []
        if user is not None and user.is_deactivated and not (viewer and viewer.admin):
            phones = []
        if viewer is not None and not viewer.report_phones(report):
            phones = []  # Net control role between nets, for someone else's net
        who["phones"] = [p.number for p in sorted(phones, key=lambda p: (not p.is_primary, p.pk))]
    return who
