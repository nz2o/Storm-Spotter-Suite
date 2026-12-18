"""Licensed operators inside an area, such as a warning polygon: the one place that answers
it, so every feature that counts or notifies operators in a warning applies the same rules.

- PO boxes never count (owner request 2026-12-17): a licence whose FCC address is a PO box
  (po_box_address, set from the FCC record on every load) is left out, whatever fix has been
  applied to it. A pin or a correction moves its marker on the map, never into a warning.
- By default, operators placed only approximately (at a ZIP centre), not found, or left off
  the map don't count either: those aren't where anyone is.
"""

from .models import License, Precision

LOCATED = [Precision.ADDRESS, Precision.PINNED]


def operators_in(geom, services=None, include_approximate=False):
    """Licences inside `geom` (a GEOS polygon or multipolygon, SRID 4326)."""
    shown = [*LOCATED, Precision.ZIP] if include_approximate else LOCATED
    query = License.objects.filter(
        location__intersects=geom, precision__in=shown, po_box_address=False
    )
    if services:
        query = query.filter(service__in=services)
    return query
