from django.urls import path

from finance import fonepay
from operations import passes

from . import api

urlpatterns = [
    path("me/", api.MeView.as_view()),
    path("dashboard/", api.DashboardView.as_view()),
    path("summary/", api.SummaryView.as_view()),
    path("statement/", api.StatementView.as_view()),
    path("payments/", api.PaymentsView.as_view()),
    path("payments/<int:pk>/", api.ReceiptView.as_view()),
    path("contacts/", api.ContactsView.as_view()),
    path("leave/", api.LeaveView.as_view()),
    path("leave/<int:pk>/decide/", api.LeaveDecisionView.as_view()),
    path("passes/", passes.PortalPassView.as_view()),
    path("pass-logo/", passes.PortalPassLogoView.as_view()),
    path("passes/<int:pk>/cancel/", passes.PortalPassCancelView.as_view()),
    path("fonepay/", fonepay.PortalFonepayView.as_view()),
    path("fonepay/<str:reference>/check/", fonepay.PortalFonepayCheckView.as_view()),
    path("meals/", api.MealsView.as_view()),
    path("meals/week/", api.MealWeekView.as_view()),
    path("complaints/", api.ComplaintsView.as_view()),
    path("complaints/<int:pk>/photos/<int:photo_id>/", api.ComplaintPhotoView.as_view()),
    path("review/", api.ReviewView.as_view()),
    path("notices/", api.NoticesView.as_view()),
    path("notices/<int:pk>/read/", api.NoticeReadView.as_view()),
    path("events/", api.EventsView.as_view()),
    path("notifications/", api.NotificationsView.as_view()),
    path("notifications/read-all/", api.NotificationReadView.as_view()),
    path("notifications/<int:pk>/read/", api.NotificationReadView.as_view()),
]
