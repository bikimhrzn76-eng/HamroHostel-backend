from django.urls import path

from . import public

urlpatterns = [
    path("my-bookings/", public.MyBookings.as_view()),
    path("hostels/<uuid:org_id>/review/", public.StudentReview.as_view()),
    path("hostels/", public.HostelList.as_view()),
    path("hostels/<uuid:org_id>/", public.HostelDetail.as_view()),
    path("hostels/<uuid:org_id>/book/", public.BookRoom.as_view()),
    path("hostels/<uuid:org_id>/photos/<int:pk>/", public.HostelPhotoFile.as_view()),
]
