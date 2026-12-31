from django.core.cache import cache
from rest_framework.test import APITestCase

from accounts.models import User
from . import tests as base

PUBLIC = "/api/v1/public/hostels/"


@base.override_settings(MEDIA_ROOT=base.tempfile.mkdtemp())
class PublicListingAndStudentTests(APITestCase):
    signup = base.OwnerVerificationTests.signup
    fill_in = base.OwnerVerificationTests.fill_in
    submit = base.OwnerVerificationTests.submit

    def setUp(self):
        cache.clear()

    def test_only_approved_hostels_are_listed_without_private_fields(self):
        client, user = self.signup()
        self.fill_in(client, user)
        client.post(f"{base.V}/photos/", {"category": "room", "file": base.png()}, format="multipart")
        photo = user.organization.photos.get()
        url = f"{PUBLIC}{user.organization_id}/photos/{photo.id}/"
        self.submit(client)
        anon = self.client_class()
        self.assertEqual(anon.get(PUBLIC).data["count"], 0)
        self.assertEqual(anon.get(url).status_code, 404)

        app = user.organization.application
        app.status = "approved"
        app.save()
        data = anon.get(PUBLIC).data
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["name"], "Himal Boys Hostel")
        text = str(data)
        for private in (user.phone, user.email, "REG-123", "123456789", "citizenship"):
            self.assertNotIn(private, text)
        self.assertEqual(anon.get(url).status_code, 200)
        self.assertEqual(anon.get(PUBLIC, {"q": "baneshwor"}).data["count"], 1)
        pin = anon.get(PUBLIC, {"map": 1, "limit": 1}).data["results"][0]  # what the map places
        self.assertIsNotNone(pin["latitude"])
        self.assertIsNotNone(pin["longitude"])
        self.assertEqual(anon.get(PUBLIC, {"type": "girls"}).data["count"], 0)

        User.objects.filter(pk=user.pk).update(is_active=False)
        self.assertEqual(anon.get(PUBLIC).data["count"], 0)

    def test_student_signup_and_login(self):
        body = {"full_name": "Ram Thapa", "phone": "9811111111", "email": "",
                "password": base.PASSWORD, "confirm_password": base.PASSWORD, "role": "super_admin"}
        r = self.client.post("/api/v1/auth/register-student/", body, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["user"]["role"], "seeker")
        self.assertIsNone(r.data["user"]["organization"])
        login = self.client.post("/api/v1/auth/login/", {"identifier": "9811111111", "password": base.PASSWORD}, format="json")
        self.assertEqual(login.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        for path in ("/api/v1/residents/residents/", "/api/v1/portal/me/", "/api/v1/platform/users/", "/api/v1/staff/"):
            self.assertIn(self.client.get(path).status_code, (403, 404), path)

    def test_listing_details_vacancy_filters_and_reviews(self):
        from residents.models import Admission, Resident
        from structure.models import Bed, Building, Room

        client, user = self.signup()
        self.fill_in(client, user)
        self.submit(client)
        org = user.organization
        org.application.status = "approved"
        org.application.save()
        r = client.patch("/api/v1/hostel/listing/", {"monthly_fee": 9000, "facilities": ["wifi", "bike_parking"], "seaters": [2, 3], "beds_available": 4}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(client.patch("/api/v1/hostel/listing/", {"facilities": ["pool"]}, format="json").status_code, 400)
        self.assertEqual(client.post("/api/v1/hostel/photos/", {"category": "parking", "file": base.png()}, format="multipart").status_code, 201)
        anon = self.client_class()
        h = anon.get(PUBLIC, {"max_fee": 9000, "facilities": "wifi,bike_parking", "vacant": 1}).data["results"][0]
        self.assertEqual((h["beds_available"], h["live"]), (4, False))
        self.assertEqual(anon.get(PUBLIC, {"max_fee": 8000}).data["count"], 0)
        self.assertEqual(anon.get(PUBLIC, {"facilities": "cctv"}).data["count"], 0)

        room = Room.objects.create(organization=org, building=Building.objects.create(organization=org, name="A"), number="1", monthly_rent=9000)
        beds = [Bed.objects.create(organization=org, room=room, label=x) for x in "ab"]
        student = User.objects.create_user(phone="9822222222", password=base.PASSWORD, full_name="Hari Rai", role="resident", organization=org)
        resident = Resident.objects.create(organization=org, full_name="Hari Rai", phone="9822222222", user=student)
        portal = self.client_class()
        portal.force_authenticate(student)
        review = {"rating": 4, "comment": "Clean rooms"}
        self.assertEqual(portal.post("/api/v1/portal/review/", review, format="json").status_code, 403)
        Admission.objects.create(organization=org, resident=resident, bed=beds[0], status="active", start_date="2026-01-01", monthly_rent=9000)
        self.assertEqual(portal.post("/api/v1/portal/review/", review, format="json").status_code, 200)
        data = anon.get(f"{PUBLIC}{org.id}/").data
        self.assertEqual((data["beds_available"], data["live"], data["rating"]), (1, True, 4.0))
        self.assertEqual(data["reviews"][0]["name"], "Hari")

    def test_booking_request_and_owner_decision(self):
        from residents.models import Booking, Resident

        client, user = self.signup()
        self.fill_in(client, user)
        client.patch("/api/v1/hostel/listing/", {"has_vacancy": True, "facilities": ["wifi", "laundry"]}, format="json")
        url = f"{PUBLIC}{user.organization_id}/book/"
        student = User.objects.create_user(phone="9844444444", password=base.PASSWORD, full_name="Gita KC", role="seeker")
        booker = self.client_class()
        self.assertEqual(booker.post(url).status_code, 401)
        booker.force_authenticate(student)
        self.assertEqual(booker.post(url).status_code, 404)  # not approved yet
        app = user.organization.application
        app.status = "approved"
        app.save()
        self.assertEqual(booker.post(url, {"features": ["cctv"]}, format="json").status_code, 400)
        self.assertEqual(booker.post(url, {"features": ["laundry"], "room_size": 2, "offered_amount": 8500}, format="json").status_code, 201)
        self.assertEqual(booker.post(url, {}, format="json").status_code, 409)

        owner = self.client_class()
        owner.force_authenticate(User.objects.get(pk=user.pk))
        self.assertEqual(owner.post(url).status_code, 403)
        rows = owner.get("/api/v1/residents/bookings/").data
        rows = rows.get("results", rows) if isinstance(rows, dict) else rows
        self.assertEqual((rows[0]["name"], rows[0]["features"]), ("Gita KC", ["Laundry"]))
        pk = rows[0]["id"]
        note = owner.get("/api/v1/notifications/").data["items"][0]
        self.assertEqual((note["title"], note["link"]), ("New booking request from Gita KC", "/app"))
        review = f"/api/v1/public/hostels/{user.organization_id}/review/"
        self.assertEqual(booker.post(review, {"rating": 5}, format="json").status_code, 403)  # still pending
        self.assertEqual(booker.post(f"/api/v1/residents/bookings/{pk}/approve/").status_code, 403)

        from accounts.models import Organization
        stranger = self.client_class()
        stranger.force_authenticate(User.objects.create_user(phone="9855555555", password=base.PASSWORD, full_name="Other Owner",
                                                             organization=Organization.objects.create(name="Other", city="")))
        self.assertEqual(stranger.post(f"/api/v1/residents/bookings/{pk}/approve/").status_code, 404)
        self.assertEqual(owner.post(f"/api/v1/residents/bookings/{pk}/approve/").status_code, 200)
        self.assertEqual(owner.post(f"/api/v1/residents/bookings/{pk}/reject/").status_code, 400)
        self.assertEqual(Resident.objects.get(organization=user.organization).full_name, "Gita KC")
        self.assertEqual(booker.get("/api/v1/public/my-bookings/").data[0]["status"], "approved")
        self.assertEqual(Booking.objects.count(), 1)
        mine = booker.get("/api/v1/public/my-bookings/").data[0]
        self.assertEqual((mine["enrolled"], mine["awaiting"], mine["offered_amount"]), (False, True, 8500))
        self.assertEqual(booker.post(url, {}, format="json").status_code, 409)  # approved, finish that first
        self.assertEqual(booker.post(review, {"rating": 5}, format="json").status_code, 403)  # not admitted yet

        from finance.models import Payment

        paid = Resident.objects.get(organization=user.organization)
        Payment.objects.create(organization=user.organization, resident=paid, amount=8500, method="cash")
        from residents.models import Admission
        from structure.models import Bed, Building, Room

        org = user.organization
        room = Room.objects.create(organization=org, building=Building.objects.create(organization=org, name="A"), number="1", monthly_rent=9000)
        bed = Bed.objects.create(organization=org, room=room, label="a")
        resident = Resident.objects.get(organization=org)
        r = owner.post("/api/v1/residents/admissions/", {"resident": resident.id, "bed": bed.id, "status": "active", "start_date": "2026-01-01"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Admission.objects.get().monthly_rent, 8500)
        self.assertTrue(booker.get("/api/v1/public/my-bookings/").data[0]["enrolled"])
        self.assertEqual(booker.post(url, {}, format="json").status_code, 409)  # already enrolled

        self.assertEqual(booker.post(review, {"rating": 6}, format="json").status_code, 400)
        self.assertEqual(booker.post(review, {"rating": 5, "comment": "Clean rooms"}, format="json").status_code, 200)
        self.assertEqual(booker.post(review, {"rating": 4}, format="json").status_code, 200)  # edits, never a second one
        self.assertEqual(booker.get(review).data["rating"], 4)
        self.assertEqual(owner.post(review, {"rating": 5}, format="json").status_code, 403)
        listed = self.client_class().get(f"/api/v1/public/hostels/{user.organization_id}/").data
        self.assertEqual((listed["rating"], listed["review_count"], listed["reviews"][0]["name"]), (4.0, 1, "Gita"))

        Admission.objects.update(status="ended")
        self.assertFalse(booker.get("/api/v1/public/my-bookings/").data[0]["enrolled"])
        self.assertEqual(booker.post(url, {}, format="json").status_code, 201)  # moved out, can book again
