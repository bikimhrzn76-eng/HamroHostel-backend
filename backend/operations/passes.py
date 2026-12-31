"""QR visitor passes. A resident asks, a warden or the owner approves, and the gate scans the code to check in and out."""
import mimetypes
import uuid
from datetime import timedelta

from django.db import transaction
from django.http import FileResponse
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response

from accounts.models import User
from accounts.tenancy import TenantSerializer, TenantViewSet
from verification.models import HostelProfile
from portal.api import PHONE, PortalView

from . import notify
from .models import Visitor, VisitorPass

STAFF = {"manager", "warden"}
PORTAL_LINK = "/app/my/passes"
MAX_WAITING = 5  # per resident, so the approval list can't be flooded


def state(p):
    """What the pass is good for right now."""
    if p.visitor_id:
        return "used" if p.visitor.checked_out_at else "inside"
    if p.status in ("pending", "approved") and p.visit_date < timezone.localdate():
        return "expired"
    return p.status


class PassSerializer(TenantSerializer):
    resident_name = serializers.CharField(source="resident.full_name", read_only=True)
    state = serializers.SerializerMethodField()
    token = serializers.SerializerMethodField()

    class Meta:
        model = VisitorPass
        fields = ("id", "resident", "resident_name", "visitor_name", "phone", "purpose", "visit_date", "state", "token", "created_at")
        read_only_fields = ("created_at",)

    def get_state(self, p):
        return state(p)

    def get_token(self, p):
        return str(p.token) if state(p) in ("approved", "inside") else None  # no code until there is something to scan

    def validate_visit_date(self, value):
        today = timezone.localdate()
        if not today <= value <= today + timedelta(days=30):
            raise serializers.ValidationError("Pick a date from today to 30 days ahead.")
        return value

    def validate_phone(self, value):
        if value and not PHONE.match(value):
            raise serializers.ValidationError("Enter a valid phone number.")
        return value


def decide(p, user, approved):
    if state(p) != "pending":
        raise ValidationError({"detail": "Only a pass waiting for approval can be changed this way."})
    p.status = VisitorPass.Status.APPROVED if approved else VisitorPass.Status.REJECTED
    p.decided_by = user
    p.save(update_fields=["status", "decided_by"])
    word = "approved" if approved else "rejected"
    notify.notify(p.organization_id, [p.resident], "visitor", f"Visitor pass {word}: {p.visitor_name}",
                  body=f"Visit on {p.visit_date:%d %b %Y}.", link=PORTAL_LINK, key=f"pass:{p.id}", refresh=True)


class VisitorPassViewSet(TenantViewSet):
    queryset = VisitorPass.objects.select_related("resident", "visitor")
    serializer_class = PassSerializer
    roles = read_roles = STAFF
    http_method_names = ["get", "post", "head", "options"]

    def perform_create(self, serializer):
        # Staff issuing a pass themselves is the approval.
        serializer.save(organization=self.request.user.organization, status="approved", decided_by=self.request.user)

    def _respond(self, p):
        return Response(self.get_serializer(p).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        p = self.get_object()
        decide(p, request.user, True)
        return self._respond(p)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        p = self.get_object()
        decide(p, request.user, False)
        return self._respond(p)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        p = self.get_object()
        if state(p) not in ("pending", "approved"):
            raise ValidationError({"detail": "This pass can't be cancelled now."})
        p.status = VisitorPass.Status.CANCELLED
        p.save(update_fields=["status"])
        return self._respond(p)

    @action(detail=False, methods=["get", "post"])
    @transaction.atomic
    def scan(self, request):
        """GET shows the pass behind a code. POST with action=check_in or check_out records the visit."""
        raw = request.query_params.get("token") if request.method == "GET" else request.data.get("token")
        try:
            token = uuid.UUID(str(raw))
        except ValueError:
            raise NotFound("This is not a visitor pass.")
        qs = self.get_queryset().filter(token=token)  # limited to this hostel
        if request.method == "POST":
            qs = VisitorPass.objects.select_for_update().filter(pk__in=qs.values("pk"))  # two scans can't both check in
        p = qs.first()
        if not p:
            raise NotFound("No pass with this code at your hostel.")
        if request.method == "POST":
            wanted = request.data.get("action")
            if wanted == "check_in":
                if state(p) != "approved" or p.visit_date != timezone.localdate():
                    raise ValidationError({"detail": "This pass can't be used to check in today."})
                p.visitor = Visitor.objects.create(
                    organization=p.organization, resident=p.resident, visitor_name=p.visitor_name, phone=p.phone,
                    purpose=p.purpose, recorded_by=request.user)
                p.save(update_fields=["visitor"])
            elif wanted == "check_out":
                if state(p) != "inside":
                    raise ValidationError({"detail": "This visitor is not inside."})
                p.visitor.checked_out_at = timezone.now()
                p.visitor.save(update_fields=["checked_out_at"])
            else:
                raise ValidationError({"detail": "Choose check in or check out."})
        data = self.get_serializer(p).data
        data["today"] = p.visit_date == timezone.localdate()
        return Response(data)


class PortalPassView(PortalView):
    """Residents (not guardians) ask for passes for their own visitors."""

    def _rows(self, resident):
        return VisitorPass.objects.filter(resident=resident, organization_id=resident.organization_id).select_related("resident", "visitor")

    def get(self, request):
        return Response(PassSerializer(self._rows(self.only_resident()), many=True).data)

    def post(self, request):
        r = self.only_resident()
        data = PassSerializer(data={**{k: request.data.get(k, "") for k in ("visitor_name", "phone", "purpose", "visit_date")}, "resident": r.id},
                              context={"request": _as_member(request, r)})
        data.is_valid(raise_exception=True)
        if self._rows(r).filter(status="pending", visit_date__gte=timezone.localdate()).count() >= MAX_WAITING:
            raise ValidationError({"detail": f"You already have {MAX_WAITING} passes waiting for approval."})
        p = data.save(organization_id=r.organization_id)
        staff = User.objects.filter(organization_id=r.organization_id, role__in=["owner", "warden", "manager"], is_active=True)
        notify.notify_users(r.organization_id, staff, "visitor", f"Visitor pass request from {r.full_name}",
                            body=f"{p.visitor_name} on {p.visit_date:%d %b %Y}.", link="/app/visitors", key=f"pass-ask:{p.id}")
        return Response(PassSerializer(p).data, status=201)


class PortalPassLogoView(PortalView):
    """The hostel's logo for the pass card. A student account belongs to no hostel, so the general logo route refuses it."""

    def get(self, request):
        profile = HostelProfile.objects.filter(organization_id=self.only_resident().organization_id).first()
        if not profile or not profile.logo:
            raise NotFound("This hostel has no logo.")
        return FileResponse(profile.logo.open("rb"), content_type=mimetypes.guess_type(profile.logo.name)[0] or "application/octet-stream")


class PortalPassCancelView(PortalView):
    def post(self, request, pk):
        r = self.only_resident()
        p = VisitorPass.objects.filter(pk=pk, resident=r).select_related("resident", "visitor").first()
        if not p:
            raise NotFound("Pass not found.")
        if state(p) not in ("pending", "approved"):
            raise ValidationError({"detail": "This pass can't be cancelled now."})
        p.status = VisitorPass.Status.CANCELLED
        p.save(update_fields=["status"])
        return Response(PassSerializer(p).data)


def _as_member(request, resident):
    """A student account has no organisation of its own; the tenant check needs the resident's."""
    class Member:
        organization_id = resident.organization_id

    class Proxy:
        user = Member()

    return Proxy()
