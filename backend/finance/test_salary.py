from datetime import date, timedelta
from unittest.mock import patch

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Organization, User
from finance.models import Expense
from finance.salary import statement
from operations.models import Notice

PASSWORD = "Str0ng!Pass#1"


class StaffTests(APITestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Himal", city="Kathmandu")
        self.owner = self.user("9812345670", "owner")
        self.warden = self.user("9812345671", "warden")
        self.cook = self.user("9812345672", "cook")

    def user(self, phone, role, org=None):
        return User.objects.create_user(phone=phone, password=PASSWORD, full_name=role, role=role, organization=org or self.org)

    def as_(self, user):
        self.client.force_authenticate(user)
        return self.client

    def test_login_pages_are_separate(self):
        student = User.objects.create_user(phone="9812345679", password=PASSWORD, full_name="S", role="seeker")
        for user, own in ((self.owner, "hostel"), (self.warden, "staff"), (student, "student")):
            for portal in ("hostel", "staff", "student"):
                from django.core.cache import cache
                cache.clear()
                r = self.client.post("/api/v1/auth/login/", {"identifier": user.phone, "password": PASSWORD, "portal": portal}, format="json")
                self.assertEqual(r.status_code == 200, portal == own, (user.role, portal, r.content))

    def test_statement(self):
        today = date(2026, 12, 25)
        url = f"/api/v1/salaries/{self.warden.id}/"
        self.assertEqual(self.as_(self.owner).post(url + "rate/", {"monthly_salary": 20000, "pay_day": 31, "from_month": "2026-10"}).status_code, 200)
        self.client.post(url + "payments/", {"kind": "salary", "amount": 20000, "paid_on": "2026-11-01"})
        advance = self.client.post(url + "payments/", {"kind": "advance", "amount": 5000, "paid_on": "2026-11-15"}).json()
        s = statement(self.warden, today)
        self.assertEqual((s["salary"], s["advance"], s["paid"], s["balance"]), (40000, 5000, 20000, 15000))
        self.assertEqual(s["next_pay_date"], date(2026, 12, 31))
        self.assertEqual([(m["month"].month, m["paid"], m["left"]) for m in s["months"]], [(11, False, 15000), (10, True, 0)])
        self.assertEqual(Expense.objects.count(), 2)
        self.assertEqual(self.client.delete(url + f"payments/{advance['id']}/").status_code, 204)
        self.assertEqual(Expense.objects.count(), 1)

    def test_who_can_see_what(self):
        now = timezone.now()
        Notice.objects.create(organization=self.org, title="plain", body="b", publish_at=now - timedelta(hours=1))
        Notice.objects.create(organization=self.org, title="pinned", body="b", pinned=True, publish_at=now - timedelta(days=1))
        Notice.objects.create(organization=self.org, title="private", body="b", audience="students", publish_at=now)
        Notice.objects.create(organization=self.org, title="later", body="b", publish_at=now + timedelta(days=1))
        d = self.as_(self.cook).get("/api/v1/staff-portal/dashboard/").json()
        self.assertEqual([n["title"] for n in d["notices"]], ["pinned", "plain"])
        self.assertFalse(d["salary"]["configured"])
        self.assertEqual(self.as_(self.owner).get("/api/v1/staff-portal/dashboard/").status_code, 403)
        self.assertEqual(self.as_(self.warden).get("/api/v1/salaries/").status_code, 403)
        other = Organization.objects.create(name="Other", city="Pokhara")
        stranger = self.user("9812345673", "owner", other)
        self.assertEqual(self.as_(stranger).post(f"/api/v1/salaries/{self.warden.id}/payments/", {"kind": "salary", "amount": 1}).status_code, 404)
