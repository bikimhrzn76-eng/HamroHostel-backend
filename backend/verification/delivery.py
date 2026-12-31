"""Sends one-time codes.

SMS (SMS_BACKEND):   console  prints the code in the server log (development and testing only)
                     twilio   Twilio Messages API (TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN,
                              and TWILIO_FROM or TWILIO_MESSAGING_SERVICE_SID)
                     sparrow  Sparrow SMS, a Nepal SMS gateway (SPARROW_TOKEN, SPARROW_FROM, optional SPARROW_URL)
                     http     generic JSON webhook (SMS_HTTP_URL, SMS_HTTP_TOKEN)
                     none     refuses to send (production default until a provider is configured)
Email (EMAIL_PROVIDER): django    normal Django email (SMTP), which Render's free plan blocks
                        sendgrid  SendGrid's HTTPS API, Twilio's email product (SENDGRID_API_KEY, SENDGRID_FROM_EMAIL)
                        brevo     Brevo's HTTPS API (BREVO_API_KEY, BREVO_SENDER_EMAIL)
"""
import base64
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.mail import send_mail

log = logging.getLogger("hamro.otp")


class DeliveryError(Exception):
    """The message is safe to show the user. provider, status and body keep the provider's answer for developers."""

    def __init__(self, message, provider=None, status=None, body=""):
        super().__init__(message)
        self.provider = provider  # "SMS" or "email" when a provider was called, None when it is not set up
        self.status = status
        self.body = body


TWILIO_HINTS = {
    70051: "Twilio does not accept these credentials. Check TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN, and copy the token again from the Twilio Console home page. If you use an API key instead, it may have been deleted or replaced, or it belongs to a different account.",
    20003: "Twilio rejected the login. Check TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN. Copy the token again from the Twilio Console home page, with no spaces or quotes around it.",
    20404: "Twilio cannot find that account. Check TWILIO_ACCOUNT_SID (it starts with AC).",
    21211: "Twilio says the phone number is not valid. Use the Nepal format 98XXXXXXXX.",
    21408: "SMS to Nepal is not enabled for this account. Enable Nepal under the messaging geographic permissions in the Twilio console.",
    21606: "Twilio does not accept the sender in TWILIO_FROM. Check the value, or wait until the Nepal sender ID is approved.",
    21608: "This is a Twilio trial account, which can only send to phone numbers verified in the console. Verify this number, or upgrade the account.",
    21614: "This number cannot receive SMS, possibly because it is a landline. Use a mobile number.",
}
SENDGRID_HINTS = {
    401: "SendGrid rejected the API key. Create a new key with Mail Send permission and set SENDGRID_API_KEY.",
    403: "SendGrid refused the sender. SENDGRID_FROM_EMAIL must be a verified sender in SendGrid, and the key needs Mail Send permission.",
}


def explain(error):
    """Turns a DeliveryError into a sentence a developer can act on. Shown in check_delivery, never to end users."""
    if error.provider is None:
        return str(error)
    if error.status is None:
        return f"The {error.provider} provider could not be reached from this server ({error.body}). Check the internet connection and firewall."
    try:
        reply = json.loads(error.body)
    except ValueError:
        reply = {}
    if error.provider == "SMS":
        code = reply.get("code") if isinstance(reply, dict) else None
        if code in TWILIO_HINTS:
            return f"Twilio error {code}. {TWILIO_HINTS[code]}"
        if code:
            return f"Twilio error {code}: {reply.get('message', '')}. Details: https://www.twilio.com/docs/api/errors/{code}"
    elif error.status in SENDGRID_HINTS:
        return SENDGRID_HINTS[error.status]
    return f"The {error.provider} provider returned HTTP {error.status}: {error.body[:200]}"


def _post(url, data, headers, what):
    """POSTs and returns (status, body). Provider errors go to the server log, never to the user."""
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    user_message = f"We couldn’t send the {what}. Try again in a moment."
    try:
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
            return response.status, response.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read(500).decode("utf-8", "replace")
        log.error("%s provider rejected the request: HTTP %s %s", what, exc.code, body)
        raise DeliveryError(user_message, provider=what, status=exc.code, body=body)
    except Exception as exc:
        log.error("%s provider could not be reached: %s", what, exc)
        raise DeliveryError(user_message, provider=what, body=str(exc))


TWILIO_MESSAGES_URL = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
SENDGRID_SEND_URL = "https://api.sendgrid.com/v3/mail/send"
TWILIO_NOT_SET_UP = "SMS delivery is not set up yet. Please contact HamroHostel support."
SENDGRID_NOT_SET_UP = "Email delivery is not set up yet. Please contact HamroHostel support."


def twilio_login():
    """Returns the (username, password) for Twilio's HTTP Basic login, or None if nothing usable is set.

    The traditional login is the Account SID with the Auth Token. An API key (SK... and its secret)
    is used only when no Auth Token is set."""
    if not settings.TWILIO_ACCOUNT_SID:
        return None
    if settings.TWILIO_AUTH_TOKEN:
        return settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN
    if settings.TWILIO_API_KEY_SID and settings.TWILIO_API_KEY_SECRET:
        return settings.TWILIO_API_KEY_SID, settings.TWILIO_API_KEY_SECRET
    return None


def _twilio_basic_auth():
    username, password = twilio_login()
    return base64.b64encode(f"{username}:{password}".encode()).decode()


def check_twilio_credentials():
    """Asks Twilio for one message from the account history. It sends nothing and costs nothing,
    and it proves the Account SID and Auth Token (or API key) work for the Messages API."""
    if not twilio_login():
        raise DeliveryError(TWILIO_NOT_SET_UP)
    url = TWILIO_MESSAGES_URL.format(sid=settings.TWILIO_ACCOUNT_SID) + "?PageSize=1"
    request = urllib.request.Request(url, headers={"Authorization": f"Basic {_twilio_basic_auth()}"}, method="GET")
    message = "We couldn’t reach Twilio."
    try:
        with urllib.request.urlopen(request, timeout=15):  # noqa: S310
            return
    except urllib.error.HTTPError as exc:
        raise DeliveryError(message, provider="SMS", status=exc.code, body=exc.read(500).decode("utf-8", "replace"))
    except Exception as exc:
        raise DeliveryError(message, provider="SMS", body=str(exc))


def _twilio_sms(phone, text):
    """Sends one SMS through Twilio. The code itself is never written to the log."""
    if not twilio_login():
        raise DeliveryError(TWILIO_NOT_SET_UP)
    fields = {"To": phone, "Body": text}
    if settings.TWILIO_MESSAGING_SERVICE_SID:
        fields["MessagingServiceSid"] = settings.TWILIO_MESSAGING_SERVICE_SID
    elif settings.TWILIO_FROM:
        fields["From"] = settings.TWILIO_FROM
    else:
        raise DeliveryError(TWILIO_NOT_SET_UP)
    credentials = _twilio_basic_auth()
    url = TWILIO_MESSAGES_URL.format(sid=settings.TWILIO_ACCOUNT_SID)
    # Twilio answers 201 Created with the message SID and status (queued, sent, failed...).
    status, body = _post(url, urllib.parse.urlencode(fields).encode(),
                         {"Content-Type": "application/x-www-form-urlencoded", "Authorization": f"Basic {credentials}"}, "SMS")
    try:
        reply = json.loads(body)
    except ValueError:
        reply = {}
    message_sid = reply.get("sid") if isinstance(reply, dict) else None
    log.info("Twilio accepted the SMS (HTTP %s, message %s)", status, message_sid or "unknown")


def _sendgrid_email(address, subject, text):
    if not (settings.SENDGRID_API_KEY and settings.SENDGRID_FROM_EMAIL):
        raise DeliveryError(SENDGRID_NOT_SET_UP)
    payload = {
        "personalizations": [{"to": [{"email": address}]}],
        "from": {"email": settings.SENDGRID_FROM_EMAIL, "name": settings.SENDGRID_FROM_NAME},
        "subject": subject,
        "content": [{"type": "text/plain", "value": text}],
    }
    # SendGrid answers 202 Accepted when it takes the message.
    _post(SENDGRID_SEND_URL, json.dumps(payload).encode(),
          {"Content-Type": "application/json", "Authorization": f"Bearer {settings.SENDGRID_API_KEY}"}, "email")


def send_sms(phone, text):
    backend = settings.SMS_BACKEND
    if backend == "console":
        log.warning("SMS to %s: %s", phone, text)
        return
    if backend == "twilio":
        return _twilio_sms(phone, text)
    if backend == "sparrow" and settings.SPARROW_TOKEN and settings.SPARROW_FROM:
        form = urllib.parse.urlencode({"token": settings.SPARROW_TOKEN, "from": settings.SPARROW_FROM, "to": phone.removeprefix("+977"), "text": text})
        status, body = _post(settings.SPARROW_URL, form.encode(), {"Content-Type": "application/x-www-form-urlencoded"}, "SMS")
        log.info("Sparrow SMS response %s: %s", status, body[:300])
        try:
            reply = json.loads(body)
        except ValueError:
            return
        if isinstance(reply, dict) and str(reply.get("response_code", 200)) != "200":
            log.error("Sparrow SMS reported a failure: %s", body[:300])
            raise DeliveryError("We couldn’t send the SMS. Try again in a moment.")
        return
    if backend == "http" and settings.SMS_HTTP_URL:
        _post(settings.SMS_HTTP_URL, json.dumps({"to": phone, "text": text}).encode(),
              {"Content-Type": "application/json", "Authorization": f"Bearer {settings.SMS_HTTP_TOKEN}"}, "SMS")
        return
    raise DeliveryError("SMS delivery is not set up yet. Please contact HamroHostel support.")


def send_email(address, subject, text):
    if settings.EMAIL_PROVIDER == "sendgrid":
        return _sendgrid_email(address, subject, text)
    if settings.EMAIL_PROVIDER == "brevo":
        if not (settings.BREVO_API_KEY and settings.BREVO_SENDER_EMAIL):
            raise DeliveryError("Email delivery is not set up yet. Please contact HamroHostel support.")
        payload = {"sender": {"name": settings.BREVO_SENDER_NAME, "email": settings.BREVO_SENDER_EMAIL},
                   "to": [{"email": address}], "subject": subject, "textContent": text}
        _post("https://api.brevo.com/v3/smtp/email", json.dumps(payload).encode(),
              {"Content-Type": "application/json", "Accept": "application/json", "api-key": settings.BREVO_API_KEY}, "email")
        return
    try:
        send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [address], fail_silently=False)
    except Exception as exc:
        log.error("Email could not be sent: %s", exc)
        raise DeliveryError("We couldn’t send the email. Try again in a moment.") from exc
