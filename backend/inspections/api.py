from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.tenancy import HasRole, TenantSerializer, TenantViewSet
from maintenance.models import Ticket
from .models import AREAS, CHECKLISTS, Inspection, InspectionItem

STAFF = {"manager", "warden"}


class ItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = InspectionItem
        fields = ("id", "text", "passed", "note", "ticket")
        read_only_fields = ("ticket",)
        extra_kwargs = {"note": {"required": False, "allow_blank": True}}


class InspectionSerializer(TenantSerializer):
    items = ItemSerializer(many=True)
    inspector = serializers.SerializerMethodField()
    score = serializers.SerializerMethodField()
    failed = serializers.SerializerMethodField()
    open_actions = serializers.SerializerMethodField()

    class Meta:
        model = Inspection
        fields = ("id", "area", "location", "inspected_at", "inspector", "reinspect_by", "items", "score", "failed", "open_actions")
        read_only_fields = ("inspected_at",)

    def get_inspector(self, obj):
        return obj.inspected_by.full_name if obj.inspected_by_id else None

    def get_score(self, obj):
        items = list(obj.items.all())
        return round(100 * sum(i.passed for i in items) / len(items)) if items else None

    def get_failed(self, obj):
        return sum(not i.passed for i in obj.items.all())

    def get_open_actions(self, obj):
        return sum(1 for i in obj.items.all() if i.ticket_id and i.ticket.status != Ticket.Status.DONE)

    def validate_items(self, items):
        if not items:
            raise serializers.ValidationError("Add at least one checklist item.")
        return items

    def create(self, data):
        items, user = data.pop("items"), self.context["request"].user
        with transaction.atomic():
            inspection = Inspection.objects.create(inspected_by=user, **data)
            for it in items:
                ticket = None
                if not it["passed"]:  # every failed item becomes a repair ticket
                    ticket = Ticket.objects.create(
                        organization=inspection.organization, created_by=user,
                        title=f"Inspection: {inspection.location} - {it['text']}"[:160], description=it.get("note", ""))
                InspectionItem.objects.create(organization=inspection.organization, inspection=inspection, ticket=ticket, **it)
        return inspection


class InspectionViewSet(TenantViewSet):
    queryset = Inspection.objects.select_related("inspected_by").prefetch_related("items__ticket")
    serializer_class = InspectionSerializer
    roles = read_roles = STAFF
    http_method_names = ["get", "post", "head", "options"]  # an inspection is a record, never edited afterwards


class TemplatesView(APIView):
    permission_classes = [HasRole]
    roles = read_roles = STAFF

    def get(self, request):
        return Response({"areas": [{"value": v, "label": l} for v, l in AREAS], "checklists": CHECKLISTS})


class SummaryView(APIView):
    """Average checklist score by area over the last 30 days. An internal indicator, not a certification."""

    permission_classes = [HasRole]
    roles = read_roles = STAFF

    def get(self, request):
        org = request.user.organization_id
        recent = Inspection.objects.filter(organization_id=org, inspected_at__gte=timezone.now() - timedelta(days=30)).prefetch_related("items")
        scores = {}
        for insp in recent:
            items = list(insp.items.all())
            if items:
                scores.setdefault(insp.area, []).append(sum(i.passed for i in items) * 100 / len(items))
        by_area = [{"area": a, "inspections": len(v), "avg_score": round(sum(v) / len(v))} for a, v in scores.items()]
        open_actions = InspectionItem.objects.filter(organization_id=org, ticket__isnull=False).exclude(ticket__status="done").count()
        return Response({"by_area": by_area, "open_actions": open_actions})
