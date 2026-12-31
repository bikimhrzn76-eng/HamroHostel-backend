"""Multi-tenancy toolkit: every business record belongs to one hostel organisation."""
from django.db import models
from rest_framework import mixins, permissions, serializers, viewsets

from .models import Organization, User


class TenantModel(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+", editable=False)

    class Meta:
        abstract = True


def organization_approved(user):
    """Hostels without an application (registered before verification existed) count as approved."""
    if not hasattr(user, "_org_approved"):
        app = getattr(user.organization, "application", None)
        user._org_approved = app is None or app.status == "approved"
    return user._org_approved


class HasRole(permissions.BasePermission):
    """Views declare `roles` (who may write) and `read_roles` (who may read; None means any staff member).
    Owners may do everything. `privileged_actions` are limited to owners and managers."""

    def has_permission(self, request, view):
        user = request.user
        if not (user.is_authenticated and user.organization_id):
            return False
        if not organization_approved(user):
            return False  # registration not approved yet
        if user.role not in (User.Role.RESIDENT, User.Role.GUARDIAN):
            from platformadmin.entitlements import require_for_path  # imported here: platformadmin depends on accounts

            require_for_path(request, user.organization_id)
        if user.role == User.Role.OWNER:
            return True
        if user.role in (User.Role.RESIDENT, User.Role.GUARDIAN):
            return False  # they only use the portal API
        if getattr(view, "action", None) in getattr(view, "privileged_actions", ()):
            return user.role == User.Role.MANAGER
        if request.method in permissions.SAFE_METHODS:
            allowed = getattr(view, "read_roles", None)
            return allowed is None or user.role in allowed
        return user.role in getattr(view, "roles", ())


class TenantSerializer(serializers.ModelSerializer):
    """Rejects any related record that belongs to another hostel."""

    def validate(self, attrs):
        org_id = self.context["request"].user.organization_id
        for value in attrs.values():
            if getattr(value, "organization_id", org_id) != org_id:
                raise serializers.ValidationError("A selected record was not found.")
        return attrs


class TenantScopeMixin:
    permission_classes = [HasRole]
    roles = ()
    read_roles = None
    privileged_actions = ()

    def get_queryset(self):
        return super().get_queryset().filter(organization_id=self.request.user.organization_id)

    def perform_create(self, serializer):
        serializer.save(organization=self.request.user.organization)


class TenantViewSet(TenantScopeMixin, viewsets.ModelViewSet):
    http_method_names = ["get", "post", "patch", "head", "options"]  # history is kept, never deleted


class TenantReadViewSet(TenantScopeMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    pass


def scoped_or_none(model, request, pk):
    try:
        return model.objects.filter(organization_id=request.user.organization_id, pk=pk).first()
    except (ValueError, TypeError):
        return None
