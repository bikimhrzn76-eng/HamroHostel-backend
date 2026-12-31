from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from residents.models import OPEN, Admission
from verification.models import FACILITIES, HostelPhoto, HostelProfile, ListingDetails
from verification.validators import check_upload
from .api import add_message, ticket_detail, ticket_row
from .models import Subscription, SupportMessage, SupportTicket
from .entitlements import plan_code
from .plans import PLANS


class IsHostelContact(BasePermission):
    """Owners and managers of a hostel. Not gated by approval, so applicants can ask for help."""

    def has_permission(self, request, view):
        u = request.user
        return bool(u.is_authenticated and u.organization_id and u.role in (User.Role.OWNER, User.Role.MANAGER))


class IsHostelOwner(IsHostelContact):
    def has_permission(self, request, view):
        return super().has_permission(request, view) and request.user.role == User.Role.OWNER


class HostelLogoView(APIView):
    """The owner can set or change the hostel's own logo at any time."""

    permission_classes = [IsHostelOwner]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        file = request.data.get("file")
        check_upload(file, allow_pdf=False)
        hp, _ = HostelProfile.objects.get_or_create(organization=request.user.organization)
        if hp.logo:
            hp.logo.delete(save=False)
        hp.logo = file
        hp.save()
        return Response({"has_logo": True}, status=201)

    def delete(self, request):
        hp = HostelProfile.objects.filter(organization=request.user.organization).first()
        if hp and hp.logo:
            hp.logo.delete(save=False)
            hp.save()
        return Response({"has_logo": False})


class PlanView(APIView):
    permission_classes = [IsHostelContact]

    def get(self, request):
        org = request.user.organization
        sub = Subscription.objects.filter(organization=org).first()
        code = plan_code(org.id)
        used = Admission.objects.filter(organization=org, status__in=OPEN).count()
        plan = PLANS[code]
        return Response({"code": code, "name": plan["name"], "price": plan["price"], "status": sub.status if sub else "active",
                         "residents_used": used, "residents_limit": plan["residents"], "unlimited": plan["unlimited"],
                         "over_limit": plan["residents"] is not None and used > plan["residents"]})


class TicketList(APIView):
    permission_classes = [IsHostelContact]

    def get(self, request):
        from django.db.models import Count
        qs = SupportTicket.objects.filter(organization=request.user.organization).select_related("organization", "created_by").annotate(n=Count("messages"))
        return Response([ticket_row(t) for t in qs])

    def post(self, request):
        subject, category = str(request.data.get("subject", "")).strip(), request.data.get("category", "other")
        if not subject:
            raise serializers.ValidationError({"subject": "Say what you need help with."})
        if category not in SupportTicket.Category.values:
            raise serializers.ValidationError({"category": "Choose a category."})
        ticket = SupportTicket.objects.create(organization=request.user.organization, created_by=request.user, subject=subject[:160], category=category)
        add_message(ticket, request.user, request.data.get("message"), from_admin=False)
        return Response(ticket_detail(ticket), status=201)


def own_ticket(request, pk):
    return get_object_or_404(SupportTicket.objects.select_related("organization", "created_by"), pk=pk, organization=request.user.organization)


class TicketDetail(APIView):
    permission_classes = [IsHostelContact]

    def get(self, request, pk):
        return Response(ticket_detail(own_ticket(request, pk)))


class TicketReply(APIView):
    permission_classes = [IsHostelContact]

    def post(self, request, pk):
        ticket = own_ticket(request, pk)
        add_message(ticket, request.user, request.data.get("body"), from_admin=False)
        return Response(ticket_detail(ticket))


class ListingSerializer(serializers.ModelSerializer):
    seaters = serializers.ListField(child=serializers.IntegerField(min_value=1, max_value=12), required=False, max_length=12)
    facilities = serializers.ListField(child=serializers.ChoiceField(choices=FACILITIES), required=False)
    meals_per_day = serializers.IntegerField(min_value=0, max_value=6, required=False, allow_null=True)

    class Meta:
        model = ListingDetails
        exclude = ("id", "organization", "updated_at")


def listing_state(org):
    listing = ListingDetails.objects.filter(organization=org).first() or ListingDetails(organization=org)
    return {"details": ListingSerializer(listing).data,
            "facility_choices": [{"id": k, "label": v} for k, v in FACILITIES],
            "photos": [{"id": p.id, "category": p.category, "filename": p.original_name} for p in org.photos.all()]}


class ListingView(APIView):
    """What students see on the public page. The owner can change it at any time."""

    permission_classes = [IsHostelOwner]

    def get(self, request):
        return Response(listing_state(request.user.organization))

    def patch(self, request):
        listing, _ = ListingDetails.objects.get_or_create(organization=request.user.organization)
        s = ListingSerializer(listing, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(listing_state(request.user.organization))


class ListingPhotoView(APIView):
    permission_classes = [IsHostelOwner]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        org, category = request.user.organization, request.data.get("category")
        if category not in HostelPhoto.Category.values:
            raise serializers.ValidationError({"category": "Choose what the photo shows."})
        if org.photos.count() >= 12:
            raise serializers.ValidationError({"detail": "You can upload up to 12 photographs."})
        file = request.data.get("file")
        content_type = check_upload(file, allow_pdf=False)
        HostelPhoto.objects.create(organization=org, category=category, image=file, original_name=file.name[:200], size=file.size, content_type=content_type)
        return Response(listing_state(org), status=201)


class ListingPhotoDetailView(APIView):
    permission_classes = [IsHostelOwner]

    def delete(self, request, pk):
        photo = get_object_or_404(HostelPhoto, pk=pk, organization=request.user.organization)
        photo.image.delete(save=False)
        photo.delete()
        return Response(listing_state(request.user.organization))
