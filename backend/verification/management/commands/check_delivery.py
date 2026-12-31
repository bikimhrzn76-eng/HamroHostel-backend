import os

from django.conf import settings
from django.core.management.base import BaseCommand

from accounts.phone import normalize_phone_or_none
from hamro.dotenv import read_dotenv
from verification import delivery

SETTING_NAMES = [
    "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_API_KEY_SID", "TWILIO_API_KEY_SECRET", "TWILIO_FROM",
    "TWILIO_MESSAGING_SERVICE_SID", "SENDGRID_API_KEY", "SENDGRID_FROM_EMAIL", "SENDGRID_FROM_NAME",
]
SECRET_NAMES = {"TWILIO_AUTH_TOKEN", "TWILIO_API_KEY_SECRET", "SENDGRID_API_KEY"}


def shown(name, value):
    """Secrets are never printed in full, only their last four characters."""
    if not value:
        return "(not set)"
    if name in SECRET_NAMES:
        return f"set, ends with {value[-4:]}" if len(value) > 8 else "set"
    return value


class Command(BaseCommand):
    help = "Shows which SMS and email providers are active, flags configuration problems, and can send a test message."

    def add_arguments(self, parser):
        parser.add_argument("--phone", help="Nepal mobile number to send a test SMS to, e.g. 98XXXXXXXX")
        parser.add_argument("--email", help="Address to send a test email to")

    def handle(self, *args, **options):
        env_path = settings.BASE_DIR / ".env"
        file_values = read_dotenv(env_path)
        self.stdout.write(f"Settings file: {env_path} ({'found' if env_path.exists() else 'NOT FOUND'})")
        self.stdout.write(f"SMS provider:   {settings.SMS_BACKEND}")
        self.stdout.write(f"Email provider: {settings.EMAIL_PROVIDER}")

        self.stdout.write("\nValues in use:")
        for name in SETTING_NAMES:
            self.stdout.write(f"  {name:<30} {shown(name, getattr(settings, name, ''))}")

        overridden = [n for n in SETTING_NAMES + ["SMS_BACKEND", "EMAIL_PROVIDER"]
                      if file_values.get(n) and os.environ.get(n) != file_values[n]]
        if overridden:
            self.stdout.write("\nWARNING: your terminal sets these, so the values in backend/.env are ignored:")
            for name in overridden:
                self.stdout.write(f"  {name}  (run:  Remove-Item Env:{name}  in PowerShell, then restart runserver)")

        problems = self.problems()
        self.stdout.write("\nProblems found:" if problems else "\nNo configuration problems found.")
        for problem in problems:
            self.stdout.write(f"  - {problem}")

        if settings.SMS_BACKEND == "twilio" and delivery.twilio_login():
            self.check_key()

        if options["phone"]:
            self.send_phone(options["phone"])
        if options["email"]:
            self.send_email(options["email"])
        if not options["phone"] and not options["email"]:
            self.stdout.write("\nTo send a test: python manage.py check_delivery --phone 98XXXXXXXX --email you@example.com")

    def problems(self):
        found = []
        if settings.SMS_BACKEND == "twilio":
            if not settings.TWILIO_ACCOUNT_SID.startswith("AC"):
                found.append("TWILIO_ACCOUNT_SID should start with AC.")
            has_api_key = settings.TWILIO_API_KEY_SID and settings.TWILIO_API_KEY_SECRET
            if not settings.TWILIO_AUTH_TOKEN and not has_api_key:
                found.append("TWILIO_AUTH_TOKEN is empty. Copy it from the Twilio Console home page.")
            checks = [("TWILIO_ACCOUNT_SID", 34), ("TWILIO_AUTH_TOKEN", 32)]
            if not settings.TWILIO_AUTH_TOKEN:
                checks += [("TWILIO_API_KEY_SID", 34), ("TWILIO_API_KEY_SECRET", 32)]
            for name, expected in checks:
                value = getattr(settings, name)
                if value and len(value) != expected:
                    found.append(f"{name} has {len(value)} characters but Twilio values are normally {expected}. A character may be missing or extra, so copy it again.")
            if not (settings.TWILIO_FROM or settings.TWILIO_MESSAGING_SERVICE_SID):
                found.append("TWILIO_FROM is empty. Twilio needs a sender, or a messaging service SID.")
        elif settings.SMS_BACKEND == "console":
            found.append("SMS_BACKEND is console, so codes are printed here and not sent.")
        if settings.EMAIL_PROVIDER == "sendgrid":
            if not settings.SENDGRID_API_KEY.startswith("SG."):
                found.append("SENDGRID_API_KEY should start with SG.")
            if not settings.SENDGRID_FROM_EMAIL:
                found.append("SENDGRID_FROM_EMAIL is empty.")
        elif settings.EMAIL_PROVIDER == "django":
            found.append("EMAIL_PROVIDER is django, so emails are printed here and not sent.")
        return found

    def check_key(self):
        """A free read-only call to Twilio. No SMS is sent."""
        method = "Account SID and Auth Token" if settings.TWILIO_AUTH_TOKEN else "API key"
        try:
            delivery.check_twilio_credentials()
        except delivery.DeliveryError as exc:
            self.stdout.write(f"\nTwilio credentials check FAILED ({method}). No SMS was sent.")
            self.stdout.write(f"  Why: {delivery.explain(exc)}")
            return
        self.stdout.write(f"\nTwilio credentials check: OK. Twilio accepts the {method}.")

    def send_phone(self, raw):
        phone = normalize_phone_or_none(raw)
        if not phone:
            self.stdout.write("\nSMS test: not a Nepal mobile number. Use 98XXXXXXXX.")
            return
        self.attempt("SMS test", lambda: delivery.send_sms(phone, "HamroHostel test SMS. If you received this, SMS works."))

    def send_email(self, address):
        self.attempt("Email test", lambda: delivery.send_email(address, "HamroHostel test email",
                                                               "This is a test email from HamroHostel. If you received it, email works."))

    def attempt(self, label, send):
        try:
            send()
        except delivery.DeliveryError as exc:
            self.stdout.write(f"\n{label} FAILED: {exc}")
            self.stdout.write(f"  Why: {delivery.explain(exc)}")
            return
        self.stdout.write(f"\n{label}: accepted by the provider. Check the phone or inbox (and spam folder).")
