from django.conf import settings
from django.db.models import Count, Q
from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import generics, serializers, status, viewsets
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from utils import cache as zcache
from utils.integrations.cloudinary_media import ALLOWED_KINDS, upload_image
from utils.permissions import IsManagerRole, StaffReadManagerWrite

from . import selectors, services
from .models import Brand, Category, Product
from .serializers import (
    AdminProductSerializer,
    BrandSerializer,
    CategorySerializer,
    ProductCardSerializer,
    ProductDetailSerializer,
    ProductSuggestionSerializer,
)


class PublicCatalogView(APIView):
    """
    Base for public catalogue reads: no authentication (skips the JWT user lookup, one less
    database round trip) and responses served from Redis.
    """

    authentication_classes = []
    permission_classes = [AllowAny]


def _storefront_counts(field: str) -> dict[int, int]:
    rows = (
        Product.objects.filter(
            status=Product.Status.ACTIVE, brand__active=True, category_id__in=selectors.visible_category_ids()
        )
        .values(field)
        .annotate(n=Count("id"))
    )
    return {row[field]: row["n"] for row in rows}


# ---------------------------------------------------------------------------
# Public: categories & brands
# ---------------------------------------------------------------------------
def _category_payload() -> list[dict]:
    visible = selectors.visible_category_ids()
    direct = _storefront_counts("category_id")
    categories = list(Category.objects.filter(pk__in=visible).order_by("position", "name"))
    meta = selectors.catalog_meta()["categories"]
    for category in categories:
        family = selectors.category_family(category.pk, meta)
        category.product_count = sum(direct.get(cid, 0) for cid in family)
    return CategorySerializer(categories, many=True).data


@extend_schema(tags=["storefront"], responses=CategorySerializer(many=True))
class CategoryListView(PublicCatalogView):
    """All visible categories (flat list; build the tree with `parentId`). Includes product counts."""

    def get(self, request):
        key = zcache.make_key((zcache.CATALOG,), "categories")
        return zcache.cached_response(key, _category_payload, settings.CACHE_TTL_CATALOG)


@extend_schema(tags=["storefront"], responses=CategorySerializer)
class CategoryDetailView(PublicCatalogView):
    def get(self, request, slug):
        key = zcache.make_key((zcache.CATALOG,), "categories")
        data, _ = zcache.get_or_set(key, _category_payload, settings.CACHE_TTL_CATALOG)
        for category in data:
            if category["slug"] == slug:
                return Response(category)
        raise Http404


def _brand_payload() -> list[dict]:
    counts = _storefront_counts("brand_id")
    brands = list(selectors.storefront_brands())
    for brand in brands:
        brand.product_count = counts.get(brand.pk, 0)
    return BrandSerializer(brands, many=True).data


@extend_schema(tags=["storefront"], responses=BrandSerializer(many=True))
class BrandListView(PublicCatalogView):
    def get(self, request):
        key = zcache.make_key((zcache.CATALOG,), "brands")
        return zcache.cached_response(key, _brand_payload, settings.CACHE_TTL_CATALOG)


@extend_schema(tags=["storefront"], responses=BrandSerializer)
class BrandDetailView(PublicCatalogView):
    def get(self, request, slug):
        key = zcache.make_key((zcache.CATALOG,), "brands")
        data, _ = zcache.get_or_set(key, _brand_payload, settings.CACHE_TTL_CATALOG)
        for brand in data:
            if brand["slug"] == slug:
                return Response(brand)
        raise Http404


# ---------------------------------------------------------------------------
# Public: products
# ---------------------------------------------------------------------------
PRODUCT_LIST_PARAMS = [
    OpenApiParameter("search", str, description="All words must match name, brand, category or SKU."),
    OpenApiParameter(
        "category", str, description="Category id(s) or slug(s), comma-separated. Includes sub-categories."
    ),
    OpenApiParameter("brand", str, description="Brand id(s) or slug(s), comma-separated."),
    OpenApiParameter("minPrice", int),
    OpenApiParameter("maxPrice", int),
    OpenApiParameter("inStock", bool),
    OpenApiParameter("onSale", bool),
    OpenApiParameter("flashSale", bool),
    OpenApiParameter("featured", bool),
    OpenApiParameter("bestSeller", bool),
    OpenApiParameter("newArrival", bool),
    OpenApiParameter(
        "sort", str, enum=["popular", "newest", "price-asc", "price-desc", "rating", "relevance"]
    ),
    OpenApiParameter("page", int),
    OpenApiParameter("pageSize", int, description="Default 12, max 100."),
]
LIST_KEYS = [p.name for p in PRODUCT_LIST_PARAMS]


@extend_schema(tags=["storefront"], parameters=PRODUCT_LIST_PARAMS)
class ProductListView(generics.ListAPIView):
    """Storefront product grid: search, filters, 5 sort orders, pagination (cached per query)."""

    authentication_classes = []
    permission_classes = [AllowAny]
    serializer_class = ProductCardSerializer
    filter_backends = []

    def get_queryset(self):
        return selectors.card_products(selectors.filter_products(self.request.query_params))

    def list(self, request, *args, **kwargs):
        params = {k: request.query_params.get(k, "") for k in LIST_KEYS}
        key = zcache.make_key((zcache.CATALOG,), "products", zcache.hash_params(params))

        def produce():
            page = self.paginate_queryset(self.get_queryset())
            return self.get_paginated_response(self.get_serializer(page, many=True).data).data

        ttl = selectors.catalog_ttl(settings.CACHE_TTL_PRODUCT_LIST)
        return zcache.cached_response(key, produce, ttl)


def _product_or_404(slug: str) -> Product:
    product = selectors.base_products().filter(slug=slug).first()
    if product is None:
        raise Http404
    return product


@extend_schema(tags=["storefront"], responses=ProductDetailSerializer)
class ProductDetailView(PublicCatalogView):
    """Product page: full details, variants, specifications and the live price."""

    def get(self, request, slug):
        key = zcache.make_key((zcache.CATALOG,), "product", slug)
        ttl = selectors.catalog_ttl(settings.CACHE_TTL_CATALOG)
        return zcache.cached_response(key, lambda: ProductDetailSerializer(_product_or_404(slug)).data, ttl)


@extend_schema(tags=["storefront"], responses=ProductCardSerializer(many=True))
class RelatedProductsView(PublicCatalogView):
    """Up to 8 best-selling products from the same category family."""

    def get(self, request, slug):
        def produce():
            product = _product_or_404(slug)
            return ProductCardSerializer(selectors.related_products(product), many=True).data

        key = zcache.make_key((zcache.CATALOG,), "related", slug)
        return zcache.cached_response(key, produce, selectors.catalog_ttl(settings.CACHE_TTL_CATALOG))


@extend_schema(
    tags=["storefront"],
    parameters=[OpenApiParameter("q", str, required=True, description="At least 2 characters.")],
    responses=ProductSuggestionSerializer(many=True),
)
class ProductSuggestView(PublicCatalogView):
    """Search-as-you-type: up to 6 matching products."""

    def get(self, request):
        q = (request.query_params.get("q") or "").strip()[:60]
        if len(q) < 2:
            return Response([])

        def produce():
            qs = selectors.search_products(selectors.base_products(), q).order_by("-search_score", "-sold")[
                :6
            ]
            return ProductSuggestionSerializer(qs, many=True).data

        key = zcache.make_key((zcache.CATALOG,), "suggest", zcache.hash_params({"q": q.lower()}))
        return zcache.cached_response(key, produce, selectors.catalog_ttl(settings.CACHE_TTL_PRODUCT_LIST))


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------
@extend_schema(
    tags=["admin-catalog"],
    parameters=[
        OpenApiParameter("search", str, description="Name, SKU, brand or category."),
        OpenApiParameter("status", str, enum=["active", "draft", "archived"]),
        OpenApiParameter("category", int),
        OpenApiParameter("brand", int),
        OpenApiParameter("stock", str, enum=["in", "low", "out"]),
        OpenApiParameter("ordering", str, enum=["-created_at", "name", "price", "-price", "stock", "-sold"]),
    ],
)
class AdminProductViewSet(viewsets.ModelViewSet):
    """Products with cost price. Staff can read; managers create, edit and delete."""

    serializer_class = AdminProductSerializer
    permission_classes = [StaffReadManagerWrite]
    filter_backends = []

    def get_queryset(self):
        qs = selectors.base_products(storefront=False)
        params = self.request.query_params
        if search := (params.get("search") or "").strip():
            qs = qs.filter(
                Q(name__icontains=search)
                | Q(sku__icontains=search)
                | Q(brand__name__icontains=search)
                | Q(category__name__icontains=search)
            )
        if params.get("status") in Product.Status.values:
            qs = qs.filter(status=params["status"])
        if (category := params.get("category", "")).isdigit():
            qs = qs.filter(category_id__in=selectors.category_family(int(category)))
        if (brand := params.get("brand", "")).isdigit():
            qs = qs.filter(brand_id=int(brand))
        stock = params.get("stock")
        if stock == "out":
            qs = qs.filter(stock=0)
        elif stock == "low":
            qs = qs.filter(stock__gt=0, stock__lte=settings.LOW_STOCK_THRESHOLD)
        elif stock == "in":
            qs = qs.filter(stock__gt=0)
        ordering = params.get("ordering", "-created_at")
        allowed = {"-created_at", "name", "price", "-price", "stock", "-sold"}
        return qs.order_by(ordering if ordering in allowed else "-created_at", "-id")

    def _respond(self, product, code=status.HTTP_200_OK):
        fresh = selectors.base_products(storefront=False).get(pk=product.pk)
        return Response(self.get_serializer(fresh).data, status=code)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = services.save_product(
            instance=None, data=dict(serializer.validated_data), actor=request.user
        )
        return self._respond(product, status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        product = services.save_product(
            instance=instance, data=dict(serializer.validated_data), actor=request.user
        )
        return self._respond(product)

    def perform_destroy(self, instance):
        services.delete_product(instance)


@extend_schema(tags=["admin-catalog"])
class AdminCategoryViewSet(viewsets.ModelViewSet):
    """All categories, including hidden ones. Deleting is refused while products or sub-categories use it."""

    serializer_class = CategorySerializer
    permission_classes = [StaffReadManagerWrite]
    pagination_class = None
    filter_backends = []

    def get_queryset(self):
        return Category.objects.annotate(product_count=Count("products")).order_by("position", "name")

    def perform_create(self, serializer):
        serializer.instance = services.save_category(instance=None, data=dict(serializer.validated_data))

    def perform_update(self, serializer):
        serializer.instance = services.save_category(
            instance=serializer.instance, data=dict(serializer.validated_data)
        )

    def perform_destroy(self, instance):
        services.delete_category(instance)


@extend_schema(tags=["admin-catalog"])
class AdminBrandViewSet(viewsets.ModelViewSet):
    serializer_class = BrandSerializer
    permission_classes = [StaffReadManagerWrite]
    pagination_class = None
    filter_backends = []

    def get_queryset(self):
        return Brand.objects.annotate(product_count=Count("products")).order_by("name")

    def perform_create(self, serializer):
        serializer.instance = services.save_brand(instance=None, data=dict(serializer.validated_data))

    def perform_update(self, serializer):
        serializer.instance = services.save_brand(
            instance=serializer.instance, data=dict(serializer.validated_data)
        )

    def perform_destroy(self, instance):
        services.delete_brand(instance)


@extend_schema(
    tags=["admin-catalog"],
    request={
        "multipart/form-data": inline_serializer(
            name="ImageUploadRequest",
            fields={
                "file": serializers.FileField(),
                "kind": serializers.ChoiceField(choices=sorted(ALLOWED_KINDS)),
            },
        )
    },
    responses={
        201: inline_serializer(
            name="ImageUploadResponse",
            fields={
                "url": serializers.URLField(),
                "public_id": serializers.CharField(),
                "width": serializers.IntegerField(allow_null=True),
                "height": serializers.IntegerField(allow_null=True),
            },
        )
    },
)
class ImageUploadView(APIView):
    """Upload a PNG/JPG/WebP (max 8 MB) to Cloudinary; use the returned `url` in product images etc."""

    permission_classes = [IsManagerRole]
    parser_classes = [MultiPartParser]
    throttle_scope = "upload"

    def post(self, request):
        file = request.FILES.get("file")
        if file is None:
            raise serializers.ValidationError({"file": ["Choose an image to upload."]})
        kind = request.data.get("kind", "products")
        return Response(upload_image(file, kind=kind), status=status.HTTP_201_CREATED)
