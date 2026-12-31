import uuid
from pathlib import Path

from django.conf import settings
from django.db import models
from django.utils import timezone

from accounts.tenancy import TenantModel
from residents.models import Resident


class Visitor(TenantModel):
    resident = models.ForeignKey(Resident, on_delete=models.PROTECT, related_name="visitors")
    visitor_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True)
    purpose = models.CharField(max_length=160, blank=True)
    checked_in_at = models.DateTimeField(default=timezone.now)
    checked_out_at = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-checked_in_at"]


class LeaveRequest(TenantModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        RETURNED = "returned", "Returned"

    resident = models.ForeignKey(Resident, on_delete=models.PROTECT, related_name="leaves")
    reason = models.CharField(max_length=200)
    leave_from = models.DateTimeField()
    expected_return = models.DateTimeField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    returned_at = models.DateTimeField(null=True, blank=True)
    emergency_contact = models.CharField(max_length=20, blank=True)
    remarks = models.CharField(max_length=500, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class Complaint(TenantModel):
    class Category(models.TextChoices):
        ELECTRICITY = "electricity", "Electricity"
        WATER = "water", "Water supply"
        WIFI = "wifi", "Wi-Fi"
        CLEANING = "cleaning", "Room cleaning"
        FURNITURE = "furniture", "Furniture"
        BATHROOM = "bathroom", "Bathroom"
        FOOD = "food", "Food quality"
        OTHER = "other", "Other"
        # Earlier categories, kept so that old complaints still read correctly.
        HYGIENE = "hygiene", "Hygiene"
        SAFETY = "safety", "Safety"
        MAINTENANCE = "maintenance", "Maintenance"

    class Status(models.TextChoices):
        OPEN = "open", "Submitted"
        UNDER_REVIEW = "under_review", "Under review"
        IN_PROGRESS = "in_progress", "In progress"
        RESOLVED = "resolved", "Resolved"
        REJECTED = "rejected", "Rejected"

    resident = models.ForeignKey(Resident, on_delete=models.PROTECT, related_name="complaints")
    category = models.CharField(max_length=12, choices=Category.choices)
    title = models.CharField(max_length=160)
    details = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    response = models.TextField(blank=True)  # resolution notes, shown to the student
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


def complaint_photo_path(instance, filename):
    return f"complaints/{instance.complaint.organization_id}/{uuid.uuid4().hex}{Path(filename).suffix.lower()}"


class ComplaintPhoto(TenantModel):
    complaint = models.ForeignKey(Complaint, on_delete=models.CASCADE, related_name="photos")
    image = models.FileField(upload_to=complaint_photo_path)
    content_type = models.CharField(max_length=40)

    class Meta:
        ordering = ["id"]


class Notice(TenantModel):
    class Category(models.TextChoices):
        GENERAL = "general", "General notice"
        IMPORTANT = "important", "Important notice"
        URGENT = "urgent", "Urgent notice"
        MAINTENANCE = "maintenance", "Maintenance notice"
        UTILITY = "utility", "Electricity/water interruption"
        RULES = "rules", "Hostel rules"
        FEE = "fee", "Fee payment reminder"
        EMERGENCY = "emergency", "Emergency notice"

    class Priority(models.TextChoices):
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    class Audience(models.TextChoices):
        ALL = "all", "All students"
        STUDENTS = "students", "Specific students"
        ROOMS = "rooms", "Specific rooms"

    title = models.CharField(max_length=160)
    body = models.TextField()
    category = models.CharField(max_length=12, choices=Category.choices, default=Category.GENERAL)
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    pinned = models.BooleanField(default=False)
    publish_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    audience = models.CharField(max_length=8, choices=Audience.choices, default=Audience.ALL)
    residents = models.ManyToManyField(Resident, blank=True, related_name="+")
    rooms = models.ManyToManyField("structure.Room", blank=True, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-pinned", "-publish_at", "-id"]


class NoticeRead(models.Model):
    notice = models.ForeignKey(Notice, on_delete=models.CASCADE, related_name="reads")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    read_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["notice", "user"], name="one_read_per_notice")]


class CalendarEvent(TenantModel):
    """Holidays, closures and events, entered by hostel staff. No dates are built into the code."""

    class Kind(models.TextChoices):
        PUBLIC = "public_holiday", "Public holiday"
        FESTIVAL = "festival", "Festival"
        HOSTEL = "hostel_holiday", "Hostel holiday"
        CLOSURE = "closure", "Hostel closure"
        EVENT = "event", "Hostel event"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    title = models.CharField(max_length=160)
    description = models.CharField(max_length=600, blank=True)
    start_date = models.DateField()  # for a closure: the day the hostel closes
    end_date = models.DateField(null=True, blank=True)
    reopening_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["start_date", "id"]


class Notification(TenantModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    kind = models.CharField(max_length=12)
    title = models.CharField(max_length=200)
    body = models.CharField(max_length=300, blank=True)
    link = models.CharField(max_length=120)
    key = models.CharField(max_length=80, blank=True)  # stops the same event being announced twice
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["user", "key"], condition=~models.Q(key=""), name="one_notification_per_event")]


class VisitorPass(TenantModel):
    """A one-visit, one-day gate pass. The QR code carries only the random token."""

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    resident = models.ForeignKey(Resident, on_delete=models.CASCADE, related_name="visitor_passes")
    visitor_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True)
    purpose = models.CharField(max_length=160, blank=True)
    visit_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    visitor = models.OneToOneField(Visitor, null=True, blank=True, on_delete=models.SET_NULL, related_name="gate_pass")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-visit_date", "-id"]
