from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0027_home_radar")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="onboarding_step",
            field=models.CharField(blank=True, default="", editable=False, max_length=16),
        ),
    ]
