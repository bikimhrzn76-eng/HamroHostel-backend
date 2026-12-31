"""The admin sets up Fonepay, sees what hostels paid, and records money taken by hand."""
from datetime import timedelta
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Organization, User
from operations.models import Notification
from platformadmin import billing
from platformadmin.models import PlatformFonepay, Subscription, SubscriptionPayment

SETUP, LIST = "/api/v1/platform/fonepay/", "/api/v1/platform/payments/"


@override_settings(PLAN_ENFORCEMENT=True)
@patch.dict("os.environ", {"FONEPAY_DEMO": "0", "FONEPAY_PLATFORM_PID": "", "FONEPAY_PLATFORM_SECRET": ""})
class AdminPaymentTests(APITestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Himal", city="Kathmandu")
        self.owner = User.objects.create_user(phone="9812345671", password="Str0ng!Pass#1", full_name="Owner", organization=self.org, role="owner")
        self.admin = User.objects.create_user(phone="9812345672", password="Str0ng!Pass#1", full_name="Admin", role="super_admin")
        self.client.force_authenticate(self.admin)

    def record(self, **extra):
        return self.client.post(LIST, {"organization": str(self.org.id), "plan": "growth", "months": 3, "method": "cash", **extra}, format="json")

    def test_only_the_admin_gets_in(self):
        self.client.force_authenticate(self.owner)
        for res in (self.client.get(SETUP), self.client.post(SETUP, {}), self.client.get(LIST), self.record()):
            self.assertEqual(res.status_code, 403)
        self.assertEqual(SubscriptionPayment.objects.count(), 0)

    def test_saved_account_is_encrypted_and_never_sent_back(self):
        self.assertFalse(self.client.get(SETUP).data["ready"])
        self.assertEqual(self.client.post(SETUP, {"merchant_code": "HH01"}, format="json").status_code, 400)  # secret needed
        res = self.client.post(SETUP, {"merchant_code": "HH01", "secret_key": "s3cret", "live": False, "enabled": True}, format="json")
        self.assertTrue(res.data["ready"])
        self.assertNotIn("s3cret", str(res.data) + PlatformFonepay.objects.get().secret)
        self.assertEqual(billing.merchant(), ("HH01", "s3cret", False))
        self.client.post(SETUP, {"merchant_code": "HH01", "enabled": False}, format="json")
        self.assertIsNone(billing.merchant())

    def test_recording_cash_starts_the_plan_and_adds_up(self):
        res = self.record(note="Receipt 12")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(SubscriptionPayment.objects.get().amount, 1499 * 3)
        self.assertEqual(Subscription.objects.get().plan, "growth")
        data = self.client.get(LIST).data
        self.assertEqual(data["summary"]["total"], 1499 * 3)
        self.assertEqual(data["summary"]["this_month"], 1499 * 3)
        self.assertEqual(data["summary"]["paying"], 1)
        self.assertEqual((data["hostels"][0]["count"], data["hostels"][0]["total"]), (1, 1499 * 3))
        self.assertEqual(self.record(plan="basic").status_code, 400)  # no downgrade mid-plan

    def test_due_soon_and_reminder(self):
        Subscription.objects.create(organization=self.org, plan="basic", status="active", period_end=timezone.localdate() + timedelta(days=3))
        self.assertEqual(self.client.get(LIST).data["due"][0]["days_left"], 3)
        self.assertEqual(self.client.post(f"{LIST}remind/{self.org.id}/").status_code, 200)
        self.assertIn("ends soon", Notification.objects.get(user=self.owner).title)
