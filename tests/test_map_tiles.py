"""Every map's base tiles send our origin as the Referer.

The site's Referrer-Policy is same-origin, which strips the Referer from cross-site
requests, and OpenStreetMap's tile servers block browser requests without one (every tile
comes back as a "403 Access blocked" image). Each base-map L.tileLayer therefore needs
referrerPolicy: "strict-origin-when-cross-origin".
"""

import re
from pathlib import Path

JS = Path(__file__).resolve().parents[1] / "src" / "static" / "js"


def test_every_tile_layer_sets_its_referrer_policy():
    found = 0
    for path in sorted(JS.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        # Base maps (cfg.tileUrl / tileUrlDark, and the live map's chosen base map src.url);
        # radar tiles come from IEM, which doesn't need a Referer.
        for match in re.finditer(r"L\.tileLayer\([^,]*(tileUrl|src\.url)", text):
            found += 1
            options = text[match.end() : match.end() + 600]
            assert 'referrerPolicy: "strict-origin-when-cross-origin"' in options, (
                f"{path.name}: L.tileLayer without referrerPolicy (OSM would block its tiles)"
            )
    assert found >= 3
