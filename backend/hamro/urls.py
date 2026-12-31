from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path

from finance import salary
from operations import inbox

def api_root(request):
    return JsonResponse({"service": "HamroHostel API", "app": "Open the website at http://localhost:5173"})


def healthz(request):
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("", api_root),
    path("healthz/", healthz),
    path("admin/", admin.site.urls),
    path("api/v1/auth/", include("accounts.urls")),
    path("api/v1/admin/", include("accounts.admin_urls")),
    path("api/v1/staff/", include("accounts.staff_urls")),
    path("api/v1/structure/", include("structure.urls")),
    path("api/v1/residents/", include("residents.urls")),
    path("api/v1/finance/", include("finance.urls")),
    path("api/v1/operations/", include("operations.urls")),
    path("api/v1/food/", include("food.urls")),
    path("api/v1/maintenance/", include("maintenance.urls")),
    path("api/v1/inspections/", include("inspections.urls")),
    path("api/v1/staff-portal/dashboard/", salary.StaffDashboardView.as_view()),
    path("api/v1/salaries/", salary.SalaryListView.as_view()),
    path("api/v1/salaries/<uuid:user_id>/rate/", salary.SalaryRateView.as_view()),
    path("api/v1/salaries/<uuid:user_id>/payments/", salary.SalaryPaymentView.as_view()),
    path("api/v1/salaries/<uuid:user_id>/payments/<int:pk>/", salary.SalaryPaymentView.as_view()),
    path("api/v1/notifications/", inbox.InboxView.as_view()),
    path("api/v1/notifications/read-all/", inbox.InboxReadView.as_view()),
    path("api/v1/notifications/<int:pk>/read/", inbox.InboxReadView.as_view()),
    path("api/v1/portal/", include("portal.urls")),
    path("api/v1/public/", include("verification.public_urls")),
    path("api/v1/verification/", include("verification.urls")),
    path("api/v1/platform/", include("platformadmin.urls")),
    path("api/v1/", include("platformadmin.owner_urls")),
    path("api/v1/utilities/", include("utilities.urls")),
]
