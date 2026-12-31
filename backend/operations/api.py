from django.core.exceptions import ValidationError
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from accounts.models import User
from accounts.tenancy import TenantReadViewSet, TenantSerializer, TenantViewSet
from maintenance.models import Ticket
from residents.models import Resident
from structure.models import Room
from . import notify
from .models import CalendarEvent, Complaint, LeaveRequest, Notice, Notification, Visitor

STAFF = {"manager", "warden"}
ASSIGNABLE = ("owner", "manager", "warden", "maintenance", "cook")


class VisitorSerializer(TenantSerializer):
    resident_name = serializers.CharField(source="resident.full_name", read_only=True)
    inside = serializers.SerializerMethodField()

    class Meta:
        model = Visitor
        fields = ("id", "resident", "resident_name", "visitor_name", "phone", "purpose", "checked_in_at", "checked_out_at", "inside")
        read_only_fields = ("checked_in_at", "checked_out_at")

    def get_inside(self, v):
        return v.checked_out_at is None


class LeaveSerializer(TenantSerializer):
    resident_name = serializers.CharField(source="resident.full_name", read_only=True)
    overdue = serializers.SerializerMethodField()

    class Meta:
        model = LeaveRequest
        fields = ("id", "resident", "resident_name", "reason", "leave_from", "expected_return", "emergency_contact",
                  "status", "remarks", "overdue", "returned_at", "created_at")
        read_only_fields = ("status", "remarks", "returned_at", "created_at")

    def get_overdue(self, leave):
        return leave.status == LeaveRequest.Status.APPROVED and leave.expected_return < timezone.now()

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if "expected_return" in attrs and "leave_from" in attrs and attrs["expected_return"] <= attrs["leave_from"]:
            raise serializers.ValidationError({"expected_return": "The return time must be after the leave time."})
        return attrs


def record_decision(leave, user, remarks=""):
    """Saves an approval or rejection (leave.status already set) and tells the student."""
    leave.decided_by, leave.decided_at, leave.remarks = user, timezone.now(), str(remarks or "")[:500]
    leave.save()
    body = f"{timezone.localtime(leave.leave_from):%d %b} to {timezone.localtime(leave.expected_return):%d %b}. {leave.remarks}".strip()
    notify.notify(leave.organization_id, [leave.resident], "leave", f"Your leave request was {leave.status}",
                  body=body, link=notify.LEAVE, email=True)


class VisitorViewSet(TenantViewSet):
    queryset = Visitor.objects.select_related("resident")
    serializer_class = VisitorSerializer
    roles = read_roles = STAFF

    def get_queryset(self):
        qs = super().get_queryset()
        return qs.filter(checked_out_at__isnull=True) if self.request.query_params.get("inside") else qs

    def perform_create(self, serializer):
        serializer.save(organization=self.request.user.organization, recorded_by=self.request.user)

    @action(detail=True, methods=["post"])
    def check_out(self, request, pk=None):
        v = self.get_object()
        if v.checked_out_at:
            return Response({"detail": "This visitor has already checked out."}, status=400)
        v.checked_out_at = timezone.now()
        v.save(update_fields=["checked_out_at"])
        return Response(self.get_serializer(v).data)


class LeaveViewSet(TenantViewSet):
    queryset = LeaveRequest.objects.select_related("resident")
    serializer_class = LeaveSerializer
    roles = read_roles = STAFF

    def get_queryset(self):
        qs, status = super().get_queryset(), self.request.query_params.get("status")
        return qs.filter(status=status) if status else qs

    def _move(self, request, allowed_from, to):
        leave = self.get_object()
        if leave.status != allowed_from:
            return Response({"detail": f"Only {allowed_from} requests can be changed this way."}, status=400)
        leave.status = to
        if to == LeaveRequest.Status.RETURNED:
            leave.returned_at = timezone.now()
            leave.save()
        else:
            record_decision(leave, request.user, request.data.get("remarks", ""))
        return Response(self.get_serializer(leave).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        return self._move(request, LeaveRequest.Status.PENDING, LeaveRequest.Status.APPROVED)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        return self._move(request, LeaveRequest.Status.PENDING, LeaveRequest.Status.REJECTED)

    @action(detail=True, methods=["post"])
    def mark_returned(self, request, pk=None):
        return self._move(request, LeaveRequest.Status.APPROVED, LeaveRequest.Status.RETURNED)


class ComplaintSerializer(serializers.ModelSerializer):
    resident_name = serializers.CharField(source="resident.full_name", read_only=True)
    category_label = serializers.CharField(source="get_category_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    assigned_name = serializers.CharField(source="assigned_to.full_name", read_only=True, default="")
    photos = serializers.SerializerMethodField()

    class Meta:
        model = Complaint
        fields = ("id", "resident", "resident_name", "category", "category_label", "title", "details", "status", "status_label",
                  "response", "assigned_to", "assigned_name", "photos", "created_at", "resolved_at")
        read_only_fields = ("id", "resident", "category", "title", "details", "status", "response", "assigned_to", "created_at", "resolved_at")

    def get_photos(self, c):
        return [p.id for p in c.photos.all()]


def complaint_photo(complaint, photo_id):
    photo = get_object_or_404(complaint.photos, pk=photo_id)
    return FileResponse(photo.image.open("rb"), content_type=photo.content_type)


def tell_about_complaint(c):
    notify.notify(c.organization_id, [c.resident], "complaint", f"Complaint {c.get_status_display().lower()}: {c.title}",
                  body=c.response, link=notify.COMPLAINTS, email=True)


class ComplaintViewSet(TenantReadViewSet):
    queryset = Complaint.objects.select_related("resident", "assigned_to").prefetch_related("photos")
    serializer_class = ComplaintSerializer
    roles = read_roles = STAFF

    def get_queryset(self):
        qs, status = super().get_queryset(), self.request.query_params.get("status")
        return qs.filter(status=status) if status else qs

    def _staff(self):
        return User.objects.filter(organization_id=self.request.user.organization_id, role__in=ASSIGNABLE, is_active=True)

    @action(detail=False)
    def assignees(self, request):
        return Response([{"id": u.id, "name": u.full_name, "role": u.get_role_display()} for u in self._staff().order_by("full_name")])

    @action(detail=True, url_path=r"photos/(?P<photo_id>\d+)")
    def photo(self, request, pk=None, photo_id=None):
        return complaint_photo(self.get_object(), photo_id)

    @action(detail=True, methods=["post"])
    def respond(self, request, pk=None):
        c = self.get_object()
        new_status = request.data.get("status")
        if new_status not in dict(Complaint.Status.choices):
            return Response({"status": "Choose a status."}, status=400)
        before = (c.status, c.response)
        if "assigned_to" in request.data:
            wanted = request.data.get("assigned_to")
            try:
                c.assigned_to = self._staff().get(pk=wanted) if wanted else None
            except (User.DoesNotExist, ValueError, TypeError, ValidationError):
                return Response({"assigned_to": "Choose a member of your staff."}, status=400)
        c.status = new_status
        c.response = str(request.data.get("response", c.response))[:2000]
        c.resolved_at = timezone.now() if new_status == Complaint.Status.RESOLVED else None
        c.save()
        if (c.status, c.response) != before:
            tell_about_complaint(c)
        return Response(self.get_serializer(c).data)

    @action(detail=True, methods=["post"])
    def to_ticket(self, request, pk=None):
        c = self.get_object()
        ticket = Ticket.objects.create(organization=c.organization, created_by=request.user, title=f"Complaint: {c.title}"[:160], description=c.details)
        if c.status in (Complaint.Status.OPEN, Complaint.Status.UNDER_REVIEW):
            c.status = Complaint.Status.IN_PROGRESS
            c.save(update_fields=["status"])
            tell_about_complaint(c)
        return Response({"ticket": ticket.id})


def publisher_of(notice):
    return notice.created_by.full_name if notice.created_by else "Hostel office"


class NoticeSerializer(TenantSerializer):
    residents = serializers.PrimaryKeyRelatedField(queryset=Resident.objects.all(), many=True, required=False)
    rooms = serializers.PrimaryKeyRelatedField(queryset=Room.objects.all(), many=True, required=False)
    publisher = serializers.SerializerMethodField()
    state = serializers.SerializerMethodField()

    class Meta:
        model = Notice
        fields = ("id", "title", "body", "category", "priority", "pinned", "publish_at", "expires_at", "audience",
                  "residents", "rooms", "publisher", "state", "created_at")
        read_only_fields = ("created_at",)

    def get_publisher(self, n):
        return publisher_of(n)

    def get_state(self, n):
        now = timezone.now()
        return "scheduled" if n.publish_at > now else "expired" if n.expires_at and n.expires_at <= now else "live"

    def validate(self, attrs):
        attrs = super().validate(attrs)
        org_id = self.context["request"].user.organization_id
        for field in ("residents", "rooms"):
            if any(x.organization_id != org_id for x in attrs.get(field, [])):
                raise serializers.ValidationError({field: "A selected record was not found."})
        current = lambda k: attrs[k] if k in attrs else getattr(self.instance, k, None)
        audience = current("audience") or Notice.Audience.ALL
        for field, wanted in (("residents", Notice.Audience.STUDENTS), ("rooms", Notice.Audience.ROOMS)):
            chosen = attrs[field] if field in attrs else (list(getattr(self.instance, field).all()) if self.instance else [])
            if audience == wanted and not chosen:
                raise serializers.ValidationError({field: f"Choose at least one {field[:-1].replace('resident', 'student')}."})
        publish, expires = current("publish_at") or timezone.now(), current("expires_at")
        if expires and expires <= publish:
            raise serializers.ValidationError({"expires_at": "The expiry must be after the publishing time."})
        return attrs


class NoticeViewSet(TenantViewSet):
    queryset = Notice.objects.select_related("created_by").prefetch_related("residents", "rooms")
    serializer_class = NoticeSerializer
    roles = read_roles = STAFF
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def perform_create(self, serializer):
        notify.announce_notice(serializer.save(organization=self.request.user.organization, created_by=self.request.user))

    def perform_update(self, serializer):
        notify.announce_notice(serializer.save())

    def perform_destroy(self, instance):
        Notification.objects.filter(key=f"notice:{instance.id}").delete()
        instance.delete()


class EventSerializer(TenantSerializer):
    kind_label = serializers.CharField(source="get_kind_display", read_only=True)
    announce = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = CalendarEvent
        fields = ("id", "kind", "kind_label", "title", "description", "start_date", "end_date", "reopening_date", "announce")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        current = lambda k: attrs[k] if k in attrs else getattr(self.instance, k, None)
        start, end, reopen = current("start_date"), current("end_date"), current("reopening_date")
        if end and end < start:
            raise serializers.ValidationError({"end_date": "The end date can't be before the start."})
        if reopen and reopen <= (end or start):
            raise serializers.ValidationError({"reopening_date": "Reopening must be after the closure."})
        return attrs


class EventViewSet(TenantViewSet):
    queryset = CalendarEvent.objects.all()
    serializer_class = EventSerializer
    roles = read_roles = STAFF
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def _save(self, serializer, **extra):
        announce = serializer.validated_data.pop("announce", False)
        event = serializer.save(**extra)
        if announce:
            body = f"{event.start_date:%d %b %Y}" + (f" to {event.end_date:%d %b %Y}" if event.end_date else "")
            if event.reopening_date:
                body += f". Reopens {event.reopening_date:%d %b %Y}"
            notify.notify_all(event.organization_id, "holiday", f"{event.get_kind_display()}: {event.title}",
                              body=body, link=notify.EVENTS, key=f"event:{event.id}", refresh=True)

    def perform_create(self, serializer):
        self._save(serializer, organization=self.request.user.organization)

    def perform_update(self, serializer):
        self._save(serializer)

    def perform_destroy(self, instance):
        Notification.objects.filter(key=f"event:{instance.id}").delete()
        instance.delete()
