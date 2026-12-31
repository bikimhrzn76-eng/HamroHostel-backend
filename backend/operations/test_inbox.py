"""Owner, staff and platform admin notifications come from real events."""
from rest_framework.test import APITestCase

from accounts.models import Organization, User
from operations import notify
from operations.models import Notification

URL = "/api/v1/notifications/"


class InboxTests(APITestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Sunrise", city="Lalitpur")
        self.owner = User.objects.create_user(phone="9800000001", password="Passw0rd!x", full_name="Olive Owner",
                                              role=User.Role.OWNER, organization=self.org)
        self.admin = User.objects.create_user(phone="9800000002", password="Passw0rd!x", full_name="Ada Admin",
                                              role=User.Role.SUPER_ADMIN)

    def feed(self, user):
        self.client.force_authenticate(user)
        return self.client.get(URL).data

    def test_signup_tells_admins(self):
        res = self.client.post("/api/v1/auth/register/", {"full_name": "New Owner", "phone": "9800000009",
                                                          "email": "new@example.com", "password": "Str0ng!Passw0rd",
                                                          "confirm_password": "Str0ng!Passw0rd"})
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(self.feed(self.admin)["items"][0]["link"], "/app/hostels")

    def test_ticket_and_reply_reach_the_other_side(self):
        self.client.force_authenticate(self.owner)
        res = self.client.post("/api/v1/support/tickets/", {"subject": "Help", "category": "other", "message": "Stuck"})
        self.assertEqual(res.status_code, 201, res.data)
        item = self.feed(self.admin)["items"][0]
        self.assertTrue(item["title"].startswith("New support ticket"))
        self.client.post(f"/api/v1/platform/support/{res.data['id']}/reply/", {"body": "On it"})
        mine = self.feed(self.owner)
        self.assertEqual(mine["unread"], 1)
        self.assertEqual(mine["items"][0]["link"], "/app/support")

    def test_only_your_own_can_be_read(self):
        notify.notify_admins(self.org.pk, "signup", "Hello", link="/app/hostels")
        note = Notification.objects.get()
        self.client.force_authenticate(self.owner)
        self.client.post(f"{URL}{note.pk}/read/")
        self.client.post(f"{URL}read-all/")
        note.refresh_from_db()
        self.assertIsNone(note.read_at)
        self.assertEqual(self.feed(self.owner)["items"], [])
        self.client.force_authenticate(self.admin)
        self.client.post(f"{URL}{note.pk}/read/")
        self.assertEqual(self.feed(self.admin)["unread"], 0)

    def test_signed_out_is_refused(self):
        self.assertEqual(self.client.get(URL).status_code, 401)
