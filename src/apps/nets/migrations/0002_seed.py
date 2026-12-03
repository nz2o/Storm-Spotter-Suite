"""Seed the Net control role, the "not relayed" reasons (FR-67; administrators edit them)
and the default activation checklist (FR-128)."""

from django.db import migrations

REASONS = [
    ("duplicate", "Duplicate of another report", False),
    ("unverifiable", "Couldn't verify / not enough detail", False),
    ("below_criteria", "Below reporting criteria", False),
    ("outside_area", "Outside the net's area", False),
    ("retracted", "Spotter retracted it", False),
    ("other", "Other", True),
]
CHECKLIST = [
    "Announce the net is open",
    "Assign a backup NCS",
    "Read the active warnings",
    "Confirm liaison to the NWS office",
    "10-minute station identification",
    "Closing announcement",
]


def seed(apps, schema_editor):
    apps.get_model("auth", "Group").objects.get_or_create(name="net_control")
    Reason = apps.get_model("nets", "DispositionReason")
    for sort, (code, label, note) in enumerate(REASONS):
        Reason.objects.get_or_create(
            code=code, defaults={"label": label, "note_required": note, "sort": sort * 10}
        )
    Template = apps.get_model("nets", "ChecklistTemplate")
    Item = apps.get_model("nets", "ChecklistTemplateItem")
    template, created = Template.objects.get_or_create(
        organization=None, defaults={"name": "Default activation checklist"}
    )
    if created:
        for sort, label in enumerate(CHECKLIST):
            Item.objects.create(template=template, label=label, sort=sort * 10)


def unseed(apps, schema_editor):
    apps.get_model("auth", "Group").objects.filter(name="net_control").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("nets", "0001_initial"),
        ("accounts", "0004_seed_role_groups"),
    ]

    operations = [migrations.RunPython(seed, unseed)]
