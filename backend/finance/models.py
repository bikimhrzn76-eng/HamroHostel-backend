from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from accounts.tenancy import TenantModel
from residents.models import Admission, Resident

DUE_KINDS = ("charge", "payment", "credit", "reversal")  # everything except deposit movements


class Invoice(TenantModel):
    resident = models.ForeignKey(Resident, on_delete=models.PROTECT, related_name="invoices")
    admission = models.ForeignKey(Admission, on_delete=models.PROTECT, null=True, blank=True)
    period = models.DateField()  # first day of the billed month
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    voided = models.BooleanField(default=False)
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-period", "-id"]
        constraints = [models.UniqueConstraint(fields=["admission", "period"], name="one_invoice_per_admission_period")]

    @property
    def due_on(self):
        """Invoices made before due dates existed fall due a week after they were raised."""
        return self.due_date or timezone.localtime(self.created_at).date() + timedelta(days=7)


class Payment(TenantModel):
    class Method(models.TextChoices):
        CASH = "cash", "Cash"
        BANK = "bank", "Bank transfer"
        ESEWA = "esewa", "eSewa"
        KHALTI = "khalti", "Khalti"
        FONEPAY = "fonepay", "Fonepay"
        OTHER = "other", "Other"

    resident = models.ForeignKey(Resident, on_delete=models.PROTECT, related_name="payments")
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, null=True, blank=True, related_name="payments")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    method = models.CharField(max_length=10, choices=Method.choices, default=Method.CASH)
    reference = models.CharField(max_length=80, blank=True)
    received_on = models.DateField(default=timezone.localdate)
    reversed = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-received_on", "-id"]


class LedgerEntry(TenantModel):
    """Append-only. Amounts are from the resident's side: positive means they owe, negative means they paid or are credited.
    Mistakes are corrected with reversal entries, never by editing history."""

    class Kind(models.TextChoices):
        CHARGE = "charge", "Charge"
        PAYMENT = "payment", "Payment"
        CREDIT = "credit", "Credit"
        REVERSAL = "reversal", "Reversal"
        DEPOSIT = "deposit", "Deposit received"
        DEPOSIT_REFUND = "deposit_refund", "Deposit refunded"

    resident = models.ForeignKey(Resident, on_delete=models.PROTECT, related_name="ledger")
    kind = models.CharField(max_length=14, choices=Kind.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    description = models.CharField(max_length=200, blank=True)
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]


class Expense(TenantModel):
    class Category(models.TextChoices):
        FOOD = "food", "Food"
        SALARIES = "salaries", "Salaries"
        UTILITIES = "utilities", "Utilities"
        SUPPLIES = "supplies", "Supplies"
        RENT = "rent", "Premises rent"
        SERVICES = "services", "Services"
        OTHER = "other", "Other"

    date = models.DateField(default=timezone.localdate)
    category = models.CharField(max_length=10, choices=Category.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    description = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date", "-id"]


def outstanding_invoices(resident):
    """[(invoice, amount still owed)], oldest first. Money received without naming an invoice is counted against
    the oldest ones, so a student is never told to pay something the account balance shows as settled."""
    owed = []
    for inv in Invoice.objects.filter(resident=resident, voided=False).prefetch_related("payments").order_by("period", "id"):
        left = inv.amount - sum((p.amount for p in inv.payments.all() if not p.reversed), Decimal("0"))
        if left > 0:
            owed.append([inv, left])
    balance = LedgerEntry.objects.filter(resident=resident, kind__in=DUE_KINDS).aggregate(t=models.Sum("amount"))["t"] or Decimal("0")
    spare = sum((left for _, left in owed), Decimal("0")) - balance
    for row in owed:
        used = max(min(spare, row[1]), Decimal("0"))
        row[1] -= used
        spare -= used
    return [(inv, left) for inv, left in owed if left > 0]


class SalaryRate(TenantModel):
    """What a staff member earns per month, from a given month onwards. A raise is a new row, so past months keep their amount."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="salary_rates")
    from_month = models.DateField()  # first day of the month
    monthly_salary = models.DecimalField(max_digits=10, decimal_places=2)
    pay_day = models.PositiveSmallIntegerField(default=31)  # day of the month; short months use their last day

    class Meta:
        ordering = ["from_month"]
        constraints = [models.UniqueConstraint(fields=["user", "from_month"], name="one_salary_rate_per_month")]


class SalaryPayment(TenantModel):
    class Kind(models.TextChoices):
        SALARY = "salary", "Salary payment"
        ADVANCE = "advance", "Advance"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="salary_payments")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    paid_on = models.DateField(default=timezone.localdate)
    note = models.CharField(max_length=160, blank=True)
    expense = models.ForeignKey(Expense, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-paid_on", "-id"]


class FonepayAccount(models.Model):
    """A hostel's own Fonepay merchant account, so money goes straight to the hostel."""

    organization = models.OneToOneField("accounts.Organization", on_delete=models.CASCADE, related_name="fonepay")
    merchant_code = models.CharField(max_length=60)
    secret = models.TextField()  # encrypted; never sent back to the browser
    live = models.BooleanField(default=False)
    enabled = models.BooleanField(default=True)


class FonepayTransaction(TenantModel):
    """One attempt to pay. It becomes a Payment only after Fonepay itself confirms it."""

    class Status(models.TextChoices):
        STARTED = "started", "Not confirmed yet"
        PENDING = "pending", "Pending at Fonepay"
        COMPLETE = "complete", "Paid"
        FAILED = "failed", "Not paid"
        REFUNDED = "refunded", "Refunded"

    reference = models.CharField(max_length=40, unique=True)  # our PRN, sent to Fonepay
    resident = models.ForeignKey(Resident, on_delete=models.PROTECT, related_name="fonepay_transactions")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    merchant_code = models.CharField(max_length=60)
    live = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.STARTED)
    gateway_ref = models.CharField(max_length=60, blank=True)  # Fonepay's trace ID
    callback = models.JSONField(default=dict, blank=True)  # Fonepay's signed reply, kept so it can be verified again
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
