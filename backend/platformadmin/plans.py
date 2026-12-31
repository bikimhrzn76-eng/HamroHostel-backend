# Plan catalogue, matching the pricing on the homepage. `monthly` is in NPR (None = agreed case by case),
# `residents` and `staff` are limits (None = no limit). Change limits and FEATURES here; the app follows.
PLANS = {
    "starter": {"name": "Starter", "price": "Free", "monthly": 0, "residents": 10, "staff": 0, "unlimited": False,
                "items": ["Up to 10 residents", "One branch", "Rooms, residents and bookings", "Notices and events"]},
    "basic": {"name": "Basic", "price": "NPR 799 / month", "monthly": 799, "residents": 30, "staff": 3, "unlimited": False,
              "items": ["Up to 30 residents", "Billing and online payments", "Basic reports", "3 staff accounts"]},
    "growth": {"name": "Growth", "price": "NPR 1,499 / month", "monthly": 1499, "residents": 75, "staff": 10, "unlimited": False,
               "items": ["Up to 75 residents", "Meals, visitors and leave", "Complaints and maintenance", "10 staff accounts"]},
    "professional": {"name": "Professional", "price": "NPR 2,499 / month", "monthly": 2499, "residents": 150, "staff": None, "unlimited": False,
                     "items": ["Up to 150 residents", "AI assistant", "Inspections, utilities and services", "Unlimited staff accounts"]},
    "enterprise": {"name": "Enterprise", "price": "Custom", "monthly": None, "residents": None, "staff": None, "unlimited": True,
                   "items": ["Unlimited residents", "Arranged with HamroHostel"]},
}
PLAN_CHOICES = [(code, p["name"]) for code, p in PLANS.items()]
RANK = {code: i for i, code in enumerate(PLANS)}
PERIODS = (1, 3, 6, 12)  # months an owner can pay for at once

# The cheapest plan that opens each feature. Anything not listed is free.
FEATURES = {
    "billing": "basic", "insights": "basic", "staff": "basic",
    "meals": "growth", "complaints": "growth", "visitors": "growth", "maintenance": "growth",
    "assistant": "professional", "inspections": "professional", "utilities": "professional", "services": "professional",
}
