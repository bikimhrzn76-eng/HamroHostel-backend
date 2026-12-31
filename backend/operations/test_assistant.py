import os
from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Organization, User
from finance.models import Invoice, LedgerEntry
from residents.models import Admission, Resident
from structure.models import Bed, Building, Room

URL = "/api/v1/operations/assistant/"


class AssistantTests(APITestCase):
    def setUp(self):
        self.org, self.owner = self.hostel("Himal", "9812345670", "Ram Thapa")
        self.other, _ = self.hostel("Other", "9812345671", "Secret Person")

    def hostel(self, name, phone, student):
        org = Organization.objects.create(name=name, city="Kathmandu")
        owner = User.objects.create_user(phone=phone, password="Str0ng!Pass#1", full_name=f"{name} Owner", organization=org)
        building = Building.objects.create(organization=org, name="A")
        room = Room.objects.create(organization=org, building=building, number="101", monthly_rent=9000)
        bed = Bed.objects.create(organization=org, room=room, label="a")
        Bed.objects.create(organization=org, room=room, label="b")
        resident = Resident.objects.create(organization=org, full_name=student, phone="98000" + phone[-5:])
        admission = Admission.objects.create(organization=org, resident=resident, bed=bed, status="active",
                                             start_date=timezone.localdate(), monthly_rent=9000)
        inv = Invoice.objects.create(organization=org, resident=resident, admission=admission, amount=9000,
                                     period=timezone.localdate().replace(day=1), due_date=timezone.localdate() - timedelta(days=1))
        LedgerEntry.objects.create(organization=org, resident=resident, kind="charge", amount=9000, invoice=inv)
        return org, owner

    def ask(self, user, **body):
        self.client.force_authenticate(user)
        return self.client.post(URL, body, format="json")

    def test_answers_from_own_hostel_only(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            d = self.ask(self.owner, question="who hasn't paid?").json()
            self.assertIn("Rs 9,000", d["text"])
            self.assertEqual(d["items"], ["Ram Thapa (Room 101): Rs 9,000, Rs 9,000 overdue"])
            self.assertIn("1 of 2 beds is vacant", self.ask(self.owner, topic="vacancy").json()["text"])
            summary = self.ask(self.owner, topic="summary").json()
            self.assertNotIn("Secret", str(summary))
            self.assertIn("I can't answer", self.ask(self.owner, question="hello").json()["text"])

    def test_only_owner_and_manager(self):
        for n, role in enumerate(["warden", "accountant", "cook", "resident"]):
            user = User.objects.create_user(phone=f"981200000{n}", password="Str0ng!Pass#1", full_name=role, role=role, organization=self.org)
            self.assertEqual(self.ask(user, topic="dues").status_code, 403, role)
        manager = User.objects.create_user(phone="9812000009", password="Str0ng!Pass#1", full_name="M", role="manager", organization=self.org)
        self.assertEqual(self.ask(manager, topic="dues").status_code, 200)

    def test_ai_gets_no_phones_and_falls_back(self):
        sent = {}

        def fake(request, timeout):
            sent["body"] = request.data.decode()
            raise OSError("down")

        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test"}), patch("urllib.request.urlopen", fake):
            d = self.ask(self.owner, question="how many beds are empty").json()
        self.assertIn("Ram Thapa", sent["body"])
        self.assertNotIn("Secret", sent["body"])
        for private in ("9812345670", "9800045670"):
            self.assertNotIn(private, sent["body"])
        self.assertIn("vacant", d["text"])
        self.assertIn("note", d)
