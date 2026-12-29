"""First sign-in setup, FR-196."""

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts import policies, prefs
from apps.accounts.models import User, UserOffice
from apps.alerts.models import Office

pytestmark = pytest.mark.django_db
URL = "/accounts/welcome/"


@pytest.fixture
def member(client):
    policies.sync_policies()
    user = User.objects.create_user("member", onboarding_step="welcome")
    client.force_login(user)
    return user


def submit(client, step, action="continue", **values):
    return client.post(URL, {"step": step, "action": action, **values})


def test_required_agreements_and_resume(client, member):
    assert client.get("/")["Location"] == URL
    assert client.get("/accounts/profile/")["Location"].startswith(URL)
    assert client.get("/policies/disclaimer/?popup=1").status_code == 200
    assert b"Step 1 of 7" in client.get(URL).content
    submit(client, "welcome")
    submit(client, "policies", "skip")
    assert submit(client, "policies").status_code == 200
    member.refresh_from_db()
    assert member.onboarding_step == "policies"
    assert not member.policy_acceptances.exists()
    docs = policies.current_documents()
    policies.record_acceptances(member, docs[:1], None)
    page = client.get(URL)
    assert f"policy_{docs[0].slug}" not in page.context["form"].fields
    data = {f"policy_{doc.slug}": "on" for doc in docs[1:]}
    data["age_attested"] = "on"
    data["privacy_version"] = next(doc.version for doc in docs if doc.slug == policies.PRIVACY)
    assert submit(client, "policies", **data).status_code == 302
    assert member.policy_acceptances.count() == len(docs)
    other = Client()
    other.force_login(member)
    assert other.get(URL).context["step"] == "contact"
    submit(client, "policies", "back")
    assert client.get(URL).context["step"] == "contact"
    assert (
        submit(other, "contact", first_name="Pat", last_name="Rain", phone="bad").status_code == 200
    )
    assert (
        submit(
            other,
            "contact",
            first_name="Pat",
            last_name="Rain",
            phone="2055551122",
            callsign="k4abc",
            emergency_contact_name="Jamie",
            emergency_contact_phone="2055554422",
        ).status_code
        == 302
    )
    member.refresh_from_db()
    assert member.profile_complete and member.callsign == "K4ABC"
    assert member.phones.get().number == "+12055551122"
    Office.objects.get_or_create(code="BMX", defaults={"name": "Birmingham"})
    assert submit(client, "location", time_zone="America/Denver", latitude="34").status_code == 200
    assert (
        submit(
            client,
            "location",
            time_zone="America/Denver",
            primary="BMX",
            latitude="34",
            longitude="-87",
        ).status_code
        == 302
    )
    assert UserOffice.objects.get(user=member, is_primary=True).office_id == "BMX"
    assert member.saved_places.get(kind="home").location.x == -87
    privacy = client.get(URL)
    assert privacy.context["step"] == "privacy"
    assert b'name="share_phones"' in privacy.content
    assert b'name="at_sign_in"' in privacy.content
    assert b'name="profile_public"' in privacy.content
    submit(client, "privacy", at_sign_in="off", share_phones="officials")
    prefs.save(member, {"sss.map.prefs": {"alerts": False}})
    assert client.get(URL).context["step"] == "display"
    submit(client, "display", theme="light", radar="on", home_radar="BMX")
    page = client.get(URL)
    assert page.context["step"] == "review"
    member.refresh_from_db()
    assert member.home_radar == "BMX" and member.time_zone == "America/Denver"
    assert not member.profile_public and member.presence.at_sign_in == "off"
    assert member.profile_sharing["phones"] == "officials"
    assert prefs.for_user(member)["data"]["sss.map.prefs"] == {
        "alerts": False,
        "theme": "light",
        "radar": True,
    }
    assert submit(client, "review", next="/people/?q=rain")["Location"] == "/people/?q=rain"
    assert other.get(URL)["Location"] == "/"
    assert other.get("/").status_code == 200
    assert submit(other, "review", "back")["Location"] == "/"
    member.refresh_from_db()
    assert not member.onboarding_step


def test_signup_agreements_not_repeated(client, member):
    member.age_attested_at = timezone.now()
    member.save()
    policies.record_acceptances(member, policies.current_documents(), None)
    old = policies.read_policy(policies.PRIVACY)
    policies.publish_privacy("# Updated policy", member, policies.digest(old))
    session = client.session
    session["policies_ok"] = True
    session.save()
    assert client.get("/people/?q=rain")["Location"] == URL + "?next=%2Fpeople%2F%3Fq%3Drain"
    submit(client, "welcome")
    page = client.get(URL)
    assert not page.context["form"].fields
    assert len(page.context["accepted"]) == len(policies.SLUGS)
    submit(client, "policies")
    submit(client, "contact", "back")
    assert client.get(URL).context["step"] == "policies"
    submit(client, "policies")
    for step in ("contact", "location", "privacy", "display"):
        assert client.get(URL).context["step"] == step
        submit(client, step, "skip")
    assert client.get(URL).context["missing"]
    assert submit(client, "review", next="https://example.org/")["Location"] == "/"
    assert member.policy_acceptances.count() == len(policies.SLUGS)
    assert not member.profile_complete


def test_pending_cannot_start(client, member):
    member.approval_status = User.Approval.PENDING
    member.save()
    assert client.get(URL)["Location"] == "/accounts/pending/"
    assert submit(client, "welcome")["Location"] == "/accounts/pending/"
    assert client.get("/accounts/profile/")["Location"].startswith("/accounts/agree/")
    assert client.post("/accounts/logout/").status_code == 302


def test_legacy_account_skips_wizard(client):
    policies.sync_policies()
    member = User.objects.create_user("existing")
    policies.record_acceptances(member, policies.current_documents(), None)
    client.force_login(member)
    assert client.get(URL)["Location"] == "/"
    assert client.get("/").status_code == 200


def test_finish_rechecks_requirements(client, member):
    member.onboarding_step = "review"
    member.save()
    submit(client, "review")
    member.refresh_from_db()
    assert member.onboarding_step == "policies"


def test_sync_disabled_preserves_device_preferences(client, member):
    member.onboarding_step = "display"
    member.save()
    prefs.set_sync(member, False)
    assert "theme" not in client.get(URL).context["form"].fields
    assert submit(client, "display", home_radar="BMX").status_code == 302
    member.refresh_from_db()
    assert member.home_radar == "BMX"
    assert not prefs.for_user(member)["sync"]
