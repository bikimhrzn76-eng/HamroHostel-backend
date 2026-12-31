from datetime import date, time, timedelta

from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.tenancy import HasRole, TenantSerializer, TenantViewSet
from operations import notify
from residents.models import Admission
from .menu import menus as effective_menus
from .models import MEALS, MealOptOut, MealRecord, Menu, WeeklyMeal

KITCHEN = {"cook", "manager", "warden"}


def parse_day(raw):
    try:
        return date.fromisoformat(raw) if raw else timezone.localdate()
    except ValueError:
        return None


def to_int(value):
    if value in (None, ""):
        return None
    n = int(value)
    if n < 0:
        raise ValueError
    return n


def build_day(org_id, day):
    active = set(Admission.objects.filter(organization_id=org_id, status="active").values_list("resident_id", flat=True))
    optouts = list(MealOptOut.objects.filter(organization_id=org_id, date=day, resident_id__in=active).select_related("resident"))
    menus = {m.meal: m for m in Menu.objects.filter(organization_id=org_id, date=day)}
    records = {r.meal: r for r in MealRecord.objects.filter(organization_id=org_id, date=day)}
    plan = {m["meal"]: m for m in effective_menus(org_id, day)[0]["meals"]}
    meals = []
    for meal in MEALS:
        outs, rec = [o for o in optouts if o.meal == meal], records.get(meal)
        prepared, leftover = (rec.prepared, rec.leftover) if rec else (None, None)
        meals.append({
            "meal": meal,
            "menu": menus[meal].items if meal in menus else "",
            "name": menus[meal].name if meal in menus else "",
            "time": menus[meal].time.strftime("%H:%M") if meal in menus and menus[meal].time else "",
            "cancelled": bool(meal in menus and menus[meal].cancelled),
            "note": menus[meal].note if meal in menus else "",
            "plan": plan[meal],
            "expected": len(active) - len(outs),
            "opted_out": [{"id": o.id, "resident": o.resident_id, "name": o.resident.full_name} for o in outs],
            "prepared": prepared,
            "leftover": leftover,
            "wastage_pct": round(leftover * 100 / prepared, 1) if prepared and leftover is not None else None,
        })
    return {"date": day, "residents": len(active), "meals": meals}


class DayView(APIView):
    permission_classes = [HasRole]
    roles = read_roles = KITCHEN

    def get(self, request):
        day = parse_day(request.query_params.get("date"))
        if day is None:
            return Response({"date": "Use the format YYYY-MM-DD."}, status=400)
        return Response(build_day(request.user.organization_id, day))

    def put(self, request):
        data, user = request.data, request.user
        day, meal = parse_day(data.get("date")), data.get("meal")
        if day is None or meal not in MEALS:
            return Response({"detail": "Choose a valid date and meal."}, status=400)
        org = user.organization
        before = served(org.id, day, meal)
        try:
            changes = {}
            if "menu" in data:
                changes["items"] = str(data["menu"]).strip()[:1000]
            if "name" in data:
                changes["name"] = str(data["name"]).strip()[:120]
            if "note" in data:
                changes["note"] = str(data["note"]).strip()[:300]
            if "time" in data:
                changes["time"] = time.fromisoformat(data["time"]) if data["time"] else None
            if "cancelled" in data:
                changes["cancelled"] = data["cancelled"] in (True, "true", "1", 1)
        except (ValueError, TypeError):
            return Response({"time": "Use the format HH:MM."}, status=400)
        try:
            if changes:
                Menu.objects.update_or_create(organization=org, date=day, meal=meal, defaults=changes)
            if "prepared" in data or "leftover" in data:
                rec, _ = MealRecord.objects.get_or_create(organization=org, date=day, meal=meal)
                if "prepared" in data:
                    rec.prepared = to_int(data["prepared"])
                if "leftover" in data:
                    rec.leftover = to_int(data["leftover"])
                rec.save()
        except (ValueError, TypeError):
            return Response({"detail": "Portions must be whole numbers, zero or more."}, status=400)
        announce_change(org.id, day, meal, before)
        return Response(build_day(user.organization_id, day))

    def delete(self, request):
        """Drops the change made for one date, so the weekly schedule applies again."""
        day, meal = parse_day(request.query_params.get("date")), request.query_params.get("meal")
        org_id = request.user.organization_id
        if day is None or meal not in MEALS:
            return Response({"detail": "Choose a valid date and meal."}, status=400)
        before = served(org_id, day, meal)
        Menu.objects.filter(organization_id=org_id, date=day, meal=meal).delete()
        announce_change(org_id, day, meal, before)
        return Response(build_day(org_id, day))


def served(org_id, day, meal):
    m = next(x for x in effective_menus(org_id, day)[0]["meals"] if x["meal"] == meal)
    return {k: m[k] for k in ("name", "description", "time", "cancelled", "note")}


def announce_change(org_id, day, meal, before):
    after = served(org_id, day, meal)
    if after == before or day < timezone.localdate():
        return
    label = f"{meal.title()} on {day:%a %d %b}"
    if after["cancelled"] and not before["cancelled"]:
        title = f"{label} is cancelled"
    elif after["note"] and after["note"] != before["note"]:
        title = f"Announcement for {label.lower()}"
    else:
        title = f"{label} has changed"
    detail = " · ".join(x for x in (after["note"], after["name"] or after["description"], after["time"] and f"at {after['time']}") if x)
    notify.notify_all(org_id, "meal", title, body=detail, link=notify.MEALS, key=f"meal:{day}:{meal}", refresh=True)


class WeeklyMealSerializer(TenantSerializer):
    weekday = serializers.IntegerField(min_value=0, max_value=6)

    class Meta:
        model = WeeklyMeal
        fields = ("id", "weekday", "meal", "name", "description", "time")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        value = lambda k: attrs.get(k, getattr(self.instance, k, None))
        clash = WeeklyMeal.objects.filter(organization_id=self.context["request"].user.organization_id, weekday=value("weekday"), meal=value("meal"))
        if clash.exclude(pk=getattr(self.instance, "pk", None)).exists():
            raise serializers.ValidationError({"meal": "That meal is already scheduled for this day. Edit it instead."})
        return attrs


class WeeklyMealViewSet(TenantViewSet):
    queryset = WeeklyMeal.objects.all()
    serializer_class = WeeklyMealSerializer
    roles = read_roles = KITCHEN
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def _announce(self):
        org_id = self.request.user.organization_id
        notify.notify_all(org_id, "meal", "The weekly meal schedule was updated", link=notify.MEALS,
                          key=f"weekly:{timezone.localdate()}", refresh=True)

    def perform_create(self, serializer):
        super().perform_create(serializer)
        self._announce()

    def perform_update(self, serializer):
        serializer.save()
        self._announce()

    def perform_destroy(self, instance):
        instance.delete()
        self._announce()


class SummaryView(APIView):
    permission_classes = [HasRole]
    roles = read_roles = KITCHEN

    def get(self, request):
        since = timezone.localdate() - timedelta(days=14)
        agg = MealRecord.objects.filter(organization_id=request.user.organization_id, date__gte=since, prepared__gt=0,
                                        leftover__isnull=False).aggregate(p=Sum("prepared"), l=Sum("leftover"))
        prepared, leftover = agg["p"] or 0, agg["l"] or 0
        return Response({"prepared": prepared, "leftover": leftover, "days": 14,
                         "wastage_pct": round(leftover * 100 / prepared, 1) if prepared else None})


class OptOutSerializer(TenantSerializer):
    resident_name = serializers.CharField(source="resident.full_name", read_only=True)

    class Meta:
        model = MealOptOut
        fields = ("id", "resident", "resident_name", "date", "meal")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if MealOptOut.objects.filter(resident=attrs["resident"], date=attrs["date"], meal=attrs["meal"]).exists():
            raise serializers.ValidationError({"meal": "This resident has already opted out of this meal."})
        return attrs


class OptOutViewSet(TenantViewSet):
    queryset = MealOptOut.objects.select_related("resident")
    serializer_class = OptOutSerializer
    roles = read_roles = KITCHEN
    http_method_names = ["get", "post", "delete", "head", "options"]
