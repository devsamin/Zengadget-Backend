from django.conf import settings
from django.db import transaction
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import generics, serializers, status
from rest_framework.permissions import SAFE_METHODS, AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.notify import store_notify_emails
from utils import cache as zcache
from utils.email import send_templated_email
from utils.permissions import IsAdminRole, IsManagerRole

from .models import HomeSection, SiteContent, StoreSettings
from .selectors import build_home, build_public_settings
from .serializers import (
    ContactMessageSerializer,
    HomeSectionSerializer,
    PublicStoreSettingsSerializer,
    SiteContentSerializer,
    StoreSettingsSerializer,
)


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------
@extend_schema(
    tags=["storefront"],
    responses=inline_serializer(
        name="HomePage",
        fields={
            "announcement": serializers.DictField(),
            "hero": serializers.ListField(child=serializers.DictField()),
            "sections": serializers.ListField(child=serializers.DictField()),
        },
    ),
)
class HomeView(APIView):
    """
    Everything the home page needs in ONE cached response: announcement, hero slides and the
    active sections in admin order (each with its products, banners, brands or reviews).
    """

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        from apps.catalog.selectors import catalog_ttl

        key = zcache.make_key((zcache.CATALOG, zcache.CONTENT), "home")
        return zcache.cached_response(key, build_home, catalog_ttl(settings.CACHE_TTL_HOME))


@extend_schema(
    tags=["storefront"],
    responses=inline_serializer(
        name="PublicSettings",
        fields={
            "assistant": serializers.BooleanField(),
            "settings": PublicStoreSettingsSerializer(),
            "announcement": serializers.DictField(),
            "footer": serializers.DictField(),
        },
    ),
)
class PublicSettingsView(APIView):
    """Store name, contact details, delivery charges, enabled payment methods, policies, footer."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        key = zcache.make_key((zcache.CONTENT,), "settings")
        response = zcache.cached_response(key, build_public_settings, settings.CACHE_TTL_CATALOG)
        # Show the chat button? Not cached, so it follows the server's keys right after a restart.
        response.data = {**response.data, "assistant": settings.ASSISTANT_ENABLED}
        return response


@extend_schema(tags=["storefront"], responses={201: ContactMessageSerializer})
class ContactView(generics.CreateAPIView):
    """Contact form. Saved for the team and forwarded by email (throttled)."""

    authentication_classes = []
    permission_classes = [AllowAny]
    serializer_class = ContactMessageSerializer
    throttle_scope = "contact"

    @transaction.atomic
    def perform_create(self, serializer):
        message = serializer.save()
        send_templated_email(
            subject=f"Contact form: {message.subject or message.name}",
            template_name="content/emails/contact_message.txt",
            context={"m": message},
            to=store_notify_emails(),
            dedupe_key=f"contact:{message.pk}",
        )


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------
class SettingsPermission(IsManagerRole):
    """Managers may read the settings; only admins may change them."""

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return super().has_permission(request, view)
        return IsAdminRole().has_permission(request, view)


@extend_schema(tags=["admin-content"])
class AdminSettingsView(APIView):
    permission_classes = [SettingsPermission]

    @extend_schema(responses=StoreSettingsSerializer)
    def get(self, request):
        return Response(StoreSettingsSerializer(StoreSettings.load()).data)

    @extend_schema(request=StoreSettingsSerializer, responses=StoreSettingsSerializer)
    def patch(self, request):
        serializer = StoreSettingsSerializer(StoreSettings.load(), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            serializer.save()
            zcache.bump_after_commit(zcache.CONTENT)
        return Response(serializer.data)


@extend_schema(tags=["admin-content"])
class AdminSiteContentView(APIView):
    """Announcement bar messages and footer."""

    permission_classes = [IsManagerRole]

    @extend_schema(responses=SiteContentSerializer)
    def get(self, request):
        return Response(SiteContentSerializer(SiteContent.load()).data)

    @extend_schema(request=SiteContentSerializer, responses=SiteContentSerializer)
    def patch(self, request):
        serializer = SiteContentSerializer(SiteContent.load(), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            serializer.save()
            zcache.bump_after_commit(zcache.CONTENT)
        return Response(serializer.data)


@extend_schema(tags=["admin-content"])
class AdminHomeSectionsView(APIView):
    """
    Home page sections. PUT the full list in display order: sections not in the list are
    removed, new ones (no `id`) are created. This makes drag-and-drop reordering one request.
    """

    permission_classes = [IsManagerRole]

    @extend_schema(responses=HomeSectionSerializer(many=True))
    def get(self, request):
        return Response(HomeSectionSerializer(HomeSection.objects.all(), many=True).data)

    @extend_schema(request=HomeSectionSerializer(many=True), responses=HomeSectionSerializer(many=True))
    def put(self, request):
        serializer = HomeSectionSerializer(data=request.data, many=True)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            keep = []
            for position, item in enumerate(serializer.validated_data):
                section = HomeSection.objects.filter(pk=item.get("id")).first() if item.get("id") else None
                section = section or HomeSection()
                section.type = item["type"]
                section.title = item["title"]
                section.category = item.get("category")
                section.active = item.get("active", True)
                section.position = position
                section.save()
                keep.append(section.pk)
            HomeSection.objects.exclude(pk__in=keep).delete()
            zcache.bump_after_commit(zcache.CONTENT)
        return Response(
            HomeSectionSerializer(HomeSection.objects.all(), many=True).data, status=status.HTTP_200_OK
        )
