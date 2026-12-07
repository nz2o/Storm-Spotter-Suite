from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("alerts", "0010_nwws_oi"),
    ]

    operations = [
        migrations.AddField(
            model_name="nwwsconfig",
            name="text_first",
            field=models.BooleanField(default=False),
        ),
    ]
