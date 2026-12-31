from django.conf import settings
from django.utils import timezone
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers, status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from .models import User
from .phone import clean_phone, normalize_phone_or_none
from .serializers import LoginSerializer, RegisterSerializer, StudentRegisterSerializer, UserSerializer

COOKIE = settings.REFRESH_COOKIE_NAME
COOKIE_PATH = settings.REFRESH_COOKIE_PATH


def set_refresh_cookie(response, token: str, remember: bool = False):
    response.set_cookie(
        COOKIE, token,
        max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()) if remember else None,
        httponly=True, secure=not settings.DEBUG, samesite="Strict", path=COOKIE_PATH,
    )


def clear_refresh_cookie(response):
    response.delete_cookie(COOKIE, path=COOKIE_PATH, samesite="Strict")


def session_response(user, status_code=status.HTTP_200_OK, remember=False):
    refresh = RefreshToken.for_user(user)
    refresh["remember"] = remember
    response = Response({"access": str(refresh.access_token), "user": UserSerializer(user).data}, status=status_code)
    set_refresh_cookie(response, str(refresh), remember)
    return response


class PublicAuthView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def get_authenticate_header(self, request):
        # Without this, DRF answers a failed sign-in with 403. 401 is the right status for bad credentials.
        return "Bearer"


class RegisterView(PublicAuthView):
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return session_response(serializer.save(), status.HTTP_201_CREATED)


class StudentRegisterView(PublicAuthView):
    def post(self, request):
        serializer = StudentRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return session_response(serializer.save(), status.HTTP_201_CREATED)


PORTAL_ROLES = {
    "student": {"seeker", "resident", "guardian"},
    "hostel": {"owner"},
    "staff": {"manager", "warden", "accountant", "cook", "maintenance"},
}
PORTAL_NAMES = {"student": "student", "hostel": "hostel owner", "staff": "staff"}


class LoginView(PublicAuthView):
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        identifier = serializer.validated_data["identifier"].strip()
        password = serializer.validated_data["password"]

        if "@" in identifier:
            user = User.objects.filter(email__iexact=identifier).first()
        else:
            # Accept the normalised form (+97798XXXXXXXX) and the form typed by hand, including older rows saved as typed.
            candidates = {clean_phone(identifier)}
            normalized = normalize_phone_or_none(identifier)
            if normalized:
                candidates.add(normalized)
            user = User.objects.filter(phone__in=candidates).first()
        if not user or not user.is_active or not user.check_password(password):
            raise AuthenticationFailed("Phone, email or password is incorrect.")
        portal = serializer.validated_data.get("portal")
        if portal and user.role not in PORTAL_ROLES[portal]:
            # Only said after the password has matched, so it reveals nothing to a stranger.
            own = next((name for name, roles in PORTAL_ROLES.items() if user.role in roles), None)
            raise AuthenticationFailed(f"This is a {PORTAL_NAMES[own]} account. Please use the {PORTAL_NAMES[own]} login."
                                       if own else "Platform administrators sign in on the admin page.")
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])
        return session_response(user, remember=serializer.validated_data["remember"])


class RefreshView(PublicAuthView):
    throttle_scope = "session"  # runs on every page load, so it must not use up the login limit

    def post(self, request):
        token = request.COOKIES.get(COOKIE)
        serializer = TokenRefreshSerializer(data={"refresh": token or ""})
        try:
            serializer.is_valid(raise_exception=True)
        except (TokenError, serializers.ValidationError, User.DoesNotExist):  # also a cookie for a deleted account or an old database
            response = Response({"detail": "Your session has expired. Log in again."}, status=status.HTTP_401_UNAUTHORIZED)
            clear_refresh_cookie(response)
            return response
        data = serializer.validated_data
        response = Response({"access": data["access"]})
        set_refresh_cookie(response, data["refresh"], bool(RefreshToken(data["refresh"]).get("remember")))  # rotated, one-time-use refresh token
        return response


class LogoutView(PublicAuthView):
    throttle_scope = "session"  # runs on every page load, so it must not use up the login limit

    def post(self, request):
        token = request.COOKIES.get(COOKIE)
        if token:
            try:
                RefreshToken(token).blacklist()
            except TokenError:
                pass
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_refresh_cookie(response)
        return response


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(UserSerializer(request.user).data)


class ChangePasswordView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        user = request.user
        if not user.check_password(request.data.get("current_password", "")):
            raise serializers.ValidationError({"current_password": "That password is incorrect."})
        new = request.data.get("new_password", "")
        try:
            validate_password(new, user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"new_password": list(exc.messages)})
        user.set_password(new)
        user.save(update_fields=["password"])
        return Response(status=status.HTTP_204_NO_CONTENT)
