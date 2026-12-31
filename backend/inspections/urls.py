from django.urls import path
from rest_framework.routers import SimpleRouter

from . import api

router = SimpleRouter()
router.register("", api.InspectionViewSet, basename="inspection")
urlpatterns = [path("templates/", api.TemplatesView.as_view()), path("summary/", api.SummaryView.as_view()), *router.urls]
