from django.urls import path

from . import api

urlpatterns = [
    path("application/", api.ApplicationView.as_view()),
    path("application/hostel/", api.HostelView.as_view()),
    path("application/business/", api.BusinessView.as_view()),
    path("documents/", api.DocumentView.as_view()),
    path("documents/<str:kind>/", api.DocumentDetailView.as_view()),
    path("photos/", api.PhotoView.as_view()),
    path("photos/<int:pk>/", api.PhotoDetailView.as_view()),
    path("logo/", api.LogoView.as_view()),
    path("otp/send/", api.OtpSendView.as_view()),
    path("otp/verify/", api.OtpVerifyView.as_view()),
    path("submit/", api.SubmitView.as_view()),
    path("files/logo/<uuid:pk>/", api.FileView.as_view(), {"kind": "logo"}),
    path("files/<str:kind>/<int:pk>/", api.FileView.as_view()),
    path("admin/applications/", api.AdminApplicationList.as_view()),
    path("admin/applications/<int:pk>/", api.AdminApplicationDetail.as_view()),
    path("admin/applications/<int:pk>/documents/<int:doc_pk>/review/", api.AdminDocumentReview.as_view()),
    path("admin/applications/<int:pk>/decision/", api.AdminDecision.as_view()),
]
