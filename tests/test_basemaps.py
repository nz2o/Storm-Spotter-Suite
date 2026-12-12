"""Base maps: Roads, Satellite and Topographic, each with a fallback (FR-93)."""

import json

import pytest

from apps.core import basemaps

pytestmark = pytest.mark.django_db


def keys():
    return [b["key"] for b in basemaps.for_map()]


def test_defaults_offer_usgs_with_fallbacks():
    offered = {b["key"]: b for b in basemaps.for_map()}
    assert keys() == ["roads", "satellite", "topo"]
    assert "USGSImageryOnly" in offered["satellite"]["url"]
    assert "World_Imagery" in offered["satellite"]["fallback"]["url"]
    assert offered["topo"]["native"] == 16 and "opentopomap" in offered["topo"]["fallback"]["url"]
    assert offered["satellite"]["attribution"]


def test_off_custom_and_bad_values():
    basemaps.save(
        {
            "satellite": {"primary": "off", "fallback": "esri"},
            "topo": {"primary": "custom", "fallback": "", "url": "https://t.example/{z}/{x}/{y}.png",
                     "attribution": "Example"},
        }
    )  # fmt: skip
    offered = {b["key"]: b for b in basemaps.for_map()}
    assert list(offered) == ["roads", "topo"]
    assert offered["topo"]["url"] == "https://t.example/{z}/{x}/{y}.png"
    assert offered["topo"]["fallback"] is None and offered["topo"]["attribution"] == "Example"
    basemaps.save({"topo": {"primary": "custom", "fallback": "usgs", "url": "http://x/{z}"}})
    offered = {b["key"]: b for b in basemaps.for_map()}
    assert "USGSTopo" in offered["topo"]["url"]  # unusable custom URL: the fallback stands in
    basemaps.save({"satellite": {"primary": "nonsense", "fallback": "also-nonsense"}})
    assert basemaps.get()["satellite"] == basemaps.DEFAULTS["satellite"]


def test_live_map_gets_the_base_maps(client):
    page = client.get("/").content.decode()
    start = page.index('id="map-config"')
    data = json.loads(page[page.index(">", start) + 1 : page.index("</script>", start)])
    assert [b["key"] for b in data["basemaps"]] == ["roads", "satellite", "topo"]


@pytest.mark.urls("spotter.urls_admin")
def test_config_map_base_maps(admin_client, settings):
    settings.SERVICE_ROLE = "admin"
    page = admin_client.get("/config/map/").content.decode()
    assert 'id="base-maps"' in page and 'name="satellite_primary"' in page
    assert "<title>Location tracking" not in page  # the page title is just "Map"
    r = admin_client.post(
        "/config/map/base-maps/",
        {"satellite_primary": "esri", "satellite_fallback": "usgs", "topo_primary": "off",
         "topo_fallback": ""},
    )  # fmt: skip
    assert r.status_code == 302
    assert keys() == ["roads", "satellite"]
    assert basemaps.get()["satellite"]["primary"] == "esri"
    admin_client.post(
        "/config/map/base-maps/",
        {"satellite_primary": "custom", "satellite_fallback": "", "satellite_url": "ftp://x",
         "topo_primary": "usgs", "topo_fallback": ""},
    )  # fmt: skip
    assert basemaps.get()["satellite"]["primary"] == "esri"  # refused: kept as it was
