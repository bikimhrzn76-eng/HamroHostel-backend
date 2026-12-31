"""Hostel owners pay HamroHostel for a plan, by Fonepay, into the platform's own merchant account.

The platform admin saves that account under Payments. FONEPAY_PLATFORM_PID, FONEPAY_PLATFORM_SECRET and
FONEPAY_PLATFORM_LIVE=1 on the server still work when nothing is saved there. The demo mode used
for student payments (FONEPAY_DEMO=1 with DEBUG) works here too and needs no merchant account."""
import os
import uuid
from datetime import timedelta
from decimal import Decimal

from cryptography.fernet import InvalidToken
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Organization
from accounts.tenancy import organization_approved
from finance.fonepay import _box, confirm, demo_mode, money_text, payment_url
from operations import notify
from residents.models import OPEN, Admission
from accounts.models import User

from . import entitlements
from .models import PlatformFonepay, Subscription, SubscriptionPayment
from .owner_api import IsHostelOwner
from .plans import FEATURES, PERIODS, PLANS, RANK


def merchant():
    """The platform's Fonepay account as (merchant code, secret, live), or None when it has not been set up."""
    saved = PlatformFonepay.objects.first()
    if saved:
        if not saved.enabled:
            return None
        try:
            return saved.merchant_code, _box().decrypt(saved.secret.encode()).decode(), saved.live
        except InvalidToken:  # SECRET_KEY changed since it was saved
            return None
    pid, secret = os.environ.get("FONEPAY_PLATFORM_PID"), os.environ.get("FONEPAY_PLATFORM_SECRET")
    return (pid, secret, os.environ.get("FONEPAY_PLATFORM_LIVE") == "1") if pid and secret else None


def current(org_id):
    """The stored subscription if it is in force today, else None."""
    sub = Subscription.objects.filter(organization_id=org_id).first()
    return sub if sub and sub.plan != "starter" and entitlements.plan_code(org_id) == sub.plan else None


def refusal(org_id, plan):
    """Why this hostel cannot buy this plan now, or None."""
    sub = current(org_id)
    if not sub:
        return None
    if RANK[plan] < RANK[sub.plan]:
        return "You can move to a smaller plan after your current one ends."
    if plan == sub.plan and not sub.period_end:
        return "Your plan has no end date, so there is nothing to renew."
    return None


def period_after(org_id, plan, months):
    """The last day covered once this payment counts. Renewing adds on; upgrading carries over the unused value."""
    today, sub = timezone.localdate(), current(org_id)
    days = 30 * months
    if sub and sub.period_end:
        if sub.plan == plan:
            return sub.period_end + timedelta(days=days)
        left = (sub.period_end - today).days + 1
        if PLANS[sub.plan]["monthly"] and PLANS[plan]["monthly"]:
            days += left * PLANS[sub.plan]["monthly"] // PLANS[plan]["monthly"]
    return today + timedelta(days=days - 1)


@transaction.atomic
def activate(payment, ref_id):
    """Starts the plan for a confirmed payment. Safe to call twice."""
    Organization.objects.select_for_update().get(pk=payment.organization_id)  # one payment at a time per hostel
    payment = SubscriptionPayment.objects.get(pk=payment.pk)
    if payment.status == "complete":
        return payment
    sub = current(payment.organization_id)
    # A payment for a smaller plan that arrives late adds its value to the bigger one instead of downgrading.
    plan, months = payment.plan, payment.months
    if sub and RANK[plan] < RANK[sub.plan]:
        plan, end = sub.plan, sub.period_end and sub.period_end + timedelta(days=30 * months * PLANS[plan]["monthly"] // (PLANS[sub.plan]["monthly"] or 1))
    else:
        end = period_after(payment.organization_id, plan, months)
    Subscription.objects.update_or_create(organization_id=payment.organization_id, defaults={
        "plan": plan, "status": "active", "period_end": end, "updated_at": timezone.now(), "updated_by": None,
        "note": f"Paid NPR {money_text(payment.amount)} by {payment.get_method_display()}"})
    payment.status, payment.gateway_ref, payment.period_end, payment.paid_at = "complete", ref_id, end, timezone.now()
    payment.save(update_fields=["status", "gateway_ref", "period_end", "paid_at"])
    name, until = PLANS[plan]["name"], f"{end:%d %b %Y}" if end else "no end date"
    notify.notify_staff(payment.organization_id, "payment", f"{name} plan is active", body=f"Paid NPR {money_text(payment.amount)}. Valid until {until}.",
                        link="/app/subscription", key=f"sub:{payment.pk}")
    org = Organization.objects.get(pk=payment.organization_id)
    notify.notify_admins(org.id, "payment", f"{org.name} paid NPR {money_text(payment.amount)} for {PLANS[payment.plan]['name']}",
                         body=f"{payment.get_method_display()}. Reference: {ref_id or payment.reference}.", link="/app/payments", key=f"sub:{payment.pk}")
    return payment


def payment_row(p):
    return {"reference": p.reference, "plan": p.plan, "plan_name": PLANS[p.plan]["name"], "months": p.months, "amount": p.amount,
            "status": p.status, "status_label": p.get_status_display(), "gateway_ref": p.gateway_ref, "created_at": p.created_at,
            "period_end": p.period_end, "method": p.get_method_display(), "checkable": bool(p.callback) or p.reference.startswith("DEMO")}


class SubscriptionView(APIView):
    permission_classes = [IsHostelOwner]

    def get(self, request):
        org = request.user.organization
        code, sub = entitlements.plan_code(org.id), Subscription.objects.filter(organization=org).first()
        end = sub.period_end if sub and sub.plan != "starter" else None
        return Response({
            "plan": code, "name": PLANS[code]["name"], "period_end": end if code != "starter" else None,
            "days_left": (end - timezone.localdate()).days + 1 if end and code != "starter" else None,
            "expired": PLANS[sub.plan]["name"] if sub and code == "starter" and sub.plan != "starter" else None,
            "residents_used": Admission.objects.filter(organization=org, status__in=OPEN).count(),
            "residents_limit": PLANS[code]["residents"],
            "can_pay": bool(merchant()) or demo_mode(), "demo": demo_mode() and not (merchant() and merchant()[2]),
            "periods": PERIODS,
            "plans": [{"code": c, "name": p["name"], "monthly": p["monthly"], "items": p["items"], "current": c == code,
                       "blocked": refusal(org.id, c) if p["monthly"] else None} for c, p in PLANS.items()],
            "payments": [payment_row(p) for p in SubscriptionPayment.objects.filter(organization=org)
                         .exclude(status__in=["started", "failed"], callback={}, created_at__lt=timezone.now() - timedelta(days=2))[:12]],
        })

    def post(self, request):
        org = request.user.organization
        if not organization_approved(request.user):
            raise ValidationError({"detail": "You can subscribe once your hostel is verified."})
        plan, months = request.data.get("plan"), request.data.get("months", 1)
        if plan not in PLANS or not PLANS[plan]["monthly"]:
            raise ValidationError({"plan": "Choose Basic, Growth or Professional."})
        if months not in PERIODS:
            raise ValidationError({"months": "Choose 1, 3, 6 or 12 months."})
        if refusal(org.id, plan):
            raise ValidationError({"detail": refusal(org.id, plan)})
        account = merchant()
        demo = demo_mode() and not (account and account[2])
        if not demo and not account:
            raise ValidationError({"detail": "Online payment is not set up yet. Contact HamroHostel support to subscribe."})
        amount = Decimal(PLANS[plan]["monthly"] * months)  # the server sets the price
        payment = SubscriptionPayment.objects.create(
            organization=org, plan=plan, months=months, amount=amount, reference=("DEMO" if demo else "HS") + uuid.uuid4().hex[:20],
            merchant_code="" if demo else account[0], live=False if demo else account[2])
        site = (request.headers.get("Origin") or request.build_absolute_uri("/")).rstrip("/")
        back = f"{site}/app/subscription/{payment.reference}"
        url = back if demo else payment_url(account[1], account[0], account[2], payment.reference, amount, back, "HamroHostel plan")
        return Response({"url": url, "demo": demo}, status=201)


class SubscriptionCheckView(APIView):
    permission_classes = [IsHostelOwner]

    def post(self, request, reference):
        payment = SubscriptionPayment.objects.filter(reference=reference, organization=request.user.organization).first()
        if not payment:
            raise NotFound("Payment not found.")
        if payment.status != "complete":
            if payment.reference.startswith("DEMO"):
                if request.data.get("demo_pay") is True and demo_mode():
                    payment = activate(payment, "DEMO")
            else:
                account = merchant()
                if account and account[0] == payment.merchant_code:
                    payment = confirm(payment, request.data, account[1], activate)
        return Response(payment_row(payment))
