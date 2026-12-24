from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, mixins, status, viewsets
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.catalog.selectors import base_products
from utils.permissions import IsStaffRole

from . import services
from .models import Review
from .serializers import (
    AdminReviewSerializer,
    ReviewCreateSerializer,
    ReviewSerializer,
    ReviewStatusSerializer,
)


@extend_schema(tags=["reviews"])
class ProductReviewsView(generics.ListCreateAPIView):
    """GET: approved reviews of a product (public). POST: write a review (signed in, held for approval)."""

    serializer_class = ReviewSerializer
    filter_backends = []

    def get_permissions(self):
        return [IsAuthenticated()] if self.request.method == "POST" else [AllowAny()]

    def get_throttles(self):
        if self.request.method == "POST":
            self.throttle_scope = "review"
        return super().get_throttles()

    def product(self):
        return get_object_or_404(base_products(), slug=self.kwargs["slug"])

    def get_queryset(self):
        return Review.objects.filter(product__slug=self.kwargs["slug"], status=Review.Status.APPROVED)

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        breakdown = (
            Review.objects.filter(product__slug=self.kwargs["slug"], status=Review.Status.APPROVED)
            .values("rating")
            .annotate(n=Count("id"))
        )
        response.data["breakdown"] = {str(r): 0 for r in range(1, 6)} | {
            str(b["rating"]): b["n"] for b in breakdown
        }
        return response

    @extend_schema(request=ReviewCreateSerializer, responses={201: ReviewSerializer})
    def post(self, request, *args, **kwargs):
        serializer = ReviewCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        review = services.submit_review(
            user=request.user, product=self.product(), **serializer.validated_data
        )
        return Response(ReviewSerializer(review).data, status=status.HTTP_201_CREATED)


@extend_schema(
    tags=["admin-catalog"],
    parameters=[
        OpenApiParameter("status", str, enum=Review.Status.values),
        OpenApiParameter("search", str, description="Author, title, comment or product name."),
    ],
)
class AdminReviewViewSet(mixins.ListModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """Review moderation (staff+). Approving or rejecting updates the product's rating."""

    serializer_class = AdminReviewSerializer
    permission_classes = [IsStaffRole]
    filter_backends = []

    def get_queryset(self):
        qs = Review.objects.select_related("product")
        p = self.request.query_params
        if p.get("status") in Review.Status.values:
            qs = qs.filter(status=p["status"])
        if search := (p.get("search") or "").strip():
            qs = qs.filter(
                Q(author__icontains=search)
                | Q(title__icontains=search)
                | Q(comment__icontains=search)
                | Q(product__name__icontains=search)
            )
        return qs

    @extend_schema(request=ReviewStatusSerializer, responses=AdminReviewSerializer)
    def partial_update(self, request, pk=None):
        review = self.get_object()
        serializer = ReviewStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.set_status(review=review, status=serializer.validated_data["status"])
        return Response(AdminReviewSerializer(review).data)

    def perform_destroy(self, instance):
        services.delete_review(instance)
