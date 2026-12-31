from django.core.management.base import BaseCommand

from accounts.models import User
from accounts.phone import normalize_phone_or_none


class Command(BaseCommand):
    help = "Rewrite stored phone numbers into the +977 form that sign-in looks up. Safe to run again."

    def handle(self, *args, **options):
        updated = skipped = 0
        for user in User.objects.order_by("date_joined"):
            normalized = normalize_phone_or_none(user.phone)
            if normalized == user.phone:
                continue
            if normalized is None:
                self.stderr.write(f"Skipped {user.full_name} ({user.phone}): not a valid Nepal mobile number.")
                skipped += 1
            elif User.objects.filter(phone=normalized).exclude(pk=user.pk).exists():
                self.stderr.write(f"Skipped {user.full_name} ({user.phone}): {normalized} already belongs to another account.")
                skipped += 1
            else:
                user.phone = normalized
                user.save(update_fields=["phone"])
                updated += 1
                self.stdout.write(f"Updated {user.full_name}: {normalized}")
        self.stdout.write(f"Done. Updated {updated}, skipped {skipped}.")
