import tempfile
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Organization, User
from operations.models import Complaint, Notification
from residents.models import Admission, Booking, Resident
from structure.models import Bed, Building, Room

PASSWORD = "Str0ng!Pass#1"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40
P = "/api/v1/portal"
O = "/api/v1/operations"


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(), NOTIFY_BY_EMAIL=False)
class StudentPortalTests(APITestCase):
    def setUp(self):
        self.org, self.owner = self.hostel("Himal", "9812345670")
        self.other_org, self.other_owner = self.hostel("Other", "9812345671")
        self.student, self.resident = self.enrol(self.org, "9811111111", "Ram Thapa")
        self.peer, self.peer_resident = self.enrol(self.org, "9811111112", "Sita Sharma")
        building = Building.objects.create(organization=self.org, name="A")
        self.room = Room.objects.create(organization=self.org, building=building, number="101", monthly_rent=9000)
        self.other_room = Room.objects.create(organization=self.org, building=building, number="102", monthly_rent=9000)
        bed = Bed.objects.create(organization=self.org, room=self.room, label="a")
        Admission.objects.create(organization=self.org, resident=self.resident, bed=bed, status="active",
                                 start_date=timezone.localdate(), monthly_rent=9000)
        peer_bed = Bed.objects.create(organization=self.org, room=Room.objects.create(organization=self.org, building=building, number="103", monthly_rent=9000), label="peer")
        Admission.objects.create(organization=self.org, resident=self.peer_resident, bed=peer_bed, status="active",
                                 start_date=timezone.localdate(), monthly_rent=9000)

    def hostel(self, name, phone):
        org = Organization.objects.create(name=name, city="Kathmandu")
        return org, User.objects.create_user(phone=phone, password=PASSWORD, full_name=f"{name} Owner", organization=org)

    def enrol(self, org, phone, name):
        student = User.objects.create_user(phone=phone, password=PASSWORD, full_name=name, role="seeker")
        resident = Resident.objects.create(organization=org, full_name=name, phone=student.phone)
        Booking.objects.create(organization=org, student=student, resident=resident, status="approved", decided_at=timezone.now())
        return student, resident

    def as_(self, user):
        client = self.client_class()
        client.force_authenticate(user)
        return client

    def test_only_approved_students_get_in(self):
        stranger = User.objects.create_user(phone="9822222222", password=PASSWORD, full_name="No Booking", role="seeker")
        for path in ("me", "dashboard", "notices", "payments", "notifications", "events", "contacts"):
            self.assertEqual(self.as_(stranger).get(f"{P}/{path}/").status_code, 403, path)
            self.assertEqual(self.as_(self.student).get(f"{P}/{path}/").status_code, 200, path)
        self.assertEqual(self.as_(self.student).get(f"{P}/me/").data["hostel"], "Himal")
        self.assertEqual(self.as_(self.student).get(f"{P}/dashboard/").data["room"]["floor"], 1)
        # A student never reaches the staff side.
        for path in ("notices", "complaints", "events", "leave"):
            self.assertEqual(self.as_(self.student).get(f"{O}/{path}/").status_code, 403, path)
        self.assertEqual(self.as_(self.student).get(f"{P}/dashboard/?resident={self.peer_resident.id}").status_code, 404)

    def test_owner_can_take_a_student_off(self):
        booking = Booking.objects.get(student=self.peer)
        Admission.objects.filter(resident=self.peer_resident).delete()  # approved, but no bed
        self.assertEqual(self.as_(self.other_owner).post(f"/api/v1/residents/bookings/{booking.id}/remove/").status_code, 404)
        self.assertEqual(self.as_(self.owner).post(f"/api/v1/residents/bookings/{Booking.objects.get(student=self.student).id}/remove/").status_code, 400)
        self.assertEqual(self.as_(self.owner).post(f"/api/v1/residents/bookings/{booking.id}/remove/").status_code, 200)
        self.assertEqual(self.as_(self.peer).get(f"{P}/dashboard/").status_code, 403)

    def test_notice_audience_schedule_expiry_and_read_state(self):
        owner, now = self.as_(self.owner), timezone.now()

        def post(title, **extra):
            r = owner.post(f"{O}/notices/", {"title": title, "body": "Text", **extra}, format="json")
            self.assertEqual(r.status_code, 201, r.content)
            return r.data["id"]

        everyone = post("All", category="urgent", priority="urgent")
        post("Only Sita", audience="students", residents=[self.peer_resident.id])
        post("Room 101", audience="rooms", rooms=[self.room.id], pinned=True)
        post("Room 102", audience="rooms", rooms=[self.other_room.id])
        post("Later", publish_at=(now + timedelta(days=1)).isoformat())
        post("Gone", publish_at=(now - timedelta(days=2)).isoformat(), expires_at=(now - timedelta(days=1)).isoformat())

        mine = self.as_(self.student).get(f"{P}/notices/").data
        self.assertEqual([n["title"] for n in mine], ["Room 101", "All"])
        self.assertEqual({n["title"] for n in self.as_(self.peer).get(f"{P}/notices/").data}, {"Only Sita", "All"})
        self.assertEqual(self.as_(self.student).get(f"{P}/dashboard/").data["unread_notices"], 2)
        self.assertEqual(self.as_(self.student).post(f"{P}/notices/{everyone}/read/").status_code, 200)
        self.assertEqual(self.as_(self.student).get(f"{P}/dashboard/").data["unread_notices"], 1)
        hidden = next(n["id"] for n in owner.get(f"{O}/notices/").data if n["title"] == "Only Sita")
        self.assertEqual(self.as_(self.student).post(f"{P}/notices/{hidden}/read/").status_code, 404)

        items = self.as_(self.student).get(f"{P}/notifications/").data["items"]
        self.assertEqual(sorted(i["title"] for i in items), ["Room 101", "Urgent: All"])
        self.assertEqual(owner.delete(f"{O}/notices/{everyone}/").status_code, 204)
        self.assertFalse(Notification.objects.filter(key=f"notice:{everyone}").exists())

        other = self.as_(self.other_owner)
        self.assertEqual(other.post(f"{O}/notices/", {"title": "x", "body": "y", "audience": "students", "residents": [self.resident.id]}, format="json").status_code, 400)
        self.assertEqual(other.delete(f"{O}/notices/{hidden}/").status_code, 404)
        self.assertEqual(owner.post(f"{O}/notices/", {"title": "x", "body": "y", "audience": "rooms"}, format="json").status_code, 400)

    def test_complaint_with_photo_assignment_and_status(self):
        student = self.as_(self.student)
        bad = student.post(f"{P}/complaints/", {"category": "wifi", "details": "Down", "photos": SimpleUploadedFile("a.png", b"not an image")}, format="multipart")
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(Complaint.objects.exists())
        r = student.post(f"{P}/complaints/", {"category": "wifi", "details": "Wi-Fi is down", "photos": SimpleUploadedFile("a.png", PNG)}, format="multipart")
        self.assertEqual(r.status_code, 201, r.content)
        pk, photo = r.data["id"], r.data["photos"][0]
        self.assertEqual(student.get(f"{P}/complaints/{pk}/photos/{photo}/").status_code, 200)
        self.assertEqual(self.as_(self.peer).get(f"{P}/complaints/{pk}/photos/{photo}/").status_code, 404)
        self.assertEqual(self.as_(self.peer).get(f"{P}/complaints/").data, [])
        self.assertEqual(self.as_(self.owner).get(f"{O}/complaints/{pk}/photos/{photo}/").status_code, 200)
        self.assertEqual(self.as_(self.owner).get("/api/v1/notifications/").data["items"][0]["link"], "/app/complaints")
        self.assertEqual(self.as_(self.other_owner).get("/api/v1/notifications/").data["items"], [])
        self.assertEqual(self.as_(self.other_owner).get(f"{O}/complaints/{pk}/photos/{photo}/").status_code, 404)

        warden = User.objects.create_user(phone="9833333333", password=PASSWORD, full_name="Warden", organization=self.org, role="warden")
        respond = f"{O}/complaints/{pk}/respond/"
        for outsider in (str(self.other_owner.id), str(self.student.id), "junk"):
            self.assertEqual(self.as_(self.owner).post(respond, {"status": "under_review", "assigned_to": outsider}, format="json").status_code, 400, outsider)
        done = self.as_(self.owner).post(respond, {"status": "resolved", "assigned_to": str(warden.id), "response": "Router replaced"}, format="json")
        self.assertEqual(done.status_code, 200, done.content)
        seen = student.get(f"{P}/complaints/").data[0]
        self.assertEqual((seen["status_label"], seen["assigned_name"], seen["response"]), ("Resolved", "Warden", "Router replaced"))
        self.assertEqual(student.get(f"{P}/notifications/").data["items"][0]["link"], "/app/my/complaints")

    def test_leave_request_and_decision(self):
        student, day = self.as_(self.student), timezone.now() + timedelta(days=3)
        body = {"reason": "Home", "leave_from": day.isoformat(), "expected_return": (day + timedelta(days=2)).isoformat()}
        self.assertEqual(student.post(f"{P}/leave/", body, format="json").status_code, 400)  # no emergency contact
        r = student.post(f"{P}/leave/", {**body, "emergency_contact": "9800000000", "status": "approved", "resident": self.peer_resident.id}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data["status"], r.data["resident"]), ("pending", self.resident.id))
        self.assertEqual(self.as_(self.peer).get(f"{P}/leave/").data, [])
        self.assertEqual(self.as_(self.owner).get("/api/v1/notifications/").data["items"][0]["link"], "/app/visitors")
        self.assertEqual(self.as_(self.other_owner).post(f"{O}/leave/{r.data['id']}/approve/").status_code, 404)
        self.assertEqual(self.as_(self.owner).post(f"{O}/leave/{r.data['id']}/approve/", {"remarks": "Safe journey"}, format="json").status_code, 200)
        self.assertEqual(student.get(f"{P}/leave/").data[0]["remarks"], "Safe journey")
        self.assertEqual(student.get(f"{P}/notifications/").data["items"][0]["title"], "Your leave request was approved")

    def test_meals_weekly_schedule_changes_and_cancellation(self):
        owner, student, today = self.as_(self.owner), self.as_(self.student), timezone.localdate()
        weekday = (today.weekday() + 1) % 7
        entry = {"weekday": weekday, "meal": "snacks", "name": "Chiura", "description": "with tea", "time": "16:00"}
        r = owner.post("/api/v1/food/weekly/", entry, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(owner.post("/api/v1/food/weekly/", entry, format="json").status_code, 400)
        self.assertEqual(student.post("/api/v1/food/weekly/", entry, format="json").status_code, 403)
        snack = lambda: student.get(f"{P}/dashboard/").data["today"]["meals"][2]
        self.assertEqual((snack()["name"], snack()["time"], snack()["changed"]), ("Chiura", "16:00", False))

        change = {"date": str(today), "meal": "snacks", "cancelled": True, "note": "Kitchen repairs"}
        self.assertEqual(owner.put("/api/v1/food/day/", change, format="json").status_code, 200)
        self.assertEqual((snack()["cancelled"], snack()["name"]), (True, "Chiura"))
        week = student.get(f"{P}/meals/week/").data
        self.assertEqual((len(week["days"]), week["days"][0]["weekday"], week["alerts"][0]["note"]), (7, 0, "Kitchen repairs"))
        self.assertTrue(Notification.objects.filter(user=self.student, key=f"meal:{today}:snacks", title__contains="cancelled").exists())
        self.assertEqual(owner.delete(f"/api/v1/food/day/?date={today}&meal=snacks").status_code, 200)
        self.assertFalse(snack()["cancelled"])
        self.assertEqual(owner.delete(f"/api/v1/food/weekly/{r.data['id']}/").status_code, 204)
        self.assertFalse(snack()["planned"])
        self.assertEqual(self.as_(self.other_owner).get(f"/api/v1/food/day/?date={today}").data["meals"][2]["plan"]["name"], "")

    def test_events_calendar(self):
        owner, today = self.as_(self.owner), timezone.localdate()
        body = {"kind": "closure", "title": "Dashain break", "start_date": str(today + timedelta(days=5)),
                "reopening_date": str(today + timedelta(days=15)), "announce": True}
        self.assertEqual(owner.post(f"{O}/events/", {**body, "reopening_date": str(today)}, format="json").status_code, 400)
        r = owner.post(f"{O}/events/", body, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        data = self.as_(self.student).get(f"{P}/events/?month={today + timedelta(days=5):%Y-%m}").data
        self.assertEqual((data["upcoming"][0]["title"], data["month"][0]["title"]), ("Dashain break", "Dashain break"))
        self.assertTrue(Notification.objects.filter(user=self.student, kind="holiday").exists())
        self.assertEqual(self.as_(self.student).get(f"{P}/events/?month=nope").status_code, 400)
        self.assertEqual(self.as_(self.other_owner).patch(f"{O}/events/{r.data['id']}/", {"title": "x"}, format="json").status_code, 404)
        self.assertEqual(owner.delete(f"{O}/events/{r.data['id']}/").status_code, 204)
        self.assertFalse(Notification.objects.filter(kind="holiday").exists())

    def test_payment_without_an_invoice_settles_the_oldest_one(self):
        owner, today = self.as_(self.owner), timezone.localdate()
        for period, due in (("2026-01", today - timedelta(days=40)), (f"{today:%Y-%m}", today + timedelta(days=20))):
            owner.post("/api/v1/finance/invoices/generate/", {"period": period, "due_date": str(due)}, format="json")
        owner.post("/api/v1/finance/payments/", {"resident": self.resident.id, "amount": "12000", "method": "cash"}, format="json")
        data = self.as_(self.student).get(f"{P}/payments/").data
        self.assertEqual((data["status"], data["next_due"], float(data["balance"])), ("due", today + timedelta(days=20), 6000.0))
        self.assertEqual([(i["status"], float(i["paid"])) for i in data["invoices"]], [("partial", 3000.0), ("paid", 9000.0)])

    def test_resident_login_and_guardian_still_work(self):
        from residents.models import GuardianLink

        login = User.objects.create_user(phone="9866666666", password=PASSWORD, full_name="Res", organization=self.org, role="resident")
        Resident.objects.create(organization=self.org, full_name="Res", phone=login.phone, user=login)
        guardian = User.objects.create_user(phone="9877777777", password=PASSWORD, full_name="Mum", organization=self.org, role="guardian")
        GuardianLink.objects.create(organization=self.org, user=guardian, resident=self.resident)
        for user in (login, guardian):
            for path in ("me", "dashboard", "notices", "payments", "notifications", "leave", "complaints", "meals", "meals/week", "events", "statement", "summary"):
                self.assertEqual(self.as_(user).get(f"{P}/{path}/").status_code, 200, (user.role, path))
        self.assertEqual(self.as_(guardian).post(f"{P}/complaints/", {"category": "wifi", "details": "x"}, format="json").status_code, 403)

    def test_payments_receipts_and_rent_notifications(self):
        owner, student = self.as_(self.owner), self.as_(self.student)
        today = timezone.localdate()
        r = owner.post("/api/v1/finance/invoices/generate/", {"period": f"{today:%Y-%m}", "due_date": str(today + timedelta(days=2))}, format="json")
        self.assertEqual(r.data["created"], 2, r.content)
        data = student.get(f"{P}/payments/").data
        self.assertEqual((data["status"], float(data["balance"]), data["next_due"]), ("due", 9000.0, today + timedelta(days=2)))
        titles = [i["title"] for i in student.get(f"{P}/notifications/").data["items"]]
        self.assertEqual(len([t for t in titles if "Rent for" in t]), 2)  # raised, then due soon
        student.get(f"{P}/notifications/")
        self.assertEqual(Notification.objects.filter(user=self.student).count(), len(titles))
        paid = owner.post("/api/v1/finance/payments/", {"resident": self.resident.id, "amount": "9000", "method": "cash", "invoice": data["invoices"][0]["id"]}, format="json")
        self.assertEqual(paid.status_code, 201, paid.content)
        self.assertEqual(student.get(f"{P}/payments/").data["status"], "clear")
        receipt = student.get(f"{P}/payments/{paid.data['id']}/")
        self.assertEqual((receipt.data["hostel"], receipt.data["resident"]), ("Himal", "Ram Thapa"))
        self.assertEqual(self.as_(self.peer).get(f"{P}/payments/{paid.data['id']}/").status_code, 404)
        self.assertEqual(student.post(f"{P}/notifications/read-all/").status_code, 200)
        self.assertEqual(student.get(f"{P}/notifications/").data["unread"], 0)
