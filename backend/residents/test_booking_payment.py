import os
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Organization, User
from finance.models import FonepayAccount, FonepayTransaction
from finance.fonepay import _box, record
from residents.models import Admission, Booking, Resident
from structure.models import Bed, Building, Room

PASSWORD = "Str0ng!Pass#1"


class BookingPaymentTests(APITestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Himal", city="Kathmandu")
        self.owner = User.objects.create_user(phone="9812345670", password=PASSWORD, full_name="O", role="owner", organization=self.org)
        self.student = User.objects.create_user(phone="9812345671", password=PASSWORD, full_name="Sita", role="seeker")
        room = Room.objects.create(organization=self.org, building=Building.objects.create(organization=self.org, name="A"), number="1", monthly_rent=6000)
        self.bed = Bed.objects.create(organization=self.org, room=room, label="a")
        self.booking = Booking.objects.create(organization=self.org, student=self.student, offered_amount=5000)

    def as_(self, user):
        self.client.force_authenticate(user)
        return self.client

    def admit(self):
        resident = Booking.objects.get().resident
        return self.as_(self.owner).post("/api/v1/residents/admissions/", {"resident": resident.id, "bed": self.bed.id, "start_date": str(timezone.localdate())})

    def test_approve_pay_then_admit(self):
        FonepayAccount.objects.create(organization=self.org, merchant_code="TESTPID", secret="x")
        r = self.as_(self.owner).post(f"/api/v1/residents/bookings/{self.booking.id}/approve/", {})
        self.assertEqual((r.status_code, r.json()["amount_due"]), (200, 5000), r.content)
        self.assertEqual(self.admit().status_code, 400)
        d = self.as_(self.student).get("/api/v1/finance/booking-payment/").json()
        self.assertEqual(d["booking"]["left"], 5000)
        txn = FonepayTransaction.objects.create(organization=self.org, resident=Resident.objects.get(), amount=2000, reference="a", merchant_code="TESTPID")
        record(txn, "R1")
        self.assertEqual(self.admit().status_code, 400)  # part payment is not enough
        self.assertEqual(self.as_(self.owner).post(f"/api/v1/residents/bookings/{self.booking.id}/remove/").status_code, 400)
        record(FonepayTransaction.objects.create(organization=self.org, resident=Resident.objects.get(), amount=3000, reference="b", merchant_code="TESTPID"), "R2")
        r = self.admit()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["monthly_rent"], "5000.00")

    def test_not_enrolled_until_paid_and_admitted(self):
        self.as_(self.owner).post(f"/api/v1/residents/bookings/{self.booking.id}/approve/", {})
        row = self.as_(self.student).get("/api/v1/public/my-bookings/")
        row = row.json()[0]
        self.assertEqual((row["enrolled"], row["awaiting"], row["payment_left"]), (False, True, 5000))
        self.assertEqual(self.client.get("/api/v1/portal/fonepay/").status_code, 403)
        info = self.client.get("/api/v1/finance/booking-payment/").json()
        self.assertEqual((info["booking"]["left"], info["enabled"]), (5000, False))
        self.assertEqual(self.admit().status_code, 400)  # no Fonepay set up still means no admission without payment
        FonepayAccount.objects.create(organization=self.org, merchant_code="TESTPID", secret=_box().encrypt(b"k").decode())
        r = self.as_(self.student).post("/api/v1/finance/booking-payment/", {"amount": 10})
        self.assertEqual((r.status_code, "AMT=5000&" in r.json()["url"]), (201, True), r.content)
        record(FonepayTransaction.objects.get(), "R1")
        self.assertFalse(self.as_(self.student).get("/api/v1/public/my-bookings/").json()[0]["enrolled"])  # paid, not admitted
        self.assertEqual(self.admit().status_code, 201)
        self.assertTrue(self.as_(self.student).get("/api/v1/public/my-bookings/").json()[0]["enrolled"])
        self.assertEqual(self.client.get("/api/v1/portal/fonepay/").status_code, 200)

    def test_demo_payment_only_in_local_demo_mode(self):
        FonepayAccount.objects.create(organization=self.org, merchant_code="TESTPID", secret=_box().encrypt(b"k").decode())
        self.as_(self.owner).post(f"/api/v1/residents/bookings/{self.booking.id}/approve/", {})
        with override_settings(DEBUG=True), patch.dict(os.environ, {"FONEPAY_DEMO": "1"}):
            r = self.as_(self.student).post("/api/v1/finance/booking-payment/", {})
        ref = FonepayTransaction.objects.get().reference
        self.assertEqual((r.json()["demo"], ref.startswith("DEMO")), (True, True))
        url = f"/api/v1/finance/booking-payment/{ref}/check/"
        for debug, flag in ((False, "1"), (True, "0")):  # deployed, or not switched on
            with override_settings(DEBUG=debug), patch.dict(os.environ, {"FONEPAY_DEMO": flag}):
                self.assertEqual(self.client.post(url, {"demo_pay": True}, format="json").json()["status"], "started")
        with override_settings(DEBUG=True), patch.dict(os.environ, {"FONEPAY_DEMO": "1"}):
            self.assertEqual(self.client.post(url, {"demo_pay": True}, format="json").json()["status"], "complete")
        self.assertEqual(self.admit().status_code, 201)

    def test_approved_student_sees_free_beds_and_picks_one(self):
        url = "/api/v1/finance/booking-payment/"
        self.assertEqual(self.as_(self.student).post(url + "bed/", {"bed": self.bed.id}).status_code, 400)  # not approved yet
        self.as_(self.owner).post(f"/api/v1/residents/bookings/{self.booking.id}/approve/", {})
        rooms = self.as_(self.student).get(url).json()["rooms"]
        self.assertEqual([(r["number"], [b["label"] for b in r["beds"]]) for r in rooms], [("1", ["a"])])
        self.assertTrue(rooms[0]["beds"][0]["free"])
        used = Bed.objects.create(organization=self.bed.organization, room=self.bed.room, label="b")
        neighbour = Resident.objects.create(organization=self.bed.organization, full_name="Hari Private")
        Admission.objects.create(organization=self.bed.organization, resident=neighbour, bed=used, start_date="2026-01-01", monthly_rent=1)
        res = self.client.get(url)
        self.assertEqual([b["free"] for b in res.json()["rooms"][0]["beds"]], [True, False])
        self.assertNotIn("Hari", res.content.decode())  # a taken bed never says who has it
        self.assertEqual(self.client.post(url + "bed/", {"bed": used.id}).status_code, 400)
        other = Organization.objects.create(name="Other", city="Kathmandu")
        room = Room.objects.create(organization=other, building=Building.objects.create(organization=other, name="Z"), number="9", monthly_rent=1)
        theirs = Bed.objects.create(organization=other, room=room, label="z")
        self.assertEqual(self.client.post(url + "bed/", {"bed": theirs.id}).status_code, 400)
        self.assertEqual(self.client.post(url + "bed/", {"bed": self.bed.id}).status_code, 200)
        row = self.as_(self.owner).get("/api/v1/residents/residents/").json()
        row = next(x for x in (row["results"] if isinstance(row, dict) else row) if x["full_name"] != "Hari Private")
        self.assertEqual(row["booking"]["preferred_bed"]["id"], self.bed.id)

    def test_owner_can_ask_an_already_approved_student(self):
        url = f"/api/v1/residents/bookings/{self.booking.id}/"
        self.as_(self.owner).post(url + "approve/", {})
        self.assertEqual(self.client.post(url + "request_payment/", {"amount": 4000}).status_code, 200)
        self.assertEqual(self.admit().status_code, 400)
