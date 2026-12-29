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
    assert submit(client, "location", time_zone="America/Denver", home_lat="34").status_code == 200
    assert (
        submit(
            client,
            "location",
            time_zone="America/Denver",
            primary="BMX",
            home_lat="34",
            home_lon="-87",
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


def test_profile_replay_is_optional_and_preserves_agreements(client):
    policies.sync_policies()
    user = User.objects.create_user("existing", time_zone="America/Chicago", first_name="Pat")
    policies.record_acceptances(user, policies.current_documents(), None)
    original = list(user.policy_acceptances.order_by("pk").values_list("pk", flat=True))
    client.force_login(user)
    other = Client()
    other.force_login(user)
    profile = "/accounts/profile/"
    base = profile + "setup/"
    assert b"Replay account setup" in client.get(profile).content
    assert client.get(base + "unknown/").status_code == 404
    for step in ("welcome", "policies", "contact", "location", "privacy", "display", "review"):
        url = base + step + "/"
        page = client.get(url)
        assert page.context["step"] == step
        assert b"Return to Profile" in page.content
        data = {"step": step, "action": "continue"}
        if step == "policies":
            assert page.context["form"] is None
            assert len(page.context["accepted"]) == len(policies.SLUGS)
        if step in ("contact", "privacy", "display"):
            data["action"] = "skip"
        if step == "contact":
            assert page.context["form"]["first_name"].value() == "Pat"
            assert (
                client.post(url, {"step": step, "action": "back"})["Location"] == base + "policies/"
            )
        if step == "location":
            assert page.context["form"]["time_zone"].value() == "America/Chicago"
            data["time_zone"] = "America/Denver"
        result = client.post(url, data)
        assert result.status_code == 302
        if step == "privacy":
            assert other.get("/").status_code == 200
            assert client.get(profile).status_code == 200
    assert result["Location"] == profile
    user.refresh_from_db()
    assert user.first_name == "Pat" and user.time_zone == "America/Denver"
    assert not user.onboarding_step and user.age_attested_at is None
    assert list(user.policy_acceptances.order_by("pk").values_list("pk", flat=True)) == original


def test_replay_cannot_bypass_first_setup_or_approval(client, member):
    url = "/accounts/profile/setup/review/"
    assert client.post(url, {"step": "review", "action": "continue"})["Location"] == URL
    member.refresh_from_db()
    assert member.onboarding_step == "welcome"
    member.approval_status = User.Approval.PENDING
    member.save()
    policies.record_acceptances(member, policies.current_documents(), None)
    assert client.get(url)["Location"] == "/accounts/pending/"
    assert b"Replay account setup" not in client.get("/accounts/profile/").content


def test_location_picker_address_and_adjusted_pin(client, member, monkeypatch):
    from apps.reports import geocode

    member.onboarding_step = "location"
    member.save()
    page = client.get(URL).content.decode()
    assert 'id="places-map"' in page and "js/my-places.js" in page
    assert 'name="home_address"' in page and 'name="work_address"' in page
    calls = []

    def lookup(queries, remember=True):
        calls.append((queries, remember))
        return 34.25, -87.5, "test"

    monkeypatch.setattr(geocode, "lookup", lookup)
    response = submit(
        client,
        "location",
        home_address="123 Sample Rd",
        work_address="Office",
        work_lat="34.2",
        work_lon="-87.1",
    )
    assert response.status_code == 302
    assert calls == [(["123 Sample Rd"], False)]
    home = member.saved_places.get(kind="home")
    work = member.saved_places.get(kind="work")
    assert home.address == "123 Sample Rd" and home.location.y == 34.25
    assert work.address == "Office" and work.location.x == -87.1
    submit(client, "privacy", "back")
    restored = client.get(URL)
    assert b"123 Sample Rd" in restored.content
    assert restored.context["places_config"]["places"]["home"]["lat"] == 34.25
    assert restored.context["places_config"]["places"]["work"]["lon"] == -87.1
    submit(client, "location", "skip", home_clear="1", work_clear="1")
    assert member.saved_places.count() == 2


def test_replay_places_clear_independently_and_preserve_invalid_edits(client, member, monkeypatch):
    from apps.accounts import places

    member.onboarding_step = ""
    member.save()
    policies.record_acceptances(member, policies.current_documents(), None)
    places.save(member, "home", 33, -87, "Original home")
    places.save(member, "work", 34, -88, "Original work")
    url = "/accounts/profile/setup/location/"
    page = client.get(url).content
    assert b"Original home" in page and b"Original work" in page
    assert b"Clear Home" in page and b"Clear Work" in page
    data = {"step": "location", "action": "continue"}
    invalid = client.post(url, data | {"home_clear": "1", "work_lat": "99", "work_lon": "-86"})
    assert invalid.status_code == 200
    assert b"Work:" in invalid.content
    assert b'name="home_clear" value="1" checked' in invalid.content
    assert member.saved_places.count() == 2

    def no_match(address):
        raise places.PlaceError("No match")

    monkeypatch.setattr(places, "lookup", no_match)
    bad = client.post(
        url, data | {"work_address": "No match", "home_lat": "33.1", "home_lon": "-86.3"}
    )
    assert b"Work: No match" in bad.content
    assert bad.context["places_config"]["places"]["home"]["lat"] == 33.1
    assert b'value="No match"' in bad.content
    assert member.saved_places.get(kind="home").location.y == 33
    assert (
        client.post(url, data | {"home_clear": "1", "home_address": "Old home"}).status_code == 302
    )
    assert member.saved_places.get().kind == "work"
    assert client.post(url, data | {"work_clear": "1"}).status_code == 302
    assert not member.saved_places.exists()
    assert client.post(url, data).status_code == 302
    assert not member.saved_places.exists()
