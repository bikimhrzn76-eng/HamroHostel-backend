from django.urls import path

from . import billing, owner_api

urlpatterns = [
    path("hostel/logo/", owner_api.HostelLogoView.as_view()),
    path("hostel/listing/", owner_api.ListingView.as_view()),
    path("hostel/photos/", owner_api.ListingPhotoView.as_view()),
    path("hostel/photos/<int:pk>/", owner_api.ListingPhotoDetailView.as_view()),
    path("plan/", owner_api.PlanView.as_view()),
    path("subscription/", billing.SubscriptionView.as_view()),
    path("subscription/<str:reference>/check/", billing.SubscriptionCheckView.as_view()),
    path("support/tickets/", owner_api.TicketList.as_view()),
    path("support/tickets/<int:pk>/", owner_api.TicketDetail.as_view()),
    path("support/tickets/<int:pk>/reply/", owner_api.TicketReply.as_view()),
]
