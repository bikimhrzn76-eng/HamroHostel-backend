from django.conf import settings
from django.db import models
from django.db.models import Prefetch, Q
from django.utils import timezone

from accounts.tenancy import TenantModel
from structure.models import Bed

OPEN = ("reserved", "active")


class Enquiry(TenantModel):
    class Status(models.TextChoices):
        NEW = "new", "New"
        VISITED = "visited", "Visited"
        APPLIED = "applied", "Applied"
        CONVERTED = "converted", "Converted"
        LOST = "lost", "Lost"

    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.NEW)
    follow_up_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class Resident(TenantModel):
    full_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True)
    guardian_name = models.CharField(max_length=120, blank=True)
    guardian_phone = models.CharField(max_length=20, blank=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="resident_profile")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["full_name"]

    def __str__(self):
        return self.full_name


class Admission(TenantModel):
    class Status(models.TextChoices):
        RESERVED = "reserved", "Reserved"
        ACTIVE = "active", "Active"
        ENDED = "ended", "Ended"

    resident = models.ForeignKey(Resident, on_delete=models.PROTECT, related_name="admissions")
    bed = models.ForeignKey(Bed, on_delete=models.PROTECT, related_name="admissions")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RESERVED)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    expected_end_date = models.DateField(null=True, blank=True)
    monthly_rent = models.DecimalField(max_digits=10, decimal_places=2)
    deposit = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["bed"], condition=Q(status__in=OPEN), name="one_open_admission_per_bed"),
            models.UniqueConstraint(fields=["resident"], condition=Q(status__in=OPEN), name="one_open_admission_per_resident"),
        ]


def open_admissions():
    """Prefetch each resident's reserved or active admission into `open_admissions`."""
    return Prefetch(
        "admissions",
        queryset=Admission.objects.filter(status__in=OPEN).select_related("bed__room__building"),
        to_attr="open_admissions",
    )


class GuardianLink(TenantModel):
    """A guardian account may see only the residents it is explicitly linked to."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="guardian_links")
    resident = models.ForeignKey(Resident, on_delete=models.CASCADE, related_name="guardian_links")
    relation = models.CharField(max_length=40, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "resident"], name="one_link_per_guardian_resident")]


class Booking(TenantModel):
    """A student's room request. The hostel approves or rejects it."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bookings")
    features = models.JSONField(default=list, blank=True)
    room_size = models.PositiveSmallIntegerField(null=True, blank=True)
    offered_amount = models.PositiveIntegerField(null=True, blank=True)  # monthly NPR the student proposes
    move_in = models.DateField(null=True, blank=True)
    message = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    resident = models.ForeignKey(Resident, null=True, blank=True, on_delete=models.SET_NULL, related_name="bookings")
    amount_due = models.PositiveIntegerField(null=True, blank=True)  # first payment needed before a bed can be given
    preferred_bed = models.ForeignKey("structure.Bed", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")  # a wish, not a reservation
    created_at = models.DateTimeField(default=timezone.now)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["organization", "student"], condition=Q(status="pending"), name="one_pending_booking_per_student")]


def current_enrolment(student):
    """The booking a student lives at a hostel through: approved and admitted to a bed. Approval alone is not enrolment."""
    for booking in Booking.objects.filter(student=student, status=Booking.Status.APPROVED).select_related("organization").order_by("-decided_at"):
        stays = Admission.objects.filter(resident_id=booking.resident_id, created_at__gte=booking.created_at)
        if booking.resident_id and stays.filter(status__in=OPEN).exists():
            return booking
    return None


def waiting_booking(student):
    """An approved booking that has not been admitted yet: the student is paying, or has paid and waits for a bed."""
    for booking in Booking.objects.filter(student=student, status=Booking.Status.APPROVED).select_related("organization", "resident").order_by("-decided_at"):
        if booking.resident_id and not Admission.objects.filter(resident_id=booking.resident_id, created_at__gte=booking.created_at).exists():
            return booking
    return None


def booking_payment(resident_id):
    """What the latest approved booking still needs paying before admission, or None for anyone who did not come through a booking.

    Any payment recorded since the request was made counts: Fonepay, or one the hostel enters in Billing."""
    from django.db.models import Sum

    from finance.models import Payment

    b = Booking.objects.filter(resident_id=resident_id, status=Booking.Status.APPROVED).order_by("-decided_at").first()
    if not b or Admission.objects.filter(resident_id=resident_id, created_at__gte=b.created_at).exists():
        return None
    paid = Payment.objects.filter(resident_id=resident_id, reversed=False, created_at__gte=b.created_at).aggregate(t=Sum("amount"))["t"] or 0
    due = b.amount_due or b.offered_amount  # older approvals have only the offer
    # left is None when no fee has been set yet: the owner has to set one before admission.
    return {"booking": b.id, "due": due, "paid": paid, "left": max(due - paid, 0) if due else None}
