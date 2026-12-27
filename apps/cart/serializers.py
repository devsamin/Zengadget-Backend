from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.catalog.serializers import ProductCardSerializer

from .services import CartView, Line


class CartLineSerializer(serializers.Serializer):
    id = serializers.IntegerField(source="item.id")
    product_id = serializers.IntegerField(source="item.product_id")
    variant_id = serializers.IntegerField(source="item.variant_id", allow_null=True)
    qty = serializers.IntegerField(source="item.qty")
    name = serializers.CharField(source="product.name")
    slug = serializers.CharField(source="product.slug")
    image = serializers.SerializerMethodField()
    brand_name = serializers.CharField(source="product.brand.name")
    variant_label = serializers.CharField(source="product.variant_label")
    variant_name = serializers.SerializerMethodField()
    unit_price = serializers.IntegerField()
    unit_compare_at = serializers.IntegerField(allow_null=True)
    available = serializers.IntegerField()
    line_total = serializers.IntegerField()

    def get_image(self, line: Line) -> str:
        return line.product.images[0] if line.product.images else ""

    def get_variant_name(self, line: Line) -> str:
        return line.item.variant.name if line.item.variant else ""


class CouponStateSerializer(serializers.Serializer):
    code = serializers.CharField()
    valid = serializers.BooleanField()
    message = serializers.CharField()


class CartSerializer(serializers.Serializer):
    """Frontend `cartTotals()` result + resolved lines."""

    cart_token = serializers.SerializerMethodField(help_text="Guests: send back as the X-Cart-Token header.")
    items = CartLineSerializer(source="lines", many=True)
    coupon = serializers.SerializerMethodField()
    area = serializers.CharField()
    subtotal = serializers.IntegerField()
    discount = serializers.IntegerField()
    delivery = serializers.IntegerField()
    total = serializers.IntegerField()
    until_free_delivery = serializers.IntegerField()
    item_count = serializers.IntegerField()

    def get_cart_token(self, view: CartView) -> str | None:
        if view.cart is None or view.cart.user_id:
            return None
        return str(view.cart.pk)

    @extend_schema_field(CouponStateSerializer(allow_null=True))
    def get_coupon(self, view: CartView) -> CouponStateSerializer | None:
        if view.cart is None or not view.cart.coupon_code or view.coupon is None:
            return None
        return {"code": view.cart.coupon_code, "valid": view.coupon.ok, "message": view.coupon.message}


class AddItemSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    variant_id = serializers.IntegerField(required=False, allow_null=True)
    qty = serializers.IntegerField(min_value=1, max_value=99, default=1)


class SetQtySerializer(serializers.Serializer):
    qty = serializers.IntegerField(min_value=1, max_value=99)


class ItemIdsField(serializers.ListField):
    """Ids of the cart lines being bought now; the others stay in the cart."""

    child = serializers.IntegerField()

    def __init__(self, **kwargs):
        super().__init__(**{"required": False, "allow_empty": False, "max_length": 200, **kwargs})


class CouponCodeSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=32)
    item_ids = ItemIdsField()


class WishlistAddSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()


WishlistProductSerializer = ProductCardSerializer
