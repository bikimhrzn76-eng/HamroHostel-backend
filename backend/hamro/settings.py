import os
import sys
from datetime import timedelta
from pathlib import Path

from hamro.dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


# Tests skip the file so that `manage.py test` can never send a real SMS or email.
if not (len(sys.argv) > 1 and sys.argv[1] == "test"):
    load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
# Paid features need a subscription. Off while running tests, except the subscription tests, which turn it on.
PLAN_ENFORCEMENT = not (len(sys.argv) > 1 and sys.argv[1] == "test")
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
if os.environ.get("RENDER_EXTERNAL_HOSTNAME"):  # set automatically by Render
    ALLOWED_HOSTS.append(os.environ["RENDER_EXTERNAL_HOSTNAME"])
CSRF_TRUSTED_ORIGINS = [o for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o]
if not DEBUG and SECRET_KEY == "dev-only-change-me":
    raise RuntimeError("Set DJANGO_SECRET_KEY before running with DJANGO_DEBUG=0.")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "accounts",
    "structure",
    "residents",
    "finance",
    "operations",
    "food",
    "maintenance",
    "inspections",
    "utilities",
    "verification",
    "platformadmin",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "hamro.urls"
WSGI_APPLICATION = "hamro.wsgi.application"

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]

if os.environ.get("DATABASE_URL"):  # Render provides this for its Postgres
    import dj_database_url

    DATABASES = {"default": dj_database_url.parse(os.environ["DATABASE_URL"], conn_max_age=600)}
elif os.environ.get("POSTGRES_DB"):
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["POSTGRES_DB"],
        "USER": os.environ.get("POSTGRES_USER", "postgres"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", ""),
        "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
    }}
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

AUTH_USER_MODEL = "accounts.User"

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

TIME_ZONE = "Asia/Kathmandu"
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Uploaded documents are private: no URL serves this folder, files are only streamed by the API after a permission check.
MEDIA_ROOT = BASE_DIR / "media"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
if os.environ.get("S3_BUCKET"):  # private S3-compatible storage, so uploads survive redeploys on hosts with temporary disks
    STORAGES["default"] = {"BACKEND": "storages.backends.s3.S3Storage", "OPTIONS": {
        "bucket_name": os.environ["S3_BUCKET"], "endpoint_url": os.environ.get("S3_ENDPOINT_URL") or None,
        "access_key": os.environ.get("S3_ACCESS_KEY"), "secret_key": os.environ.get("S3_SECRET_KEY"),
        "region_name": os.environ.get("S3_REGION") or None, "default_acl": None, "querystring_auth": True, "file_overwrite": False}}

# One-time codes. SMS needs a provider, so production refuses to send until SMS_BACKEND is configured.
SMS_BACKEND = os.environ.get("SMS_BACKEND", "console" if DEBUG else "none")
SMS_HTTP_URL = os.environ.get("SMS_HTTP_URL", "")
SMS_HTTP_TOKEN = os.environ.get("SMS_HTTP_TOKEN", "")
EMAIL_BACKEND = os.environ.get("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend" if DEBUG else "django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "1") == "1"
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "HamroHostel <no-reply@hamrohostel.local>")
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
# Students with an email address also get urgent notices, complaint updates and leave decisions by email.
NOTIFY_BY_EMAIL = os.environ.get("NOTIFY_BY_EMAIL", "1") == "1"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework_simplejwt.authentication.JWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_THROTTLE_RATES": {"auth": "5/min", "session": "60/min", "otp": "20/hour"},
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
}

# The refresh token lives in an HttpOnly cookie; the access token stays in memory on the client.
REFRESH_COOKIE_NAME = "hh_refresh"
REFRESH_COOKIE_PATH = "/api/v1/auth/"

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")  # Render terminates TLS in front of Django
    SECURE_REDIRECT_EXEMPT = [r"^healthz/$"]
    MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")
    STORAGES["staticfiles"] = {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"}
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 31536000
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# Real SMS and email delivery for one-time codes (see verification/delivery.py).
SPARROW_URL = os.environ.get("SPARROW_URL", "http://api.sparrowsms.com/v2/sms/")
SPARROW_TOKEN = os.environ.get("SPARROW_TOKEN", "")
SPARROW_FROM = os.environ.get("SPARROW_FROM", "")
EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "django")
BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "")
BREVO_SENDER_EMAIL = os.environ.get("BREVO_SENDER_EMAIL", "")
BREVO_SENDER_NAME = os.environ.get("BREVO_SENDER_NAME", "HamroHostel")

# Owners must verify their mobile number and email with a 6-digit code before submitting only when this is on.
# It is off for now: set REQUIRE_CONTACT_VERIFICATION=1 once SMS and email delivery work.
REQUIRE_CONTACT_VERIFICATION = os.environ.get("REQUIRE_CONTACT_VERIFICATION", "0") == "1"

# Twilio sends the SMS codes. The traditional login is the Account SID plus the Auth Token, both on the Twilio Console home page.
# An API key (SK... SID and secret) still works as an alternative, but only while TWILIO_AUTH_TOKEN is empty.
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")  # starts with AC
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")  # 32 characters
TWILIO_API_KEY_SID = os.environ.get("TWILIO_API_KEY_SID", "")  # starts with SK
TWILIO_API_KEY_SECRET = os.environ.get("TWILIO_API_KEY_SECRET", "")
TWILIO_FROM = os.environ.get("TWILIO_FROM", "")  # your pre-registered alphanumeric sender ID for Nepal, e.g. HamroHostel
TWILIO_MESSAGING_SERVICE_SID = os.environ.get("TWILIO_MESSAGING_SERVICE_SID", "")  # optional, starts with MG; used instead of TWILIO_FROM

# SendGrid sends the email codes. SendGrid is Twilio's email product and needs its own API key.
SENDGRID_API_KEY = os.environ.get("SENDGRID_API_KEY", "")  # starts with SG.
SENDGRID_FROM_EMAIL = os.environ.get("SENDGRID_FROM_EMAIL", "")  # a sender verified in SendGrid
SENDGRID_FROM_NAME = os.environ.get("SENDGRID_FROM_NAME", "HamroHostel")
