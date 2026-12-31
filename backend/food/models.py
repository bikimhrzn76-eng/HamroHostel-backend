from django.db import models

from accounts.tenancy import TenantModel
from residents.models import Resident

MEALS = ("breakfast", "lunch", "snacks", "dinner")
MEAL_CHOICES = [(m, m.title()) for m in MEALS]


class Menu(TenantModel):
    date = models.DateField()
    meal = models.CharField(max_length=10, choices=MEAL_CHOICES)
    items = models.TextField(blank=True)
    # Changes for this one date. Anything left blank comes from the weekly schedule.
    name = models.CharField(max_length=120, blank=True)
    time = models.TimeField(null=True, blank=True)
    cancelled = models.BooleanField(default=False)
    note = models.CharField(max_length=300, blank=True)  # special announcement for this meal

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "date", "meal"], name="uniq_menu_per_meal")]


class WeeklyMeal(TenantModel):
    """The menu that repeats every week. weekday: 0 is Sunday, 6 is Saturday."""

    weekday = models.PositiveSmallIntegerField()
    meal = models.CharField(max_length=10, choices=MEAL_CHOICES)
    name = models.CharField(max_length=120)
    description = models.CharField(max_length=500, blank=True)
    time = models.TimeField(null=True, blank=True)

    class Meta:
        ordering = ["weekday", "id"]
        constraints = [models.UniqueConstraint(fields=["organization", "weekday", "meal"], name="uniq_weekly_meal")]


class MealOptOut(TenantModel):
    resident = models.ForeignKey(Resident, on_delete=models.CASCADE, related_name="meal_optouts")
    date = models.DateField()
    meal = models.CharField(max_length=10, choices=MEAL_CHOICES)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "resident", "date", "meal"], name="uniq_optout")]


class MealRecord(TenantModel):
    date = models.DateField()
    meal = models.CharField(max_length=10, choices=MEAL_CHOICES)
    prepared = models.PositiveIntegerField(null=True, blank=True)
    leftover = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "date", "meal"], name="uniq_record_per_meal")]
