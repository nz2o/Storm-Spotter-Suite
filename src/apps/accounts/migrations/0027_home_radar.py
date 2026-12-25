from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0026_slack_mention_inside"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="home_radar",
            field=models.CharField(blank=True, default="", max_length=3),
        ),
    ]
