from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Organization, User
from operations.models import Visitor
from residents.models import Resident
from verification.models import HostelProfile

PASSWORD = "Str0ng!Pass#1"
STAFF_URL = "/api/v1/operations/passes/"
MINE = "/api/v1/portal/passes/"


class PassTests(APITestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Himal", city="Kathmandu")
        self.warden = self.user("9812345671", "warden", self.org)
        self.student = self.user("9812345672", "resident", self.org)
        self.resident = Resident.objects.create(organization=self.org, full_name="Sita", phone="9800000001", user=self.student)
        other = Organization.objects.create(name="Other", city="Pokhara")
        self.stranger = self.user("9812345673", "owner", other)

    def user(self, phone, role, org):
        return User.objects.create_user(phone=phone, password=PASSWORD, full_name=role, role=role, organization=org)

    def as_(self, user):
        self.client.force_authenticate(user)
        return self.client

    def ask(self, **extra):
        body = {"visitor_name": "Aama", "phone": "9841000000", "visit_date": str(timezone.localdate()), **extra}
        return self.as_(self.student).post(MINE, body, format="json")

    def scan(self, user, token, action):
        return self.as_(user).post(STAFF_URL + "scan/", {"token": token, "action": action}, format="json")

    def test_request_approve_scan_once(self):
        r = self.ask()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.json()["state"], r.json()["token"]), ("pending", None))
        self.assertEqual(self.as_(self.student).post(f"{STAFF_URL}{r.json()['id']}/approve/").status_code, 403)
        token = self.as_(self.warden).post(f"{STAFF_URL}{r.json()['id']}/approve/").json()["token"]
        self.assertEqual(self.as_(self.stranger).get(f"{STAFF_URL}scan/?token={token}").status_code, 404)
        self.assertEqual(self.scan(self.stranger, token, "check_in").status_code, 404)
        self.assertEqual(self.scan(self.student, token, "check_in").status_code, 403)
        self.assertEqual(self.scan(self.warden, token, "check_out").status_code, 400)
        self.assertEqual(self.scan(self.warden, token, "check_in").json()["state"], "inside")
        self.assertEqual(self.scan(self.warden, token, "check_in").status_code, 400)
        self.assertEqual(self.scan(self.warden, token, "check_out").json()["state"], "used")
        self.assertEqual(self.scan(self.warden, token, "check_in").status_code, 400)
        self.assertEqual(Visitor.objects.count(), 1)

    def test_dates_cancel_and_bad_codes(self):
        self.assertEqual(self.ask(visit_date=str(timezone.localdate() - timedelta(days=1))).status_code, 400)
        later = self.as_(self.warden).post(STAFF_URL, {"resident": self.resident.id, "visitor_name": "B",
                                                      "visit_date": str(timezone.localdate() + timedelta(days=2))}).json()
        self.assertEqual(later["state"], "approved")  # staff passes need no second approval
        self.assertEqual(self.scan(self.warden, later["token"], "check_in").status_code, 400)  # wrong day
        self.assertEqual(self.as_(self.student).post(f"{MINE}{later['id']}/cancel/").json()["state"], "cancelled")
        self.assertEqual(self.scan(self.warden, later["token"], "check_in").status_code, 400)
        self.assertEqual(self.as_(self.warden).get(STAFF_URL + "scan/?token=nonsense").status_code, 404)

    def test_pass_logo_is_only_the_residents_own_hostel(self):
        url = "/api/v1/portal/pass-logo/"
        self.assertEqual(self.as_(self.student).get(url).status_code, 404)  # none uploaded yet
        HostelProfile.objects.create(organization=self.org, logo=SimpleUploadedFile("logo.png", b"\x89PNG\r\n\x1a\n"))
        res = self.as_(self.student).get(url)
        self.assertEqual((res.status_code, res["Content-Type"]), (200, "image/png"))
        res.close()
        self.assertEqual(self.as_(self.stranger).get(url).status_code, 403)
