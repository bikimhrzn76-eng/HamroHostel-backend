"""In-app notifications (with optional email copies) and who a notice or event is meant for."""
import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from finance.models import outstanding_invoices
from residents.models import OPEN, Admission, Booking, Resident, current_enrolment
from verification.delivery import send_email
from .models import Notice, NoticeRead, Notification

log = logging.getLogger("hamro.notify")

NOTICES, MEALS, EVENTS, COMPLAINTS, LEAVE, PAYMENTS = (
    "/app/my/notices", "/app/my/meals", "/app/my/events", "/app/my/complaints", "/app/my/leave", "/app/my/statement")


def users_for(resident):
    """The accounts a resident reads the app with: a resident login, or the student account whose booking was approved."""
    users = {}
    if resident.user_id and resident.user.is_active:
        users[resident.user_id] = resident.user
    for booking in Booking.objects.filter(resident=resident, status=Booking.Status.APPROVED).select_related("student"):
        current = current_enrolment(booking.student) if booking.student.is_active else None
        if current and current.resident_id == resident.id:
            users[booking.student_id] = booking.student
    return list(users.values())


def hostel_residents(org_id):
    """Everyone living in (or about to move into) the hostel: people whose stays have all ended are left out."""
    stays = Admission.objects.filter(organization_id=org_id)
    moved_out = set(stays.values_list("resident_id", flat=True)) - set(stays.filter(status__in=OPEN).values_list("resident_id", flat=True))
    return Resident.objects.filter(organization_id=org_id).exclude(id__in=moved_out).select_related("user")


def _send_later(addresses, subject, text):
    def run():
        for address in addresses:
            try:
                send_email(address, subject, text)
            except Exception:  # an email problem must never break the action that caused it
                log.warning("Notification email could not be sent", exc_info=True)

    if addresses and getattr(settings, "NOTIFY_BY_EMAIL", True):
        transaction.on_commit(lambda: threading.Thread(target=run, daemon=True).start())


def notify_users(org_id, users, kind, title, body="", link=NOTICES, key="", refresh=False, email=False):
    """key stops duplicates; refresh turns an existing one back into an unread one with the new text."""
    addresses = []
    for user in users:
        values = {"organization_id": org_id, "kind": kind, "title": title[:200], "body": body[:300], "link": link}
        if not key:
            Notification.objects.create(user=user, **values)
        elif refresh:
            Notification.objects.update_or_create(user=user, key=key, defaults={**values, "read_at": None, "created_at": timezone.now()})
        else:
            _, created = Notification.objects.get_or_create(user=user, key=key, defaults=values)
            if not created:
                continue
        if user.email:
            addresses.append(user.email)
    if email:
        _send_later(addresses, f"HamroHostel: {title}"[:200], f"{title}\n\n{body}\n\nOpen HamroHostel to read more.")


def notify(org_id, residents, kind, title, **options):
    users = {u.id: u for r in residents for u in users_for(r)}
    notify_users(org_id, users.values(), kind, title, **options)


def notify_all(org_id, kind, title, **options):
    notify(org_id, hostel_residents(org_id), kind, title, **options)


# --- hostel staff and platform admins -------------------------------------

def notify_staff(org_id, kind, title, roles=("owner",), **options):
    """A hostel's own people. options must include the page to open (link)."""
    notify_users(org_id, User.objects.filter(organization_id=org_id, role__in=roles, is_active=True), kind, title, **options)


def notify_admins(org_id, kind, title, **options):
    """Platform admins. org_id is the hostel the event is about."""
    notify_users(org_id, User.objects.filter(role=User.Role.SUPER_ADMIN, is_active=True), kind, title, **options)


def review_posted(org_id, author, rating, comment):
    notify_staff(org_id, "review", f"{author.full_name} rated your hostel {rating} out of 5", body=comment,
                 link="/app", key=f"review:{author.pk}", refresh=True)


# --- notices ---------------------------------------------------------------

def current_room_id(resident):
    stay = Admission.objects.filter(resident=resident, status__in=OPEN).select_related("bed").first()
    return stay.bed.room_id if stay else None


def visible_notices(org_id, resident):
    """Published, not expired, and addressed to this resident."""
    now = timezone.now()
    audience = Q(audience=Notice.Audience.ALL) | Q(audience=Notice.Audience.STUDENTS, residents=resident)
    room = current_room_id(resident)
    if room:
        audience |= Q(audience=Notice.Audience.ROOMS, rooms=room)
    ids = Notice.objects.filter(audience, organization_id=org_id, publish_at__lte=now).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now)).values("id")
    return Notice.objects.filter(id__in=ids).select_related("created_by")


def unread_notice_count(user, notices):
    return notices.exclude(id__in=NoticeRead.objects.filter(user=user).values("notice_id")).count()


def is_live(notice):
    now = timezone.now()
    return notice.publish_at <= now and (notice.expires_at is None or notice.expires_at > now)


def notice_audience(notice):
    if notice.audience == Notice.Audience.STUDENTS:
        return list(notice.residents.select_related("user"))
    if notice.audience == Notice.Audience.ROOMS:
        return list(Resident.objects.filter(organization_id=notice.organization_id, admissions__status__in=OPEN,
                                            admissions__bed__room__in=notice.rooms.all()).distinct().select_related("user"))
    return list(hostel_residents(notice.organization_id))


def _urgent(notice):
    return notice.priority == Notice.Priority.URGENT or notice.category in (Notice.Category.URGENT, Notice.Category.EMERGENCY)


def announce_notice(notice):
    """Called when a notice is posted or edited. Scheduled notices are picked up later by sync()."""
    key = f"notice:{notice.id}"
    users = {u.id: u for r in notice_audience(notice) for u in users_for(r)} if is_live(notice) else {}
    Notification.objects.filter(key=key).exclude(user_id__in=list(users)).delete()
    notify_users(notice.organization_id, users.values(), "notice", f"{'Urgent: ' if _urgent(notice) else ''}{notice.title}",
                 body=notice.body, link=f"{NOTICES}?open={notice.id}", key=key, email=_urgent(notice))


# --- things that become true with time ------------------------------------

def sync(user, resident):
    """Adds notifications for scheduled notices that have gone live and rent that is about to fall due.
    Runs when the list is read, so no background scheduler is needed."""
    org_id = resident.organization_id
    since = max(user.date_joined, timezone.now() - timedelta(days=30))
    for n in visible_notices(org_id, resident).filter(publish_at__gte=since):
        notify_users(org_id, [user], "notice", f"{'Urgent: ' if _urgent(n) else ''}{n.title}", body=n.body,
                     link=f"{NOTICES}?open={n.id}", key=f"notice:{n.id}")
    if user.role == User.Role.GUARDIAN:
        return
    today = timezone.localdate()
    for inv, left in outstanding_invoices(resident):
        if inv.due_on <= today + timedelta(days=3):
            late = inv.due_on < today
            notify_users(org_id, [user], "payment", f"Rent for {inv.period:%B %Y} is {'overdue' if late else 'due soon'}",
                         body=f"NPR {left:,.0f} {'was' if late else 'is'} due on {inv.due_on:%d %b %Y}.",
                         link=PAYMENTS, key=f"{'late' if late else 'soon'}:{inv.id}")
