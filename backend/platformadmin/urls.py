from django.urls import path

from . import api, payments

urlpatterns = [
    path("overview/", api.OverviewView.as_view()),
    path("users/", api.UserListView.as_view()),
    path("users/<uuid:pk>/active/", api.UserActiveView.as_view()),
    path("plans/", api.PlanListView.as_view()),
    path("plans/<uuid:pk>/", api.PlanChangeView.as_view()),
    path("fonepay/", payments.FonepaySetupView.as_view()),
    path("payments/", payments.PaymentListView.as_view()),
    path("payments/<int:pk>/verify/", payments.VerifyView.as_view()),
    path("payments/remind/<uuid:pk>/", payments.RemindView.as_view()),
    path("audit/", api.AuditListView.as_view()),
    path("support/", api.AdminTicketList.as_view()),
    path("support/<int:pk>/", api.AdminTicketDetail.as_view()),
    path("support/<int:pk>/reply/", api.AdminTicketReply.as_view()),
    path("support/<int:pk>/status/", api.AdminTicketStatus.as_view()),
    path("system/", api.SystemView.as_view()),
]
