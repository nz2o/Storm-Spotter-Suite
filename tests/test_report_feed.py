"""Recent reports feed: spotter reports + NWS LSRs, the public filter, trained spotters."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.gis.geos import Point
from django.http import QueryDict
from django.utils import timezone

from apps.accounts import approval
from apps.accounts.models import User
from apps.alerts.models import LocalStormReport, Office, TextProduct
from apps.reports import feed
from apps.reports.models import HazardType, SpotterReport

pytestmark = pytest.mark.django_db
PASSWORD = "a-Long-test-passphrase-42"  # noqa: S105


def make_lsr(event_type, hours_ago=1, key=None, **extra):
    now = timezone.now()
    office, _ = Office.objects.get_or_create(code="BMX", defaults={"name": "Birmingham"})
    product, _ = TextProduct.objects.get_or_create(
        product_id="lsr-p1",
        defaults=dict(
            product_type="LSR", office=office, issued_at=now, product_text="...", received_at=now
        ),
    )
    return LocalStormReport.objects.create(
        text_product=product,
        first_text_product=product,
        office=office,
        event_at=now - timedelta(hours=hours_ago),
        event_type=event_type,
        location="2 N PELHAM",
        county="SHELBY",
        state="AL",
        source="TRAINED SPOTTER",
        geom=Point(-86.8, 33.3, srid=4326),
        report_key=key or f"{event_type}-{hours_ago}",
        received_at=now,
        **extra,
    )


def make_spotter(hazard="hail", hours_ago=1, trained=False, test=False):
    user = User.objects.create_user(f"u{SpotterReport.objects.count()}", password=None)
    return SpotterReport.objects.create(
        hazard=HazardType.objects.get(code=hazard),
        location=Point(-86.8, 33.5, srid=4326),
        location_source="device",
        observed_at=timezone.now() - timedelta(hours=hours_ago),
        reporter_callsign="KD4PAT",
        reporter_trained=trained,
        is_test=test,
        test_of="Tornado Warning (test)" if test else "",
        submitted_by=user,
        moderation_status="published",
    )


def q(s):
    return feed.ReportFilter.from_query(QueryDict(s))


@pytest.mark.parametrize(
    "wording, code",
    [
        ("TORNADO", "tornado_funnel"),
        ("FUNNEL CLOUD", "tornado_funnel"),
        ("HAIL", "hail"),
        ("MARINE HAIL", "hail"),
        ("TSTM WND DMG", "wind_damage"),
        ("NON-TSTM WND GST", "wind_damage"),
        ("FLASH FLOOD", "flooding"),
        ("HEAVY RAIN", "other"),
        ("SNOW", "other"),
    ],
)
def test_lsr_hazard_mapping(wording, code):
    assert feed.lsr_hazard(wording) == code


def test_feed_merges_newest_first_and_defaults_to_everything():
    make_spotter(hours_ago=2)
    make_lsr("TSTM WND DMG", hours_ago=1, magnitude=Decimal("60"), magnitude_units="MPH")
    make_lsr("HAIL", hours_ago=30)  # outside 24 h
    items = feed.items(q(""))
    assert [i["kind"] for i in items] == ["lsr", "spotter"]
    lsr = items[0]
    assert lsr["hazard"] == "wind_damage" and lsr["magnitude"] == "60 MPH"
    assert lsr["place"] == "2 N PELHAM, SHELBY AL" and lsr["source"] == "TRAINED SPOTTER"
    assert len(feed.items(q("hours=48"))) == 3


def test_filters():
    make_spotter("hail")
    make_spotter("wind_damage", trained=True)
    make_spotter("hail", test=True)
    make_lsr("HAIL")
    make_lsr("SNOW")
    kinds = lambda s: sorted((i["kind"], i["hazard"]) for i in feed.items(q(s)))  # noqa: E731

    assert len(kinds("")) == 5
    assert kinds("f=1&source=lsr&hazard=hail&hazard=other&tests=1") == [
        ("lsr", "hail"),
        ("lsr", "other"),
    ]
    assert kinds("f=1&source=spotter&hazard=hail&tests=1") == [
        ("spotter", "hail"),
        ("spotter", "hail"),
    ]
    assert kinds("f=1&source=spotter&hazard=hail") == [("spotter", "hail")]  # no tests
    # Trained-only narrows spotter reports; LSRs are NWS products and stay.
    assert kinds(
        "f=1&source=spotter&source=lsr&hazard=hail&hazard=wind_damage&trained=1&tests=1"
    ) == [("lsr", "hail"), ("spotter", "wind_damage")]
    assert kinds("f=1&hazard=hail&tests=1") == []  # no source ticked: nothing
    assert q("hours=999").hours == feed.DEFAULT_HOURS


def test_recent_panel_labels_lsr_as_nws_not_unconfirmed(client):
    make_lsr("TORNADO", hours_ago=1)
    make_spotter(trained=True, hours_ago=2)
    html = client.get("/reports/recent/").content.decode()
    lsr_block, spotter_block = html.split('class="recent-report', 2)[1:]
    assert "NWS LSR" in lsr_block and "unconfirmed" not in lsr_block
    assert "spotter report" in spotter_block and "trained spotter" in spotter_block
    assert (
        "Tornado"
        in client.get("/reports/recent/?f=1&source=lsr&hazard=tornado_funnel").content.decode()
    )
    assert (
        "No reports match"
        in client.get("/reports/recent/?f=1&source=lsr&hazard=hail").content.decode()
    )


def test_map_data_uses_the_filter(client):
    make_lsr("HAIL")
    make_spotter("wind_damage")
    data = client.get("/map/data/?f=1&source=lsr&hazard=hail").json()
    (feature,) = data["reports"]["features"]
    assert feature["properties"]["kind"] == "lsr" and feature["properties"]["id"].startswith("lsr-")
    assert len(client.get("/map/data/").json()["reports"]["features"]) == 2


def test_home_page_has_filter(client):
    html = client.get("/").content.decode()
    assert 'id="report-filter"' in html and "NWS storm reports (LSR)" in html
    assert "Other (NWS)" in html and "Trained spotters only" in html


# --- Trained spotters --------------------------------------------------------------------------


@pytest.fixture
def boss():
    return User.objects.create_superuser("boss", "boss@example.org", PASSWORD)


def test_set_trained_spotter_records_who(boss):
    user = User.objects.create_user("pat", "p@example.org", PASSWORD)
    approval.set_trained_spotter(user, boss, True)
    user.refresh_from_db()
    assert user.is_trained_spotter and user.trained_spotter_by == boss
    assert user.modified_by == boss
    approval.set_trained_spotter(user, boss, False)
    user.refresh_from_db()
    assert not user.is_trained_spotter and user.trained_spotter_by is None


def test_approve_can_mark_trained(boss):
    pending = User.objects.create_user("pend", "x@example.org", PASSWORD, approval_status="pending")
    approval.approve(pending, boss, trained=True)
    pending.refresh_from_db()
    assert pending.is_approved and pending.is_trained_spotter


@pytest.mark.urls("spotter.urls_admin")
def test_console_marks_trained(client, boss):
    user = User.objects.create_user("pat", "p@example.org", PASSWORD, first_name="Pat")
    client.force_login(boss)
    page = client.get("/config/accounts/?q=pat").content.decode()
    assert "People and roles" in page and "Mark trained" in page
    response = client.post(f"/config/accounts/{user.pk}/trained/", {"trained": "1", "q": "pat"})
    assert response.status_code == 302 and "q=pat" in response["Location"]
    user.refresh_from_db()
    assert user.is_trained_spotter
    client.post(f"/config/accounts/{user.pk}/trained/", {"trained": "0"})
    user.refresh_from_db()
    assert not user.is_trained_spotter


@pytest.mark.urls("spotter.urls_admin")
def test_admin_actions_and_filter(client, boss):
    user = User.objects.create_user("pat", "p@example.org", PASSWORD)
    client.force_login(boss)
    client.post(
        "/accounts/user/",
        {"action": "mark_trained", "_selected_action": [user.pk]},
    )
    user.refresh_from_db()
    assert user.is_trained_spotter
    listing = client.get("/accounts/user/?trained=yes").content.decode()
    assert "pat" in listing
