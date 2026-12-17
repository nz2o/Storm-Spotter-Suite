"""PO boxes written in the street line ("P.O. Box 12", "P O Box 12" ...) now go straight to
their ZIP centre instead of a geocoder: queue the ones already looked up, so the next
geocoding run moves them. Those still waiting are handled anyway."""

from django.db import migrations
from django.utils import timezone


def requeue(apps, schema_editor):
    from apps.uls.normalize import is_po_box

    License = apps.get_model("uls", "License")
    candidates = (
        License.objects.filter(street__iregex=r"box|pob")
        .exclude(geocode_source="po_box")
        .exclude(geocode_source="override")
        .exclude(precision="")
        .values_list("usi", "street")
    )
    due = [usi for usi, street in candidates.iterator() if is_po_box(street)]
    for start in range(0, len(due), 5000):
        License.objects.filter(usi__in=due[start : start + 5000]).update(
            geocode_due=timezone.now()
        )


class Migration(migrations.Migration):
    dependencies = [("uls", "0001_initial")]

    operations = [migrations.RunPython(requeue, migrations.RunPython.noop)]
