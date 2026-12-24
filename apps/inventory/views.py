from django.conf import settings
from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics
from rest_framework.response import Response

from apps.catalog.models import Product
from apps.catalog.selectors import base_products
from utils.permissions import IsStaffRole

from . import services
from .models import InventoryLog
from .serializers import InventoryItemSerializer, InventoryLogSerializer, StockAdjustmentSerializer


@extend_schema(
    tags=["admin-inventory"],
    parameters=[
        OpenApiParameter("search", str),
        OpenApiParameter("stock", str, enum=["in", "low", "out"]),
    ],
)
class InventoryListView(generics.ListAPIView):
    """Stock levels for every product (low = at or below the threshold, default 8)."""

    serializer_class = InventoryItemSerializer
    permission_classes = [IsStaffRole]
    filter_backends = []

    def get_queryset(self):
        qs = (
            Product.objects.select_related("brand", "category")
            .prefetch_related("variants")
            .order_by("stock", "name")
        )
        params = self.request.query_params
        if search := (params.get("search") or "").strip():
            qs = qs.filter(Q(name__icontains=search) | Q(sku__icontains=search))
        stock = params.get("stock")
        if stock == "out":
            qs = qs.filter(stock=0)
        elif stock == "low":
            qs = qs.filter(stock__gt=0, stock__lte=settings.LOW_STOCK_THRESHOLD)
        elif stock == "in":
            qs = qs.filter(stock__gt=settings.LOW_STOCK_THRESHOLD)
        return qs


@extend_schema(tags=["admin-inventory"], request=StockAdjustmentSerializer, responses=InventoryItemSerializer)
class StockAdjustView(generics.GenericAPIView):
    """Set an absolute stock level for a product or one of its variants, with a reason."""

    permission_classes = [IsStaffRole]
    serializer_class = StockAdjustmentSerializer

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        product = services.adjust_stock(
            product_id=data["product_id"],
            variant_id=data.get("variant_id"),
            new_stock=data["new_stock"],
            reason=data["reason"],
            actor=request.user,
        )
        fresh = base_products(storefront=False).get(pk=product.pk)
        return Response(InventoryItemSerializer(fresh).data)


@extend_schema(
    tags=["admin-inventory"],
    parameters=[OpenApiParameter("product", int, description="Only this product's history.")],
)
class InventoryLogListView(generics.ListAPIView):
    """Stock history, newest first."""

    serializer_class = InventoryLogSerializer
    permission_classes = [IsStaffRole]
    filter_backends = []

    def get_queryset(self):
        qs = InventoryLog.objects.select_related("product", "variant", "actor")
        if (product := self.request.query_params.get("product", "")).isdigit():
            qs = qs.filter(product_id=int(product))
        return qs
