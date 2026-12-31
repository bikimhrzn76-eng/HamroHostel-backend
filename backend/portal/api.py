import re
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Organization, User
from finance.api import InvoiceSerializer, InvoiceViewSet, build_statement
from finance.models import DUE_KINDS, LedgerEntry, Payment, outstanding_invoices
from food.api import parse_day
from food.menu import menus, next_meal, weekday_of
from food.models import MEALS, MealOptOut
from food.rules import cutoff
from operations import notify
from platformadmin.entitlements import PORTAL_WRITES, require_for_path
from operations.inbox import feed
from operations.api import ComplaintSerializer, LeaveSerializer, complaint_photo, publisher_of, record_decision
from operations.models import CalendarEvent, Complaint, ComplaintPhoto, LeaveRequest, NoticeRead, Notification
from residents.models import OPEN, Admission, GuardianLink, current_enrolment
from verification.models import Review
from verification.validators import check_upload

# Categories a student can choose. Older ones stay readable but are not offered.
CATEGORIES = ("electricity", "water", "wifi", "cleaning", "furniture", "bathroom", "food", "other")
PHONE = re.compile(r"^\+?[0-9][0-9\- ]{6,18}$")
MAX_PHOTOS = 3


class PortalAccess(BasePermission):
    """Residents, guardians, and students whose booking a hostel has approved."""

    message = "This opens once a hostel admits you."

    def has_permission(self, request, view):
        u = request.user
        if not u.is_authenticated:
            return False
        if u.role == User.Role.SEEKER:
            view.enrolment = current_enrolment(u)
            org_id = view.enrolment and view.enrolment.organization_id
        else:
            org_id = u.role in (User.Role.RESIDENT, User.Role.GUARDIAN) and u.organization_id
        if not org_id:
            return False
        if request.method not in SAFE_METHODS:
            require_for_path(request, org_id, PORTAL_WRITES)
        return True


class PortalView(APIView):
    """Residents see themselves. Guardians see only the residents they are linked to."""

    permission_classes = [PortalAccess]
    enrolment = None

    def residents(self):
        u = self.request.user
        if u.role == User.Role.SEEKER:
            return [self.enrolment.resident]
        if u.role == User.Role.RESIDENT:
            r = getattr(u, "resident_profile", None)
            return [r] if r else []
        return [link.resident for link in GuardianLink.objects.filter(user=u).select_related("resident")]

    def resident(self):
        rs, wanted = self.residents(), self.request.query_params.get("resident")
        if wanted:
            for r in rs:
                if str(r.id) == str(wanted):
                    return r
            raise NotFound("Resident not found.")
        if not rs:
            raise NotFound("No resident is linked to this account.")
        return rs[0]

    def only_resident(self):
        if self.request.user.role not in (User.Role.RESIDENT, User.Role.SEEKER):
            raise PermissionDenied("Only residents can do this.")
        return self.resident()


def current_stay(resident):
    return Admission.objects.filter(resident=resident, status__in=OPEN).select_related("bed__room__building").first()


class MeView(PortalView):
    def get(self, request):
        rs = self.residents()
        beds = {a.resident_id: a for a in Admission.objects.filter(resident__in=rs, status__in=OPEN).select_related("bed__room__building")}
        # An approved student uses the portal exactly as a resident does.
        role = User.Role.RESIDENT if request.user.role == User.Role.SEEKER else request.user.role
        hostel = Organization.objects.filter(id=rs[0].organization_id).first() if rs else None
        return Response({"role": role, "hostel": hostel.name if hostel else "", "residents": [
            {"id": r.id, "name": r.full_name, "bed": beds[r.id].bed.full_label() if r.id in beds else None} for r in rs]})


def money_position(resident):
    totals = LedgerEntry.objects.filter(organization_id=resident.organization_id, resident=resident).values("kind").annotate(t=Sum("amount"))
    balance = sum((x["t"] for x in totals if x["kind"] in DUE_KINDS), Decimal("0"))
    deposit = sum((x["t"] for x in totals if x["kind"] not in DUE_KINDS), Decimal("0"))
    owed = {inv.id: left for inv, left in outstanding_invoices(resident)}
    unpaid = student_invoices(resident, id__in=list(owed))
    next_due = min((i.due_on for i in unpaid), default=None)
    overdue = bool(next_due and next_due < timezone.localdate() and balance > 0)
    status = "overdue" if overdue else "due" if balance > 0 else "clear"
    return balance, deposit, unpaid, next_due, status


def student_invoices(resident, **filters):
    """Invoices with `paid` adjusted for payments that did not name one."""
    owed = {inv.id: left for inv, left in outstanding_invoices(resident)}
    rows = list(InvoiceViewSet.queryset.filter(resident=resident, **filters).order_by("-period"))
    for inv in rows:
        if not inv.voided:
            inv.paid = inv.amount - owed.get(inv.id, 0)
    return rows


class SummaryView(PortalView):
    def get(self, request):
        r = self.resident()
        balance, deposit, unpaid, next_due, _ = money_position(r)
        adm = current_stay(r)
        away = LeaveRequest.objects.filter(resident=r, status="approved").first()
        return Response({
            "resident": {"id": r.id, "name": r.full_name}, "balance": balance, "deposit_held": deposit, "next_due": next_due,
            "bed": adm.bed.full_label() if adm else None, "stay": adm.status if adm else None, "monthly_rent": adm.monthly_rent if adm else None,
            "invoices": InvoiceSerializer(unpaid[:5], many=True).data,
            "away": {"expected_return": away.expected_return, "overdue": away.expected_return < timezone.now()} if away else None,
        })


def event_data(e):
    return {"id": e.id, "kind": e.kind, "kind_label": e.get_kind_display(), "title": e.title, "description": e.description,
            "start_date": e.start_date, "end_date": e.end_date, "reopening_date": e.reopening_date}


def last_day(e):
    return e.end_date or e.reopening_date or e.start_date


def upcoming_events(org_id, limit):
    today = timezone.localdate()
    return [event_data(e) for e in CalendarEvent.objects.filter(organization_id=org_id) if last_day(e) >= today][:limit]


def notice_data(n, read):
    return {"id": n.id, "title": n.title, "body": n.body, "category": n.category, "category_label": n.get_category_display(),
            "priority": n.priority, "pinned": n.pinned, "date": n.publish_at, "publisher": publisher_of(n), "read": n.id in read}


def read_ids(user):
    return set(NoticeRead.objects.filter(user=user).values_list("notice_id", flat=True))


class DashboardView(PortalView):
    def get(self, request):
        r = self.resident()
        org_id, adm = r.organization_id, current_stay(r)
        balance, _, _, next_due, rent_status = money_position(r)
        rent = adm.monthly_rent if adm else (self.enrolment.offered_amount if self.enrolment else None)
        notices = notify.visible_notices(org_id, r)
        read = read_ids(request.user)
        away = LeaveRequest.objects.filter(resident=r, status="approved", expected_return__gte=timezone.now()).first()
        complaints = Complaint.objects.filter(resident=r).select_related("resident", "assigned_to").prefetch_related("photos")[:3]
        return Response({
            "room": {"label": adm.bed.full_label(), "floor": adm.bed.room.floor, "since": adm.start_date, "stay": adm.status} if adm else None,
            "rent": {"status": rent_status, "balance": balance, "monthly": rent, "next_due": next_due},
            "next_meal": next_meal(org_id),
            "unread_notices": notify.unread_notice_count(request.user, notices),
            "today": menus(org_id, timezone.localdate())[0],
            "announcements": [notice_data(n, read) for n in notices[:3]],
            "events": upcoming_events(org_id, 4),
            "complaints": ComplaintSerializer(complaints, many=True).data,
            "away": {"expected_return": away.expected_return, "from": away.leave_from} if away else None,
        })


class StatementView(PortalView):
    def get(self, request):
        r = self.resident()
        return Response(build_statement(r.organization_id, r))


def payment_data(p):
    return {"id": p.id, "number": f"RCPT-{p.id:06d}", "amount": p.amount, "method": p.get_method_display(), "reference": p.reference,
            "received_on": p.received_on, "reversed": p.reversed, "period": p.invoice.period if p.invoice else None}


class PaymentsView(PortalView):
    """The student's view of the existing billing records. Nothing is stored here."""

    def get(self, request):
        r = self.resident()
        balance, deposit, _, next_due, status = money_position(r)
        adm = current_stay(r)
        return Response({
            "monthly_rent": adm.monthly_rent if adm else (self.enrolment.offered_amount if self.enrolment else None),
            "balance": balance, "deposit_held": deposit, "next_due": next_due, "status": status,
            "invoices": InvoiceSerializer(student_invoices(r), many=True).data,
            "payments": [payment_data(p) for p in Payment.objects.filter(resident=r).select_related("invoice").order_by("-received_on", "-id")],
        })


class ReceiptView(PortalView):
    def get(self, request, pk):
        r = self.resident()
        p = get_object_or_404(Payment.objects.select_related("invoice"), pk=pk, resident=r)
        org = Organization.objects.select_related("hostel_profile").get(id=r.organization_id)
        hp = getattr(org, "hostel_profile", None)
        return Response({**payment_data(p), "hostel": org.name, "address": getattr(hp, "address", "") or org.city,
                         "phone": getattr(hp, "contact_phone", ""), "resident": r.full_name})


class ContactsView(PortalView):
    def get(self, request):
        org = Organization.objects.select_related("hostel_profile").get(id=self.resident().organization_id)
        hp = getattr(org, "hostel_profile", None)
        staff = User.objects.filter(organization=org, role__in=("manager", "warden"), is_active=True).order_by("role", "full_name")
        return Response({"hostel": org.name, "address": getattr(hp, "address", "") or org.city, "phone": getattr(hp, "contact_phone", ""),
                         "staff": [{"name": u.full_name, "role": u.get_role_display(), "phone": u.phone} for u in staff]})


class LeaveView(PortalView):
    def get(self, request):
        return Response(LeaveSerializer(LeaveRequest.objects.filter(resident=self.resident()).select_related("resident"), many=True).data)

    def post(self, request):
        r = self.only_resident()
        contact = str(request.data.get("emergency_contact", "")).strip()
        if not PHONE.match(contact):
            raise serializers.ValidationError({"emergency_contact": "Enter a phone number we can call in an emergency."})
        data = {k: request.data.get(k) for k in ("reason", "leave_from", "expected_return") if request.data.get(k) is not None}
        # A student account has no hostel of its own, so the tenant check is made against the hostel they are enrolled in.
        tenant = SimpleNamespace(user=SimpleNamespace(organization_id=r.organization_id))
        s = LeaveSerializer(data={**data, "emergency_contact": contact, "resident": r.id}, context={"request": tenant})
        s.is_valid(raise_exception=True)
        if timezone.localtime(s.validated_data["leave_from"]).date() < timezone.localdate():
            raise serializers.ValidationError({"leave_from": "Choose today or a later date."})
        leave = s.save(organization_id=r.organization_id)
        notify.notify_staff(r.organization_id, "leave", f"Leave request from {r.full_name}", roles=("owner", "manager", "warden"),
                            body=f"{timezone.localtime(leave.leave_from):%d %b} to {timezone.localtime(leave.expected_return):%d %b %Y}. {leave.reason}",
                            link="/app/visitors", key=f"leave-ask:{leave.pk}")
        return Response(s.data, status=201)


class LeaveDecisionView(PortalView):
    """A linked guardian approves or rejects a pending leave request."""

    def post(self, request, pk):
        if request.user.role != User.Role.GUARDIAN:
            raise PermissionDenied("Only a linked guardian can decide a leave request.")
        ids = [r.id for r in self.residents()]
        leave = LeaveRequest.objects.filter(pk=pk, resident_id__in=ids).first()
        if leave is None:
            raise NotFound("Leave request not found.")
        decision = request.data.get("decision")
        if decision not in ("approve", "reject") or leave.status != LeaveRequest.Status.PENDING:
            return Response({"detail": "Only a pending request can be approved or rejected."}, status=400)
        leave.status = LeaveRequest.Status.APPROVED if decision == "approve" else LeaveRequest.Status.REJECTED
        record_decision(leave, request.user, request.data.get("remarks", ""))
        return Response(LeaveSerializer(leave).data)


class MealsView(PortalView):
    def get(self, request):
        r, day = self.resident(), parse_day(request.query_params.get("date"))
        if day is None:
            return Response({"date": "Use the format YYYY-MM-DD."}, status=400)
        skipped = set(MealOptOut.objects.filter(resident=r, date=day).values_list("meal", flat=True))
        active, now = Admission.objects.filter(resident=r, status="active").exists(), timezone.now()
        can_edit = active and request.user.role != User.Role.GUARDIAN
        plan = {m["meal"]: m for m in menus(r.organization_id, day)[0]["meals"]}
        return Response({"date": day, "active": active, "meals": [
            {**plan[m], "attending": m not in skipped, "cutoff": cutoff(day, m),
             "can_change": can_edit and not plan[m]["cancelled"] and now < cutoff(day, m)} for m in MEALS]})

    def post(self, request):
        r, d = self.only_resident(), request.data
        day, meal = parse_day(d.get("date")), d.get("meal")
        if day is None or meal not in MEALS:
            return Response({"detail": "Choose a valid date and meal."}, status=400)
        if timezone.now() >= cutoff(day, meal):
            return Response({"detail": "The cutoff for this meal has passed."}, status=400)
        if not Admission.objects.filter(resident=r, status="active").exists():
            return Response({"detail": "Only residents with an active stay can confirm meals."}, status=400)
        if d.get("attending") in (True, "true", "True", 1):
            MealOptOut.objects.filter(resident=r, date=day, meal=meal).delete()
        else:
            MealOptOut.objects.get_or_create(organization_id=r.organization_id, resident=r, date=day, meal=meal)
        return Response({"ok": True})


class MealWeekView(PortalView):
    """Sunday to Saturday of the current week, plus special announcements and changes still to come."""

    def get(self, request):
        org_id, today = self.resident().organization_id, timezone.localdate()
        week = menus(org_id, today - timedelta(days=weekday_of(today)), 7)
        alerts = [{"date": d["date"], **m} for d in menus(org_id, today, 14) for m in d["meals"]
                  if m["note"] or m["cancelled"] or m["changed"]]
        return Response({"today": today, "days": week, "alerts": alerts})


class ComplaintsView(PortalView):
    def get(self, request):
        qs = Complaint.objects.filter(resident=self.resident()).select_related("resident", "assigned_to").prefetch_related("photos")
        return Response(ComplaintSerializer(qs, many=True).data)

    def post(self, request):
        r, d = self.only_resident(), request.data
        category = d.get("category")
        title, details = str(d.get("title", "")).strip()[:160], str(d.get("details", "")).strip()[:2000]
        if category not in CATEGORIES:
            raise serializers.ValidationError({"category": "Choose a category."})
        if not (title or details):
            raise serializers.ValidationError({"details": "Describe the problem."})
        files = request.FILES.getlist("photos")
        if len(files) > MAX_PHOTOS:
            raise serializers.ValidationError({"photos": f"Attach up to {MAX_PHOTOS} photos."})
        try:
            types = [check_upload(f, allow_pdf=False) for f in files]
        except serializers.ValidationError as exc:
            raise serializers.ValidationError({"photos": exc.detail["file"]})
        with transaction.atomic():
            c = Complaint.objects.create(organization_id=r.organization_id, resident=r, category=category,
                                         title=title or details[:60], details=details)
            for f, content_type in zip(files, types):
                ComplaintPhoto.objects.create(organization_id=r.organization_id, complaint=c, image=f, content_type=content_type)
        notify.notify_staff(r.organization_id, "complaint", f"New complaint from {r.full_name}: {c.title}", roles=("owner", "manager", "warden"),
                            body=c.details, link="/app/complaints", key=f"complaint-new:{c.pk}")
        return Response(ComplaintSerializer(c).data, status=201)


class ComplaintPhotoView(PortalView):
    def get(self, request, pk, photo_id):
        return complaint_photo(get_object_or_404(Complaint, pk=pk, resident=self.resident()), photo_id)


class NoticesView(PortalView):
    def get(self, request):
        r, read = self.resident(), read_ids(request.user)
        return Response([notice_data(n, read) for n in notify.visible_notices(r.organization_id, r)[:100]])


class NoticeReadView(PortalView):
    def post(self, request, pk):
        r = self.resident()
        notice = get_object_or_404(notify.visible_notices(r.organization_id, r), pk=pk)
        NoticeRead.objects.get_or_create(notice=notice, user=request.user)
        Notification.objects.filter(user=request.user, key=f"notice:{notice.id}", read_at__isnull=True).update(read_at=timezone.now())
        return Response({"ok": True})


class EventsView(PortalView):
    def get(self, request):
        org_id = self.resident().organization_id
        try:
            year, month = map(int, request.query_params.get("month", f"{timezone.localdate():%Y-%m}").split("-"))
            first = date(year, month, 1)
            following = date(year + month // 12, month % 12 + 1, 1)
        except ValueError:
            return Response({"month": "Use the format YYYY-MM."}, status=400)
        in_month = [event_data(e) for e in CalendarEvent.objects.filter(organization_id=org_id, start_date__lt=following) if last_day(e) >= first]
        return Response({"month": in_month, "upcoming": upcoming_events(org_id, 20)})


class NotificationsView(PortalView):
    def get(self, request):
        r = self.resident()
        for each in self.residents():
            notify.sync(request.user, each)
        rows = Notification.objects.filter(user=request.user, organization_id=r.organization_id)
        return Response(feed(rows))


class NotificationReadView(PortalView):
    def post(self, request, pk=None):
        rows = Notification.objects.filter(user=request.user, read_at__isnull=True)
        if pk is not None:
            rows = rows.filter(pk=pk)
        rows.update(read_at=timezone.now())
        return Response({"ok": True})


class ReviewInput(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    comment = serializers.CharField(max_length=600, required=False, allow_blank=True)


class ReviewView(PortalView):
    """A resident's own review of their hostel, shown publicly with their first name."""

    def get(self, request):
        r = Review.objects.filter(user=request.user, organization_id=self.resident().organization_id).first()
        return Response({"rating": r.rating if r else None, "comment": r.comment if r else ""})

    def post(self, request):
        resident = self.only_resident()
        if not Admission.objects.filter(resident=resident, status__in=("active", "ended")).exists():
            raise PermissionDenied("You can review after your stay has started.")
        s = ReviewInput(data=request.data)
        s.is_valid(raise_exception=True)
        Review.objects.update_or_create(organization_id=resident.organization_id, user=request.user,
                                        defaults={"rating": s.validated_data["rating"], "comment": s.validated_data.get("comment", "")})
        notify.review_posted(resident.organization_id, request.user, s.validated_data["rating"], s.validated_data.get("comment", ""))
        return Response({"ok": True})
