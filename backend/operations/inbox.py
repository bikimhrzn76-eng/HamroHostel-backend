"""The signed-in person's own notifications. Used by the owner, staff and platform admin bell."""
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Notification


def feed(rows):
    return {"unread": rows.filter(read_at__isnull=True).count(), "items": [
        {"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link, "read": bool(n.read_at), "created_at": n.created_at}
        for n in rows[:50]]}


class InboxView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(feed(Notification.objects.filter(user=request.user)))


class InboxReadView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk=None):
        rows = Notification.objects.filter(user=request.user, read_at__isnull=True)
        if pk is not None:
            rows = rows.filter(pk=pk)
        rows.update(read_at=timezone.now())
        return Response({"ok": True})
