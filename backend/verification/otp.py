import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from . import delivery
from .models import ContactVerification

DeliveryError = delivery.DeliveryError
TTL = timedelta(minutes=5)
COOLDOWN = 60
MAX_ATTEMPTS = 5


class OtpError(Exception):
    pass


class Cooldown(Exception):
    def __init__(self, seconds):
        self.seconds = seconds


def generate_code():
    return f"{secrets.randbelow(10 ** 6):06d}"


def _hash(user, channel, code):
    return hmac.new(settings.SECRET_KEY.encode(), f"{user.pk}:{channel}:{code}".encode(), hashlib.sha256).hexdigest()


def target_for(user, channel):
    return user.phone if channel == "phone" else (user.email or "").lower()


def mask(channel, target):
    if channel == "phone":
        return "*" * max(0, len(target) - 4) + target[-4:]
    name, _, domain = target.partition("@")
    return f"{name[:1]}***@{domain}"


def cooldown_left(cv):
    if not cv or not cv.last_sent_at:
        return 0
    return max(0, COOLDOWN - int((timezone.now() - cv.last_sent_at).total_seconds()))


def send(user, channel):
    cv, _ = ContactVerification.objects.get_or_create(user=user, channel=channel, defaults={"target": target_for(user, channel)})
    if cv.verified_at:
        return {"verified": True}
    wait = cooldown_left(cv)
    if wait:
        raise Cooldown(wait)
    code = generate_code()
    text = f"Your HamroHostel verification code is {code}. It expires in 5 minutes. Never share it with anyone."
    if channel == "phone":
        delivery.send_sms(cv.target, text)
    else:
        delivery.send_email(cv.target, "Your HamroHostel verification code", text)
    now = timezone.now()
    cv.code_hash, cv.expires_at, cv.attempts, cv.last_sent_at = _hash(user, channel, code), now + TTL, 0, now
    cv.save()
    return {"sent_to": mask(channel, cv.target), "expires_in": int(TTL.total_seconds()), "resend_in": COOLDOWN}


def verify(user, channel, code):
    cv = ContactVerification.objects.filter(user=user, channel=channel).first()
    if cv and cv.verified_at:
        return
    if not cv or not cv.code_hash:
        raise OtpError("Ask for a code first.")
    if cv.attempts >= MAX_ATTEMPTS:
        raise OtpError("Too many wrong attempts. Ask for a new code.")
    if not cv.expires_at or cv.expires_at < timezone.now():
        raise OtpError("This code has expired. Ask for a new one.")
    if not hmac.compare_digest(cv.code_hash, _hash(user, channel, str(code).strip())):
        cv.attempts += 1
        cv.save(update_fields=["attempts"])
        left = MAX_ATTEMPTS - cv.attempts
        raise OtpError(f"That code is not right. {left} attempt{'s' if left != 1 else ''} left." if left else "Too many wrong attempts. Ask for a new code.")
    cv.verified_at, cv.code_hash, cv.expires_at = timezone.now(), "", None
    cv.save()
