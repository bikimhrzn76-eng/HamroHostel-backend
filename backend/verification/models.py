import uuid
from pathlib import Path

from django.conf import settings
from django.db import models
from django.utils import timezone

from accounts.models import Organization

PROVINCES = [("koshi", "Koshi"), ("madhesh", "Madhesh"), ("bagmati", "Bagmati"), ("gandaki", "Gandaki"),
             ("lumbini", "Lumbini"), ("karnali", "Karnali"), ("sudurpashchim", "Sudurpashchim")]


def _stored(instance, folder, filename):
    # Random file names, so a stored file can never be guessed from an owner's details.
    return f"verification/{instance.organization_id}/{folder}/{uuid.uuid4().hex}{Path(filename).suffix.lower()}"


def document_path(instance, filename):
    return _stored(instance, "documents", filename)


def photo_path(instance, filename):
    return _stored(instance, "photos", filename)


def logo_path(instance, filename):
    return _stored(instance, "logo", filename)


class Application(models.Model):
    """One hostel registration. Until it is approved, the hostel cannot use the management features."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PENDING = "pending", "Pending verification"
        UNDER_REVIEW = "under_review", "Under review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        ACTION_REQUIRED = "action_required", "Action required"

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="application")
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="application")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    reference_id = models.CharField(max_length=20, unique=True, null=True, blank=True)
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    @property
    def editable(self):
        return self.status in (self.Status.DRAFT, self.Status.ACTION_REQUIRED)


class HostelProfile(models.Model):
    class Type(models.TextChoices):
        BOYS = "boys", "Boys hostel"
        GIRLS = "girls", "Girls hostel"
        COED = "coed", "Co-ed hostel"

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="hostel_profile")
    hostel_type = models.CharField(max_length=6, choices=Type.choices, blank=True)
    province = models.CharField(max_length=14, choices=PROVINCES, blank=True)
    district = models.CharField(max_length=80, blank=True)
    municipality = models.CharField(max_length=120, blank=True)
    ward = models.PositiveSmallIntegerField(null=True, blank=True)
    address = models.CharField(max_length=250, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    maps_url = models.URLField(max_length=500, blank=True)
    contact_phone = models.CharField(max_length=20, blank=True)
    capacity = models.PositiveIntegerField(null=True, blank=True)
    logo = models.FileField(upload_to=logo_path, blank=True)


class OwnerProfile(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        CO_OWNER = "co_owner", "Co-owner"
        MANAGER = "manager", "Manager"
        REPRESENTATIVE = "representative", "Authorized representative"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="owner_profile")
    role = models.CharField(max_length=16, choices=Role.choices, blank=True)
    business_registered = models.BooleanField(null=True, blank=True)
    registration_number = models.CharField(max_length=60, blank=True)
    issuing_authority = models.CharField(max_length=120, blank=True)
    registration_date = models.DateField(null=True, blank=True)
    has_pan = models.BooleanField(null=True, blank=True)
    pan_number = models.CharField(max_length=9, blank=True)
    business_phone = models.CharField(max_length=20, blank=True)
    business_email = models.EmailField(blank=True)


class Document(models.Model):
    class Kind(models.TextChoices):
        CITIZENSHIP_FRONT = "citizenship_front", "Citizenship certificate (front)"
        CITIZENSHIP_BACK = "citizenship_back", "Citizenship certificate (back)"
        BUSINESS_REGISTRATION = "business_registration", "Business registration certificate"
        PAN = "pan_certificate", "PAN certificate"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        RESUBMISSION = "resubmission", "Resubmission required"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="documents")
    kind = models.CharField(max_length=24, choices=Kind.choices)
    file = models.FileField(upload_to=document_path)
    original_name = models.CharField(max_length=200)
    size = models.PositiveIntegerField(default=0)
    content_type = models.CharField(max_length=40)
    status = models.CharField(max_length=14, choices=Status.choices, default=Status.PENDING)
    comment = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "kind"], name="one_document_per_kind")]


class HostelPhoto(models.Model):
    class Category(models.TextChoices):
        EXTERIOR = "exterior", "Exterior"
        ROOM = "room", "Rooms"
        BATHROOM = "bathroom", "Bathrooms"
        KITCHEN = "kitchen", "Kitchen"
        DINING = "dining", "Dining area"
        COMMON = "common", "Common areas"
        PARKING = "parking", "Parking"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="photos")
    category = models.CharField(max_length=10, choices=Category.choices)
    image = models.FileField(upload_to=photo_path)
    original_name = models.CharField(max_length=200)
    size = models.PositiveIntegerField(default=0)
    content_type = models.CharField(max_length=40)
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class ContactVerification(models.Model):
    """One-time code state per contact. Only a keyed hash of the code is stored, never the code."""

    class Channel(models.TextChoices):
        PHONE = "phone", "Mobile number"
        EMAIL = "email", "Email"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="contact_verifications")
    channel = models.CharField(max_length=5, choices=Channel.choices)
    target = models.CharField(max_length=254)
    code_hash = models.CharField(max_length=64, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "channel"], name="one_verification_per_channel")]


class VerificationHistory(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="verification_history")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=40)
    detail = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]


FACILITIES = [("bike_parking", "Bike and scooter parking"), ("covered_parking", "Covered parking"), ("wifi", "Wi-Fi"),
              ("hot_water", "Hot water"), ("drinking_water", "Filtered drinking water"), ("power_backup", "Power backup"),
              ("cctv", "CCTV"), ("warden", "Warden on site"), ("study_room", "Study room"), ("study_table", "Study table"),
              ("laundry", "Laundry"), ("meals", "Meals"), ("cleaning", "Regular cleaning"), ("heater_fan", "Heater or fan")]


class ListingDetails(models.Model):
    """What a student checks before choosing. Entered by the owner; blank means not provided."""

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="listing")
    monthly_fee = models.PositiveIntegerField(null=True, blank=True)  # starting price, NPR
    admission_fee = models.PositiveIntegerField(null=True, blank=True)
    deposit = models.PositiveIntegerField(null=True, blank=True)
    fee_includes = models.CharField(max_length=250, blank=True)
    nearby = models.CharField(max_length=400, blank=True)  # colleges and bus stops with walking time
    seaters = models.JSONField(default=list, blank=True)  # used only when rooms and beds are not set up
    beds_available = models.PositiveIntegerField(null=True, blank=True)  # same
    has_vacancy = models.BooleanField(null=True, blank=True)  # yes/no from signup, used until there is a number
    facilities = models.JSONField(default=list, blank=True)
    food_type = models.CharField(max_length=6, blank=True, choices=[("veg", "Vegetarian"), ("nonveg", "Non-vegetarian"), ("both", "Veg and non-veg")])
    meals_per_day = models.PositiveSmallIntegerField(null=True, blank=True)
    menu = models.TextField(max_length=1500, blank=True)
    gate_time = models.CharField(max_length=60, blank=True)
    rules = models.TextField(max_length=1500, blank=True)  # visitors, leave, cooking, notice period
    parking_note = models.CharField(max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class Review(models.Model):
    """Written by residents with a stay on record, or students whose booking the owner approved."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="reviews")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField()
    comment = models.CharField(max_length=600, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["organization", "user"], name="one_review_per_resident")]
