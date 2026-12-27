import contextlib

from django.db import IntegrityError
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTStatelessUserAuthentication

from apps.catalog.selectors import base_products
from apps.users.models import Customer

from . import services
from .models import WishlistItem
from .serializers import (
    AddItemSerializer,
    CartSerializer,
    CouponCodeSerializer,
    SetQtySerializer,
    WishlistAddSerializer,
    WishlistProductSerializer,
)

CART_TOKEN_HEADER = OpenApiParameter(
    "X-Cart-Token", str, location=OpenApiParameter.HEADER, required=False, description="Guest cart id."
)
AREA_PARAM = OpenApiParameter(
    "area", str, enum=["inside", "outside"], description="Delivery area (default inside)."
)

ITEMS_PARAM = OpenApiParameter(
    "items", str, description="Comma-separated line ids: show and total only these lines."
)


class CartBaseView(APIView):
    """
    Works for guests and signed-in shoppers. Stateless JWT authentication reads the user id
    straight from the signed token without a database query, keeping cart calls fast.
    """

    authentication_classes = [JWTStatelessUserAuthentication]
    permission_classes = [AllowAny]

    @property
    def user_id(self):
        user = self.request.user
        return getattr(user, "id", None) if user and user.is_authenticated else None

    def token(self):
        return self.request.headers.get("X-Cart-Token")

    def cart(self, create=False):
        return services.get_cart(user_id=self.user_id, token=self.token(), create=create)

    def customer(self):
        return Customer.objects.filter(user_id=self.user_id).first() if self.user_id else None

    def respond(self, cart, code=status.HTTP_200_OK, item_ids=None):
        area = self.request.query_params.get("area", "inside")
        area = area if area in ("inside", "outside") else "inside"
        customer = self.customer() if cart is not None and cart.coupon_code else None
        view = services.view_cart(cart, area=area, customer=customer, item_ids=item_ids)
        response = Response(CartSerializer(view).data, status=code)
        if view.cart is not None and not view.cart.user_id:
            response["X-Cart-Token"] = str(view.cart.pk)
        return response


@extend_schema(tags=["cart"], parameters=[CART_TOKEN_HEADER, AREA_PARAM])
class CartView(CartBaseView):
    @extend_schema(responses=CartSerializer, parameters=[ITEMS_PARAM])
    def get(self, request):
        """The cart with live prices, coupon result, delivery charge and totals."""
        raw = request.query_params.get("items")
        try:
            item_ids = None if raw is None else [int(i) for i in raw.split(",") if i]
        except ValueError:
            raise ValidationError({"items": ["Use comma-separated line ids."]}) from None
        return self.respond(self.cart(), item_ids=item_ids)

    @extend_schema(responses=CartSerializer)
    def delete(self, request):
        """Empty the cart and remove the coupon."""
        cart = self.cart()
        if cart:
            services.clear(cart)
        return self.respond(cart)


@extend_schema(tags=["cart"], parameters=[CART_TOKEN_HEADER, AREA_PARAM])
class CartItemsView(CartBaseView):
    @extend_schema(request=AddItemSerializer, responses={201: CartSerializer})
    def post(self, request):
        """Add a product (quantity is capped at available stock). Creates a guest cart if needed."""
        serializer = AddItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cart = self.cart(create=True)
        services.add_item(cart, **serializer.validated_data)
        return self.respond(cart, status.HTTP_201_CREATED)


@extend_schema(tags=["cart"], parameters=[CART_TOKEN_HEADER, AREA_PARAM])
class CartItemDetailView(CartBaseView):
    def _cart_or_404(self):
        cart = self.cart()
        if cart is None:
            raise NotFound("Cart not found.")
        return cart

    @extend_schema(request=SetQtySerializer, responses=CartSerializer)
    def patch(self, request, item_id):
        serializer = SetQtySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cart = self._cart_or_404()
        services.set_quantity(cart, item_id=item_id, qty=serializer.validated_data["qty"])
        return self.respond(cart)

    @extend_schema(responses=CartSerializer)
    def delete(self, request, item_id):
        cart = self._cart_or_404()
        services.remove_item(cart, item_id=item_id)
        return self.respond(cart)


@extend_schema(tags=["cart"], parameters=[CART_TOKEN_HEADER, AREA_PARAM])
class CartCouponView(CartBaseView):
    throttle_scope = "coupon"

    @extend_schema(request=CouponCodeSerializer, responses=CartSerializer)
    def put(self, request):
        """Apply a coupon. 400 with the reason (expired, minimum spend...) when it cannot be used."""
        serializer = CouponCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cart = self.cart(create=True)
        services.apply_coupon(cart, **serializer.validated_data, customer=self.customer())
        return self.respond(cart)

    @extend_schema(responses=CartSerializer)
    def delete(self, request):
        cart = self.cart()
        if cart:
            services.remove_coupon(cart)
        return self.respond(cart)


@extend_schema(
    tags=["cart"], parameters=[CART_TOKEN_HEADER, AREA_PARAM], request=None, responses=CartSerializer
)
class CartMergeView(CartBaseView):
    """Call right after login with the guest X-Cart-Token: its lines move into the account cart."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        cart = services.merge_guest_cart(user_id=self.user_id, token=self.token())
        return self.respond(cart)


# ---------------------------------------------------------------------------
# Wishlist (signed-in customers)
# ---------------------------------------------------------------------------
@extend_schema(tags=["wishlist"])
class WishlistView(APIView):
    authentication_classes = [JWTStatelessUserAuthentication]
    permission_classes = [IsAuthenticated]

    def _products(self):
        ids = list(
            WishlistItem.objects.filter(user_id=self.request.user.id).values_list("product_id", flat=True)
        )
        products = {p.pk: p for p in base_products().filter(pk__in=ids)}
        return [products[i] for i in ids if i in products]

    @extend_schema(responses=WishlistProductSerializer(many=True))
    def get(self, request):
        return Response(WishlistProductSerializer(self._products(), many=True).data)

    @extend_schema(request=WishlistAddSerializer, responses={201: WishlistProductSerializer(many=True)})
    def post(self, request):
        serializer = WishlistAddSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product_id = serializer.validated_data["product_id"]
        if not base_products().filter(pk=product_id).exists():
            raise NotFound("Product not found.")
        with contextlib.suppress(IntegrityError):  # added by a parallel request
            WishlistItem.objects.get_or_create(user_id=request.user.id, product_id=product_id)
        return Response(
            WishlistProductSerializer(self._products(), many=True).data, status=status.HTTP_201_CREATED
        )


@extend_schema(tags=["wishlist"], responses={204: None})
class WishlistItemView(APIView):
    authentication_classes = [JWTStatelessUserAuthentication]
    permission_classes = [IsAuthenticated]

    def delete(self, request, product_id):
        WishlistItem.objects.filter(user_id=request.user.id, product_id=product_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
