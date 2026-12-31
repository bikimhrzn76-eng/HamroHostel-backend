"""What a hostel's subscription lets it do. Checked on the server, so hiding a menu item is never the only lock."""
from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from .plans import FEATURES, PLANS, RANK

# First match wins, so longer paths come before the shorter ones that contain them.
PATHS = (
    ("finance/", "billing"), ("salaries/", "staff"), ("staff/", "staff"), ("food/", "meals"),
    ("operations/complaints/", "complaints"), ("operations/visitors/", "visitors"), ("operations/passes/", "visitors"),
    ("operations/leave/", "visitors"), ("operations/assistant/", "assistant"),
    ("maintenance/providers/", "services"), ("maintenance/services/", "services"), ("maintenance/", "maintenance"),
    ("inspections/", "inspections"), ("utilities/", "utilities"), ("residents/forecast/", "insights"),
)
# Residents keep reading their own records on any plan; these only stop new requests the hostel could not see.
PORTAL_WRITES = (("portal/complaints/", "complaints"), ("portal/leave/", "visitors"), ("portal/passes/", "visitors"))


def plan_code(org_id):
    """The plan in force today. A lapsed, cancelled or unpaid subscription falls back to Starter."""
    from .models import Subscription

    sub = Subscription.objects.filter(organization_id=org_id).first()
    if not sub or sub.status not in ("active", "trial") or (sub.period_end and sub.period_end < timezone.localdate()):
        return "starter"
    return sub.plan


def has_feature(org_id, feature):
    return not settings.PLAN_ENFORCEMENT or RANK[plan_code(org_id)] >= RANK[FEATURES[feature]]


def open_features(org_id):
    return [f for f in FEATURES if has_feature(org_id, f)]


def limit(org_id, what):
    """The resident or staff limit in force, or None for no limit."""
    return PLANS[plan_code(org_id)][what] if settings.PLAN_ENFORCEMENT else None


def require(org_id, feature):
    if not has_feature(org_id, feature):
        name = PLANS[FEATURES[feature]]["name"]
        raise PermissionDenied(f"This is part of the {name} plan. The hostel owner can upgrade under Subscription.")


def require_for_path(request, org_id, table=PATHS):
    path = request.path.split("/api/v1/", 1)[-1]
    for prefix, feature in table:
        if path.startswith(prefix):
            return require(org_id, feature)
