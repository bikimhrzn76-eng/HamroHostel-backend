from rest_framework.routers import SimpleRouter

from . import api

router = SimpleRouter()
router.register("meters", api.MeterViewSet, basename="meter")
router.register("readings", api.ReadingViewSet, basename="reading")
urlpatterns = router.urls
