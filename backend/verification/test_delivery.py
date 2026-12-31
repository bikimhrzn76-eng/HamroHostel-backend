import base64
import io
import json
import urllib.error
import urllib.parse
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from . import delivery

ACCOUNT_SID = "AC" + "1" * 32
AUTH_TOKEN = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
KEY_SID = "SK" + "2" * 32
KEY_SECRET = "k" * 32
TWILIO = dict(
    SMS_BACKEND="twilio", TWILIO_ACCOUNT_SID=ACCOUNT_SID, TWILIO_AUTH_TOKEN=AUTH_TOKEN,
    TWILIO_API_KEY_SID="", TWILIO_API_KEY_SECRET="", TWILIO_FROM="HamroHostel", TWILIO_MESSAGING_SERVICE_SID="",
)
TWILIO_API_KEY = {**TWILIO, "TWILIO_AUTH_TOKEN": "", "TWILIO_API_KEY_SID": KEY_SID, "TWILIO_API_KEY_SECRET": KEY_SECRET}
SENDGRID = dict(
    EMAIL_PROVIDER="sendgrid", SENDGRID_API_KEY="SG.test-key",
    SENDGRID_FROM_EMAIL="no-reply@example.com", SENDGRID_FROM_NAME="HamroHostel",
)
URLOPEN = "verification.delivery.urllib.request.urlopen"
MESSAGES_URL = f"https://api.twilio.com/2010-04-01/Accounts/{ACCOUNT_SID}/Messages.json"


def basic(username, password):
    return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()


def response(status, body=b""):
    reply = mock.MagicMock()
    reply.status = status
    reply.read.return_value = body
    context = mock.MagicMock()
    context.__enter__.return_value = reply
    return context


def rejected(status, body):
    return urllib.error.HTTPError("https://example.test", status, "Rejected", {}, io.BytesIO(body))


@override_settings(**TWILIO)
class TwilioSmsTests(SimpleTestCase):
    def test_sends_with_account_sid_and_auth_token(self):
        with mock.patch(URLOPEN, return_value=response(201, b'{"sid":"SM123","status":"queued"}')) as urlopen:
            delivery.send_sms("+9779812345678", "Your code is 123456")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, MESSAGES_URL)
        self.assertEqual(request.get_header("Authorization"), basic(ACCOUNT_SID, AUTH_TOKEN))
        form = urllib.parse.parse_qs(request.data.decode())
        self.assertEqual(form, {"To": ["+9779812345678"], "Body": ["Your code is 123456"], "From": ["HamroHostel"]})

    @override_settings(**TWILIO_API_KEY)
    def test_an_api_key_still_works_when_there_is_no_auth_token(self):
        with mock.patch(URLOPEN, return_value=response(201, b"{}")) as urlopen:
            delivery.send_sms("+9779812345678", "code")
        self.assertEqual(urlopen.call_args.args[0].get_header("Authorization"), basic(KEY_SID, KEY_SECRET))

    @override_settings(TWILIO_API_KEY_SID=KEY_SID, TWILIO_API_KEY_SECRET=KEY_SECRET)
    def test_the_auth_token_wins_when_both_are_set(self):
        with mock.patch(URLOPEN, return_value=response(201, b"{}")) as urlopen:
            delivery.send_sms("+9779812345678", "code")
        self.assertEqual(urlopen.call_args.args[0].get_header("Authorization"), basic(ACCOUNT_SID, AUTH_TOKEN))

    @override_settings(TWILIO_FROM="", TWILIO_MESSAGING_SERVICE_SID="MG" + "3" * 32)
    def test_uses_messaging_service_when_one_is_set(self):
        with mock.patch(URLOPEN, return_value=response(201, b"{}")) as urlopen:
            delivery.send_sms("+9779812345678", "code")
        form = urllib.parse.parse_qs(urlopen.call_args.args[0].data.decode())
        self.assertEqual(form["MessagingServiceSid"], ["MG" + "3" * 32])
        self.assertNotIn("From", form)

    def test_the_code_is_not_written_to_the_log(self):
        with mock.patch(URLOPEN, return_value=response(201, b'{"sid":"SM1","status":"queued"}')):
            with self.assertLogs("hamro.otp", level="INFO") as logs:
                delivery.send_sms("+9779812345678", "Your code is 987654")
        self.assertNotIn("987654", "\n".join(logs.output))
        self.assertIn("SM1", "\n".join(logs.output))

    @override_settings(TWILIO_AUTH_TOKEN="")
    def test_missing_auth_token_gives_the_setup_message(self):
        with self.assertRaises(delivery.DeliveryError) as ctx:
            delivery.send_sms("+9779812345678", "code")
        self.assertIn("not set up yet", str(ctx.exception))

    @override_settings(TWILIO_ACCOUNT_SID="")
    def test_missing_account_sid_gives_the_setup_message(self):
        with self.assertRaises(delivery.DeliveryError):
            delivery.send_sms("+9779812345678", "code")

    @override_settings(TWILIO_FROM="")
    def test_missing_sender_gives_the_setup_message(self):
        with self.assertRaises(delivery.DeliveryError):
            delivery.send_sms("+9779812345678", "code")

    def test_twilio_rejection_becomes_a_friendly_error(self):
        with mock.patch(URLOPEN, side_effect=rejected(400, b'{"code":21614,"message":"Invalid To"}')):
            with self.assertRaises(delivery.DeliveryError) as ctx:
                delivery.send_sms("+9779812345678", "code")
        self.assertIn("Try again", str(ctx.exception))


@override_settings(**SENDGRID)
class SendGridEmailTests(SimpleTestCase):
    def test_sends_through_sendgrid_with_bearer_key(self):
        with mock.patch(URLOPEN, return_value=response(202)) as urlopen:
            delivery.send_email("owner@example.com", "Your HamroHostel verification code", "Code 123456")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.sendgrid.com/v3/mail/send")
        self.assertEqual(request.get_header("Authorization"), "Bearer SG.test-key")
        payload = json.loads(request.data.decode())
        self.assertEqual(payload["personalizations"], [{"to": [{"email": "owner@example.com"}]}])
        self.assertEqual(payload["from"], {"email": "no-reply@example.com", "name": "HamroHostel"})
        self.assertEqual(payload["subject"], "Your HamroHostel verification code")
        self.assertEqual(payload["content"], [{"type": "text/plain", "value": "Code 123456"}])

    @override_settings(SENDGRID_API_KEY="")
    def test_missing_key_gives_the_setup_message(self):
        with self.assertRaises(delivery.DeliveryError) as ctx:
            delivery.send_email("owner@example.com", "Subject", "text")
        self.assertIn("not set up yet", str(ctx.exception))

    def test_sendgrid_rejection_becomes_a_friendly_error(self):
        with mock.patch(URLOPEN, side_effect=rejected(403, b'{"errors":[{"message":"forbidden"}]}')):
            with self.assertRaises(delivery.DeliveryError):
                delivery.send_email("owner@example.com", "Subject", "text")


class ProviderErrorDetailsTests(SimpleTestCase):
    @override_settings(**TWILIO)
    def test_twilio_error_keeps_the_provider_code_and_explains_it(self):
        with mock.patch(URLOPEN, side_effect=rejected(400, b'{"code":21608,"message":"Unverified"}')):
            with self.assertRaises(delivery.DeliveryError) as ctx:
                delivery.send_sms("+9779812345678", "code")
        error = ctx.exception
        self.assertEqual((error.provider, error.status), ("SMS", 400))
        self.assertIn("trial", delivery.explain(error))

    @override_settings(**SENDGRID)
    def test_sendgrid_403_explains_the_unverified_sender(self):
        with mock.patch(URLOPEN, side_effect=rejected(403, b'{"errors":[]}')):
            with self.assertRaises(delivery.DeliveryError) as ctx:
                delivery.send_email("owner@example.com", "Subject", "text")
        self.assertIn("verified sender", delivery.explain(ctx.exception))

    def test_unreachable_provider_is_explained(self):
        error = delivery.DeliveryError("We couldn’t send the SMS.", provider="SMS", body="timed out")
        self.assertIn("could not be reached", delivery.explain(error))

    def test_missing_setup_keeps_the_setup_message(self):
        error = delivery.DeliveryError(delivery.TWILIO_NOT_SET_UP)
        self.assertEqual(delivery.explain(error), delivery.TWILIO_NOT_SET_UP)


@override_settings(**TWILIO)
class TwilioCredentialsCheckTests(SimpleTestCase):
    def test_check_reads_message_history_without_sending(self):
        with mock.patch(URLOPEN, return_value=response(200, b'{"messages":[]}')) as urlopen:
            delivery.check_twilio_credentials()
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, MESSAGES_URL + "?PageSize=1")
        self.assertEqual(request.get_header("Authorization"), basic(ACCOUNT_SID, AUTH_TOKEN))
        self.assertIsNone(request.data)

    def test_login_failures_are_explained(self):
        for code in (70051, 20003):
            with self.subTest(code=code):
                body = json.dumps({"code": code, "message": "failed", "status": 401}).encode()
                with mock.patch(URLOPEN, side_effect=rejected(401, body)):
                    with self.assertRaises(delivery.DeliveryError) as ctx:
                        delivery.check_twilio_credentials()
                self.assertIn("TWILIO_AUTH_TOKEN", delivery.explain(ctx.exception))

    @override_settings(TWILIO_AUTH_TOKEN="")
    def test_check_needs_credentials(self):
        with self.assertRaises(delivery.DeliveryError):
            delivery.check_twilio_credentials()


class CheckDeliveryCommandTests(SimpleTestCase):
    def run_command(self, *args, side_effect=None, return_value=None):
        out = StringIO()
        kwargs = {"side_effect": side_effect} if side_effect is not None else {"return_value": return_value or response(200, b"{}")}
        with mock.patch(URLOPEN, **kwargs) as urlopen:
            call_command("check_delivery", *args, stdout=out)
        return out.getvalue(), urlopen

    @override_settings(**TWILIO, **SENDGRID)
    def test_secrets_are_masked_and_the_credentials_are_checked(self):
        text, _ = self.run_command()
        self.assertIn("SMS provider:   twilio", text)
        self.assertNotIn(AUTH_TOKEN, text)
        self.assertIn("ends with", text)
        self.assertIn("Twilio credentials check: OK", text)
        self.assertIn("Account SID and Auth Token", text)

    @override_settings(**TWILIO_API_KEY, **SENDGRID)
    def test_an_api_key_setup_is_still_checked(self):
        text, _ = self.run_command()
        self.assertNotIn(KEY_SECRET, text)
        self.assertIn("Twilio credentials check: OK. Twilio accepts the API key", text)

    @override_settings(**{**TWILIO, **SENDGRID, "TWILIO_ACCOUNT_SID": ""})
    def test_a_missing_account_sid_is_reported_and_the_check_is_skipped(self):
        text, urlopen = self.run_command()
        self.assertIn("TWILIO_ACCOUNT_SID should start with AC", text)
        urlopen.assert_not_called()

    @override_settings(**{**TWILIO, **SENDGRID, "TWILIO_AUTH_TOKEN": ""})
    def test_a_missing_auth_token_is_reported(self):
        text, urlopen = self.run_command()
        self.assertIn("TWILIO_AUTH_TOKEN is empty", text)
        urlopen.assert_not_called()

    @override_settings(**{**TWILIO, **SENDGRID, "TWILIO_AUTH_TOKEN": "short-token"})
    def test_a_wrong_length_token_is_flagged(self):
        text, _ = self.run_command()
        self.assertIn("TWILIO_AUTH_TOKEN has 11 characters but Twilio values are normally 32", text)

    @override_settings(**TWILIO, **SENDGRID)
    def test_rejected_credentials_are_reported_before_any_sms_is_tried(self):
        body = b'{"code":20003,"message":"Authenticate","status":401}'
        text, _ = self.run_command(side_effect=rejected(401, body))
        self.assertIn("Twilio credentials check FAILED (Account SID and Auth Token). No SMS was sent.", text)
        self.assertIn("Copy the token again", text)

    @override_settings(**TWILIO, **SENDGRID)
    def test_a_rejected_test_sms_prints_the_reason(self):
        sms_rejected = rejected(400, b'{"code":21608,"message":"Unverified"}')
        text, _ = self.run_command("--phone", "9800000000", side_effect=[response(200, b"{}"), sms_rejected])
        self.assertIn("SMS test FAILED", text)
        self.assertIn("trial", text)

    @override_settings(**TWILIO, **SENDGRID)
    def test_a_successful_test_email_is_reported(self):
        text, _ = self.run_command("--email", "owner@example.com", side_effect=[response(200, b"{}"), response(202)])
        self.assertIn("Email test: accepted", text)
