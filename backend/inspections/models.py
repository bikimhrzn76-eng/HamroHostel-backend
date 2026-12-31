from django.conf import settings
from django.db import models
from django.utils import timezone

from accounts.tenancy import TenantModel
from maintenance.models import Ticket

AREAS = [("room", "Room"), ("bathroom", "Bathroom"), ("kitchen", "Kitchen"), ("common", "Common area"), ("safety", "Safety equipment")]
CHECKLISTS = {
    "room": ["Bed and mattress in good condition", "Floor and walls clean", "Lights and fans working", "Windows and locks working"],
    "bathroom": ["Toilet and washbasin clean", "No leaks or blocked drains", "Water supply working", "Ventilation working"],
    "kitchen": ["Cooking area clean", "Food stored safely", "Utensils clean", "Gas and stove safe", "Waste disposed of properly"],
    "common": ["Floors and stairs clean", "Lighting working", "Seating and furniture in good condition", "Drinking water available"],
    "safety": ["Fire extinguisher in date", "Emergency exit clear", "First aid kit stocked", "Emergency contacts displayed"],
}


class Inspection(TenantModel):
    area = models.CharField(max_length=10, choices=AREAS)
    location = models.CharField(max_length=120)
    inspected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    inspected_at = models.DateTimeField(default=timezone.now)
    reinspect_by = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-inspected_at"]


class InspectionItem(TenantModel):
    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="items")
    text = models.CharField(max_length=200)
    passed = models.BooleanField(default=True)
    note = models.CharField(max_length=200, blank=True)
    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")  # corrective action
