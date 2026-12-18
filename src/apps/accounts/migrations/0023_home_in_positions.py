from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0022_distress_call")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="home_in_positions",
            field=models.BooleanField(default=False),
        ),
    ]
