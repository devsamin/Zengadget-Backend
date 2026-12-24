from django.db.models import Prefetch
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core import activity
from utils import cache as zcache
from utils.csv_export import csv_response
from utils.permissions import IsManagerRole

from . import services
from .models import Banner, Coupon, DiscountRule, FlashSale, FlashSaleItem, Subscriber
from .serializers import (
    BannerSerializer,
    CouponSerializer,
    DiscountRuleSerializer,
    FlashSaleSerializer,
    SubscriberSerializer,
    SubscribeSerializer,
)


class InvalidatingModelViewSet(viewsets.ModelViewSet):
    """ModelViewSet that bumps cache namespaces after every successful write."""

    invalidates: tuple[str, ...] = ()

    def perform_create(self, serializer):
        super().perform_create(serializer)
        zcache.bump_after_commit(*self.invalidates)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        zcache.bump_after_commit(*self.invalidates)

    def perform_destroy(self, instance):
        super().perform_destroy(instance)
        zcache.bump_after_commit(*self.invalidates)


@extend_schema(tags=["admin-marketing"])
class CouponViewSet(viewsets.ModelViewSet):
    """Coupon codes (percent or fixed, minimum spend, cap, expiry, usage limits). Manager+."""

    serializer_class = CouponSerializer
    permission_classes = [IsManagerRole]
    queryset = Coupon.objects.all()
    search_fields = ["code", "description"]
    filterset_fields = ["active", "type"]
    ordering_fields = ["created_at", "expires_at", "used", "code"]

    def perform_create(self, serializer):
        coupon = serializer.save()
        activity.record("marketing", f"Coupon {coupon.code} created")


@extend_schema(tags=["admin-marketing"])
class DiscountRuleViewSet(InvalidatingModelViewSet):
    """Automatic % off a brand or a category (including its sub-categories). Manager+."""

    serializer_class = DiscountRuleSerializer
    permission_classes = [IsManagerRole]
    queryset = DiscountRule.objects.select_related("brand", "category")
    pagination_class = None
    filter_backends = []
    invalidates = (zcache.CATALOG, zcache.CONTENT)


@extend_schema(tags=["admin-marketing"])
class FlashSaleView(APIView):
    """The single store-wide flash sale: switch, title, end time and the deal prices."""

    permission_classes = [IsManagerRole]

    def _payload(self):
        sale = FlashSale.objects.prefetch_related(
            Prefetch("items", queryset=FlashSaleItem.objects.select_related("product"))
        ).get(pk=FlashSale.load().pk)
        return FlashSaleSerializer(sale).data

    @extend_schema(responses=FlashSaleSerializer)
    def get(self, request):
        return Response(self._payload())

    @extend_schema(request=FlashSaleSerializer, responses=FlashSaleSerializer)
    def put(self, request):
        serializer = FlashSaleSerializer(FlashSale.load(), data=request.data)
        serializer.is_valid(raise_exception=True)
        services.save_flash_sale(data=dict(serializer.validated_data))
        return Response(self._payload())


@extend_schema(tags=["admin-marketing"])
class BannerViewSet(InvalidatingModelViewSet):
    """Hero slides, promo cards and the wide banner on the home page. Manager+."""

    serializer_class = BannerSerializer
    permission_classes = [IsManagerRole]
    queryset = Banner.objects.all()
    pagination_class = None
    filterset_fields = ["placement", "active"]
    invalidates = (zcache.CONTENT,)


@extend_schema(
    tags=["admin-marketing"], parameters=[OpenApiParameter("search", str, description="Email contains.")]
)
class SubscriberViewSet(mixins.ListModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """Newsletter subscribers. Manager+."""

    serializer_class = SubscriberSerializer
    permission_classes = [IsManagerRole]
    queryset = Subscriber.objects.all()
    search_fields = ["email"]

    @extend_schema(responses={(200, "text/csv"): str})
    @action(detail=False, methods=["get"], url_path="export")
    def export(self, request):
        """Download all subscribers as CSV."""
        rows = [["Email", "Subscribed at"]]
        rows += [[s.email, s.created_at.isoformat()] for s in self.filter_queryset(self.get_queryset())]
        return csv_response("zengadget-subscribers.csv", rows)


@extend_schema(tags=["storefront"], request=SubscribeSerializer, responses={201: SubscriberSerializer})
class NewsletterSubscribeView(generics.GenericAPIView):
    """Public newsletter signup (throttled)."""

    authentication_classes = []
    permission_classes = [AllowAny]
    serializer_class = SubscribeSerializer
    throttle_scope = "newsletter"

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        subscriber = services.subscribe(serializer.validated_data["email"])
        return Response(SubscriberSerializer(subscriber).data, status=status.HTTP_201_CREATED)
