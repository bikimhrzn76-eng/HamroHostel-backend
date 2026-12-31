#!/usr/bin/env bash
# Render build step: install, collect static files, create/upgrade tables, fix stored phone numbers, optionally create the platform admin.
set -o errexit
pip install -r requirements.txt
python manage.py collectstatic --no-input
python manage.py migrate --no-input
python manage.py normalize_phones
if [ -n "$DJANGO_SUPERUSER_PHONE" ]; then
  # Needs DJANGO_SUPERUSER_PHONE (98XXXXXXXX or +97798XXXXXXXX), DJANGO_SUPERUSER_FULL_NAME and DJANGO_SUPERUSER_PASSWORD.
  # Safe to repeat. If the phone is already registered, the build continues. Any other error is printed in the log.
  python manage.py createsuperuser --no-input || echo "Platform admin was not created. If the phone is already registered, this is expected. Otherwise read the error above."
fi
