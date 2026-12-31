from django.conf import settings
from django.db import models
from django.utils import timezone

from accounts.models import Organization
from .plans import PLAN_CHOICES


class AuditEvent(models.Model):
    """Platform-level admin actions. Verification decisions are kept in verification.VerificationHistory."""

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=60)
    target = models.CharField(max_length=160, blank=True)
    detail = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]


class Subscription(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        TRIAL = "trial", "Trial"
        PAST_DUE = "past_due", "Past due"
        CANCELLED = "cancelled", "Cancelled"

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="subscription")
    plan = models.CharField(max_length=12, choices=PLAN_CHOICES, default="starter")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    note = models.CharField(max_length=200, blank=True)
    period_end = models.DateField(null=True, blank=True)  # last day covered; empty means no end date (set by an admin)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(default=timezone.now)


class SubscriptionPayment(models.Model):
    """One attempt by a hostel owner to pay HamroHostel. The plan starts only after Fonepay confirms it."""

    class Status(models.TextChoices):
        STARTED = "started", "Not confirmed yet"
        PENDING = "pending", "Pending at Fonepay"
        COMPLETE = "complete", "Paid"
        FAILED = "failed", "Not paid"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="subscription_payments")
    plan = models.CharField(max_length=12, choices=PLAN_CHOICES)
    months = models.PositiveSmallIntegerField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reference = models.CharField(max_length=40, unique=True)
    merchant_code = models.CharField(max_length=60, blank=True)
    live = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.STARTED)
    gateway_ref = models.CharField(max_length=60, blank=True)
    callback = models.JSONField(default=dict, blank=True)
    period_end = models.DateField(null=True, blank=True)  # where this payment took the subscription to
    created_at = models.DateTimeField(default=timezone.now)
    method = models.CharField(max_length=8, choices=[("fonepay", "Fonepay"), ("cash", "Cash"), ("bank", "Bank transfer")], default="fonepay")
    paid_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class PlatformFonepay(models.Model):
    """HamroHostel's own Fonepay merchant account, which hostel owners pay into. There is only ever one row."""

    merchant_code = models.CharField(max_length=60)
    secret = models.TextField()  # encrypted; never sent back to the browser
    live = models.BooleanField(default=False)
    enabled = models.BooleanField(default=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(default=timezone.now)


class SupportTicket(models.Model):
    class Category(models.TextChoices):
        VERIFICATION = "verification", "Verification"
        BILLING = "billing", "Plan and billing"
        TECHNICAL = "technical", "Technical problem"
        ACCOUNT = "account", "Account"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        IN_PROGRESS = "in_progress", "In progress"
        RESOLVED = "resolved", "Resolved"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="support_tickets")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    subject = models.CharField(max_length=160)
    category = models.CharField(max_length=12, choices=Category.choices, default=Category.OTHER)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-updated_at", "-id"]


class SupportMessage(models.Model):
    ticket = models.ForeignKey(SupportTicket, on_delete=models.CASCADE, related_name="messages")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    from_admin = models.BooleanField(default=False)
    body = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
