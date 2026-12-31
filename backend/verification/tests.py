import tempfile
from datetime import timedelta
from unittest import mock

from django.core.cache import cache

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from .models import ContactVerification, Document

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64
PASSWORD = "Str0ng!Pass#1"
V = "/api/v1/verification"
HOSTEL = {"name": "Himal Boys Hostel", "hostel_type": "boys", "province": "bagmati", "district": "Kathmandu", "municipality": "Kathmandu",
          "ward": 10, "address": "Baneshwor", "latitude": "27.688000", "longitude": "85.335000", "capacity": 40}
BUSINESS = {"role": "owner", "business_registered": True, "registration_number": "REG-123", "issuing_authority": "Company Registrar",
            "registration_date": "2020-01-15", "has_pan": True, "pan_number": "123456789"}


def png(name="id.png", data=PNG):
    return SimpleUploadedFile(name, data, content_type="image/png")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class OwnerVerificationTests(APITestCase):
    def setUp(self):
        cache.clear()  # reset the login and OTP rate limits between tests

    def signup(self, phone="9812345678", email="owner@example.com"):
        client = self.client_class()
        r = client.post("/api/v1/auth/register/", {"full_name": "Sita Sharma", "phone": phone, "email": email,
                                                    "password": PASSWORD, "confirm_password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")
        return client, User.objects.get(phone=f"+977{phone}")

    def fill_in(self, client, user, verify_contacts=True):
        if verify_contacts:
            for channel in ("phone", "email"):
                ContactVerification.objects.update_or_create(user=user, channel=channel, defaults={"target": "x", "verified_at": timezone.now()})
        self.assertEqual(client.patch(f"{V}/application/hostel/", HOSTEL, format="json").status_code, 200)
        self.assertEqual(client.patch(f"{V}/application/business/", BUSINESS, format="json").status_code, 200)
        for kind in ("citizenship_front", "citizenship_back", "business_registration", "pan_certificate"):
            r = client.post(f"{V}/documents/", {"kind": kind, "file": png()}, format="multipart")
            self.assertEqual(r.status_code, 201, r.content)

    def submit(self, client):
        return client.post(f"{V}/submit/", {"accept_terms": True}, format="json")

    def admin(self):
        User.objects.create_superuser(phone="+9779800000000", password=PASSWORD, full_name="Admin")
        client = self.client_class()
        r = client.post("/api/v1/auth/login/", {"identifier": "9800000000", "password": PASSWORD}, format="json")
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")
        return client

    def test_signup_creates_a_draft_and_locks_management_features(self):
        client, _ = self.signup()
        self.assertEqual(client.get(f"{V}/application/").data["status"], "draft")
        self.assertEqual(client.get("/api/v1/structure/rooms/").status_code, 403)

    def test_duplicate_phone_and_email_are_rejected(self):
        self.signup()
        r = self.client.post("/api/v1/auth/register/", {"full_name": "X", "phone": "9812345678", "email": "owner@example.com",
                                                         "password": PASSWORD, "confirm_password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("phone", r.data)
        self.assertIn("email", r.data)

    def test_otp_cooldown_attempt_limit_and_success(self):
        client, user = self.signup()
        with mock.patch("verification.otp.generate_code", return_value="123456"):
            self.assertEqual(client.post(f"{V}/otp/send/", {"channel": "phone"}, format="json").status_code, 200)
            self.assertEqual(client.post(f"{V}/otp/send/", {"channel": "phone"}, format="json").status_code, 429)  # 60 second cooldown
            for _ in range(5):
                self.assertEqual(client.post(f"{V}/otp/verify/", {"channel": "phone", "code": "000000"}, format="json").status_code, 400)
            self.assertEqual(client.post(f"{V}/otp/verify/", {"channel": "phone", "code": "123456"}, format="json").status_code, 400)  # locked
            ContactVerification.objects.filter(user=user).update(last_sent_at=timezone.now() - timedelta(seconds=61))
            self.assertEqual(client.post(f"{V}/otp/send/", {"channel": "phone"}, format="json").status_code, 200)
            self.assertEqual(client.post(f"{V}/otp/verify/", {"channel": "phone", "code": "123456"}, format="json").status_code, 200)
        cv = ContactVerification.objects.get(user=user, channel="phone")
        self.assertIsNotNone(cv.verified_at)
        self.assertEqual(cv.code_hash, "")

    def test_expired_code_is_refused(self):
        client, user = self.signup()
        with mock.patch("verification.otp.generate_code", return_value="123456"):
            client.post(f"{V}/otp/send/", {"channel": "email"}, format="json")
        ContactVerification.objects.filter(user=user).update(expires_at=timezone.now() - timedelta(minutes=1))
        r = client.post(f"{V}/otp/verify/", {"channel": "email", "code": "123456"}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_upload_validation(self):
        client, _ = self.signup()
        post = lambda f: client.post(f"{V}/documents/", {"kind": "citizenship_front", "file": f}, format="multipart")  # noqa: E731
        self.assertEqual(post(SimpleUploadedFile("id.txt", b"hello")).status_code, 400)  # wrong type
        self.assertEqual(post(png("fake.png", b"this is not an image")).status_code, 400)  # wrong signature
        self.assertEqual(post(png("big.png", PNG + b"0" * (5 * 1024 * 1024))).status_code, 400)  # over 5 MB
        self.assertEqual(post(png()).status_code, 201)

    @override_settings(REQUIRE_CONTACT_VERIFICATION=True)
    def test_cannot_submit_until_everything_is_done(self):
        client, _ = self.signup()
        r = self.submit(client)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Mobile number verified", r.data["missing"])

    def test_contact_verification_is_off_by_default(self):
        client, _ = self.signup()
        state = client.get(f"{V}/application/").data
        self.assertFalse(state["contact_verification_required"])
        self.assertNotIn("mobile", [i["key"] for i in state["checklist"]])
        self.assertNotIn("email", [i["key"] for i in state["checklist"]])
        r = self.submit(client)
        self.assertEqual(r.status_code, 400)  # still blocked by the real gaps
        self.assertNotIn("Mobile number verified", r.data["missing"])
        self.assertNotIn("Email verified", r.data["missing"])

    def test_owner_can_submit_without_verifying_mobile_or_email(self):
        client, user = self.signup()
        self.fill_in(client, user, verify_contacts=False)
        self.assertFalse(ContactVerification.objects.filter(user=user, verified_at__isnull=False).exists())
        r = self.submit(client)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["status"], "pending")
        self.assertTrue(r.data["reference_id"].startswith("HH-"))

    def test_admin_can_approve_an_application_that_was_never_verified(self):
        client, user = self.signup()
        self.fill_in(client, user, verify_contacts=False)
        app_id = self.submit(client).data["id"]
        admin = self.admin()
        detail = admin.get(f"{V}/admin/applications/{app_id}/").data
        self.assertNotIn("Mobile number verified", detail["blockers"])
        self.assertNotIn("Email verified", detail["blockers"])
        self.assertTrue(detail["blockers"])  # only the unreviewed documents remain
        self.assertFalse(detail["contact_verification_required"])
        for doc in detail["documents"]:
            if doc["id"]:
                admin.post(f"{V}/admin/applications/{app_id}/documents/{doc['id']}/review/", {"decision": "approve"}, format="json")
        done = admin.post(f"{V}/admin/applications/{app_id}/decision/", {"decision": "approve"}, format="json")
        self.assertEqual(done.status_code, 200, done.content)

    @override_settings(REQUIRE_CONTACT_VERIFICATION=True)
    def test_verification_can_be_switched_back_on(self):
        client, user = self.signup()
        self.fill_in(client, user, verify_contacts=False)
        state = client.get(f"{V}/application/").data
        self.assertTrue(state["contact_verification_required"])
        self.assertIn("mobile", [i["key"] for i in state["checklist"]])
        r = self.submit(client)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Mobile number verified", r.data["missing"])
        self.assertIn("Email verified", r.data["missing"])
        for channel in ("phone", "email"):
            ContactVerification.objects.update_or_create(user=user, channel=channel, defaults={"target": "x", "verified_at": timezone.now()})
        self.assertEqual(self.submit(client).status_code, 200)

    def test_admin_approval_unlocks_the_workspace(self):
        client, user = self.signup()
        self.fill_in(client, user)
        admin = self.admin()
        r = self.submit(client)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.data["reference_id"].startswith("HH-"))
        self.assertEqual(client.patch(f"{V}/application/hostel/", {"address": "Elsewhere"}, format="json").status_code, 403)  # locked while in review
        app_id = r.data["id"]
        self.assertEqual(admin.post(f"{V}/admin/applications/{app_id}/decision/", {"decision": "approve"}, format="json").status_code, 400)
        for doc in admin.get(f"{V}/admin/applications/{app_id}/").data["documents"]:
            if doc["id"]:
                ok = admin.post(f"{V}/admin/applications/{app_id}/documents/{doc['id']}/review/", {"decision": "approve"}, format="json")
                self.assertEqual(ok.status_code, 200, ok.content)
        done = admin.post(f"{V}/admin/applications/{app_id}/decision/", {"decision": "approve"}, format="json")
        self.assertEqual(done.status_code, 200, done.content)
        self.assertEqual(client.get("/api/v1/structure/rooms/").status_code, 200)
        self.assertIn("applied for verification", admin.get("/api/v1/notifications/").data["items"][0]["title"])
        self.assertEqual(client.get("/api/v1/notifications/").data["items"][0]["title"], "Your hostel is verified and listed")

    def test_rejected_document_must_be_replaced_before_resubmitting(self):
        client, user = self.signup()
        self.fill_in(client, user)
        app_id = self.submit(client).data["id"]
        admin = self.admin()
        doc = next(d for d in admin.get(f"{V}/admin/applications/{app_id}/").data["documents"] if d["kind"] == "citizenship_front")
        self.assertEqual(admin.post(f"{V}/admin/applications/{app_id}/documents/{doc['id']}/review/", {"decision": "reject"}, format="json").status_code, 400)  # needs a reason
        admin.post(f"{V}/admin/applications/{app_id}/documents/{doc['id']}/review/", {"decision": "reject", "comment": "Photo is blurry"}, format="json")
        admin.post(f"{V}/admin/applications/{app_id}/decision/", {"decision": "request_action", "comment": "Replace the blurry photo"}, format="json")
        self.assertEqual(self.submit(client).status_code, 400)
        self.assertEqual(client.post(f"{V}/documents/", {"kind": "citizenship_front", "file": png()}, format="multipart").status_code, 201)
        self.assertEqual(Document.objects.get(kind="citizenship_front").status, "pending")
        self.assertEqual(self.submit(client).data["status"], "pending")

    def test_documents_are_private(self):
        a, user_a = self.signup()
        b, _ = self.signup("9823456789", "other@example.com")
        doc_id = a.post(f"{V}/documents/", {"kind": "citizenship_front", "file": png()}, format="multipart") and Document.objects.get().id
        self.assertEqual(a.get(f"{V}/files/document/{doc_id}/").status_code, 200)
        self.assertEqual(b.get(f"{V}/files/document/{doc_id}/").status_code, 404)
        self.assertEqual(self.client_class().get(f"{V}/files/document/{doc_id}/").status_code, 401)
