from rest_framework.routers import SimpleRouter

from . import api

router = SimpleRouter()
router.register("assets", api.AssetViewSet, basename="asset")
router.register("tickets", api.TicketViewSet, basename="ticket")
router.register("providers", api.ProviderViewSet, basename="provider")
router.register("services", api.ServiceRequestViewSet, basename="service")
urlpatterns = router.urls
