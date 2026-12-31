from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers

from .models import Organization, User
from .phone import normalize_phone_or_none


def normalize_phone(raw: str) -> str:
    phone = normalize_phone_or_none(raw)
    if not phone:
        raise serializers.ValidationError("Enter a valid Nepal mobile number, like 98XXXXXXXX.")
    return phone


class OrganizationSerializer(serializers.ModelSerializer):
    verification_status = serializers.SerializerMethodField()
    has_logo = serializers.SerializerMethodField()
    features = serializers.SerializerMethodField()

    class Meta:
        model = Organization
        fields = ("id", "name", "city", "verification_status", "has_logo", "features")

    def get_features(self, org):
        from platformadmin.entitlements import open_features  # imported here: platformadmin depends on accounts

        return open_features(org.id)

    def get_verification_status(self, org):
        app = getattr(org, "application", None)
        return app.status if app else "approved"  # hostels registered before verification existed stay approved

    def get_has_logo(self, org):
        profile = getattr(org, "hostel_profile", None)
        return bool(profile and profile.logo)


class UserSerializer(serializers.ModelSerializer):
    organization = OrganizationSerializer(read_only=True)

    class Meta:
        model = User
        fields = ("id", "full_name", "phone", "email", "role", "organization")


class LoginSerializer(serializers.Serializer):
    identifier = serializers.CharField()
    password = serializers.CharField(trim_whitespace=False)
    remember = serializers.BooleanField(required=False, default=False)
    portal = serializers.ChoiceField(choices=["student", "hostel", "staff"], required=False)  # which login page was used


class StudentRegisterSerializer(serializers.Serializer):
    """A student looking for a hostel. No hostel or organisation is attached to the account."""

    full_name = serializers.CharField(max_length=120)
    phone = serializers.CharField()
    email = serializers.EmailField(required=False, allow_blank=True)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    confirm_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_phone(self, value):
        phone = normalize_phone(value)
        if User.objects.filter(phone=phone).exists():
            raise serializers.ValidationError("An account with this phone number already exists.")
        return phone

    def validate_email(self, value):
        value = value.strip().lower()
        if value and User.objects.filter(email=value).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return value or None

    def validate(self, attrs):
        if attrs["password"] != attrs["confirm_password"]:
            raise serializers.ValidationError({"confirm_password": "Passwords don’t match."})
        candidate = User(full_name=attrs["full_name"], phone=attrs["phone"], email=attrs.get("email"))
        try:
            validate_password(attrs["password"], candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)})
        return attrs

    def create(self, data):
        return User.objects.create_user(phone=data["phone"], password=data["password"], full_name=data["full_name"],
                                        email=data.get("email"), role=User.Role.SEEKER)


class RegisterSerializer(serializers.Serializer):
    """Owner signup, step 1 of hostel registration. The hostel stays a draft until a platform admin approves it."""

    full_name = serializers.CharField(max_length=120)
    phone = serializers.CharField()
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    confirm_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_phone(self, value):
        phone = normalize_phone(value)
        if User.objects.filter(phone=phone).exists():
            raise serializers.ValidationError("An account with this phone number already exists.")
        return phone

    def validate_email(self, value):
        value = value.strip().lower()
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return value

    def validate(self, attrs):
        if attrs["password"] != attrs["confirm_password"]:
            raise serializers.ValidationError({"confirm_password": "Passwords don’t match."})
        candidate = User(full_name=attrs["full_name"], phone=attrs["phone"], email=attrs["email"])
        try:
            validate_password(attrs["password"], candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)})
        return attrs

    @transaction.atomic
    def create(self, data):
        from operations import notify  # imported here: operations depends on accounts
        from verification.models import Application, VerificationHistory

        org = Organization.objects.create(name="", city="")
        user = User.objects.create_user(phone=data["phone"], password=data["password"], full_name=data["full_name"],
                                        email=data["email"], role=User.Role.OWNER, organization=org)
        Application.objects.create(organization=org, owner=user)
        VerificationHistory.objects.create(organization=org, actor=user, action="account_created")
        notify.notify_admins(org.pk, "signup", f"New hostel owner signed up: {user.full_name}", body=user.phone, link="/app/hostels")
        return user

class AdminOrganizationSerializer(serializers.ModelSerializer):
    """What a platform admin sees about a registered hostel: no resident or financial data."""

    owner = serializers.SerializerMethodField()
    members = serializers.IntegerField(source="member_count", read_only=True)

    class Meta:
        model = Organization
        fields = ("id", "name", "city", "created_at", "owner", "members")

    def get_owner(self, org):
        owner = org.owners[0] if org.owners else None
        if not owner:
            return None
        return {"full_name": owner.full_name, "phone": owner.phone, "email": owner.email}
