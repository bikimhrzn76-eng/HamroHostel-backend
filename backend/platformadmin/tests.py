import tempfile
from datetime import timedelta  # noqa: F401

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase

from accounts.models import Organization, User

PASSWORD = "Str0ng!Pass#1"
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class PlatformAdminTests(APITestCase):
    def setUp(self):
        cache.clear()  # reset the login rate limit
        self.org = Organization.objects.create(name="Himal Hostel", city="Kathmandu")
        self.owner = User.objects.create_user(phone="+9779811111111", password=PASSWORD, full_name="Owner One", role="owner", organization=self.org)
        self.admin_user = User.objects.create_superuser(phone="+9779800000000", password=PASSWORD, full_name="Admin")

    def login(self, phone):
        client = self.client_class()
        r = client.post("/api/v1/auth/login/", {"identifier": phone, "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")
        return client

    def test_only_admins_reach_platform_endpoints(self):
        owner, admin = self.login("9811111111"), self.login("9800000000")
        for path in ("overview", "users", "plans", "audit", "support", "system"):
            self.assertEqual(owner.get(f"/api/v1/platform/{path}/").status_code, 403, path)
            self.assertEqual(admin.get(f"/api/v1/platform/{path}/").status_code, 200, path)

    def test_deactivating_a_user_blocks_login_and_is_audited(self):
        admin = self.login("9800000000")
        self.assertEqual(admin.post(f"/api/v1/platform/users/{self.admin_user.id}/active/", {"active": False}, format="json").status_code, 400)  # not yourself
        self.assertEqual(admin.post(f"/api/v1/platform/users/{self.owner.id}/active/", {"active": False}, format="json").status_code, 200)
        r = self.client.post("/api/v1/auth/login/", {"identifier": "9811111111", "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 401)
        actions = [e["action"] for e in admin.get("/api/v1/platform/audit/").data["results"]]
        self.assertIn("user_deactivated", actions)

    def test_plan_change_is_visible_to_the_owner(self):
        admin, owner = self.login("9800000000"), self.login("9811111111")
        self.assertEqual(owner.get("/api/v1/plan/").data["code"], "starter")
        r = admin.post(f"/api/v1/platform/plans/{self.org.id}/", {"plan": "growth", "status": "active"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(owner.get("/api/v1/plan/").data["residents_limit"], 75)
        self.assertEqual(admin.post(f"/api/v1/platform/plans/{self.org.id}/", {"plan": "gold"}, format="json").status_code, 400)

    def test_support_ticket_conversation(self):
        admin, owner = self.login("9800000000"), self.login("9811111111")
        t = owner.post("/api/v1/support/tickets/", {"subject": "Document rejected", "category": "verification", "message": "Why?"}, format="json")
        self.assertEqual(t.status_code, 201, t.content)
        tid = t.data["id"]
        self.assertEqual(admin.get("/api/v1/platform/support/").data["count"], 1)
        admin.post(f"/api/v1/platform/support/{tid}/reply/", {"body": "Please upload a clearer photo."}, format="json")
        thread = owner.get(f"/api/v1/support/tickets/{tid}/").data
        self.assertEqual([m["from_admin"] for m in thread["thread"]], [False, True])
        self.assertEqual(thread["status"], "in_progress")
        admin.post(f"/api/v1/platform/support/{tid}/status/", {"status": "resolved"}, format="json")
        self.assertEqual(owner.post(f"/api/v1/support/tickets/{tid}/reply/", {"body": "Thanks, one more thing"}, format="json").data["status"], "open")

    def test_hostel_logo_is_visible_inside_that_hostel_only(self):
        owner = self.login("9811111111")
        up = owner.post("/api/v1/hostel/logo/", {"file": SimpleUploadedFile("logo.png", PNG, content_type="image/png")}, format="multipart")
        self.assertEqual(up.status_code, 201, up.content)
        self.assertTrue(owner.get("/api/v1/auth/me/").data["organization"]["has_logo"])
        User.objects.create_user(phone="+9779822222222", password=PASSWORD, full_name="Warden", role="warden", organization=self.org)
        other_org = Organization.objects.create(name="Other", city="Pokhara")
        User.objects.create_user(phone="+9779833333333", password=PASSWORD, full_name="Other Owner", role="owner", organization=other_org)
        self.assertEqual(self.login("9822222222").get(f"/api/v1/verification/files/logo/{self.org.id}/").status_code, 200)
        self.assertEqual(self.login("9833333333").get(f"/api/v1/verification/files/logo/{self.org.id}/").status_code, 404)
