"""Event types become admin-editable: map colour + NWS priority + audit fields (FR-65/88/112).

Seeds color_hex/priority for all 111 NWS hazards from data/nws_hazard_colors.json, creating
event types that didn't exist yet; existing emoji are kept.
"""

import json
from pathlib import Path

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

COLORS_FILE = Path(__file__).resolve().parent.parent / "data" / "nws_hazard_colors.json"


def seed_colors(apps, schema_editor):
    EventType = apps.get_model("alerts", "EventType")
    for hazard in json.loads(COLORS_FILE.read_text())["hazards"]:
        event = EventType.objects.filter(name__iexact=hazard["event"]).first()
        if event is None:
            event = EventType(name=hazard["event"])
        event.color_hex = hazard["hex"]
        event.priority = hazard["priority"]
        event.save()


class Migration(migrations.Migration):
    dependencies = [
        ("alerts", "0004_spc_products"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="eventtype",
            name="color_hex",
            field=models.CharField(
                blank=True, default="", help_text="Map colour, #RRGGBB", max_length=7
            ),
        ),
        migrations.AddField(
            model_name="eventtype",
            name="priority",
            field=models.PositiveSmallIntegerField(
                blank=True, null=True, help_text="NWS display priority (1 = highest)"
            ),
        ),
        migrations.AddField(
            model_name="eventtype",
            name="created_at",
            field=models.DateTimeField(auto_now_add=True, default=django.utils.timezone.now),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="eventtype",
            name="modified_at",
            field=models.DateTimeField(auto_now=True),
        ),
        migrations.AddField(
            model_name="eventtype",
            name="created_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="eventtype",
            name="modified_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="eventtype",
            constraint=models.CheckConstraint(
                condition=models.Q(("color_hex", ""), ("color_hex__regex", "^#[0-9A-F]{6}$"), _connector="OR"),
                name="alerts_event_type_color_hex",
            ),
        ),
        migrations.RunPython(seed_colors, migrations.RunPython.noop),
    ]
