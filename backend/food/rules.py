from datetime import datetime, time, timedelta

from django.utils import timezone

# (days before the meal day, hour of day). Residents can change a meal until this moment.
CUTOFFS = {"breakfast": (-1, 21), "lunch": (0, 9), "snacks": (0, 12), "dinner": (0, 15)}


def cutoff(day, meal):
    offset, hour = CUTOFFS[meal]
    return timezone.make_aware(datetime.combine(day + timedelta(days=offset), time(hour)))
