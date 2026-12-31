from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from accounts.tenancy import TenantSerializer, TenantViewSet
from finance.models import Expense
from .models import Asset, Provider, ServiceRequest, Ticket

STAFF = {"manager", "warden", "maintenance"}


class AssetSerializer(TenantSerializer):
    flags = serializers.SerializerMethodField()

    class Meta:
        model = Asset
        fields = ("id", "name", "location", "purchased_on", "warranty_until", "service_interval_days", "last_service_on", "next_service_on", "flags")

    def get_flags(self, a):
        today, flags = timezone.localdate(), []
        if a.next_service_on:
            if a.next_service_on < today:
                flags.append("service_overdue")
            elif a.next_service_on <= today + timedelta(days=14):
                flags.append("service_soon")
        if a.warranty_until and today <= a.warranty_until <= today + timedelta(days=30):
            flags.append("warranty_expiring")
        return flags

    def create(self, data):
        if data.get("service_interval_days") and data.get("last_service_on") and not data.get("next_service_on"):
            data["next_service_on"] = data["last_service_on"] + timedelta(days=data["service_interval_days"])
        return super().create(data)


class TicketSerializer(TenantSerializer):
    asset_name = serializers.SerializerMethodField()
    assigned_name = serializers.SerializerMethodField()

    class Meta:
        model = Ticket
        fields = ("id", "title", "description", "priority", "status", "asset", "asset_name", "assigned_to", "assigned_name", "cost", "created_at", "closed_at")
        read_only_fields = ("status", "cost", "created_at", "closed_at")

    def get_asset_name(self, t):
        return t.asset.name if t.asset_id else None

    def get_assigned_name(self, t):
        return t.assigned_to.full_name if t.assigned_to_id else None


class AssetViewSet(TenantViewSet):
    queryset = Asset.objects.all()
    serializer_class = AssetSerializer
    roles = {"manager", "warden"}
    read_roles = STAFF

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("due"):
            today = timezone.localdate()
            qs = qs.filter(Q(next_service_on__lte=today + timedelta(days=14)) | Q(warranty_until__range=(today, today + timedelta(days=30))))
        return qs


class TicketViewSet(TenantViewSet):
    queryset = Ticket.objects.select_related("asset", "assigned_to")
    serializer_class = TicketSerializer
    roles = read_roles = STAFF

    def get_queryset(self):
        qs, user = super().get_queryset(), self.request.user
        if user.role == "maintenance":  # maintenance staff see only their own work orders
            qs = qs.filter(assigned_to=user)
        status = self.request.query_params.get("status")
        return qs.filter(status=status) if status else qs

    def perform_create(self, serializer):
        serializer.save(organization=self.request.user.organization, created_by=self.request.user)

    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        t = self.get_object()
        if t.status != Ticket.Status.OPEN:
            return Response({"detail": "Only an open ticket can be started."}, status=400)
        t.status = Ticket.Status.IN_PROGRESS
        t.save(update_fields=["status"])
        return Response(self.get_serializer(t).data)

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        t = self.get_object()
        if t.status == Ticket.Status.DONE:
            return Response({"detail": "This ticket is already done."}, status=400)
        cost = request.data.get("cost")
        if cost not in (None, ""):
            try:
                t.cost = Decimal(str(cost))
                if t.cost < 0:
                    raise InvalidOperation
            except InvalidOperation:
                return Response({"cost": "Enter a cost of zero or more."}, status=400)
        t.status, t.closed_at = Ticket.Status.DONE, timezone.now()
        t.save()
        if t.asset_id:  # a finished job counts as a service event for its asset
            a = t.asset
            a.last_service_on = timezone.localdate()
            if a.service_interval_days:
                a.next_service_on = a.last_service_on + timedelta(days=a.service_interval_days)
            a.save()
        return Response(self.get_serializer(t).data)


def money(value):
    """Parse an optional non-negative amount; returns None when blank, raises InvalidOperation when invalid."""
    if value in (None, ""):
        return None
    amount = Decimal(str(value))
    if amount < 0:
        raise InvalidOperation
    return amount


class ProviderSerializer(TenantSerializer):
    class Meta:
        model = Provider
        fields = ("id", "name", "category", "phone", "notes", "verified")


class ServiceRequestSerializer(TenantSerializer):
    provider_name = serializers.CharField(source="provider.name", read_only=True)

    class Meta:
        model = ServiceRequest
        fields = ("id", "provider", "provider_name", "title", "details", "status", "quote_amount", "final_cost", "created_at", "completed_at")
        read_only_fields = ("status", "quote_amount", "final_cost", "created_at", "completed_at")


class ProviderViewSet(TenantViewSet):
    queryset = Provider.objects.all()
    serializer_class = ProviderSerializer
    roles = {"manager"}
    read_roles = {"manager", "warden"}


class ServiceRequestViewSet(TenantViewSet):
    queryset = ServiceRequest.objects.select_related("provider")
    serializer_class = ServiceRequestSerializer
    roles = read_roles = {"manager", "warden"}
    privileged_actions = ("assign", "complete")

    def perform_create(self, serializer):
        serializer.save(organization=self.request.user.organization, created_by=self.request.user)

    def _guard(self, req, allowed):
        if req.status not in allowed:
            return Response({"detail": f"This request is already {req.status}."}, status=400)
        return None

    @action(detail=True, methods=["post"])
    def quote(self, request, pk=None):
        req = self.get_object()
        if (blocked := self._guard(req, ("requested", "quoted"))):
            return blocked
        try:
            amount = money(request.data.get("amount"))
        except InvalidOperation:
            amount = None
        if amount is None:
            return Response({"amount": "Enter the quoted amount."}, status=400)
        req.quote_amount, req.status = amount, ServiceRequest.Status.QUOTED
        req.save()
        return Response(self.get_serializer(req).data)

    @action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        req = self.get_object()
        if (blocked := self._guard(req, ("requested", "quoted"))):
            return blocked
        req.status = ServiceRequest.Status.ASSIGNED
        req.save(update_fields=["status"])
        return Response(self.get_serializer(req).data)

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        req = self.get_object()
        if (blocked := self._guard(req, ("assigned",))):
            return blocked
        try:
            cost = money(request.data.get("cost"))
        except InvalidOperation:
            return Response({"cost": "Enter a cost of zero or more."}, status=400)
        with transaction.atomic():
            req.status, req.final_cost, req.completed_at = ServiceRequest.Status.COMPLETED, cost, timezone.now()
            req.save()
            if cost:  # the cost lands in profitability as a "services" expense
                Expense.objects.create(organization=req.organization, category="services", amount=cost, created_by=request.user,
                                       date=timezone.localdate(), description=f"{req.provider.name}: {req.title}"[:200])
        return Response(self.get_serializer(req).data)
