"""Fonepay web payments.

The student is sent to Fonepay with a signed link. Nothing the browser brings back is trusted on its own: the reply must
carry a valid signature, and a payment is recorded only when our server asks Fonepay's verification service and it
answers "successful"."""
import base64
import hashlib
import hmac
import json
import logging
import os
import uuid
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from urllib.request import urlopen

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.tenancy import organization_approved
from platformadmin.entitlements import has_feature, require
from operations import notify
from residents.models import OPEN, Admission, Booking, booking_payment, waiting_booking
from structure.models import Bed
from portal.api import PortalView

from .models import DUE_KINDS, FonepayAccount, FonepayTransaction, LedgerEntry, Payment, outstanding_invoices

log = logging.getLogger(__name__)
MIN_AMOUNT = Decimal("10")
HOSTS = {False: "https://dev-clientapi.fonepay.com", True: "https://clientapi.fonepay.com"}
REQUEST_PATH = "/api/merchantRequest"
VERIFY_PATH = "/api/merchantRequest/verificationMerchant"


def demo_mode():
    """A stand-in for Fonepay on your own computer. Needs DEBUG and FONEPAY_DEMO=1, so a deployed site never has it."""
    return settings.DEBUG and os.environ.get("FONEPAY_DEMO") == "1"


def _box():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"fonepay:{settings.SECRET_KEY}".encode()).digest()))


def money_text(value):
    return str(int(value)) if value == int(value) else f"{value:.2f}"


def sign(secret, *parts):
    """Fonepay's "DV": HMAC-SHA512, in hex, of the values joined by commas."""
    return hmac.new(secret.encode(), ",".join(parts).encode(), hashlib.sha512).hexdigest()


def signed_reply(secret, params):
    fields = ("PRN", "PID", "PS", "RC", "UID", "BC", "INI", "P_AMT", "R_AMT")
    expected = sign(secret, *(params.get(f, "") for f in fields))
    return hmac.compare_digest(expected.encode(), params.get("DV", "").lower().encode())


def parse_verification(body):
    """The verification answer as a dict. Fonepay replies in XML; JSON is accepted too. None if unreadable."""
    text = body.decode("utf-8", "replace").strip()
    try:
        if text.startswith("{"):
            data = json.loads(text)
        elif "<!DOCTYPE" in text.upper():
            return None
        else:
            data = {child.tag: (child.text or "") for child in ET.fromstring(text)}
    except (ValueError, ET.ParseError):
        return None
    code = data.get("response_code") or data.get("responseCode")
    return {"code": str(code), "success": str(data.get("success", "true")).lower()} if code else None


def fetch_verification(txn, secret, params):
    """Fonepay's own answer for this payment, or None if it could not be reached."""
    values = {"PRN": txn.reference, "PID": txn.merchant_code, "BID": params.get("BC", ""), "AMT": params.get("P_AMT", ""),
              "UID": params.get("UID", "")}
    values["DV"] = sign(secret, values["PID"], values["AMT"], values["PRN"], values["BID"], values["UID"])
    override = os.environ.get("FONEPAY_VERIFY_URL") if settings.DEBUG else None
    url = override or HOSTS[txn.live] + VERIFY_PATH
    try:
        with urlopen(f"{url}?{urlencode(values)}", timeout=15) as response:
            return parse_verification(response.read(20000))
    except Exception:
        log.warning("Fonepay verification failed at %s", url, exc_info=True)
        return None


@transaction.atomic
def record(txn, ref_id):
    """Turns a confirmed transaction into payments, oldest invoice first. Safe to call twice."""
    txn = FonepayTransaction.objects.select_for_update().get(pk=txn.pk)
    if txn.status in ("complete", "refunded"):
        return txn
    left, parts = txn.amount, []
    for invoice, owed in sorted(outstanding_invoices(txn.resident), key=lambda x: (x[0].due_on, x[0].id)):
        if left <= 0:
            break
        parts.append((invoice, min(owed, left)))
        left -= parts[-1][1]
    if left > 0:
        parts.append((None, left))
    for invoice, amount in parts:
        p = Payment.objects.create(organization_id=txn.organization_id, resident=txn.resident, invoice=invoice, amount=amount,
                                   method=Payment.Method.FONEPAY, reference=ref_id or txn.reference)
        LedgerEntry.objects.create(organization_id=txn.organization_id, resident=txn.resident, kind=LedgerEntry.Kind.PAYMENT,
                                   amount=-amount, description="Payment by Fonepay", payment=p, invoice=invoice)
    txn.status, txn.gateway_ref = "complete", ref_id or ""
    txn.save(update_fields=["status", "gateway_ref"])
    staff = User.objects.filter(organization_id=txn.organization_id, role__in=["owner", "accountant"], is_active=True)
    notify.notify_users(txn.organization_id, staff, "payment", f"Fonepay: NPR {money_text(txn.amount)} from {txn.resident.full_name}",
                        body=f"Fonepay trace ID {txn.gateway_ref or txn.reference}.", link="/app/billing", key=f"fonepay:{txn.pk}")
    return txn


def secret_of(account):
    try:
        return _box().decrypt(account.secret.encode()).decode()
    except InvalidToken:
        raise ValidationError({"detail": "Fonepay needs to be set up again by the hostel."})


def _mark(txn, status):
    type(txn).objects.filter(pk=txn.pk).exclude(status="complete").update(status=status)
    txn.refresh_from_db()
    return txn


def confirm(txn, data, secret, on_paid):
    """Settles a transaction from what the browser brought back: a signed reply first, then Fonepay's own answer.

    Works for any model with reference, merchant_code, live, amount, status and callback."""
    sent = data.get("params")
    params = {str(k): str(v) for k, v in sent.items()} if isinstance(sent, dict) else {}
    genuine = bool(params) and params.get("PRN") == txn.reference and params.get("PID") == txn.merchant_code and signed_reply(secret, params)
    if genuine:
        type(txn).objects.filter(pk=txn.pk).update(callback=params)
        txn.callback = params
    params = txn.callback  # only ever a reply that passed the signature check
    if not params:
        return txn
    if params.get("PS", "").lower() != "true":
        return _mark(txn, "failed")
    try:
        asked = Decimal(params.get("R_AMT", "").replace(",", ""))
    except InvalidOperation:
        asked = None
    if asked != txn.amount:
        log.error("Fonepay amount does not match transaction %s: %s", txn.reference, params.get("R_AMT"))
        return txn
    answer = fetch_verification(txn, secret, params)
    if answer is None:
        return _mark(txn, "pending")
    if answer["code"].lower() == "successful" and answer["success"] != "false":
        return on_paid(txn, params.get("UID", "")[:60])
    return _mark(txn, "failed")


def check(txn, data):
    """data is what the browser sent: the parameters Fonepay added to the return address, or a demo confirmation."""
    if txn.reference.startswith("DEMO"):  # never sent to Fonepay
        return record(txn, "DEMO") if data.get("demo_pay") is True and demo_mode() else txn
    if txn.status in ("complete", "refunded"):
        return txn
    account = FonepayAccount.objects.filter(organization_id=txn.organization_id, merchant_code=txn.merchant_code).first()
    if not account:
        return txn
    return confirm(txn, data, secret_of(account), record)


def payment_url(secret, merchant_code, live, reference, amount, back, note):
    values = {"PID": merchant_code, "MD": "P", "PRN": reference, "AMT": money_text(amount), "CRN": "NPR",
              "DT": timezone.localdate().strftime("%m/%d/%Y"), "R1": note, "R2": "N/A", "RU": back}
    values["DV"] = sign(secret, *values.values())  # the order above is the order Fonepay signs
    return f"{HOSTS[live]}{REQUEST_PATH}?{urlencode(values)}"


def txn_data(t):
    return {"reference": t.reference, "amount": t.amount, "status": t.status, "status_label": t.get_status_display(),
            "gateway_ref": t.gateway_ref, "created_at": t.created_at,
            "checkable": bool(t.callback) or t.reference.startswith("DEMO")}


def balance_of(resident):
    rows = LedgerEntry.objects.filter(organization_id=resident.organization_id, resident=resident, kind__in=DUE_KINDS)
    return sum((e.amount for e in rows), Decimal("0"))


def payable(resident):
    """The ledger balance, or the booking payment still needed, whichever is larger."""
    booking = booking_payment(resident.id)
    return max(balance_of(resident), (booking["left"] or 0) if booking else 0), booking


def account_for(org_id):
    if not has_feature(org_id, "billing"):
        return None
    return FonepayAccount.objects.filter(organization_id=org_id, enabled=True).first()


def start_payment(request, r, account, amount):
    secret = secret_of(account)
    demo = demo_mode() and not account.live
    reference = ("DEMO" if demo else "HH") + uuid.uuid4().hex[:20]  # Fonepay allows at most 25 characters
    txn = FonepayTransaction.objects.create(organization_id=r.organization_id, resident=r, amount=amount, reference=reference,
                                            merchant_code=account.merchant_code, live=account.live)
    site = (request.headers.get("Origin") or request.build_absolute_uri("/")).rstrip("/")
    back = f"{site}/app/fonepay/{txn.reference}"
    if demo:
        return Response({"url": back, "demo": True}, status=201)
    return Response({"url": payment_url(secret, account.merchant_code, account.live, reference, amount, back, "Hostel fee")}, status=201)


class PortalFonepayView(PortalView):
    """Residents and their guardians pay the resident's rent."""

    def get(self, request):
        r = self.resident()
        rows = FonepayTransaction.objects.filter(resident=r, organization_id=r.organization_id)
        amount, booking = payable(r)
        return Response({"enabled": bool(account_for(r.organization_id)), "payable": amount, "booking": booking,
                         "unconfirmed": [txn_data(t) for t in rows.exclude(status__in=["complete", "refunded"])[:5]]})

    def post(self, request):
        r = self.resident()
        account = account_for(r.organization_id)
        if not account:
            raise ValidationError({"detail": "This hostel does not take Fonepay payments yet."})
        try:
            amount = serializers.DecimalField(max_digits=12, decimal_places=2).to_internal_value(request.data.get("amount"))
        except serializers.ValidationError:
            raise ValidationError({"amount": "Enter an amount."})
        balance, _ = payable(r)
        if balance < MIN_AMOUNT:
            raise ValidationError({"detail": "There is nothing to pay right now."})
        if not MIN_AMOUNT <= amount <= balance:
            raise ValidationError({"amount": f"Pay between Rs {money_text(MIN_AMOUNT)} and Rs {money_text(balance)}."})
        return start_payment(request, r, account, amount)


class PortalFonepayCheckView(PortalView):
    def post(self, request, reference):
        mine = [r.id for r in self.residents()]
        txn = FonepayTransaction.objects.filter(reference=reference, resident_id__in=mine).select_related("resident").first()
        if not txn:
            raise NotFound("Payment not found.")
        return Response(txn_data(check(txn, request.data)))


class IsStudent(BasePermission):
    def has_permission(self, request, view):
        return bool(request.user.is_authenticated and request.user.role == User.Role.SEEKER)


def free_beds(org_id):
    taken = Admission.objects.filter(organization_id=org_id, status__in=OPEN).values("bed_id")
    return Bed.objects.filter(organization_id=org_id).exclude(id__in=taken).select_related("room__building")


def room_map(org_id):
    """Every room and bed, for the student's bed picker. A taken bed says only that it is taken, never who has it."""
    free = set(free_beds(org_id).values_list("id", flat=True))
    rooms = {}
    beds = Bed.objects.filter(organization_id=org_id).select_related("room__building")
    for bed in beds.order_by("room__building__name", "room__floor", "room__number", "label"):
        room = bed.room
        row = rooms.setdefault(room.id, {"id": room.id, "building": room.building.name, "number": room.number, "floor": room.floor, "beds": []})
        row["beds"].append({"id": bed.id, "label": bed.label, "free": bed.id in free})
    return list(rooms.values())


class BookingPayView(APIView):
    """The first month's fee, paid by an approved student before the hostel admits them. They have no portal yet."""

    permission_classes = [IsStudent]

    def get(self, request):
        b = waiting_booking(request.user)
        if not b:
            return Response({"booking": None})
        payment = booking_payment(b.resident_id)
        rows = FonepayTransaction.objects.filter(resident_id=b.resident_id)
        return Response({"booking": {"hostel": b.organization.name, "hostel_id": str(b.organization_id), **payment},
                         "enabled": bool(account_for(b.organization_id)),
                         "rooms": room_map(b.organization_id), "preferred_bed": b.preferred_bed_id,
                         "unconfirmed": [txn_data(t) for t in rows.exclude(status__in=["complete", "refunded"])[:5]]})

    def post(self, request):
        b = waiting_booking(request.user)
        payment = booking_payment(b.resident_id) if b else None
        if not payment or not payment["left"]:
            raise ValidationError({"detail": "There is nothing to pay right now."})
        account = account_for(b.organization_id)
        if not account:
            raise ValidationError({"detail": "This hostel does not take Fonepay payments yet."})
        # The server sets the amount: the whole of what is left, never a figure from the browser.
        return start_payment(request, b.resident, account, Decimal(max(payment["left"], MIN_AMOUNT)))


class BookingBedView(APIView):
    """The bed an approved student would like. The hostel still chooses when admitting."""

    permission_classes = [IsStudent]

    def post(self, request):
        b = waiting_booking(request.user)
        if not b:
            raise ValidationError({"detail": "You have no approved booking waiting for a bed."})
        wanted = request.data.get("bed")
        bed = None
        if wanted not in (None, ""):
            bed = free_beds(b.organization_id).filter(pk=wanted).first() if str(wanted).isdigit() else None
            if not bed:
                raise ValidationError({"bed": "That bed is no longer free."})
        Booking.objects.filter(pk=b.pk).update(preferred_bed=bed)
        return Response({"preferred_bed": bed.id if bed else None})


class BookingPayCheckView(APIView):
    permission_classes = [IsStudent]

    def post(self, request, reference):
        mine = Booking.objects.filter(student=request.user, status=Booking.Status.APPROVED).values_list("resident_id", flat=True)
        txn = FonepayTransaction.objects.filter(reference=reference, resident_id__in=mine).select_related("resident").first()
        if not txn:
            raise NotFound("Payment not found.")
        return Response(txn_data(check(txn, request.data)))


class IsOwner(BasePermission):
    def has_permission(self, request, view):
        u = request.user
        if not (u.is_authenticated and u.organization_id and u.role == User.Role.OWNER and organization_approved(u)):
            return False
        require(u.organization_id, "billing")
        return True


class SettingsInput(serializers.Serializer):
    merchant_code = serializers.RegexField(r"^[A-Za-z0-9_\-]{3,20}$", error_messages={"invalid": "Enter the merchant code Fonepay gave you."})
    secret_key = serializers.CharField(max_length=200, required=False, allow_blank=True, trim_whitespace=True)
    live = serializers.BooleanField(default=False)
    enabled = serializers.BooleanField(default=True)


class FonepaySettingsView(APIView):
    permission_classes = [IsOwner]

    def _data(self, account):
        if not account:
            return {"configured": False, "merchant_code": "", "live": False, "enabled": False}
        return {"configured": True, "merchant_code": account.merchant_code, "live": account.live, "enabled": account.enabled}

    def get(self, request):
        return Response(self._data(FonepayAccount.objects.filter(organization=request.user.organization).first()))

    def post(self, request):
        data = SettingsInput(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        account = FonepayAccount.objects.filter(organization=request.user.organization).first()
        secret = v.get("secret_key")
        if not secret and (not account or account.merchant_code != v["merchant_code"] or account.live != v["live"]):
            raise ValidationError({"secret_key": "Enter the secret key for this merchant code."})
        account = account or FonepayAccount(organization=request.user.organization)
        account.merchant_code, account.live, account.enabled = v["merchant_code"], v["live"], v["enabled"]
        if secret:
            account.secret = _box().encrypt(secret.encode()).decode()
        account.save()
        return Response(self._data(account))
