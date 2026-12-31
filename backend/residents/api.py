from datetime import timedelta

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.db.models import Prefetch, Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import normalize_phone
from accounts.tenancy import HasRole, TenantSerializer, TenantReadViewSet, TenantViewSet, scoped_or_none
from structure.models import Bed, Building, Room
from platformadmin.entitlements import limit
from finance.models import FonepayAccount, LedgerEntry, Payment
from operations import notify
from .models import OPEN, Admission, Booking, Enquiry, GuardianLink, Resident, booking_payment, open_admissions

STAFF = {"manager", "warden"}


def clean_phone(raw):
    try:
        return normalize_phone(raw)
    except serializers.ValidationError as exc:
        raise serializers.ValidationError({"phone": exc.detail})


def make_user(request, role, full_name, phone, password):
    if User.objects.filter(phone=phone).exists():
        raise serializers.ValidationError({"phone": "An account with this phone number already exists."})
    try:
        validate_password(password, User(full_name=full_name, phone=phone))
    except DjangoValidationError as exc:
        raise serializers.ValidationError({"password": list(exc.messages)})
    return User.objects.create_user(phone=phone, password=password, full_name=full_name, role=role, organization=request.user.organization)
READERS = {"manager", "warden", "accountant"}


class EnquirySerializer(TenantSerializer):
    class Meta:
        model = Enquiry
        fields = ("id", "name", "phone", "notes", "status", "follow_up_date", "created_at")
        read_only_fields = ("created_at",)


class ResidentSerializer(TenantSerializer):
    admission = serializers.SerializerMethodField()

    class Meta:
        model = Resident
        fields = ("id", "full_name", "phone", "email", "guardian_name", "guardian_phone", "admission", "has_access", "guardians", "booking")

    def get_admission(self, resident):
        open_ = getattr(resident, "open_admissions", None)
        if not open_:
            return None
        a = open_[0]
        return {"id": a.id, "status": a.status, "bed": a.bed.full_label(), "monthly_rent": str(a.monthly_rent)}

    booking = serializers.SerializerMethodField()

    def get_booking(self, resident):
        """The approved request behind this student, so the list can show whether they have paid."""
        if getattr(resident, "open_admissions", None):
            return None
        b = resident.bookings.filter(status=Booking.Status.APPROVED).order_by("-decided_at").first()
        if not b:
            return None
        bed = b.preferred_bed
        wanted = {"id": bed.id, "label": bed.full_label()} if bed else None
        return {"id": b.id, "offered_amount": b.offered_amount, "payment": booking_payment(resident.id), "preferred_bed": wanted}

    has_access = serializers.SerializerMethodField()
    guardians = serializers.SerializerMethodField()

    def get_has_access(self, resident):
        return bool(resident.user_id and resident.user.is_active)

    def get_guardians(self, resident):
        return [{"name": g.user.full_name, "phone": g.user.phone} for g in resident.guardian_links.all()]


class AdmissionSerializer(TenantSerializer):
    resident_name = serializers.CharField(source="resident.full_name", read_only=True)
    bed_label = serializers.CharField(source="bed.full_label", read_only=True)

    class Meta:
        model = Admission
        fields = ("id", "resident", "resident_name", "bed", "bed_label", "status", "start_date", "end_date", "expected_end_date", "monthly_rent", "deposit")
        read_only_fields = ("status", "end_date")
        extra_kwargs = {"monthly_rent": {"required": False}, "deposit": {"required": False}}

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance is None:
            bed, resident = attrs["bed"], attrs["resident"]
            if Admission.objects.filter(bed=bed, status__in=OPEN).exists():
                raise serializers.ValidationError({"bed": "This bed is already taken."})
            if Admission.objects.filter(resident=resident, status__in=OPEN).exists():
                raise serializers.ValidationError({"resident": "This resident already has a bed."})
            org_id = self.context["request"].user.organization_id
            most = limit(org_id, "residents")
            if most is not None and Admission.objects.filter(organization_id=org_id, status__in=OPEN).count() >= most:
                raise serializers.ValidationError({"resident": f"Your plan allows {most} residents. Upgrade under Subscription to admit more."})
            payment = booking_payment(resident.id)
            if payment and payment["left"] is None:
                raise serializers.ValidationError({"resident": "Set the first month’s fee and collect it before admission."})
            if payment and payment["left"]:
                raise serializers.ValidationError({"resident": f"Waiting for payment: Rs {payment['left']:,.0f} is still due before admission."})
            agreed = Booking.objects.filter(resident=resident, status=Booking.Status.APPROVED, offered_amount__isnull=False).order_by("-decided_at").first()
            attrs.setdefault("monthly_rent", agreed.offered_amount if agreed else bed.room.monthly_rent)
        return attrs

    def update(self, instance, data):
        data.pop("bed", None)  # moving beds goes through the transfer action
        data.pop("resident", None)
        return super().update(instance, data)


class EnquiryViewSet(TenantViewSet):
    queryset = Enquiry.objects.all()
    serializer_class = EnquirySerializer
    roles = STAFF
    read_roles = STAFF

    @action(detail=True, methods=["post"])
    def convert(self, request, pk=None):
        enquiry = self.get_object()
        resident = Resident.objects.create(organization=enquiry.organization, full_name=enquiry.name, phone=enquiry.phone)
        enquiry.status = Enquiry.Status.CONVERTED
        enquiry.save(update_fields=["status"])
        return Response(ResidentSerializer(resident, context={"request": request}).data, status=201)


class BookingSerializer(TenantSerializer):
    name = serializers.CharField(source="student.full_name", read_only=True)
    phone = serializers.CharField(source="student.phone", read_only=True)
    features = serializers.SerializerMethodField()

    class Meta:
        model = Booking
        fields = ("id", "name", "phone", "features", "room_size", "offered_amount", "move_in", "message", "status", "created_at", "decided_at", "amount_due")

    def get_features(self, booking):
        from verification.models import FACILITIES

        names = dict(FACILITIES)
        return [names.get(f, f) for f in booking.features]


def takes_online(org_id):
    return FonepayAccount.objects.filter(organization_id=org_id, enabled=True).exists()


def payment_amount(raw, fallback):
    value = raw if raw not in (None, "") else fallback
    try:
        return serializers.IntegerField(min_value=10, max_value=10_000_000).run_validation(value)
    except serializers.ValidationError:
        raise serializers.ValidationError({"amount": "Enter the amount the student must pay, Rs 10 or more."})


def ask_to_pay(booking):
    notify.notify_users(booking.organization_id, [booking.student], "payment",
                        f"Booking approved: pay the first month’s fee, NPR {booking.amount_due:,}",
                        body="You are admitted after the payment.", link="/app", key=f"booking:{booking.id}", refresh=True)


class BookingViewSet(TenantReadViewSet):
    """Room requests from students. Only the owner, manager or warden can decide them."""

    queryset = Booking.objects.select_related("student")
    serializer_class = BookingSerializer
    roles = {"manager", "warden"}
    read_roles = {"manager", "warden"}

    def decide(self, status):
        with transaction.atomic():
            booking = get_object_or_404(self.get_queryset().select_for_update(of=("self",)), pk=self.kwargs["pk"])
            if booking.status != Booking.Status.PENDING:
                raise serializers.ValidationError({"detail": "This request was already decided."})
            booking.status, booking.decided_at = status, timezone.now()
            if status == Booking.Status.APPROVED:
                student = booking.student
                booking.resident = (Resident.objects.filter(organization_id=booking.organization_id, phone=student.phone).first()
                                    or Resident.objects.create(organization_id=booking.organization_id, full_name=student.full_name,
                                                               phone=student.phone, email=student.email or ""))
                listing = getattr(booking.organization, "listing", None)
                booking.amount_due = payment_amount(self.request.data.get("amount"), booking.offered_amount or getattr(listing, "monthly_fee", None))
            booking.save()
            if status == Booking.Status.APPROVED and booking.amount_due:
                ask_to_pay(booking)
        return Response(self.get_serializer(booking).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        return self.decide(Booking.Status.APPROVED)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        return self.decide(Booking.Status.REJECTED)

    @action(detail=False)
    def payment_setup(self, request):
        return Response({"online": takes_online(request.user.organization_id)})

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def fee_received(self, request, pk=None):
        """The hostel took the first month's fee by hand. Open on every plan, so admission never depends on Billing."""
        booking = get_object_or_404(self.get_queryset().select_for_update(of=("self",)), pk=pk)
        due = booking.status == Booking.Status.APPROVED and booking_payment(booking.resident_id)
        if not due or due["booking"] != booking.id or not due["left"]:
            raise serializers.ValidationError({"detail": "There is no fee waiting to be collected for this student."})
        payment = Payment.objects.create(organization_id=booking.organization_id, resident_id=booking.resident_id,
                                         amount=due["left"], method=Payment.Method.CASH, reference="Booking fee")
        LedgerEntry.objects.create(organization_id=booking.organization_id, resident_id=booking.resident_id,
                                   kind=LedgerEntry.Kind.PAYMENT, amount=-payment.amount, description="First month's fee, received by the hostel",
                                   payment=payment)
        return Response(self.get_serializer(booking).data)

    @action(detail=True, methods=["post"])
    def request_payment(self, request, pk=None):
        """For a student approved earlier (or whose amount needs changing) who has no bed yet."""
        booking = self.get_object()
        if booking.status != Booking.Status.APPROVED or Admission.objects.filter(resident_id=booking.resident_id, status__in=OPEN).exists():
            return Response({"detail": "Only an approved student without a bed can be asked to pay."}, status=400)
        booking.amount_due = payment_amount(request.data.get("amount"), booking.offered_amount)
        booking.save(update_fields=["amount_due"])
        ask_to_pay(booking)
        return Response(self.get_serializer(booking).data)

    @action(detail=True, methods=["post"])
    def remove(self, request, pk=None):
        """Withdraws an approval, which also closes the student's access to this hostel's pages."""
        booking = self.get_object()
        if booking.status != Booking.Status.APPROVED:
            return Response({"detail": "Only an approved student can be removed."}, status=400)
        if Admission.objects.filter(resident_id=booking.resident_id, status__in=OPEN).exists():
            return Response({"detail": "This student has a bed. End their stay under Residents first."}, status=400)
        payment = booking_payment(booking.resident_id)
        if payment and payment["paid"]:
            return Response({"detail": f"This student has paid Rs {payment['paid']:,.0f}. Refund it and reverse the payment in Billing first."}, status=400)
        booking.status, booking.decided_at = Booking.Status.REJECTED, timezone.now()
        booking.save(update_fields=["status", "decided_at"])
        return Response(self.get_serializer(booking).data)


class ResidentViewSet(TenantViewSet):
    queryset = Resident.objects.select_related("user").prefetch_related(open_admissions(), "guardian_links__user")
    serializer_class = ResidentSerializer
    roles = STAFF
    read_roles = READERS
    privileged_actions = ("grant_access", "revoke_access", "add_guardian")

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if p.get("q"):
            qs = qs.filter(Q(full_name__icontains=p["q"]) | Q(phone__icontains=p["q"]))
        if p.get("active"):
            qs = qs.filter(admissions__status="active").distinct()
        return qs

    @action(detail=True, methods=["post"])
    def grant_access(self, request, pk=None):
        r = self.get_object()
        password = request.data.get("password", "")
        with transaction.atomic():
            if r.user_id and r.user.is_active:
                return Response({"detail": "This resident already has app access."}, status=400)
            if r.user_id:  # access was revoked earlier: switch it back on with a new password
                try:
                    validate_password(password, r.user)
                except DjangoValidationError as exc:
                    raise serializers.ValidationError({"password": list(exc.messages)})
                r.user.set_password(password)
                r.user.is_active = True
                r.user.save()
            else:
                r.user = make_user(request, "resident", r.full_name, clean_phone(r.phone), password)
                r.save(update_fields=["user"])
        return Response(self.get_serializer(r).data)

    @action(detail=True, methods=["post"])
    def revoke_access(self, request, pk=None):
        r = self.get_object()
        if not r.user_id:
            return Response({"detail": "This resident has no app access."}, status=400)
        r.user.is_active = False
        r.user.save(update_fields=["is_active"])
        return Response(self.get_serializer(r).data)

    @action(detail=True, methods=["post"])
    def add_guardian(self, request, pk=None):
        r, d = self.get_object(), request.data
        phone = clean_phone(d.get("phone", ""))
        existing = User.objects.filter(phone=phone).first()
        with transaction.atomic():
            if existing:
                if existing.role != User.Role.GUARDIAN or existing.organization_id != r.organization_id:
                    raise serializers.ValidationError({"phone": "This number already belongs to another account."})
                user = existing
            else:
                if not d.get("password"):
                    raise serializers.ValidationError({"password": "Set a temporary password for a new guardian."})
                user = make_user(request, "guardian", str(d.get("full_name", "")).strip() or "Guardian", phone, d["password"])
            GuardianLink.objects.get_or_create(organization=r.organization, user=user, resident=r, defaults={"relation": str(d.get("relation", ""))[:40]})
        return Response(self.get_serializer(r).data)


class AdmissionViewSet(TenantViewSet):
    queryset = Admission.objects.select_related("resident", "bed__room__building")
    serializer_class = AdmissionSerializer
    roles = STAFF
    read_roles = READERS

    def get_queryset(self):
        qs = super().get_queryset()
        status = self.request.query_params.get("status")
        return qs.filter(status=status) if status else qs

    @action(detail=True, methods=["post"])
    def activate(self, request, pk=None):
        a = self.get_object()
        if a.status != Admission.Status.RESERVED:
            return Response({"detail": "Only a reservation can be moved in."}, status=400)
        a.status, a.start_date = Admission.Status.ACTIVE, timezone.localdate()
        a.save()
        return Response(self.get_serializer(a).data)

    @action(detail=True, methods=["post"])
    def end(self, request, pk=None):
        a = self.get_object()
        if a.status == Admission.Status.ENDED:
            return Response({"detail": "This stay has already ended."}, status=400)
        a.status, a.end_date = Admission.Status.ENDED, timezone.localdate()
        a.save()
        return Response(self.get_serializer(a).data)

    @action(detail=True, methods=["post"])
    def transfer(self, request, pk=None):
        a = self.get_object()
        bed = scoped_or_none(Bed, request, request.data.get("bed"))
        if a.status == Admission.Status.ENDED:
            return Response({"detail": "This stay has ended."}, status=400)
        if bed is None:
            return Response({"bed": "Choose a bed."}, status=400)
        if Admission.objects.filter(bed=bed, status__in=OPEN).exists():
            return Response({"bed": "This bed is already taken."}, status=400)
        a.bed = bed
        a.save()
        return Response(self.get_serializer(a).data)


class OccupancyView(APIView):
    """The live bed board: every building, room and bed with its current state."""

    permission_classes = [HasRole]
    roles = ()
    read_roles = None

    def get(self, request):
        org = request.user.organization_id
        open_ = {a.bed_id: a for a in Admission.objects.filter(organization_id=org, status__in=OPEN).select_related("resident")}
        rooms = Room.objects.order_by("floor", "number").prefetch_related("beds")
        buildings = Building.objects.filter(organization_id=org).prefetch_related(Prefetch("rooms", queryset=rooms))
        counts = {"occupied": 0, "reserved": 0, "vacant": 0}
        data = []
        for b in buildings:
            room_rows = []
            for r in b.rooms.all():
                beds = []
                for bed in r.beds.all():
                    a = open_.get(bed.id)
                    state = "vacant" if not a else ("occupied" if a.status == "active" else "reserved")
                    counts[state] += 1
                    beds.append({"id": bed.id, "label": bed.label, "state": state, "resident": a.resident.full_name if a else None})
                room_rows.append({"id": r.id, "number": r.number, "floor": r.floor, "monthly_rent": str(r.monthly_rent), "beds": beds})
            data.append({"id": b.id, "name": b.name, "rooms": room_rows})
        return Response({"counts": {**counts, "total": sum(counts.values())}, "buildings": data})


class ForecastView(APIView):
    """Rule-based occupancy outlook for 30, 60 and 90 days. These are estimates, not certainties."""

    permission_classes = [HasRole]
    roles = ()
    read_roles = {"manager", "accountant"}

    def get(self, request):
        org, today = request.user.organization_id, timezone.localdate()
        try:
            threshold = max(0, min(100, int(request.query_params.get("threshold", 20))))
        except ValueError:
            threshold = 20
        total = Bed.objects.filter(organization_id=org).count()
        open_ = Admission.objects.filter(organization_id=org, status__in=OPEN)
        active = open_.filter(status="active")
        occupied = active.count()
        pipeline = Enquiry.objects.filter(organization_id=org, status__in=["visited", "applied"]).count()
        rows = []
        for days in (30, 60, 90):
            end = today + timedelta(days=days)
            leaving = active.filter(expected_end_date__isnull=False, expected_end_date__lte=end).count()
            arriving = open_.filter(status="reserved", start_date__lte=end).count()
            expected = min(total, max(0, occupied - leaving + arriving))
            vacancy = round((total - expected) * 100 / total, 1) if total else None
            rows.append({"days": days, "departures": leaving, "arrivals": arriving, "expected": expected,
                         "high": min(total, expected + pipeline), "vacant": total - expected, "vacancy_pct": vacancy,
                         "alert": vacancy is not None and vacancy > threshold})
        return Response({"total_beds": total, "occupied": occupied, "pipeline": pipeline, "threshold": threshold,
                         "unknown_departures": active.filter(expected_end_date__isnull=True).count(), "horizons": rows})
