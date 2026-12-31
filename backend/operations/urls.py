from django.urls import path
from rest_framework.routers import SimpleRouter

from . import api
from .assistant import AssistantView
from .passes import VisitorPassViewSet

router = SimpleRouter()
router.register("visitors", api.VisitorViewSet, basename="visitor")
router.register("passes", VisitorPassViewSet, basename="visitor-pass")
router.register("leave", api.LeaveViewSet, basename="leave")
router.register("complaints", api.ComplaintViewSet, basename="complaint")
router.register("notices", api.NoticeViewSet, basename="notice")
router.register("events", api.EventViewSet, basename="event")
urlpatterns = [path("assistant/", AssistantView.as_view()), *router.urls]
