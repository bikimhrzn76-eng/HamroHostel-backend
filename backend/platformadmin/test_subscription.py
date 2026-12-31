"""Plans lock features on the server, and a confirmed payment unlocks them."""
from datetime import timedelta
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Organization, User
from finance.models import Payment
from platformadmin.models import Subscription, SubscriptionPayment
from residents.models import Admission, Booking, Resident
from structure.models import Bed, Building, Room

URL = "/api/v1/subscription/"


@override_settings(PLAN_ENFORCEMENT=True, DEBUG=True)
@patch.dict("os.environ", {"FONEPAY_DEMO": "1"})
class SubscriptionTests(APITestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Himal", city="Kathmandu")
        self.owner = User.objects.create_user(phone="9812345671", password="Str0ng!Pass#1", full_name="Owner", organization=self.org)
        self.client.force_authenticate(self.owner)

    def buy(self, plan, months=1):
        res = self.client.post(URL, {"plan": plan, "months": months}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        ref = res.data["url"].rsplit("/", 1)[1]
        return self.client.post(f"{URL}{ref}/check/", {"demo_pay": True}, format="json").data

    def status_of(self, path):
        return self.client.get(f"/api/v1/{path}").status_code

    def test_starter_is_locked_until_paid(self):
        for path in ("finance/invoices/", "operations/complaints/", "food/weekly/", "utilities/meters/", "staff/", "salaries/", "finance/fonepay/"):
            self.assertEqual(self.status_of(path), 403, path)
        for path in ("structure/rooms/", "residents/residents/", "operations/notices/", "operations/events/"):
            self.assertEqual(self.status_of(path), 200, path)
        self.assertEqual(self.buy("basic")["status"], "complete")
        self.assertEqual(self.status_of("finance/invoices/"), 200)
        self.assertEqual(self.status_of("operations/complaints/"), 403)  # that is Growth
        self.buy("professional")
        self.assertEqual(self.status_of("utilities/meters/"), 200)

    def test_starting_a_payment_unlocks_nothing(self):
        res = self.client.post(URL, {"plan": "basic", "months": 1}, format="json")
        ref = res.data["url"].rsplit("/", 1)[1]
        self.client.post(f"{URL}{ref}/check/", {"params": {"PS": "true"}}, format="json")
        self.assertEqual(SubscriptionPayment.objects.get().status, "started")
        self.assertEqual(self.status_of("finance/invoices/"), 403)

    def test_price_comes_from_the_server_and_renewal_adds_on(self):
        self.buy("basic", 3)
        self.assertEqual(SubscriptionPayment.objects.get().amount, 799 * 3)
        first = Subscription.objects.get().period_end
        self.buy("basic")
        self.assertEqual(Subscription.objects.get().period_end, first + timedelta(days=30))

    def test_upgrade_keeps_unused_value_and_downgrade_waits(self):
        self.buy("basic")
        self.buy("growth")
        sub = Subscription.objects.get()
        self.assertEqual(sub.period_end, timezone.localdate() + timedelta(days=30 + 30 * 799 // 1499 - 1))
        self.assertEqual(self.client.post(URL, {"plan": "basic", "months": 1}, format="json").status_code, 400)

    def test_lapsed_plan_locks_again(self):
        self.buy("growth")
        Subscription.objects.update(period_end=timezone.localdate() - timedelta(days=1))
        self.assertEqual(self.status_of("operations/complaints/"), 403)
        self.assertEqual(self.client.get(URL).data["expired"], "Growth")

    def test_only_the_owner_pays(self):
        manager = User.objects.create_user(phone="9812345672", password="Str0ng!Pass#1", full_name="M", role="manager", organization=self.org)
        self.client.force_authenticate(manager)
        self.assertEqual(self.client.post(URL, {"plan": "basic"}, format="json").status_code, 403)

    def test_resident_limit_and_fee_received_on_starter(self):
        building = Building.objects.create(organization=self.org, name="A")
        room = Room.objects.create(organization=self.org, building=building, number="1", monthly_rent=5000)
        beds = [Bed.objects.create(organization=self.org, room=room, label=str(i)) for i in range(11)]
        for i, bed in enumerate(beds[:9]):
            r = Resident.objects.create(organization=self.org, full_name=f"R{i}")
            Admission.objects.create(organization=self.org, resident=r, bed=bed, start_date="2026-01-01", monthly_rent=1)
        student = User.objects.create_user(phone="9812345673", password="Str0ng!Pass#1", full_name="S", role="seeker")
        tenth = Resident.objects.create(organization=self.org, full_name="Ten")
        booking = Booking.objects.create(organization=self.org, student=student, resident=tenth, status="approved", amount_due=4000)
        admit = lambda r, bed: self.client.post("/api/v1/residents/admissions/", {"resident": r.id, "bed": bed.id, "start_date": "2026-01-01"}, format="json")
        self.assertEqual(admit(tenth, beds[9]).status_code, 400)  # not paid
        self.assertEqual(self.client.post(f"/api/v1/residents/bookings/{booking.id}/fee_received/").status_code, 200)
        self.assertEqual(Payment.objects.get().amount, 4000)
        self.assertEqual(admit(tenth, beds[9]).status_code, 201)
        over = admit(Resident.objects.create(organization=self.org, full_name="Eleven"), beds[10])
        self.assertEqual(over.status_code, 400)
        self.assertIn("10 residents", str(over.data))
