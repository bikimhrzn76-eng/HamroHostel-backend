from django.db import models

from accounts.tenancy import TenantModel


class Meter(TenantModel):
    class Kind(models.TextChoices):
        ELECTRICITY = "electricity", "Electricity"
        WATER = "water", "Water"

    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=Kind.choices)

    class Meta:
        ordering = ["name"]


class Reading(TenantModel):
    meter = models.ForeignKey(Meter, on_delete=models.CASCADE, related_name="readings")
    date = models.DateField()
    value = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["date", "id"]
        constraints = [models.UniqueConstraint(fields=["meter", "date"], name="one_reading_per_meter_per_day")]
