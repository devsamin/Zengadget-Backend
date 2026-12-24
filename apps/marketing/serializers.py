from django.utils import timezone
from rest_framework import serializers

from apps.catalog.models import Brand, Category, Product
from apps.catalog.serializers import ImageUrlField

from .models import Banner, Coupon, DiscountRule, FlashSale, Subscriber


class CouponSerializer(serializers.ModelSerializer):
    class Meta:
        model = Coupon
        fields = [
            "id",
            "code",
            "description",
            "type",
            "value",
            "min_spend",
            "max_discount",
            "expires_at",
            "active",
            "used",
            "usage_limit",
            "per_customer_limit",
            "created_at",
        ]
        read_only_fields = ["id", "used", "created_at"]
        extra_kwargs = {"code": {"validators": []}}

    def validate_code(self, value):
        code = value.strip().upper()
        if not code.replace("-", "").replace("_", "").isalnum():
            raise serializers.ValidationError("Use letters, numbers, - and _ only.")
        qs = Coupon.objects.filter(code=code)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(f"Coupon {code} already exists.")
        return code

    def validate(self, attrs):
        coupon_type = attrs.get("type", getattr(self.instance, "type", None))
        value = attrs.get("value", getattr(self.instance, "value", 0))
        if coupon_type == Coupon.Type.PERCENT and not 1 <= value <= 100:
            raise serializers.ValidationError({"value": "A percent coupon must be between 1 and 100."})
        if value < 1:
            raise serializers.ValidationError({"value": "Value must be at least 1."})
        return attrs


class DiscountRuleSerializer(serializers.ModelSerializer):
    """Frontend shape: {scope, targetId}; stored as a real brand or category foreign key."""

    target_id = serializers.IntegerField()
    target_name = serializers.SerializerMethodField()

    class Meta:
        model = DiscountRule
        fields = ["id", "name", "scope", "target_id", "target_name", "percent", "active", "created_at"]
        read_only_fields = ["id", "created_at"]

    def get_target_name(self, obj) -> str:
        target = obj.brand if obj.scope == DiscountRule.Scope.BRAND else obj.category
        return target.name if target else ""

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["target_id"] = (
            instance.brand_id if instance.scope == DiscountRule.Scope.BRAND else instance.category_id
        )
        return data

    def validate(self, attrs):
        scope = attrs.get("scope", getattr(self.instance, "scope", None))
        target_id = attrs.pop("target_id", None)
        if target_id is None and self.instance:
            target_id = self.instance.brand_id or self.instance.category_id
        model = Brand if scope == DiscountRule.Scope.BRAND else Category
        target = model.objects.filter(pk=target_id).first()
        if target is None:
            raise serializers.ValidationError({"target_id": f"No {scope} with this id."})
        attrs["brand"] = target if scope == DiscountRule.Scope.BRAND else None
        attrs["category"] = target if scope == DiscountRule.Scope.CATEGORY else None
        return attrs


class FlashSaleItemSerializer(serializers.Serializer):
    product_id = serializers.PrimaryKeyRelatedField(source="product", queryset=Product.objects.all())
    price = serializers.IntegerField(min_value=1)
    product_name = serializers.CharField(source="product.name", read_only=True)
    regular_price = serializers.IntegerField(source="product.regular_price", read_only=True)

    def validate(self, attrs):
        if attrs["price"] > attrs["product"].regular_price:
            raise serializers.ValidationError(
                {"price": f"Deal price for {attrs['product'].name} must not exceed its regular price."}
            )
        return attrs


class FlashSaleSerializer(serializers.ModelSerializer):
    items = FlashSaleItemSerializer(many=True, required=False)
    is_live = serializers.BooleanField(read_only=True)

    class Meta:
        model = FlashSale
        fields = ["active", "title", "subtitle", "ends_at", "is_live", "items"]

    def validate_items(self, value):
        ids = [item["product"].pk for item in value]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("Each product can appear only once.")
        return value

    def validate(self, attrs):
        active = attrs.get("active", getattr(self.instance, "active", False))
        ends_at = attrs.get("ends_at", getattr(self.instance, "ends_at", None))
        if active and (ends_at is None or ends_at <= timezone.now()):
            raise serializers.ValidationError(
                {"ends_at": "An active flash sale needs an end time in the future."}
            )
        return attrs


class BannerSerializer(serializers.ModelSerializer):
    image = ImageUrlField(required=False, allow_blank=True)

    class Meta:
        model = Banner
        fields = [
            "id",
            "placement",
            "eyebrow",
            "title",
            "subtitle",
            "cta_label",
            "href",
            "image",
            "theme",
            "active",
            "order",
        ]
        read_only_fields = ["id"]


class SubscriberSerializer(serializers.ModelSerializer):
    class Meta:
        model = Subscriber
        fields = ["id", "email", "created_at"]
        read_only_fields = ["id", "created_at"]


class SubscribeSerializer(serializers.Serializer):
    email = serializers.EmailField()
