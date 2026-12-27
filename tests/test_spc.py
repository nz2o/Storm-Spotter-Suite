"""SPC outlooks and Mesoscale Discussions: parsing, overlap, and relay."""

import copy
from datetime import UTC, datetime, timedelta

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Point
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.alerts import spc, spc_source
from apps.alerts.models import Office, SpcProduct
from apps.alerts.nws import SpcClient
from apps.core.crypto import encrypt
from apps.slack import maps, relay
from apps.slack.decide import Action
from apps.slack.models import RelayStream, SlackConfig, SlackPost
from tests.conftest import FIXTURES, load_fixture
from tests.test_ingest_relay import FakeBot, FakeWebhook

SPC = "https://www.spc.noaa.gov"
NOWHERE = Point(-150, 20, srid=4326).buffer(0.5)  # mid-Pacific: overlaps nothing


def md_html():
    return (FIXTURES / "spc" / "md2475.html").read_text(encoding="latin-1")


def mrgl_point():
    """A point inside today's Day 1 Marginal area (from the real fixture)."""
    cat = load_fixture("spc/day1otlk_cat.geojson")
    ((props, geom),) = [f for f in spc.layer_features(cat) if f[0]["LABEL"] == "MRGL"]
    return geom.point_on_surface


def boundary_at(point, size=0.2):
    return MultiPolygon(point.buffer(size), srid=4326)


# --- parsing ------------------------------------------------------------------------------


def test_decode_latlon_handles_longitudes_past_100w():
    ring = spc.decode_latlon("36898777 31890432")
    assert ring == [(-87.77, 36.89), (-104.32, 31.89), (-87.77, 36.89)]


def test_parse_real_md_2475():
    md = spc.parse_md(md_html())
    assert md["number"] == 2475
    assert md["issued_at"] == datetime(2026, 11, 29, 21, 24, tzinfo=UTC)  # 0324 PM CST
    assert md["valid_from"] == datetime(2026, 11, 29, 21, 24, tzinfo=UTC)
    assert md["valid_to"] == datetime(2026, 11, 30, 0, 0, tzinfo=UTC)  # crosses midnight
    assert md["watch_probability"] == 20
    assert md["attn_wfos"] == ["ILN", "LMK", "IND", "PAH"]
    assert "Kentucky" in md["areas"]
    assert md["concerning"].startswith("Severe potential")
    assert md["polygon"].contains(Point(-87.0, 37.5, srid=4326))  # western KY


def test_placeholder_features_are_ignored():
    assert spc.layer_features(load_fixture("spc/day1otlk_hail.geojson")) == []  # "Less Than 5%"
    labels = [p["LABEL"] for p, _ in spc.layer_features(load_fixture("spc/day1otlk_cat.geojson"))]
    assert labels == ["TSTM", "MRGL"]


def test_summarize_overlap_category_and_probabilities():
    layers = {
        name: load_fixture(f"spc/day1otlk_{name}.geojson")
        for name in ("cat", "torn", "hail", "wind")
    }
    offices, top, details = spc.summarize_outlook("D1", layers, {"BMX": boundary_at(mrgl_point())})
    assert offices == ["BMX"] and top == "MRGL"
    assert details["categories"] == {"BMX": "MRGL"}
    assert "hail" not in details["probabilities"]  # no hail areas today
    offices, top, _ = spc.summarize_outlook("D1", layers, {"BMX": MultiPolygon(NOWHERE, srid=4326)})
    assert offices == [] and top == ""


def test_category_rank():
    assert spc.category_rank("TSTM") < spc.category_rank("SLGT") < spc.category_rank("HIGH")
    assert spc.category_rank("") == -1


# --- ingest + relay ------------------------------------------------------------------------

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spc_on_schedule(monkeypatch):
    """SPC's outlook files are asked every poll here (the schedule is in test_spc_requests)."""
    monkeypatch.setattr(spc_source, "spc_outlook_due", lambda kind, now: True)


@pytest.fixture
def bmx():
    return Office.objects.create(
        code="BMX",
        name="NWS Birmingham",
        states=["AL"],
        is_selected=True,
        is_primary=True,
        boundary=boundary_at(mrgl_point()),
    )


@pytest.fixture
def bot(monkeypatch):
    fake = FakeBot()
    monkeypatch.setattr(relay, "make_bot", lambda token: fake)
    monkeypatch.setattr(maps, "render_outlook_png", lambda product, boundaries: b"png")
    SlackConfig.objects.filter(id=1).update(
        delivery_method="bot", bot_token_encrypted=encrypt("xoxb-t")
    )
    RelayStream.objects.filter(code="spc").update(is_enabled=True, channel_id="C0SPC")
    return fake


def day1_layers(issue=None, relabel=None, valid=None):
    layers = {n: load_fixture(f"spc/day1otlk_{n}.geojson") for n in ("cat", "torn", "hail", "wind")}
    if issue or relabel or valid:
        layers = copy.deepcopy(layers)
        for layer in layers.values():
            for feature in layer["features"]:
                if issue:
                    feature["properties"]["ISSUE_ISO"] = issue
                if valid:
                    feature["properties"]["VALID_ISO"] = valid
                if relabel and feature["properties"].get("LABEL") in relabel:
                    feature["properties"]["LABEL"], feature["properties"]["DN"] = relabel[
                        feature["properties"]["LABEL"]
                    ]
    return layers


def serve_day1(mock, layers):
    for name, layer in layers.items():
        mock.get(f"/products/outlook/day1otlk_{name}.lyr.geojson").respond(200, json=layer)


def ingest_day1(layers, boundaries):
    with respx.mock(base_url=SPC, assert_all_called=False) as mock:
        serve_day1(mock, layers)
        return spc.ingest_outlooks(SpcClient(), boundaries, kinds=["D1"])


def test_each_valid_period_is_a_new_post_and_never_edits_older_ones(bmx, bot):
    boundaries = {"BMX": bmx.boundary}
    (first,) = ingest_day1(day1_layers(), boundaries)
    product = SpcProduct.objects.get(id=first)
    assert (product.kind, product.overlap_offices, product.max_category) == ("D1", ["BMX"], "MRGL")
    assert product.series_key == f"D1-{product.valid_from:%Y-%m-%dT%H:%M}"
    assert ingest_day1(day1_layers(), boundaries) == []  # same issuance: nothing new
    assert relay.relay_spc_product(first) == Action.NEW
    assert "Marginal Risk over BMX" in bot.calls[-1][2]

    # The 01Z issuance has its own Valid time: a new post; the 20Z post is not touched.
    (next_period,) = ingest_day1(
        day1_layers(issue="2026-11-30T01:00:00+00:00", valid="2026-11-30T01:00:00+00:00"),
        boundaries,
    )
    bot.calls.clear()
    assert relay.relay_spc_product(next_period) == Action.NEW
    assert bot.kinds() == ["upload", "post"]  # no "update" of the older post
    assert "issued 19:00 CST" in bot.calls[-1][2]


def test_update_to_same_valid_period_edits_and_always_replies(bmx, bot):
    boundaries = {"BMX": bmx.boundary}
    (first,) = ingest_day1(day1_layers(), boundaries)
    relay.relay_spc_product(first)
    root_ts = [c for c in bot.calls if c[0] == "post"][0]

    # Re-sent for the same Valid period, nothing changed: edit + "Updated" reply (quiet).
    (resent,) = ingest_day1(day1_layers(issue="2026-11-29T20:12:00+00:00"), boundaries)
    bot.calls.clear()
    assert relay.relay_spc_product(resent) == Action.UPDATED
    assert bot.kinds() == ["upload", "update", "post"]
    reply = bot.calls[-1]
    assert reply[2].startswith(
        "🔄 Updated by SPC (issued 14:12 CST Nov 29): still Marginal Risk over BMX"
    )
    assert reply[4] is False  # not broadcast: nothing changed

    # Corrected to Slight: edit + reply, broadcast to the channel.
    (corrected,) = ingest_day1(
        day1_layers(issue="2026-11-29T20:30:00+00:00", relabel={"MRGL": ("SLGT", 4)}), boundaries
    )
    bot.calls.clear()
    assert relay.relay_spc_product(corrected) == Action.UPDATED
    assert "Marginal Risk → Slight Risk" in bot.calls[-1][2] and bot.calls[-1][4] is True
    assert relay.relay_spc_product(corrected) == Action.SKIP  # each issuance once
    assert root_ts[1] == "C0SPC"


def test_outlook_outside_cwa_or_below_threshold_is_not_posted(bmx, bot):
    (far,) = ingest_day1(day1_layers(), {"BMX": MultiPolygon(NOWHERE, srid=4326)})
    assert relay.relay_spc_product(far) == Action.SKIP
    SpcProduct.objects.all().delete()
    RelayStream.objects.filter(code="spc").update(spc_min_category="SLGT")
    (near,) = ingest_day1(day1_layers(), {"BMX": bmx.boundary})
    assert relay.relay_spc_product(near) == Action.SKIP  # MRGL < SLGT


def test_baseline_and_force(bmx, bot):
    (pid,) = ingest_day1(day1_layers(), {"BMX": bmx.boundary})
    RelayStream.objects.filter(code="spc").update(baseline_at=timezone.now())
    assert relay.relay_spc_product(pid) == Action.SKIP
    assert relay.relay_spc_product(pid, force=True) == Action.MANUAL


def test_unticked_product_type_is_skipped(bmx, bot):
    RelayStream.objects.filter(code="spc").update(product_types=["MD"])
    (pid,) = ingest_day1(day1_layers(), {"BMX": bmx.boundary})
    assert relay.relay_spc_product(pid) == Action.SKIP


def md_mock(mock):
    mock.get("/products/spcmdrss.xml").respond(
        200, text=(FIXTURES / "spc" / "spcmdrss.xml").read_text()
    )
    mock.get("/products/md/md2475.html").respond(200, text=md_html())
    mock.get("/products/md/md2474.html").respond(404)
    mock.get("/products/md/mcd2475.png").respond(200, content=b"\x89PNG")


def test_md_overlapping_is_posted_with_spc_graphic(bot):
    kentucky = boundary_at(Point(-87.0, 37.5, srid=4326))
    Office.objects.create(
        code="PAH", name="NWS Paducah", states=["KY"], is_selected=True, boundary=kentucky
    )
    with respx.mock(base_url=SPC, assert_all_called=False) as mock:
        md_mock(mock)
        (pid,) = spc.ingest_mds(SpcClient(), {"PAH": kentucky})
        product = SpcProduct.objects.get(id=pid)
        assert product.md_number == 2475 and product.overlap_offices == ["PAH"]
        assert relay.relay_spc_product(pid) == Action.NEW
    assert bot.kinds() == ["upload", "post"]
    assert "Mesoscale Discussion #2475" in bot.calls[-1][2]


def test_md_elsewhere_is_skipped(bmx, bot):
    with respx.mock(base_url=SPC, assert_all_called=False) as mock:
        md_mock(mock)
        (pid,) = spc.ingest_mds(SpcClient(), {"BMX": MultiPolygon(NOWHERE, srid=4326)})
    assert SpcProduct.objects.get(id=pid).overlap_offices == []
    assert relay.relay_spc_product(pid) == Action.SKIP


def test_webhook_mode_new_period_posts_and_updates_follow_up(bmx, monkeypatch):
    hook = FakeWebhook()
    monkeypatch.setattr(relay, "make_webhook", lambda url: hook)
    monkeypatch.setattr(maps, "render_outlook_png", lambda product, boundaries: b"png")
    monkeypatch.setattr(maps, "publish_png", lambda png: "https://example.org/relay-maps/x.png")
    SlackConfig.objects.filter(id=1).update(delivery_method="webhook")
    RelayStream.objects.filter(code="spc").update(
        is_enabled=True,
        webhook_url_encrypted=encrypt("https://hooks.slack.com/services/T/B/x"),
    )
    boundaries = {"BMX": bmx.boundary}
    (a,) = ingest_day1(day1_layers(), boundaries)
    (b,) = ingest_day1(day1_layers(issue="2026-11-29T20:12:00+00:00"), boundaries)  # update
    (c,) = ingest_day1(
        day1_layers(issue="2026-11-30T01:00:00+00:00", valid="2026-11-30T01:00:00+00:00"),
        boundaries,
    )  # new Valid period
    assert [relay.relay_spc_product(x) for x in (a, b, c)] == [
        Action.NEW,
        Action.UPDATED,
        Action.NEW,
    ]
    assert len(hook.posts) == 3 and hook.posts[1].startswith("🔄 Updated by SPC")


def test_slack_post_allows_exactly_one_subject_including_spc(bmx):
    (pid,) = ingest_day1(day1_layers(), {"BMX": bmx.boundary})
    stream_id = RelayStream.objects.get(code="spc").id
    alert_free_insert = (
        "INSERT INTO slack_post (posted_at, stream_id, delivery_method, action, spc_product_id,"
        " alert_id, succeeded) VALUES (%s, %s, 'bot', 'new', %s, %s, true)"
    )
    with connection.cursor() as cursor:
        cursor.execute(alert_free_insert, [timezone.now(), stream_id, pid, None])
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            alert_free_insert, [timezone.now() + timedelta(seconds=1), stream_id, pid, 999999]
        )
    assert SlackPost.objects.filter(spc_product_id=pid).count() == 1


def test_post_all_reports_spc_reasons_and_isolates_failures(bmx, bot, monkeypatch):
    from apps.core import status

    (d1,) = ingest_day1(day1_layers(), {"BMX": bmx.boundary})
    SpcProduct.objects.update(valid_to=timezone.now() + timedelta(hours=6))  # fixture is dated
    RelayStream.objects.filter(code="spc").update(baseline_at=timezone.now())
    # An alert that blows up must not stop the SPC part.
    monkeypatch.setattr(relay, "relay_alert", lambda *a, **k: 1 / 0)
    from apps.alerts.models import Alert, EventType

    Alert.objects.create(
        event_key="X",
        event_type=EventType.objects.first(),
        first_sent_at=timezone.now(),
        last_sent_at=timezone.now(),
    )
    results = relay.post_all_active()
    assert results[f"spc:{d1}"] == Action.MANUAL
    assert any(str(v).startswith("error") for k, v in results.items() if k.startswith("alert:"))
    summary = status.events()[0]["message"]
    assert "1 posted, 1 error(s)" in summary and "Day 1 Convective Outlook" in summary


def test_explain_spc_reasons(bmx):
    (pid,) = ingest_day1(day1_layers(), {"BMX": bmx.boundary})
    product, stream = SpcProduct.objects.get(id=pid), RelayStream.objects.get(code="spc")
    assert relay.explain_spc(stream, product) == "SPC stream is turned off"
    stream.is_enabled = True
    assert relay.explain_spc(stream, product) == ""
    stream.spc_min_category = "SLGT"
    assert "below the stream's minimum" in relay.explain_spc(stream, product)
    stream.product_types = ["MD"]
    assert "isn't ticked" in relay.explain_spc(stream, product)


@pytest.mark.urls("spotter.urls_admin")
def test_status_page_lists_current_spc_products(bmx, admin_client):
    ingest_day1(day1_layers(), {"BMX": bmx.boundary})
    SpcProduct.objects.update(valid_to=timezone.now() + timedelta(hours=6))
    content = admin_client.get("/config/status/").content.decode()
    assert "Current SPC outlooks" in content and "Day 1 Convective Outlook" in content
    assert "MRGL" in content and "SPC stream is turned off" in content


def test_advisory_lock_accepts_keys_beyond_int4():
    # zlib.crc32 values above 2**31 and big ids used to fail with
    # "function pg_advisory_xact_lock(integer, bigint) does not exist".
    with transaction.atomic():
        for key in (0, 2**31 - 1, 2**31, 3_606_566_942, 2**32 - 1, 2**40 + 5):
            relay.advisory_lock(relay.LOCK_SPC_SERIES, key)
    assert relay._int4(2**31) == -(2**31) and relay._int4(5) == 5


def test_spc_series_with_large_crc_relays(bmx, bot, monkeypatch):
    import zlib

    monkeypatch.setattr(zlib, "crc32", lambda data: 3_606_566_942)  # the key from the dev error
    (pid,) = ingest_day1(day1_layers(), {"BMX": bmx.boundary})
    assert relay.relay_spc_product(pid) == Action.NEW


def test_spc_refire_adds_copy_and_reissues_edit_every_copy(bmx, bot):
    boundaries = {"BMX": bmx.boundary}
    (first,) = ingest_day1(day1_layers(), boundaries)
    assert relay.relay_spc_product(first) == Action.NEW
    assert relay.relay_spc_product(first, refire=True) == Action.MANUAL
    copies = [c for c in bot.calls if c[0] == "post"]
    assert len(copies) == 2

    (second,) = ingest_day1(
        day1_layers(issue="2026-11-30T06:00:00+00:00", relabel={"MRGL": ("SLGT", 4)}), boundaries
    )
    bot.calls.clear()
    assert relay.relay_spc_product(second) == Action.UPDATED
    edits = [c for c in bot.calls if c[0] == "update"]
    replies = [c for c in bot.calls if c[0] == "post"]
    assert len(edits) == 2  # both copies edited
    assert len(replies) == 1 and replies[0][3] == edits[0][2]  # reply on the newest copy


def test_spc_refire_skips_products_not_over_cwas(bmx, bot):
    (far,) = ingest_day1(day1_layers(), {"BMX": MultiPolygon(NOWHERE, srid=4326)})
    assert relay.relay_spc_product(far, refire=True) == Action.SKIP


@pytest.mark.urls("spotter.urls_admin")
def test_spc_and_everything_refire_buttons(bmx, bot, admin_client):
    from apps.core import status

    (pid,) = ingest_day1(day1_layers(), {"BMX": bmx.boundary})
    SpcProduct.objects.update(valid_to=timezone.now() + timedelta(hours=6))
    page = admin_client.get("/config/status/").content.decode()
    assert 'name="spc"' in page and "Re-post all current as new" in page
    response = admin_client.post("/config/spc/refire/", {"spc": [str(pid)]})
    assert b"Queued: re-posting 1 selected SPC" in response.content
    assert "Re-post SPC as new: 1 of 1 posted" in status.events()[0]["message"]

    streams = admin_client.get("/config/streams/").content.decode()
    assert "Re-post everything as new" in streams
    admin_client.post("/config/refire-everything/")
    assert "Re-post SPC as new: 1 of 1 posted" in status.events()[0]["message"]
    assert SlackPost.objects.filter(spc_product_id=pid, action="manual").count() == 2


# --- Conditional Intensity Groups and stuck ETags (2026-12-06) ----------------------------


def test_hazard_labels():
    assert spc.hazard_label("0.05") == ("prob", 0.05)
    assert spc.hazard_label("SIGN") == ("sign", None)
    assert spc.hazard_label("CIG1") == ("cig", 1) and spc.hazard_label("cig3") == ("cig", 3)
    assert spc.hazard_label("SOMETHING NEW") == (None, None)


def _area(label, dn, geom):
    import json

    props = {
        "DN": dn, "LABEL": label, "ISSUE_ISO": "2026-12-05T17:40:00+00:00",
        "VALID_ISO": "2026-12-06T12:00:00+00:00", "EXPIRE_ISO": "2026-12-07T12:00:00+00:00",
    }  # fmt: skip
    return {"type": "Feature", "properties": props, "geometry": json.loads(geom.geojson)}


def test_intensity_groups_and_unknown_labels_dont_stop_the_outlook(bmx, bot):
    """SPC's CIG1-3 areas (which replaced SIGN) sit in the same layers as the
    probabilities; one over the CWA used to crash the whole outlook (Day 2, 2026-12-05)."""
    over = bmx.boundary.buffer(0.1)
    layers = {
        "cat": {"features": [_area("SLGT", 4, over)]},
        "torn": {"features": [_area("0.05", 5, over), _area("CIG1", 2, over)]},
        "wind": {"features": [_area("0.15", 15, over), _area("CIG2", 3, over)]},
        "hail": {"features": [_area("0.05", 5, over), _area("NEWTHING", 9, over)]},
    }
    offices, top, details = spc.summarize_outlook("D2", layers, {"BMX": bmx.boundary})
    assert offices == ["BMX"] and top == "SLGT"
    probs = details["probabilities"]
    assert probs["torn"] == {"max": "0.05", "significant": False, "intensity": 1}
    assert probs["wind"]["intensity"] == 2 and probs["hail"]["max"] == "0.05"

    product = SpcProduct.objects.create(
        kind="D2", series_key="D2-x", issued_at=timezone.now(), overlap_offices=offices,
        max_category=top, details=details, raw={}, source_url=SPC, received_at=timezone.now(),
    )  # fmt: skip
    assert relay.relay_spc_product(product.id) == Action.NEW
    from apps.slack import blocks

    text = str(blocks.spc_outlook_message(product, True, "BMX"))
    assert "Tornado 5% (intensity group 1)" in text and "Wind 15% (intensity group 2)" in text


def test_a_failed_outlook_is_retried_and_doesnt_stop_the_others(bmx, monkeypatch):
    """The ETag is saved when the file is fetched. If processing then fails it must be
    forgotten, or every later poll gets 304 and that issuance is never stored."""
    boundaries = {"BMX": bmx.boundary}
    real = spc.summarize_outlook
    fail = {"D1"}

    def flaky(kind, layers, bounds):
        if kind in fail:
            raise ValueError("boom")
        return real(kind, layers, bounds)

    monkeypatch.setattr(spc, "summarize_outlook", flaky)
    layers = day1_layers()

    def respond(request):
        if request.headers.get("If-None-Match") == '"v1"':
            return respx.MockResponse(304)
        return respx.MockResponse(200, json=layers["cat"], headers={"ETag": '"v1"'})

    with respx.mock(base_url=SPC, assert_all_called=False) as mock:
        mock.get("/products/outlook/day1otlk_cat.lyr.geojson").mock(side_effect=respond)
        for name in ("torn", "hail", "wind"):
            mock.get(f"/products/outlook/day1otlk_{name}.lyr.geojson").respond(
                200, json=layers[name]
            )
        mock.get("/products/outlook/day3otlk_cat.lyr.geojson").respond(
            200, json=day1_layers(valid="2026-12-07T12:00:00+00:00")["cat"]
        )
        new = spc.ingest_outlooks(SpcClient(), boundaries, kinds=["D1", "D3"])
        assert [SpcProduct.objects.get(id=i).kind for i in new] == ["D3"]  # D3 still stored
        from apps.core import status

        assert "D1: ValueError: boom" in str(status.feeds())
        fail.clear()
        (retried,) = spc.ingest_outlooks(SpcClient(), boundaries, kinds=["D1"])
        assert SpcProduct.objects.get(id=retried).kind == "D1"
        assert spc.ingest_outlooks(SpcClient(), boundaries, kinds=["D1"]) == []  # now 304


def test_an_md_that_fails_is_retried_next_poll(monkeypatch):
    kentucky = boundary_at(Point(-87.0, 37.5, srid=4326))
    calls = []

    def feed(request):
        calls.append(request.headers.get("If-None-Match"))
        if request.headers.get("If-None-Match") == '"f1"':
            return respx.MockResponse(304)
        text = (FIXTURES / "spc" / "spcmdrss.xml").read_text()
        return respx.MockResponse(200, text=text, headers={"ETag": '"f1"'})

    with respx.mock(base_url=SPC, assert_all_called=False) as mock:
        mock.get("/products/spcmdrss.xml").mock(side_effect=feed)
        page = mock.get("/products/md/md2475.html")
        page.respond(500)
        mock.get("/products/md/md2474.html").respond(404)  # gone: skipped, not retried
        assert spc.ingest_mds(SpcClient(sleep=lambda s: None), {"PAH": kentucky}) == []
        page.respond(200, text=md_html())
        (pid,) = spc.ingest_mds(SpcClient(sleep=lambda s: None), {"PAH": kentucky})
        assert SpcProduct.objects.get(id=pid).md_number == 2475
        assert spc.ingest_mds(SpcClient(sleep=lambda s: None), {"PAH": kentucky}) == []
    assert calls == [None, None, '"f1"']  # full fetch again after the failure, then 304


def test_outlook_etag_is_saved_only_once_stored(bmx, monkeypatch):
    """A worker killed (or any crash) between fetching and storing must not leave the
    issuance marked as seen: the next poll has to fetch it again."""
    import redis
    from django.conf import settings

    from apps.alerts import nws

    boundaries = {"BMX": bmx.boundary}
    layers = day1_layers()

    def respond(request):
        if request.headers.get("If-None-Match") == '"v1"':
            return respx.MockResponse(304)
        return respx.MockResponse(200, json=layers["cat"], headers={"ETag": '"v1"'})

    def killed(*args, **kwargs):
        raise SystemExit("worker killed")  # not an Exception: skips the error handling

    store = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    with respx.mock(base_url=SPC, assert_all_called=False) as mock:
        mock.get("/products/outlook/day1otlk_cat.lyr.geojson").mock(side_effect=respond)
        for name in ("torn", "hail", "wind"):
            mock.get(f"/products/outlook/day1otlk_{name}.lyr.geojson").respond(
                200, json=layers[name]
            )
        real = spc._store_outlook
        monkeypatch.setattr(spc, "_store_outlook", killed)
        with pytest.raises(SystemExit):
            spc.ingest_outlooks(SpcClient(), boundaries, kinds=["D1"])
        assert not store.hgetall(nws._ETAGS)  # nothing marked as seen
        monkeypatch.setattr(spc, "_store_outlook", real)
        (stored,) = spc.ingest_outlooks(SpcClient(), boundaries, kinds=["D1"])
        assert SpcProduct.objects.get(id=stored).kind == "D1"
        assert list(store.hgetall(nws._ETAGS).values()) == ['"v1"']
        assert spc.ingest_outlooks(SpcClient(), boundaries, kinds=["D1"]) == []  # 304 now
