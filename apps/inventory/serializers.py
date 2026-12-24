from django.conf import settings
from rest_framework import serializers

from apps.catalog.models import Product
from apps.catalog.serializers import VariantSerializer

from .models import InventoryLog


class InventoryItemSerializer(serializers.ModelSerializer):
    image = serializers.SerializerMethodField()
    brand_name = serializers.CharField(source="brand.name", read_only=True)
    category_name = serializers.CharField(source="category.name", read_only=True)
    variants = VariantSerializer(many=True, read_only=True)
    stock_status = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "sku",
            "image",
            "brand_name",
            "category_name",
            "status",
            "stock",
            "sold",
            "cost_price",
            "variant_label",
            "variants",
            "stock_status",
        ]

    def get_image(self, obj) -> str:
        return obj.images[0] if obj.images else ""

    def get_stock_status(self, obj) -> str:
        if obj.stock == 0:
            return "out"
        return "low" if obj.stock <= settings.LOW_STOCK_THRESHOLD else "in"


class StockAdjustmentSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    variant_id = serializers.IntegerField(required=False, allow_null=True)
    new_stock = serializers.IntegerField(min_value=0, max_value=1_000_000)
    reason = serializers.CharField(max_length=160)


class InventoryLogSerializer(serializers.ModelSerializer):
    product_id = serializers.IntegerField(read_only=True)
    variant_id = serializers.IntegerField(read_only=True, allow_null=True)
    product_name = serializers.CharField(source="product.name", read_only=True)
    variant_name = serializers.CharField(source="variant.name", read_only=True, default="")
    actor_name = serializers.CharField(source="actor.full_name", read_only=True, default="")

    class Meta:
        model = InventoryLog
        fields = [
            "id",
            "product_id",
            "variant_id",
            "product_name",
            "variant_name",
            "change",
            "stock_after",
            "reason",
            "actor_name",
            "created_at",
        ]
