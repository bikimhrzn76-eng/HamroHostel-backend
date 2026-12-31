from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("residents", "0004_booking_amount_due"), ("structure", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="booking",
            name="preferred_bed",
            field=models.ForeignKey(blank=True, null=True, on_delete=models.SET_NULL, related_name="+", to="structure.bed"),
        ),
    ]
