import mimetypes
import re
from decimal import Decimal

from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, Throttled
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.admin_views import AdminPagination
from accounts.models import User
from accounts.permissions import IsSuperAdmin
from operations import notify
from . import otp
from .models import PROVINCES, Application, Document, HostelPhoto, HostelProfile, OwnerProfile, VerificationHistory
from .rules import DOC_LABELS, approval_blockers, checklist
from .state import application_state
from .validators import check_upload

MAX_PHOTOS = 12
PHONE_LIKE = r"^\+?[0-9][0-9\- ]{6,18}$"


def log(app, actor, action, detail=""):
    VerificationHistory.objects.create(organization=app.organization, actor=actor, action=action, detail=str(detail)[:500])


class IsApplicant(BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u.is_authenticated and u.role == User.Role.OWNER and u.organization_id and hasattr(u, "application"))


def my_app(request):
    return Application.objects.select_related("organization", "owner").get(owner=request.user)


def editable_app(request):
    app = my_app(request)
    if not app.editable:
        raise PermissionDenied("This application can’t be edited right now.")
    return app


# ---------------------------------------------------------------- owner: details
def coords_from_url(url):
    for pattern in (r"@(-?\d+\.\d+),(-?\d+\.\d+)", r"[?&](?:q|ll)=(-?\d+\.\d+),(-?\d+\.\d+)", r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)"):
        m = re.search(pattern, url)
        if m:
            return Decimal(m.group(1)).quantize(Decimal("0.000001")), Decimal(m.group(2)).quantize(Decimal("0.000001"))
    return None


class HostelInput(serializers.Serializer):
    name = serializers.CharField(max_length=160, required=False, allow_blank=True)
    hostel_type = serializers.ChoiceField(choices=HostelProfile.Type.choices, required=False, allow_blank=True)
    province = serializers.ChoiceField(choices=PROVINCES, required=False, allow_blank=True)
    district = serializers.CharField(max_length=80, required=False, allow_blank=True)
    municipality = serializers.CharField(max_length=120, required=False, allow_blank=True)
    ward = serializers.IntegerField(min_value=1, max_value=35, required=False, allow_null=True)
    address = serializers.CharField(max_length=250, required=False, allow_blank=True)
    latitude = serializers.DecimalField(max_digits=9, decimal_places=6, required=False, allow_null=True)
    longitude = serializers.DecimalField(max_digits=9, decimal_places=6, required=False, allow_null=True)
    maps_url = serializers.URLField(max_length=500, required=False, allow_blank=True)
    contact_phone = serializers.RegexField(PHONE_LIKE, required=False, allow_blank=True, error_messages={"invalid": "Enter a valid phone number."})
    capacity = serializers.IntegerField(min_value=1, max_value=5000, required=False, allow_null=True)

    def validate_latitude(self, v):
        if v is not None and not Decimal("26.3") <= v <= Decimal("30.5"):
            raise serializers.ValidationError("This latitude is outside Nepal.")
        return v

    def validate_longitude(self, v):
        if v is not None and not Decimal("80.0") <= v <= Decimal("88.3"):
            raise serializers.ValidationError("This longitude is outside Nepal.")
        return v


class BusinessInput(serializers.Serializer):
    role = serializers.ChoiceField(choices=OwnerProfile.Role.choices, required=False, allow_blank=True)
    business_registered = serializers.BooleanField(required=False, allow_null=True)
    registration_number = serializers.CharField(max_length=60, required=False, allow_blank=True)
    issuing_authority = serializers.CharField(max_length=120, required=False, allow_blank=True)
    registration_date = serializers.DateField(required=False, allow_null=True)
    has_pan = serializers.BooleanField(required=False, allow_null=True)
    pan_number = serializers.CharField(max_length=9, required=False, allow_blank=True)
    business_phone = serializers.RegexField(PHONE_LIKE, required=False, allow_blank=True, error_messages={"invalid": "Enter a valid phone number."})
    business_email = serializers.EmailField(required=False, allow_blank=True)

    def validate_pan_number(self, v):
        if v and not re.fullmatch(r"\d{9}", v):
            raise serializers.ValidationError("A PAN number has exactly 9 digits.")
        return v

    def validate_registration_date(self, v):
        if v and v > timezone.localdate():
            raise serializers.ValidationError("The registration date can’t be in the future.")
        return v


class ApplicationView(APIView):
    permission_classes = [IsApplicant]

    def get(self, request):
        return Response(application_state(my_app(request)))


class HostelView(APIView):
    permission_classes = [IsApplicant]

    def patch(self, request):
        app = editable_app(request)
        org = app.organization
        s = HostelInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = dict(s.validated_data)
        if d.get("maps_url") and "latitude" not in d and "longitude" not in d:
            coords = coords_from_url(d["maps_url"])
            if coords:
                d["latitude"], d["longitude"] = coords
        hp, _ = HostelProfile.objects.get_or_create(organization=org)
        if "name" in d:
            org.name = d.pop("name")
        for key, value in d.items():
            setattr(hp, key, value)
        if (hp.latitude is None) != (hp.longitude is None):
            raise serializers.ValidationError({"latitude": "Enter both latitude and longitude."})
        hp.save()
        org.city = hp.municipality or hp.district or org.city
        org.save()
        log(app, request.user, "hostel_saved")
        return Response(application_state(app))


class BusinessView(APIView):
    permission_classes = [IsApplicant]

    def patch(self, request):
        app = editable_app(request)
        s = BusinessInput(data=request.data)
        s.is_valid(raise_exception=True)
        op, _ = OwnerProfile.objects.get_or_create(user=request.user)
        for key, value in s.validated_data.items():
            setattr(op, key, value)
        op.save()
        log(app, request.user, "business_saved")
        return Response(application_state(app))


# ---------------------------------------------------------------- owner: files
class DocumentView(APIView):
    permission_classes = [IsApplicant]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        app, op = editable_app(request), getattr(request.user, "owner_profile", None)
        kind = request.data.get("kind")
        if kind not in DOC_LABELS:
            raise serializers.ValidationError({"kind": "Choose a document type."})
        if kind == "business_registration" and not (op and op.business_registered):
            raise serializers.ValidationError({"detail": "Say that the business is registered, in your business details, first."})
        if kind == "pan_certificate" and not (op and op.has_pan):
            raise serializers.ValidationError({"detail": "Say that you have a PAN, in your business details, first."})
        file = request.data.get("file")
        content_type = check_upload(file, allow_pdf=True)
        with transaction.atomic():
            doc = Document.objects.filter(organization=app.organization, kind=kind).first()
            if doc and doc.status == Document.Status.APPROVED:
                raise serializers.ValidationError({"detail": "An approved document can’t be replaced."})
            if doc:
                doc.file.delete(save=False)
            else:
                doc = Document(organization=app.organization, kind=kind)
            doc.file, doc.original_name, doc.size, doc.content_type = file, file.name[:200], file.size, content_type
            doc.status, doc.comment, doc.reviewed_by, doc.reviewed_at, doc.uploaded_at = Document.Status.PENDING, "", None, None, timezone.now()
            doc.save()
            log(app, request.user, "document_uploaded", DOC_LABELS[kind])
        return Response(application_state(app), status=201)


class DocumentDetailView(APIView):
    permission_classes = [IsApplicant]

    def delete(self, request, kind):
        app = editable_app(request)
        doc = get_object_or_404(Document, organization=app.organization, kind=kind)
        if doc.status == Document.Status.APPROVED:
            raise serializers.ValidationError({"detail": "An approved document can’t be removed."})
        doc.file.delete(save=False)
        doc.delete()
        log(app, request.user, "document_removed", DOC_LABELS[kind])
        return Response(application_state(app))


class PhotoView(APIView):
    permission_classes = [IsApplicant]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        app = editable_app(request)
        category = request.data.get("category")
        if category not in HostelPhoto.Category.values:
            raise serializers.ValidationError({"category": "Choose what the photo shows."})
        if app.organization.photos.count() >= MAX_PHOTOS:
            raise serializers.ValidationError({"detail": f"You can upload up to {MAX_PHOTOS} photographs."})
        file = request.data.get("file")
        content_type = check_upload(file, allow_pdf=False)
        HostelPhoto.objects.create(organization=app.organization, category=category, image=file, original_name=file.name[:200], size=file.size, content_type=content_type)
        log(app, request.user, "photo_uploaded", category)
        return Response(application_state(app), status=201)


class PhotoDetailView(APIView):
    permission_classes = [IsApplicant]

    def delete(self, request, pk):
        app = editable_app(request)
        photo = get_object_or_404(HostelPhoto, pk=pk, organization=app.organization)
        photo.image.delete(save=False)
        photo.delete()
        return Response(application_state(app))


class LogoView(APIView):
    permission_classes = [IsApplicant]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        app = editable_app(request)
        file = request.data.get("file")
        check_upload(file, allow_pdf=False)
        hp, _ = HostelProfile.objects.get_or_create(organization=app.organization)
        if hp.logo:
            hp.logo.delete(save=False)
        hp.logo = file
        hp.save()
        return Response(application_state(app), status=201)

    def delete(self, request):
        app = editable_app(request)
        hp = getattr(app.organization, "hostel_profile", None)
        if hp and hp.logo:
            hp.logo.delete(save=False)
            hp.save()
        return Response(application_state(app))


class FileView(APIView):
    """Documents are never public. Only the owning applicant and platform admins can open them."""

    permission_classes = [IsAuthenticated]

    def get(self, request, kind, pk):
        if kind == "document":
            obj = get_object_or_404(Document, pk=pk)
            org_id, stored, name, ctype = obj.organization_id, obj.file, obj.original_name, obj.content_type
        elif kind == "photo":
            obj = get_object_or_404(HostelPhoto, pk=pk)
            org_id, stored, name, ctype = obj.organization_id, obj.image, obj.original_name, obj.content_type
        elif kind == "logo":
            obj = get_object_or_404(HostelProfile, organization_id=pk)
            org_id, stored, name = pk, obj.logo, "logo"
            ctype = mimetypes.guess_type(obj.logo.name)[0] or "application/octet-stream"
        else:
            raise NotFound()
        u = request.user
        same_org = u.organization_id == org_id
        if not stored or not (u.role == User.Role.SUPER_ADMIN or (same_org and (kind == "logo" or u.role == User.Role.OWNER))):
            raise NotFound()
        return FileResponse(stored.open("rb"), content_type=ctype, as_attachment=request.query_params.get("download") == "1", filename=name)


# ---------------------------------------------------------------- owner: OTP and submission
class OtpView(APIView):
    permission_classes = [IsApplicant]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def channel(self, request):
        channel = request.data.get("channel")
        if channel not in ("phone", "email"):
            raise serializers.ValidationError({"channel": "Choose phone or email."})
        return channel


class OtpSendView(OtpView):
    def post(self, request):
        channel = self.channel(request)
        try:
            return Response(otp.send(request.user, channel))
        except otp.Cooldown as exc:
            raise Throttled(wait=exc.seconds, detail=f"Wait {exc.seconds} seconds before asking for another code.")
        except otp.DeliveryError as exc:
            return Response({"detail": str(exc)}, status=503)


class OtpVerifyView(OtpView):
    def post(self, request):
        channel = self.channel(request)
        try:
            otp.verify(request.user, channel, request.data.get("code", ""))
        except otp.OtpError as exc:
            raise serializers.ValidationError({"code": str(exc)})
        return Response({"verified": True})


class SubmitView(APIView):
    permission_classes = [IsApplicant]

    def post(self, request):
        app = editable_app(request)
        org, op = app.organization, getattr(request.user, "owner_profile", None)
        if request.data.get("accept_terms") is not True:
            raise serializers.ValidationError({"detail": "Accept the declaration to submit your application."})
        items, _ = checklist(app)
        problems = [i["label"] for i in items if not i["done"] and i["key"] != "terms"]
        problems += [f"{d.get_kind_display()} must be replaced" for d in org.documents.filter(status__in=["rejected", "resubmission"])]
        rivals = Application.objects.exclude(pk=app.pk).exclude(status__in=["draft", "rejected"])
        hp = getattr(org, "hostel_profile", None)
        if hp and rivals.filter(organization__name__iexact=org.name, organization__hostel_profile__municipality__iexact=hp.municipality).exists():
            problems.append("A hostel with this name is already registered in this municipality")
        if op and op.registration_number and rivals.filter(owner__owner_profile__registration_number=op.registration_number).exists():
            problems.append("This business registration number is already used by another application")
        if problems:
            return Response({"detail": "Finish these first: " + "; ".join(problems) + ".", "missing": problems}, status=400)
        with transaction.atomic():
            was = app.status
            app.status, app.submitted_at, app.terms_accepted_at, app.decision_note = Application.Status.PENDING, timezone.now(), timezone.now(), ""
            if not app.reference_id:
                app.reference_id = f"HH-{timezone.now():%Y}-{app.id:06d}"
            app.save()
            log(app, request.user, "resubmitted" if was == "action_required" else "submitted", app.reference_id)
            notify.notify_admins(org.pk, "verification", f"{org.name or app.owner.full_name} {'resubmitted' if was == 'action_required' else 'applied'} for verification",
                                 body=f"Application {app.reference_id} from {app.owner.full_name}.", link="/app/verification")
        return Response(application_state(app))


# ---------------------------------------------------------------- platform admin
def admin_row(app):
    hp = getattr(app.organization, "hostel_profile", None)
    docs = list(app.organization.documents.all())
    return {
        "id": app.id, "reference_id": app.reference_id, "status": app.status, "hostel": app.organization.name or "Unnamed hostel",
        "location": ", ".join(filter(None, [hp.municipality, hp.district])) if hp else "",
        "owner": app.owner.full_name, "phone": app.owner.phone, "email": app.owner.email, "submitted_at": app.submitted_at,
        "documents": {"pending": sum(d.status == "pending" for d in docs), "approved": sum(d.status == "approved" for d in docs),
                      "needs_action": sum(d.status in ("rejected", "resubmission") for d in docs)},
    }


class AdminApplicationList(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        p = request.query_params
        qs = Application.objects.select_related("organization__hostel_profile", "owner").prefetch_related("organization__documents")
        status = p.get("status")
        qs = qs.filter(status=status) if status in Application.Status.values else qs.exclude(status="draft")
        q = p.get("q", "").strip()
        if q:
            qs = qs.filter(Q(organization__name__icontains=q) | Q(reference_id__icontains=q) | Q(owner__full_name__icontains=q)
                           | Q(owner__phone__icontains=q) | Q(owner__owner_profile__registration_number__icontains=q))
        qs = qs.order_by("-submitted_at", "-id")
        paginator = AdminPagination()
        page = paginator.paginate_queryset(qs, request)
        return paginator.get_paginated_response([admin_row(a) for a in page])


def load_application(pk):
    return get_object_or_404(Application.objects.select_related("organization", "owner"), pk=pk)


class AdminApplicationDetail(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request, pk):
        return Response(application_state(load_application(pk), admin=True))


class AdminDocumentReview(APIView):
    permission_classes = [IsSuperAdmin]
    OUTCOMES = {"approve": "approved", "reject": "rejected", "resubmission": "resubmission"}

    def post(self, request, pk, doc_pk):
        app = load_application(pk)
        doc = get_object_or_404(Document, pk=doc_pk, organization=app.organization)
        decision, comment = request.data.get("decision"), str(request.data.get("comment", "")).strip()
        if app.status not in ("pending", "under_review", "action_required"):
            raise serializers.ValidationError({"detail": "Documents can only be reviewed on a submitted application."})
        if decision not in self.OUTCOMES:
            raise serializers.ValidationError({"detail": "Choose approve, reject or resubmission."})
        if decision != "approve" and not comment:
            raise serializers.ValidationError({"comment": "Tell the owner what is wrong."})
        with transaction.atomic():
            doc.status, doc.comment, doc.reviewed_by, doc.reviewed_at = self.OUTCOMES[decision], comment, request.user, timezone.now()
            doc.save()
            if app.status == "pending":
                app.status = Application.Status.UNDER_REVIEW
                app.save(update_fields=["status"])
            log(app, request.user, f"document_{self.OUTCOMES[decision]}", f"{DOC_LABELS[doc.kind]}: {comment}".strip(": "))
            if decision != "approve":
                notify.notify_staff(app.organization_id, "verification", f"{DOC_LABELS[doc.kind]} needs to be replaced",
                                    body=comment, link="/app")
        return Response(application_state(app, admin=True))


class AdminDecision(APIView):
    permission_classes = [IsSuperAdmin]

    def post(self, request, pk):
        app = load_application(pk)
        decision, note = request.data.get("decision"), str(request.data.get("comment", "")).strip()
        if app.status == "draft":
            raise serializers.ValidationError({"detail": "The owner has not submitted this application yet."})
        S = Application.Status
        with transaction.atomic():
            if decision == "start_review" and app.status == S.PENDING:
                app.status = S.UNDER_REVIEW
            elif decision == "approve":
                blockers = approval_blockers(app)
                if app.status not in (S.PENDING, S.UNDER_REVIEW) or blockers:
                    raise serializers.ValidationError({"detail": "Can’t approve yet: " + ("; ".join(blockers) or f"the application is {app.status}") + "."})
                app.status, app.decision_note = S.APPROVED, note
            elif decision in ("reject", "request_action") and app.status in (S.PENDING, S.UNDER_REVIEW, S.ACTION_REQUIRED):
                if not note:
                    raise serializers.ValidationError({"comment": "Give the owner a reason."})
                app.status, app.decision_note = (S.REJECTED if decision == "reject" else S.ACTION_REQUIRED), note
            else:
                raise serializers.ValidationError({"detail": "That action isn’t available for this application."})
            if decision != "start_review":
                app.decided_at, app.reviewed_by = timezone.now(), request.user
            app.save()
            log(app, request.user, f"application_{decision}", note)
            if decision != "start_review":
                title = {"approve": "Your hostel is verified and listed", "reject": "Your verification was rejected",
                         "request_action": "Your verification needs changes"}[decision]
                notify.notify_staff(app.organization_id, "verification", title, body=note, link="/app")
        return Response(application_state(app, admin=True))
