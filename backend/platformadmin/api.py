from datetime import timedelta

import django
from django.conf import settings
from django.db import connection
from django.db.models import Count, Prefetch, Q
from django.db.models.functions import TruncMonth
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.admin_views import AdminPagination
from accounts.models import Organization, User
from accounts.permissions import IsSuperAdmin
from operations import notify
from residents.models import OPEN, Admission
from verification.models import Application, VerificationHistory
from .models import AuditEvent, Subscription, SupportMessage, SupportTicket
from .plans import PLANS


def audit(actor, action, target="", detail=""):
    AuditEvent.objects.create(actor=actor, action=action, target=str(target)[:160], detail=str(detail)[:500])


def merged_events(limit=400):
    events = [{"when": e.created_at, "actor": e.actor.full_name if e.actor else "System", "action": e.action, "target": e.target, "detail": e.detail, "source": "platform"}
              for e in AuditEvent.objects.select_related("actor")[:limit]]
    events += [{"when": h.created_at, "actor": h.actor.full_name if h.actor else "System", "action": h.action, "target": h.organization.name or "Unnamed hostel", "detail": h.detail, "source": "verification"}
               for h in VerificationHistory.objects.select_related("actor", "organization")[:limit]]
    return sorted(events, key=lambda e: e["when"], reverse=True)


def paged(request, rows, size=25):
    try:
        page = max(1, int(request.query_params.get("page", 1)))
    except ValueError:
        page = 1
    start = (page - 1) * size
    return {"count": len(rows), "results": rows[start:start + size], "next": start + size < len(rows), "previous": page > 1}


def month_start(d, back):
    year, month = divmod(d.year * 12 + d.month - 1 - back, 12)
    return d.replace(year=year, month=month + 1, day=1)


# ------------------------------------------------------------------ overview
class OverviewView(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        now = timezone.now()
        apps = dict(Application.objects.values_list("status").annotate(n=Count("id")))
        approved = apps.get("approved", 0) + Organization.objects.filter(application__isnull=True).count()
        plans = dict(Subscription.objects.values_list("plan").annotate(n=Count("id")))
        plans["starter"] = plans.get("starter", 0) + max(0, approved - sum(plans.values()))
        counted = {(r["m"].year, r["m"].month): r["n"] for r in Organization.objects.filter(created_at__gte=month_start(now, 5).replace(hour=0, minute=0, second=0, microsecond=0))
                   .annotate(m=TruncMonth("created_at")).values("m").annotate(n=Count("id"))}
        signups = [{"month": month_start(now, i).strftime("%b"), "count": counted.get((month_start(now, i).year, month_start(now, i).month), 0)} for i in range(5, -1, -1)]
        return Response({
            "hostels_approved": approved, "applications": apps,
            "open_tickets": SupportTicket.objects.exclude(status="resolved").count(),
            "active_residents": Admission.objects.filter(status="active").count(),
            "users_by_role": dict(User.objects.values_list("role").annotate(n=Count("id"))),
            "plans": plans, "signups": signups, "recent": merged_events(40)[:8],
        })


# ------------------------------------------------------------------ users
def user_row(u):
    return {"id": u.id, "full_name": u.full_name, "phone": u.phone, "email": u.email, "role": u.role, "is_active": u.is_active,
            "hostel": (u.organization.name or "Unnamed hostel") if u.organization_id else None, "last_login": u.last_login, "date_joined": u.date_joined}


class UserListView(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        p = request.query_params
        qs = User.objects.select_related("organization").order_by("-date_joined")
        if p.get("role") in User.Role.values:
            qs = qs.filter(role=p["role"])
        if p.get("active") in ("0", "1"):
            qs = qs.filter(is_active=p["active"] == "1")
        q = p.get("q", "").strip()
        if q:
            qs = qs.filter(Q(full_name__icontains=q) | Q(phone__icontains=q) | Q(email__icontains=q) | Q(organization__name__icontains=q))
        paginator = AdminPagination()
        return paginator.get_paginated_response([user_row(u) for u in paginator.paginate_queryset(qs, request)])


class UserActiveView(APIView):
    permission_classes = [IsSuperAdmin]

    def post(self, request, pk):
        user = get_object_or_404(User.objects.select_related("organization"), pk=pk)
        if user.pk == request.user.pk or user.role == User.Role.SUPER_ADMIN:
            raise serializers.ValidationError({"detail": "You can’t change this account."})
        user.is_active = bool(request.data.get("active"))
        user.save(update_fields=["is_active"])
        audit(request.user, "user_activated" if user.is_active else "user_deactivated", f"{user.full_name} ({user.phone})")
        return Response(user_row(user))


# ------------------------------------------------------------------ plans and subscriptions
def plan_row(org, used):
    sub = getattr(org, "subscription", None)
    plan = sub.plan if sub else "starter"
    limit = PLANS[plan]["residents"]
    owner = next(iter(getattr(org, "owners", [])), None)
    return {"id": org.id, "hostel": org.name or "Unnamed hostel", "owner": owner.full_name if owner else "—", "plan": plan, "plan_name": PLANS[plan]["name"],
            "status": sub.status if sub else "active", "note": sub.note if sub else "", "updated_at": sub.updated_at if sub else None,
            "period_end": sub.period_end if sub else None, "residents": used, "limit": limit, "unlimited": PLANS[plan]["unlimited"], "over_limit": limit is not None and used > limit}


class PlanListView(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        q = request.query_params.get("q", "").strip()
        qs = Organization.objects.select_related("subscription").filter(Q(application__isnull=True) | Q(application__status="approved")).prefetch_related(
            Prefetch("users", queryset=User.objects.filter(role="owner"), to_attr="owners")).order_by("name")
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(users__full_name__icontains=q, users__role="owner")).distinct()
        usage = dict(Admission.objects.filter(status__in=OPEN).values_list("organization_id").annotate(n=Count("id")))
        paginator = AdminPagination()
        page = paginator.paginate_queryset(qs, request)
        response = paginator.get_paginated_response([plan_row(o, usage.get(o.id, 0)) for o in page])
        response.data["plans"] = [{"code": c, **p} for c, p in PLANS.items()]
        return response


class PlanChangeView(APIView):
    permission_classes = [IsSuperAdmin]

    def post(self, request, pk):
        org = get_object_or_404(Organization.objects.select_related("subscription"), pk=pk)
        plan, status = request.data.get("plan"), request.data.get("status", "active")
        if plan not in PLANS:
            raise serializers.ValidationError({"plan": "Choose a plan."})
        if status not in Subscription.Status.values:
            raise serializers.ValidationError({"status": "Choose a status."})
        before = getattr(org, "subscription", None)
        until = request.data.get("period_end") or None
        if until:
            until = serializers.DateField().run_validation(until)
        Subscription.objects.update_or_create(organization=org, defaults={"plan": plan, "status": status, "period_end": until, "note": str(request.data.get("note", ""))[:200],
                                                                          "updated_by": request.user, "updated_at": timezone.now()})
        audit(request.user, "plan_changed", org.name or f"hostel {org.id}", f"{before.plan if before else 'starter'} to {plan} ({status})")
        org = Organization.objects.select_related("subscription").prefetch_related(Prefetch("users", queryset=User.objects.filter(role="owner"), to_attr="owners")).get(pk=pk)
        return Response(plan_row(org, Admission.objects.filter(organization=org, status__in=OPEN).count()))


# ------------------------------------------------------------------ audit log
class AuditListView(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        p = request.query_params
        events = merged_events()
        if p.get("source") in ("platform", "verification"):
            events = [e for e in events if e["source"] == p["source"]]
        q = p.get("q", "").strip().lower()
        if q:
            events = [e for e in events if q in f"{e['actor']} {e['action']} {e['target']} {e['detail']}".lower()]
        return Response(paged(request, events))


# ------------------------------------------------------------------ support tickets
def ticket_row(t):
    return {"id": t.id, "subject": t.subject, "category": t.category, "status": t.status, "hostel": t.organization.name or "Unnamed hostel",
            "created_by": t.created_by.full_name, "created_at": t.created_at, "updated_at": t.updated_at, "messages": getattr(t, "n", None)}


def ticket_detail(t):
    return {**ticket_row(t), "thread": [{"id": m.id, "author": (m.author.full_name if m.author else "HamroHostel"), "from_admin": m.from_admin, "body": m.body, "created_at": m.created_at}
                                         for m in t.messages.select_related("author")]}


def add_message(ticket, user, body, from_admin):
    body = str(body or "").strip()
    if not body:
        raise serializers.ValidationError({"body": "Write a message."})
    SupportMessage.objects.create(ticket=ticket, author=user, from_admin=from_admin, body=body[:4000])
    ticket.updated_at = timezone.now()
    if from_admin and ticket.status == "open":
        ticket.status = "in_progress"
    if not from_admin and ticket.status == "resolved":
        ticket.status = "open"  # a reply reopens a resolved ticket
    ticket.save()
    if from_admin:
        people = {ticket.created_by, *User.objects.filter(organization_id=ticket.organization_id, role=User.Role.OWNER, is_active=True)}
        notify.notify_users(ticket.organization_id, people, "support", f"Support replied: {ticket.subject}", body=body, link="/app/support")
    else:
        what = "New support ticket" if ticket.messages.count() == 1 else "Support reply"
        notify.notify_admins(ticket.organization_id, "support", f"{what} from {ticket.organization.name or user.full_name}: {ticket.subject}",
                             body=body, link="/app/tickets")


class AdminTicketList(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        p = request.query_params
        qs = SupportTicket.objects.select_related("organization", "created_by").annotate(n=Count("messages"))
        if p.get("status") in SupportTicket.Status.values:
            qs = qs.filter(status=p["status"])
        q = p.get("q", "").strip()
        if q:
            qs = qs.filter(Q(subject__icontains=q) | Q(organization__name__icontains=q) | Q(created_by__full_name__icontains=q))
        paginator = AdminPagination()
        return paginator.get_paginated_response([ticket_row(t) for t in paginator.paginate_queryset(qs, request)])


class AdminTicketDetail(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request, pk):
        return Response(ticket_detail(get_object_or_404(SupportTicket.objects.select_related("organization", "created_by"), pk=pk)))


class AdminTicketReply(APIView):
    permission_classes = [IsSuperAdmin]

    def post(self, request, pk):
        t = get_object_or_404(SupportTicket.objects.select_related("organization", "created_by"), pk=pk)
        add_message(t, request.user, request.data.get("body"), from_admin=True)
        return Response(ticket_detail(t))


class AdminTicketStatus(APIView):
    permission_classes = [IsSuperAdmin]

    def post(self, request, pk):
        t = get_object_or_404(SupportTicket.objects.select_related("organization", "created_by"), pk=pk)
        status = request.data.get("status")
        if status not in SupportTicket.Status.values:
            raise serializers.ValidationError({"status": "Choose a status."})
        t.status, t.updated_at = status, timezone.now()
        t.save()
        audit(request.user, "ticket_status", f"#{t.id} {t.subject}", status)
        return Response(ticket_detail(t))


# ------------------------------------------------------------------ system status
class SystemView(APIView):
    """Which integrations are configured. Never shows secrets."""

    permission_classes = [IsSuperAdmin]

    def get(self, request):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            database = {"ok": True, "detail": connection.vendor}
        except Exception as exc:
            database = {"ok": False, "detail": str(exc)[:120]}
        sms = settings.SMS_BACKEND
        sms_ok = (sms == "sparrow" and bool(settings.SPARROW_TOKEN and settings.SPARROW_FROM)) or (sms == "http" and bool(settings.SMS_HTTP_URL))
        email_ok = (settings.EMAIL_PROVIDER == "brevo" and bool(settings.BREVO_API_KEY and settings.BREVO_SENDER_EMAIL)) or (
            settings.EMAIL_PROVIDER != "brevo" and (bool(settings.EMAIL_HOST) or "console" in settings.EMAIL_BACKEND))
        s3 = settings.STORAGES["default"]["BACKEND"].endswith("S3Storage")
        return Response({
            "database": database,
            "storage": {"ok": s3, "detail": "Private S3-compatible storage" if s3 else "Server disk (files are lost on redeploy on Render)"},
            "sms": {"ok": sms_ok, "detail": {"console": "Console: codes appear in the server log (testing only)", "none": "Not configured: signups can’t verify mobile numbers"}.get(sms, f"Provider: {sms}")},
            "email": {"ok": email_ok, "detail": f"Provider: {settings.EMAIL_PROVIDER}" + (" (console)" if "console" in settings.EMAIL_BACKEND and settings.EMAIL_PROVIDER != "brevo" else "")},
            "debug": settings.DEBUG, "django": django.get_version(), "time": timezone.now(),
            "queue": {"pending_applications": Application.objects.filter(status__in=["pending", "under_review"]).count(),
                      "open_tickets": SupportTicket.objects.exclude(status="resolved").count()},
        })
