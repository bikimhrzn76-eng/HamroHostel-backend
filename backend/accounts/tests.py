from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APITestCase

from .models import User

PASSWORD = "Str0ng!Pass#1"


class PhoneStorageTests(TestCase):
    def test_create_user_stores_the_normalised_phone(self):
        user = User.objects.create_user(phone="98 0000-0000", password=PASSWORD, full_name="Owner")
        self.assertEqual(user.phone, "+9779800000000")

    def test_create_superuser_stores_the_normalised_phone(self):
        admin = User.objects.create_superuser(phone="9800000000", password=PASSWORD, full_name="Admin")
        self.assertEqual(admin.phone, "+9779800000000")

    def test_non_nepal_numbers_are_rejected(self):
        with self.assertRaises(ValueError):
            User.objects.create_user(phone="12345", password=PASSWORD, full_name="Owner")


class LoginTests(APITestCase):
    URL = "/api/v1/auth/login/"

    def setUp(self):
        User.objects.create_superuser(phone="+9779800000000", password=PASSWORD, full_name="Admin",
                                      email="admin@example.com")

    def login(self, identifier, password=PASSWORD):
        cache.clear()  # the sign-in throttle allows 5 attempts a minute; each test starts fresh
        return self.client.post(self.URL, {"identifier": identifier, "password": password}, format="json")

    def test_admin_signs_in_with_any_typed_form_of_the_phone(self):
        for identifier in ["9800000000", "+9779800000000", "+977 98 00000000", "98-00000000"]:
            with self.subTest(identifier=identifier):
                self.assertEqual(self.login(identifier).status_code, 200)

    def test_admin_signs_in_with_email_in_any_case(self):
        self.assertEqual(self.login("ADMIN@example.com").status_code, 200)

    def test_older_row_saved_without_the_country_code_still_signs_in(self):
        User.objects.filter(email="admin@example.com").update(phone="9800000000")
        self.assertEqual(self.login("9800000000").status_code, 200)

    def test_wrong_password_is_401_with_the_standard_message(self):
        response = self.login("9800000000", "wrong-password")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "Phone, email or password is incorrect.")

    def test_unknown_account_gives_the_same_message(self):
        response = self.login("9811111111")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "Phone, email or password is incorrect.")


class NormalizePhonesCommandTests(TestCase):
    def test_fixes_older_rows_and_skips_conflicts(self):
        older = User.objects.create_user(phone="98 3333 3333", password=PASSWORD, full_name="Older")
        User.objects.filter(pk=older.pk).update(phone="9833333333")  # saved the old way, without +977

        # Two accounts that would end up with the same number: one already stored correctly, one saved the old way.
        User.objects.create_user(phone="98 4444 4444", password=PASSWORD, full_name="Already correct")
        clash = User.objects.create_user(phone="98 5555 5555", password=PASSWORD, full_name="Clash")
        User.objects.filter(pk=clash.pk).update(phone="9844444444")

        out, err = StringIO(), StringIO()
        call_command("normalize_phones", stdout=out, stderr=err)

        self.assertEqual(User.objects.get(pk=older.pk).phone, "+9779833333333")
        self.assertEqual(User.objects.get(pk=clash.pk).phone, "9844444444")
        self.assertIn("already belongs to another account", err.getvalue())
        self.assertIn("Done. Updated 1, skipped 1.", out.getvalue())
