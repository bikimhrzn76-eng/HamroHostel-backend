"""Public hostel listing for the landing page. No login needed, so only safe fields leave the server.

Owner details, documents and registration numbers are never included.
"""
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Organization, User
from operations import notify
from platformadmin.entitlements import open_features
from residents.models import OPEN, Admission, Booking, booking_payment, current_enrolment, waiting_booking
from structure.models import Bed
from .models import FACILITIES, PROVINCES, Application, HostelPhoto, Review

PROVINCE_NAMES = dict(PROVINCES)
LISTING_FIELDS = ("monthly_fee", "admission_fee", "deposit", "fee_includes", "nearby", "food_type", "meals_per_day",
                  "menu", "gate_time", "rules", "parking_note", "has_vacancy")


def room_summary(org, listing):
    """Vacancy from the hostel's own rooms and beds when set up, otherwise what the owner typed."""
    taken = set(Admission.objects.filter(organization=org, status__in=OPEN).values_list("bed_id", flat=True))
    sizes = {}
    rows = Bed.objects.filter(organization=org).values_list("id", "room_id")
    rooms = {}
    for bed_id, room_id in rows:
        rooms.setdefault(room_id, []).append(bed_id)
    for beds in rooms.values():
        sizes[len(beds)] = sizes.get(len(beds), 0) + sum(b not in taken for b in beds)
    if sizes:
        return {"beds_available": sum(sizes.values()), "live": True,
                "seaters": [{"size": s, "free": free} for s, free in sorted(sizes.items())]}
    return {"beds_available": getattr(listing, "beds_available", None), "live": False,
            "seaters": [{"size": s, "free": None} for s in getattr(listing, "seaters", [])]}


def listed_hostels():
    """Hostels a platform admin has approved, with an active owner account."""
    owners = User.objects.filter(role=User.Role.OWNER, is_active=True).values("organization_id")
    return Organization.objects.filter(application__status=Application.Status.APPROVED, id__in=owners)


def card(org):
    hp = getattr(org, "hostel_profile", None)
    photos = sorted(org.photos.all(), key=lambda p: (p.category != "exterior", p.id))
    listing = getattr(org, "listing", None)
    ratings = [r.rating for r in org.reviews.all()]
    chosen = set(getattr(listing, "facilities", []))
    return {
        **{f: getattr(listing, f, None) for f in LISTING_FIELDS},
        **room_summary(org, listing),
        "facilities": [{"id": k, "label": v} for k, v in FACILITIES if k in chosen],
        "updated_at": getattr(listing, "updated_at", None),
        "rating": round(sum(ratings) / len(ratings), 1) if ratings else None, "review_count": len(ratings),
        "id": str(org.id), "name": org.name,
        "hostel_type": getattr(hp, "hostel_type", ""),
        "address": getattr(hp, "address", ""), "municipality": getattr(hp, "municipality", ""),
        "district": getattr(hp, "district", ""), "province": PROVINCE_NAMES.get(getattr(hp, "province", ""), ""),
        "latitude": getattr(hp, "latitude", None), "longitude": getattr(hp, "longitude", None),
        "contact_phone": getattr(hp, "contact_phone", ""), "capacity": getattr(hp, "capacity", None),
        "photos": [{"id": p.id, "category": p.get_category_display()} for p in photos],
    }


class PublicView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]


def cards(qs):
    return [card(o) for o in qs.select_related("hostel_profile", "listing").prefetch_related("photos", "reviews")]


class HostelList(PublicView):
    def get(self, request):
        params = request.query_params
        qs = listed_hostels().order_by("name")
        q = params.get("q", "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(hostel_profile__address__icontains=q)
                           | Q(hostel_profile__municipality__icontains=q) | Q(hostel_profile__district__icontains=q)
                           | Q(listing__nearby__icontains=q))
        kind = params.get("type")
        if kind in ("boys", "girls", "coed"):
            qs = qs.filter(hostel_profile__hostel_type=kind)
        results = cards(qs)
        # Filtered here rather than in SQL: facility lists are JSON and vacancy is computed.
        max_fee = params.get("max_fee", "")
        if max_fee.isdigit():
            results = [h for h in results if h["monthly_fee"] is not None and h["monthly_fee"] <= int(max_fee)]
        wanted = {f for f in params.get("facilities", "").split(",") if f}
        if wanted:
            results = [h for h in results if wanted <= {f["id"] for f in h["facilities"]}]
        if params.get("vacant") == "1":
            results = [h for h in results if (h["beds_available"] if h["beds_available"] is not None else h["has_vacancy"])]
        try:
            limit = min(max(int(params.get("limit", 9)), 1), 60)
        except ValueError:
            limit = 9
        if params.get("map") == "1":  # the map shows every match, not one page of them
            limit = len(results)
        return Response({"count": len(results), "results": results[:limit]})


class HostelDetail(PublicView):
    def get(self, request, org_id):
        org = get_object_or_404(listed_hostels(), pk=org_id)
        data = cards(listed_hostels().filter(pk=org.pk))[0]
        data["reviews"] = [{"name": (r.user.full_name.split() or ["Resident"])[0], "rating": r.rating, "comment": r.comment, "created_at": r.created_at}
                           for r in org.reviews.select_related("user")[:30]]
        return Response(data)


FACILITY_NAMES = dict(FACILITIES)


class BookingInput(serializers.Serializer):
    features = serializers.ListField(child=serializers.ChoiceField(choices=FACILITIES), required=False, default=list)
    room_size = serializers.IntegerField(min_value=1, max_value=12, required=False, allow_null=True, default=None)
    move_in = serializers.DateField(required=False, allow_null=True, default=None)
    offered_amount = serializers.IntegerField(min_value=1, max_value=1_000_000, required=False, allow_null=True, default=None)
    message = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")

    def validate_move_in(self, value):
        if value and value < timezone.localdate():
            raise serializers.ValidationError("Choose today or a later date.")
        return value


class BookRoom(APIView):
    """A signed-in student asks for a room. The owner approves or rejects it on the dashboard."""

    permission_classes = [IsAuthenticated]

    def post(self, request, org_id):
        if request.user.role != User.Role.SEEKER:
            return Response({"detail": "Log in with a student account to book a room."}, status=403)
        org = get_object_or_404(listed_hostels(), pk=org_id)
        enrolled = current_enrolment(request.user)
        if enrolled:
            return Response({"detail": f"You are already enrolled at {enrolled.organization.name}."}, status=409)
        waiting = waiting_booking(request.user)
        if waiting:
            return Response({"detail": f"{waiting.organization.name} has approved your request. Complete that booking, or ask them to cancel it."}, status=409)
        s = BookingInput(data=request.data)
        s.is_valid(raise_exception=True)
        offered = set(getattr(getattr(org, "listing", None), "facilities", []))
        if not set(s.validated_data["features"]) <= offered:
            raise serializers.ValidationError({"features": "This hostel doesn’t offer one of the selected features."})
        try:
            with transaction.atomic():
                booking = Booking.objects.create(organization=org, student=request.user, **s.validated_data)
        except IntegrityError:
            return Response({"detail": "You already have a request waiting with this hostel."}, status=409)
        offer = f"Offers NPR {booking.offered_amount:,.0f}." if booking.offered_amount else ""
        # Owners answer requests on the overview, which staff find at its own address.
        for roles, link in ((("owner",), "/app"), (("manager", "warden"), "/app/overview")):
            notify.notify_staff(org.id, "booking", f"New booking request from {request.user.full_name}", roles=roles,
                                body=offer, link=link, key=f"booking:{booking.id}")
        return Response({"created": True}, status=201)


class MyBookings(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        rows = Booking.objects.filter(student=request.user).select_related("organization")
        enrolled = current_enrolment(request.user)
        waiting = waiting_booking(request.user)
        return Response([{"id": b.id, "awaiting": bool(waiting and waiting.id == b.id), "enrolled": bool(enrolled and enrolled.id == b.id), "offered_amount": b.offered_amount, "hostel_id": str(b.organization_id), "hostel": b.organization.name, "status": b.status,
                          "hostel_features": open_features(b.organization_id),
                          "payment_left": (booking_payment(b.resident_id) or {}).get("left") if b.status == "approved" else None,
                          "features": [FACILITY_NAMES.get(f, f) for f in b.features], "created_at": b.created_at} for b in rows])


class ReviewInput(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    comment = serializers.CharField(max_length=600, required=False, allow_blank=True, default="")


class StudentReview(APIView):
    """A student's one rating of a hostel, open once that hostel's owner has approved their booking."""

    permission_classes = [IsAuthenticated]

    def booking(self, request, org_id):
        row = Booking.objects.filter(student=request.user, organization_id=org_id, status=Booking.Status.APPROVED).first()
        if request.user.role != User.Role.SEEKER or not row or not Admission.objects.filter(resident_id=row.resident_id).exists():
            raise PermissionDenied("You can review a hostel after it admits you.")
        return row

    def get(self, request, org_id):
        self.booking(request, org_id)
        r = Review.objects.filter(organization_id=org_id, user=request.user).first()
        return Response({"rating": r.rating if r else None, "comment": r.comment if r else ""})

    def post(self, request, org_id):
        self.booking(request, org_id)
        s = ReviewInput(data=request.data)
        s.is_valid(raise_exception=True)
        Review.objects.update_or_create(organization_id=org_id, user=request.user, defaults=s.validated_data)
        notify.review_posted(org_id, request.user, s.validated_data["rating"], s.validated_data.get("comment", ""))
        return Response({"ok": True})


class HostelPhotoFile(PublicView):
    """Hostel photographs of listed hostels only. Identity and business documents have no public route."""

    def get(self, request, org_id, pk):
        photo = get_object_or_404(HostelPhoto, pk=pk, organization_id=org_id, organization__in=listed_hostels())
        response = FileResponse(photo.image.open("rb"), content_type=photo.content_type)
        response["Cache-Control"] = "public, max-age=300"
        return response
