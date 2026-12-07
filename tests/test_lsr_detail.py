"""The NWS LSR popup: the report plus its whole LSR product text, this report highlighted."""

from decimal import Decimal

import pytest
from django.contrib.gis.geos import Point
from django.urls import reverse
from django.utils import timezone

from apps.alerts.lsr import parse_lsr, split_at_report
from apps.alerts.models import LocalStormReport, Office, TextProduct
from tests.conftest import load_fixture

TEXT = """NWS Birmingham AL
705 PM CDT Mon May 04 2026

..TIME...   ...EVENT...      ...CITY LOCATION...     ...LAT.LON...
..DATE...   ....MAG....      ..COUNTY LOCATION..ST.. ...SOURCE....
            ..REMARKS..

0650 PM     Hail             2 N Pelham               33.31N 86.81W
05/04/2026  E1.75 INCH       Shelby             AL   Trained Spotter

            Golf ball size hail.

0655 PM     Tstm Wnd Dmg     Alabaster                33.24N 86.82W
05/04/2026                   Shelby             AL   Public

            Trees down on <Main St>.

&&

$$
"""


def test_split_at_report_finds_the_block():
    before, block, after = split_at_report(TEXT, "Alabaster", "Tstm Wnd Dmg")
    assert block.startswith("0655 PM     Tstm Wnd Dmg     Alabaster")
    assert block.rstrip().endswith("Trees down on <Main St>.")
    assert "2 N Pelham" in before and "&&" in after
    assert (before + block + after).splitlines() == TEXT.splitlines()


def test_split_at_report_not_found_returns_whole_text():
    assert split_at_report(TEXT, "Nowhere", "Hail") == (TEXT, "", "")


def test_split_matches_every_parsed_report_in_a_real_product():
    text = load_fixture("nws/lsr_OUN.json")["productText"]
    for r in parse_lsr(text):
        _, block, _ = split_at_report(text, r.location, r.event_type)
        assert r.location in block


@pytest.fixture
def lsr(db):
    now = timezone.now()
    office, _ = Office.objects.get_or_create(code="BMX", defaults={"name": "Birmingham"})
    product = TextProduct.objects.create(
        product_id="lsr-detail-1", product_type="LSR", office=office,
        issued_at=now, product_text=TEXT, received_at=now,
    )  # fmt: skip
    return LocalStormReport.objects.create(
        text_product=product, first_text_product=product, office=office, event_at=now,
        event_type="Tstm Wnd Dmg", location="Alabaster", county="Shelby", state="AL",
        source="Public", remarks="Trees down on <Main St>.", magnitude=None,
        geom=Point(-86.82, 33.24, srid=4326), report_key="k-alabaster", received_at=now,
    )  # fmt: skip


def test_lsr_detail_is_public_and_shows_full_text_highlighted(client, lsr):
    r = client.get(reverse("lsr-detail", args=[lsr.pk]))
    assert r.status_code == 200
    html = r.content.decode()
    assert "NWS Local Storm Report" in html
    assert '<mark class="lsr-this">0655 PM' in html
    assert "2 N Pelham" in html  # the rest of the product is there too
    assert "&lt;Main St&gt;" in html and "<Main St>" not in html  # escaped
    # Its point in Google Maps, in a new window.
    assert (
        'href="https://www.google.com/maps/search/?api=1&amp;query=33.24000,-86.82000" '
        'target="_blank" rel="noopener"'
    ) in html


def test_lsr_detail_magnitude_and_qualifier(client, lsr):
    lsr.event_type, lsr.location = "Hail", "2 N Pelham"
    lsr.magnitude, lsr.magnitude_units, lsr.magnitude_qualifier = Decimal("1.75"), "INCH", "E"
    lsr.save()
    html = client.get(reverse("lsr-detail", args=[lsr.pk])).content.decode()
    assert "1.75 INCH" in html and "(estimated)" in html
    assert '<mark class="lsr-this">0650 PM     Hail' in html


def test_lsr_detail_404(client, db):
    assert client.get(reverse("lsr-detail", args=[999999])).status_code == 404


def test_home_map_config_has_lsr_url(client, db):
    html = client.get("/").content.decode()
    assert "lsrDetailUrl" in html
