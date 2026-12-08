"""Map layer drawing order: the site default (Config → Map layers) and what the maps get."""

import json

import pytest

from apps.core import layer_order
from apps.placefiles.models import Placefile

pytestmark = pytest.mark.django_db


def test_default_and_saved_orders():
    assert layer_order.get() == layer_order.DEFAULT
    roads = Placefile.objects.create(name="Roads", kind="upload")
    saved = layer_order.save(["radar", f"pf:{roads.pk}", "alerts", "bogus", "radar"])
    # Unknown and repeated keys dropped; built-ins not given go back where the default
    # has them (after the nearest layer above them that is placed).
    assert saved[0] == "radar"
    assert saved.index(f"pf:{roads.pk}") < saved.index("alerts")
    assert set(saved) == set(layer_order.DEFAULT) | {f"pf:{roads.pk}"}
    assert saved.index("mds") == saved.index("alerts") + 1  # its default neighbour
    assert saved.index("cwas") == saved.index("radar") + 1  # stays just under radar
    assert layer_order.labels()[f"pf:{roads.pk}"] == "Placefile: Roads"
    roads.delete()
    assert f"pf:{roads.pk}" not in layer_order.get()  # a removed placefile drops out
    layer_order.reset()
    assert layer_order.get() == layer_order.DEFAULT


@pytest.mark.urls("spotter.urls_admin")
def test_config_page(client, admin_user, settings):
    settings.SERVICE_ROLE = "admin"
    client.force_login(admin_user)
    assert (
        client.get("/config/map-layers/")["Location"] == "/config/map/?open=map-layers#map-layers"
    )
    page = client.get("/config/map/").content.decode()
    assert "drawing order" in page and "Radar" in page and "Placefiles (any not placed" in page
    roads = Placefile.objects.create(name="Roads", kind="upload")
    assert "Placefile: Roads" in client.get("/config/map/").content.decode()
    roads.delete()
    order = ["radar"] + [k for k in layer_order.DEFAULT if k != "radar"]
    response = client.post("/config/map-layers/", {"order": order})
    assert response["Location"] == "/config/map/?open=map-layers#map-layers"
    assert layer_order.get()[0] == "radar"
    client.post("/config/map-layers/", {"reset": "1"})
    assert layer_order.get() == layer_order.DEFAULT


def test_maps_get_the_site_order(client):
    layer_order.save(["radar", "alerts"])
    html = client.get("/").content.decode()
    start = html.index('id="map-config"')
    config = json.loads(html[html.index(">", start) + 1 : html.index("</script>", start)])
    order = config["layerOrder"]
    assert order[0] == "radar" and order.index("alerts") > 0
