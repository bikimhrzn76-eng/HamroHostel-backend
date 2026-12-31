from django.urls import path
from rest_framework.routers import SimpleRouter

from . import api, fonepay

router = SimpleRouter()
router.register("invoices", api.InvoiceViewSet, basename="invoice")
router.register("payments", api.PaymentViewSet, basename="payment")
router.register("ledger", api.LedgerViewSet, basename="ledger")
router.register("expenses", api.ExpenseViewSet, basename="expense")
urlpatterns = [
    path("fonepay/", fonepay.FonepaySettingsView.as_view()),
    path("booking-payment/", fonepay.BookingPayView.as_view()),
    path("booking-payment/bed/", fonepay.BookingBedView.as_view()),
    path("booking-payment/<str:reference>/check/", fonepay.BookingPayCheckView.as_view()),
    path("summary/", api.SummaryView.as_view()),
    path("profit/", api.ProfitView.as_view()),
    path("balances/", api.BalancesView.as_view()),
    path("statement/<int:pk>/", api.StatementView.as_view()),
    *router.urls,
]
