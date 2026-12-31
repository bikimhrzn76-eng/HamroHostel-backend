"""Staff salaries and the staff member's own dashboard. Only the owner sets and records pay; each person sees only their own."""
import calendar
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.staff import STAFF_ROLES
from accounts.tenancy import organization_approved
from platformadmin.entitlements import require
from operations.models import CalendarEvent, Notice
from portal.api import event_data, last_day, publisher_of, upcoming_events

from .models import Expense, SalaryPayment, SalaryRate

ZERO = Decimal("0")


def next_month(month):
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def pay_date(month, pay_day):
    return month.replace(day=min(pay_day, calendar.monthrange(month.year, month.month)[1]))


def statement(user, today=None):
    """Salary that has fallen due, minus advances, minus payments. Money is counted against the oldest months first."""
    today = today or timezone.localdate()
    rates = list(SalaryRate.objects.filter(user=user, organization_id=user.organization_id).order_by("from_month"))
    payments = list(SalaryPayment.objects.filter(user=user, organization_id=user.organization_id))
    advance = sum((p.amount for p in payments if p.kind == "advance"), ZERO)
    paid = sum((p.amount for p in payments if p.kind == "salary"), ZERO)
    this_month = today.replace(day=1)
    rate_for = lambda m: next((r for r in reversed(rates) if r.from_month <= m), None)

    months, pool, due_total = [], advance + paid, ZERO
    month = rates[0].from_month if rates else None
    while month and month <= this_month:
        rate = rate_for(month)
        when = pay_date(month, rate.pay_day)
        covered = min(pool, rate.monthly_salary)
        pool -= covered
        if when <= today:
            due_total += rate.monthly_salary
        months.append({"month": month, "pay_date": when, "salary": rate.monthly_salary, "left": rate.monthly_salary - covered,
                       "due": when <= today, "paid": covered == rate.monthly_salary})
        month = next_month(month)

    upcoming = None
    if rates:
        start = max(this_month, rates[0].from_month)
        upcoming = pay_date(start, rate_for(start).pay_day)
        if upcoming < today:
            upcoming = pay_date(next_month(start), rate_for(next_month(start)).pay_day)
    latest = rates[-1] if rates else None
    return {
        "configured": bool(rates),
        "monthly_salary": latest.monthly_salary if latest else None,
        "pay_day": latest.pay_day if latest else None,
        "next_pay_date": upcoming,
        "salary": due_total, "advance": advance, "paid": paid, "balance": due_total - advance - paid,
        # Months that have fallen due, plus the current one if it has been paid early. Newest first.
        "months": [m for m in reversed(months) if m["due"] or m["paid"]][:6],
    }


class IsStaffMember(BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u.is_authenticated and u.organization_id and u.role in STAFF_ROLES and organization_approved(u))


class IsOwner(BasePermission):
    def has_permission(self, request, view):
        u = request.user
        if not (u.is_authenticated and u.organization_id and u.role == User.Role.OWNER and organization_approved(u)):
            return False
        require(u.organization_id, "staff")
        return True


def staff_notices(org_id):
    """Live notices sent to all students. Ones addressed to particular students or rooms stay private to them."""
    now = timezone.now()
    rows = Notice.objects.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now), organization_id=org_id,
                                 audience=Notice.Audience.ALL, publish_at__lte=now).select_related("created_by")
    data = [{"id": n.id, "title": n.title, "body": n.body, "category_label": n.get_category_display(), "priority": n.priority,
             "date": n.publish_at, "publisher": publisher_of(n),
             "important": n.pinned or n.priority != "normal" or n.category in ("important", "urgent", "emergency")} for n in rows]
    data.sort(key=lambda n: n["date"], reverse=True)
    data.sort(key=lambda n: not n["important"])  # stable: important ones first, newest first within each group
    return data[:20]


class StaffDashboardView(APIView):
    permission_classes = [IsStaffMember]

    def get(self, request):
        org_id = request.user.organization_id
        try:
            year, month = map(int, request.query_params.get("month", f"{timezone.localdate():%Y-%m}").split("-"))
            first = date(year, month, 1)
            following = next_month(first)
        except ValueError:
            return Response({"month": "Use the format YYYY-MM."}, status=400)
        in_month = [event_data(e) for e in CalendarEvent.objects.filter(organization_id=org_id, start_date__lt=following)
                    if last_day(e) >= first]
        return Response({"notices": staff_notices(org_id), "month": in_month, "upcoming": upcoming_events(org_id, 5),
                         "salary": statement(request.user)})


def staff_member(request, user_id):
    return get_object_or_404(User, pk=user_id, organization_id=request.user.organization_id, role__in=STAFF_ROLES)


class SalaryListView(APIView):
    permission_classes = [IsOwner]

    def get(self, request):
        staff = User.objects.filter(organization_id=request.user.organization_id, role__in=STAFF_ROLES)
        rows = {}
        for user in staff:
            s = statement(user)
            rows[str(user.id)] = {k: s[k] for k in ("configured", "monthly_salary", "pay_day", "balance", "next_pay_date")}
        return Response(rows)


class RateInput(serializers.Serializer):
    monthly_salary = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("1"))
    pay_day = serializers.IntegerField(min_value=1, max_value=31)
    from_month = serializers.RegexField(r"^\d{4}-(0[1-9]|1[0-2])$", error_messages={"invalid": "Pick a month."})


class SalaryRateView(APIView):
    permission_classes = [IsOwner]

    def post(self, request, user_id):
        user = staff_member(request, user_id)
        data = RateInput(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        year, month = map(int, v["from_month"].split("-"))
        if not 2000 <= year <= timezone.localdate().year + 1:
            return Response({"from_month": "Pick a recent month."}, status=400)
        SalaryRate.objects.update_or_create(
            user=user, from_month=date(year, month, 1),
            defaults={"organization": request.user.organization, "monthly_salary": v["monthly_salary"], "pay_day": v["pay_day"]})
        return Response(statement(user))


class PaymentInput(serializers.ModelSerializer):
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("1"))

    class Meta:
        model = SalaryPayment
        fields = ("id", "kind", "amount", "paid_on", "note")

    def validate_paid_on(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError("The payment date can't be in the future.")
        return value


class SalaryPaymentView(APIView):
    """Each payment or advance is also booked as a salary expense, so the accounts stay complete."""

    permission_classes = [IsOwner]

    def get(self, request, user_id):
        user = staff_member(request, user_id)
        return Response(PaymentInput(SalaryPayment.objects.filter(user=user, organization=request.user.organization), many=True).data)

    @transaction.atomic
    def post(self, request, user_id):
        user = staff_member(request, user_id)
        data = PaymentInput(data=request.data)
        data.is_valid(raise_exception=True)
        payment = data.save(user=user, organization=request.user.organization)
        payment.expense = Expense.objects.create(
            organization=request.user.organization, category="salaries", amount=payment.amount, date=payment.paid_on,
            description=f"{payment.get_kind_display()}: {user.full_name}"[:200], created_by=request.user)
        payment.save(update_fields=["expense"])
        return Response(data.data, status=201)

    @transaction.atomic
    def delete(self, request, user_id, pk):
        user = staff_member(request, user_id)
        payment = get_object_or_404(SalaryPayment, pk=pk, user=user, organization=request.user.organization)
        expense = payment.expense
        payment.delete()
        if expense:
            expense.delete()
        return Response(status=204)
