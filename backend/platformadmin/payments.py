"""The platform admin's side of subscriptions: the Fonepay account, what hostels have paid, and who is due."""
import uuid
from datetime import timedelta
from decimal import Decimal

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Organization, User
from accounts.permissions import IsSuperAdmin
from finance.fonepay import _box, confirm, demo_mode, money_text
from operations import notify

from . import billing
from .api import audit
from .models import PlatformFonepay, Subscription, SubscriptionPayment
from .plans import PERIODS, PLANS

SOON_DAYS = 14  # "due soon" looks this far ahead


class SetupInput(serializers.Serializer):
    merchant_code = serializers.RegexField(r"^[A-Za-z0-9_-]{2,60}$", error_messages={"invalid": "Use the merchant code exactly as Fonepay gave it."})
    secret_key = serializers.CharField(max_length=200, required=False, allow_blank=True)
    live = serializers.BooleanField(default=False)
    enabled = serializers.BooleanField(default=True)


class FonepaySetupView(APIView):
    permission_classes = [IsSuperAdmin]

    def _data(self):
        saved, account = PlatformFonepay.objects.first(), billing.merchant()
        return {"saved": bool(saved), "ready": bool(account), "demo": demo_mode(),
                "merchant_code": saved.merchant_code if saved else (account[0] if account else ""),
                "live": saved.live if saved else bool(account and account[2]), "enabled": saved.enabled if saved else bool(account),
                "from_server": bool(account and not saved)}

    def get(self, request):
        return Response(self._data())

    def post(self, request):
        data = SetupInput(data=request.data)
        data.is_valid(raise_exception=True)
        v, saved = data.validated_data, PlatformFonepay.objects.first()
        secret = v.get("secret_key")
        if not secret and (not saved or saved.merchant_code != v["merchant_code"] or saved.live != v["live"]):
            raise serializers.ValidationError({"secret_key": "Enter the secret key for this merchant code."})
        saved = saved or PlatformFonepay()
        saved.merchant_code, saved.live, saved.enabled = v["merchant_code"], v["live"], v["enabled"]
        if secret:
            saved.secret = _box().encrypt(secret.encode()).decode()
        saved.updated_by, saved.updated_at = request.user, timezone.now()
        saved.save()
        audit(request.user, "fonepay_saved", saved.merchant_code, f"{'live' if saved.live else 'test'}, {'on' if saved.enabled else 'off'}")
        return Response(self._data())


class OfflineInput(serializers.Serializer):
    """Money taken outside Fonepay: cash or a bank transfer the admin has seen arrive."""

    organization = serializers.UUIDField()
    plan = serializers.ChoiceField([c for c, p in PLANS.items() if p["monthly"]])
    months = serializers.ChoiceField(PERIODS)
    method = serializers.ChoiceField(["cash", "bank"])
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("1"), required=False)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)


def counted():
    """Paid rows that are money. Demo payments count only on a computer running demo mode."""
    paid = SubscriptionPayment.objects.filter(status="complete")
    return paid if demo_mode() else paid.exclude(reference__startswith="DEMO")


def row(p):
    return {**billing.payment_row(p), "id": p.id, "hostel": p.organization.name or "Unnamed hostel", "organization": p.organization_id,
            "paid_at": p.paid_at, "note": p.note, "demo": p.reference.startswith("DEMO"),
            "can_verify": p.status in ("started", "pending") and bool(p.callback)}


class PaymentListView(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        today = timezone.localdate()
        payments = SubscriptionPayment.objects.select_related("organization")
        q, status = request.query_params.get("q", "").strip(), request.query_params.get("status", "")
        if q:
            payments = payments.filter(Q(organization__name__icontains=q) | Q(reference__icontains=q) | Q(gateway_ref__icontains=q))
        if status in SubscriptionPayment.Status.values:
            payments = payments.filter(status=status)

        money = list(counted().select_related("organization"))
        when = lambda p: timezone.localtime(p.paid_at or p.created_at).date()
        months, cursor = [], today.replace(day=1)
        for _ in range(6):
            months.insert(0, cursor)
            cursor = (cursor - timedelta(days=1)).replace(day=1)
        by_month = [{"month": m, "amount": sum((p.amount for p in money if when(p).replace(day=1) == m), Decimal("0"))} for m in months]

        subs = {s.organization_id: s for s in Subscription.objects.select_related("organization")}
        hostels = {}
        for p in money:
            h = hostels.setdefault(p.organization_id, {"id": p.organization_id, "hostel": p.organization.name or "Unnamed hostel",
                                                        "count": 0, "total": Decimal("0"), "last_paid": None})
            h["count"] += 1
            h["total"] += p.amount
            h["last_paid"] = max(filter(None, [h["last_paid"], when(p)]))
        for org_id, h in hostels.items():
            s = subs.get(org_id)
            h.update(plan_name=PLANS[s.plan]["name"] if s else "Starter", period_end=s.period_end if s else None)

        due = []
        for s in subs.values():
            if s.plan == "starter" or not s.period_end or not PLANS[s.plan]["monthly"]:
                continue
            left = (s.period_end - today).days
            if -60 <= left <= SOON_DAYS:
                due.append({"id": s.organization_id, "hostel": s.organization.name or "Unnamed hostel", "plan_name": PLANS[s.plan]["name"],
                            "period_end": s.period_end, "days_left": left, "monthly": PLANS[s.plan]["monthly"]})
        due.sort(key=lambda d: d["period_end"])

        approved = Organization.objects.filter(Q(application__isnull=True) | Q(application__status="approved")).order_by("name")
        return Response({
            "summary": {"total": sum((p.amount for p in money), Decimal("0")), "this_month": by_month[-1]["amount"],
                        "paying": sum(1 for s in subs.values() if s.plan != "starter" and s.period_end and s.period_end >= today),
                        "unconfirmed": SubscriptionPayment.objects.filter(status__in=["started", "pending"]).exclude(callback={}).count(),
                        "demo": demo_mode()},
            "by_month": by_month, "hostels": sorted(hostels.values(), key=lambda h: -h["total"]), "due": due,
            "payments": [row(p) for p in payments[:200]],
            "options": {"hostels": [{"id": o.id, "name": o.name or "Unnamed hostel"} for o in approved], "periods": PERIODS,
                        "plans": [{"code": c, "name": p["name"], "monthly": p["monthly"]} for c, p in PLANS.items() if p["monthly"]]},
        })

    def post(self, request):
        data = OfflineInput(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        org = get_object_or_404(Organization, pk=v["organization"])
        refused = billing.refusal(org.id, v["plan"])
        if refused:
            raise serializers.ValidationError({"plan": refused})
        amount = v.get("amount") or Decimal(PLANS[v["plan"]]["monthly"] * v["months"])
        payment = SubscriptionPayment.objects.create(organization=org, plan=v["plan"], months=v["months"], amount=amount, method=v["method"],
                                                     note=v.get("note", ""), reference="OFF" + uuid.uuid4().hex[:20], live=True)
        payment = billing.activate(payment, "")
        audit(request.user, "payment_recorded", org.name or f"hostel {org.id}", f"NPR {money_text(amount)} by {v['method']}, {v['plan']} x {v['months']}")
        return Response(row(payment), status=201)


class VerifyView(APIView):
    """Asks Fonepay again about a payment it could not confirm at the time. Only Fonepay's answer can mark it paid."""

    permission_classes = [IsSuperAdmin]

    def post(self, request, pk):
        payment = get_object_or_404(SubscriptionPayment.objects.select_related("organization"), pk=pk)
        account = billing.merchant()
        if payment.status != "complete":
            if not account or account[0] != payment.merchant_code:
                raise serializers.ValidationError({"detail": "This payment was made to a different merchant account, or Fonepay is switched off."})
            payment = confirm(payment, {}, account[1], billing.activate)
            audit(request.user, "payment_checked", payment.organization_id, f"{payment.reference}: {payment.status}")
        return Response(row(SubscriptionPayment.objects.select_related("organization").get(pk=pk)))


class RemindView(APIView):
    permission_classes = [IsSuperAdmin]

    def post(self, request, pk):
        sub = get_object_or_404(Subscription.objects.select_related("organization"), organization_id=pk)
        if not sub.period_end:
            raise serializers.ValidationError({"detail": "This plan has no end date."})
        ended = sub.period_end < timezone.localdate()
        notify.notify_staff(pk, "payment", f"Your {PLANS[sub.plan]['name']} plan {'has ended' if ended else 'ends soon'}",
                            body=f"{'It ended' if ended else 'It ends'} on {sub.period_end:%d %b %Y}. Renew under Subscription to keep your features.",
                            link="/app/subscription", key=f"sub-due:{sub.period_end}", refresh=True)
        audit(request.user, "renewal_reminder", sub.organization.name or f"hostel {pk}")
        return Response({"ok": True})
