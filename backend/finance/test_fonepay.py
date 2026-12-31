import hashlib
import hmac
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Organization, User
from finance.fonepay import parse_verification
from finance.models import FonepayAccount, FonepayTransaction, Invoice, LedgerEntry, Payment, outstanding_invoices
from residents.models import Admission, Resident
from structure.models import Bed, Building, Room

PASSWORD, SECRET = "Str0ng!Pass#1", "test-secret"


def dv(text):
    return hmac.new(SECRET.encode(), text.encode(), hashlib.sha512).hexdigest()


class FonepayTests(APITestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Himal", city="Kathmandu")
        self.owner = self.user("9812345670", "owner")
        self.student = self.user("9812345671", "resident")
        self.resident = Resident.objects.create(organization=self.org, full_name="Sita", phone="9800000001", user=self.student)
        room = Room.objects.create(organization=self.org, building=Building.objects.create(organization=self.org, name="A"), number="1", monthly_rent=5000)
        bed = Bed.objects.create(organization=self.org, room=room, label="a")
        adm = Admission.objects.create(organization=self.org, resident=self.resident, bed=bed, status="active",
                                       start_date=timezone.localdate(), monthly_rent=5000)
        for month in (1, 2):
            inv = Invoice.objects.create(organization=self.org, resident=self.resident, admission=adm, amount=5000,
                                         period=timezone.localdate().replace(month=month, day=1))
            LedgerEntry.objects.create(organization=self.org, resident=self.resident, kind="charge", amount=5000, invoice=inv)

    def user(self, phone, role):
        return User.objects.create_user(phone=phone, password=PASSWORD, full_name=role, role=role, organization=self.org)

    def as_(self, user):
        self.client.force_authenticate(user)
        return self.client

    def setup_account(self):
        r = self.as_(self.owner).post("/api/v1/finance/fonepay/", {"merchant_code": "TESTPID", "secret_key": SECRET}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertNotIn(SECRET, r.content.decode())
        self.assertNotIn(SECRET, FonepayAccount.objects.get().secret)

    def start(self, amount="7000"):
        r = self.as_(self.student).post("/api/v1/portal/fonepay/", {"amount": amount}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        url = urlparse(r.json()["url"])
        return url, {k: v[0] for k, v in parse_qs(url.query).items()}

    def reply(self, prn, **changes):
        p = {"PRN": prn, "PID": "TESTPID", "PS": "true", "RC": "successful", "UID": "99", "BC": "NICENPKA", "INI": "98",
             "P_AMT": "7000", "R_AMT": "7000", **changes}
        p["DV"] = dv(",".join(p.values())).upper()
        return p

    def test_request_is_signed(self):
        self.setup_account()
        url, q = self.start()
        self.assertEqual((url.netloc, url.path), ("dev-clientapi.fonepay.com", "/api/merchantRequest"))
        self.assertLessEqual(len(q["PRN"]), 25)
        self.assertEqual(q["DV"], dv(",".join(q[k] for k in ("PID", "MD", "PRN", "AMT", "CRN", "DT", "R1", "R2", "RU"))))

    def test_recorded_only_when_signed_and_verified_and_only_once(self):
        self.setup_account()
        _, q = self.start()
        check = f"/api/v1/portal/fonepay/{q['PRN']}/check/"
        good = self.reply(q["PRN"])
        yes = {"code": "successful", "success": "true"}
        with patch("finance.fonepay.fetch_verification", return_value=yes) as verify:
            for bad in ({}, {**good, "DV": "00"}, {**good, "R_AMT": "10"}, self.reply("HHother"), self.reply(q["PRN"], PID="X")):
                self.client.post(check, {"params": bad}, format="json")
            verify.assert_not_called()
        self.assertEqual(Payment.objects.count(), 0)
        with patch("finance.fonepay.fetch_verification", return_value=None):  # Fonepay unreachable: kept for later
            r = self.client.post(check, {"params": good}, format="json").json()
        self.assertEqual((r["status"], r["checkable"]), ("pending", True))
        with patch("finance.fonepay.fetch_verification", return_value=yes):
            self.assertEqual(self.client.post(check, {}, format="json").json()["status"], "complete")
            self.client.post(check, {"params": good}, format="json")
        self.assertEqual(sorted(Payment.objects.values_list("amount", flat=True)), [2000, 5000])
        self.assertEqual([left for _, left in outstanding_invoices(self.resident)], [3000])

    def test_refused_and_cancelled(self):
        self.setup_account()
        _, q = self.start()
        check = f"/api/v1/portal/fonepay/{q['PRN']}/check/"
        r = self.client.post(check, {"params": self.reply(q["PRN"], PS="false", RC="cancel")}, format="json")
        self.assertEqual(r.json()["status"], "failed")
        with patch("finance.fonepay.fetch_verification", return_value={"code": "failed", "success": "false"}):
            self.assertEqual(self.client.post(check, {"params": self.reply(q["PRN"])}, format="json").json()["status"], "failed")
        self.assertEqual(Payment.objects.count(), 0)

    def test_reads_xml_answer(self):
        xml = b"<response><response_code>successful</response_code><success>true</success></response>"
        self.assertEqual(parse_verification(xml), {"code": "successful", "success": "true"})
        for junk in (b"<html>down", b'<!DOCTYPE x [<!ENTITY a "b">]><x/>', b"<response/>"):
            self.assertIsNone(parse_verification(junk))

    def test_limits(self):
        self.assertEqual(self.as_(self.student).post("/api/v1/portal/fonepay/", {"amount": "100"}, format="json").status_code, 400)  # not set up
        self.setup_account()
        for amount in ("5", "10001", "abc"):
            self.assertEqual(self.as_(self.student).post("/api/v1/portal/fonepay/", {"amount": amount}, format="json").status_code, 400, amount)
        self.assertEqual(self.as_(self.student).get("/api/v1/finance/fonepay/").status_code, 403)
        self.assertEqual(FonepayTransaction.objects.count(), 0)
