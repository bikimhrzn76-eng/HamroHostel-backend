from rest_framework import serializers

from accounts.tenancy import TenantSerializer, TenantViewSet
from .models import Meter, Reading

UNITS = {"electricity": "kWh", "water": "units"}
STAFF = {"manager", "warden"}


class MeterSerializer(TenantSerializer):
    unit = serializers.SerializerMethodField()
    latest_reading = serializers.SerializerMethodField()
    daily_use = serializers.SerializerMethodField()
    series = serializers.SerializerMethodField()
    alert = serializers.SerializerMethodField()
    change_pct = serializers.SerializerMethodField()

    class Meta:
        model = Meter
        fields = ("id", "name", "kind", "unit", "latest_reading", "daily_use", "series", "alert", "change_pct")

    def _stats(self, meter):
        if not hasattr(meter, "_stats"):
            rs = list(meter.readings.all())
            rates = [float(b.value - a.value) / max(1, (b.date - a.date).days) for a, b in zip(rs, rs[1:])]
            prior = rates[:-1][-6:]
            avg = sum(prior) / len(prior) if prior else 0
            latest = rates[-1] if rates else None
            meter._stats = {
                "reading": rs[-1] if rs else None,
                "daily": round(latest, 2) if latest is not None else None,
                "series": [round(r, 2) for r in rates[-6:]],
                "alert": bool(latest is not None and len(prior) >= 2 and avg > 0 and latest > 1.3 * avg),
                "change": round((latest / avg - 1) * 100) if latest is not None and prior and avg > 0 else None,
            }
        return meter._stats

    def get_unit(self, m):
        return UNITS[m.kind]

    def get_latest_reading(self, m):
        r = self._stats(m)["reading"]
        return {"date": r.date, "value": r.value} if r else None

    def get_daily_use(self, m):
        return self._stats(m)["daily"]

    def get_series(self, m):
        return self._stats(m)["series"]

    def get_alert(self, m):
        return self._stats(m)["alert"]

    def get_change_pct(self, m):
        return self._stats(m)["change"]


class ReadingSerializer(TenantSerializer):
    class Meta:
        model = Reading
        fields = ("id", "meter", "date", "value")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        meter, day, value = attrs["meter"], attrs["date"], attrs["value"]
        others = Reading.objects.filter(meter=meter)
        if others.filter(date=day).exists():
            raise serializers.ValidationError({"date": "A reading for this date already exists."})
        prev = others.filter(date__lt=day).order_by("-date").first()
        nxt = others.filter(date__gt=day).order_by("date").first()
        if prev and value < prev.value:
            raise serializers.ValidationError({"value": f"This is lower than the previous reading ({prev.value})."})
        if nxt and value > nxt.value:
            raise serializers.ValidationError({"value": f"This is higher than the next reading ({nxt.value})."})
        return attrs


class MeterViewSet(TenantViewSet):
    queryset = Meter.objects.prefetch_related("readings")
    serializer_class = MeterSerializer
    roles = STAFF
    read_roles = STAFF | {"accountant"}


class ReadingViewSet(TenantViewSet):
    queryset = Reading.objects.select_related("meter")
    serializer_class = ReadingSerializer
    roles = STAFF
    read_roles = STAFF | {"accountant"}
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs, meter = super().get_queryset(), self.request.query_params.get("meter")
        return qs.filter(meter_id=meter) if meter else qs
