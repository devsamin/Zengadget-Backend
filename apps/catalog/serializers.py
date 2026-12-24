from rest_framework import serializers

from .models import Brand, Category, Product, ProductVariant
from .pricing import display_prices


class ImageUrlField(serializers.CharField):
    """A Cloudinary https URL or a frontend-relative path such as /images/products/xm4.jpg."""

    def __init__(self, **kwargs):
        kwargs.setdefault("max_length", 500)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data).strip()
        if value and not (value.startswith("https://") or value.startswith("/")):
            raise serializers.ValidationError("Use an https:// URL or a path starting with /.")
        return value


# ---------------------------------------------------------------------------
# Categories & brands
# ---------------------------------------------------------------------------
class CategorySerializer(serializers.ModelSerializer):
    parent_id = serializers.PrimaryKeyRelatedField(
        source="parent", queryset=Category.objects.all(), allow_null=True, required=False
    )
    image = ImageUrlField(required=False, allow_blank=True)
    product_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Category
        fields = [
            "id",
            "name",
            "slug",
            "description",
            "image",
            "icon",
            "parent_id",
            "visible",
            "position",
            "product_count",
        ]
        extra_kwargs = {"slug": {"required": False, "allow_blank": True, "validators": []}}

    def validate(self, attrs):
        parent = attrs.get("parent")
        if self.instance and parent:
            from .selectors import category_family

            all_categories = list(Category.objects.values("id", "parent_id"))
            if parent.pk in category_family(self.instance.pk, all_categories):
                raise serializers.ValidationError(
                    {"parent_id": "A category cannot sit inside itself or its own sub-category."}
                )
        return attrs


class BrandSerializer(serializers.ModelSerializer):
    logo = ImageUrlField(required=False, allow_blank=True)
    product_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Brand
        fields = ["id", "name", "slug", "logo", "description", "active", "product_count"]
        extra_kwargs = {"slug": {"required": False, "allow_blank": True, "validators": []}}


# ---------------------------------------------------------------------------
# Products (read)
# ---------------------------------------------------------------------------
class VariantSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)

    class Meta:
        model = ProductVariant
        fields = ["id", "name", "price_delta", "stock"]


class SpecificationSerializer(serializers.Serializer):
    label = serializers.CharField(max_length=80)
    value = serializers.CharField(max_length=300)


class ProductCardSerializer(serializers.ModelSerializer):
    """Compact shape for grids and carousels (no long texts): smaller, faster responses."""

    brand_id = serializers.IntegerField(read_only=True)
    category_id = serializers.IntegerField(read_only=True)
    brand_name = serializers.CharField(source="brand.name", read_only=True)
    category_name = serializers.CharField(source="category.name", read_only=True)
    brand_slug = serializers.CharField(source="brand.slug", read_only=True)
    category_slug = serializers.CharField(source="category.slug", read_only=True)
    variants = VariantSerializer(many=True, read_only=True)
    rating = serializers.FloatField(read_only=True)
    # Computed selling price (see pricing.py): `price` is a queryset annotation.
    price = serializers.IntegerField(read_only=True)
    compare_at = serializers.SerializerMethodField()
    discount_percent = serializers.SerializerMethodField()
    in_flash_sale = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "slug",
            "sku",
            "brand_id",
            "category_id",
            "brand_name",
            "category_name",
            "brand_slug",
            "category_slug",
            "images",
            "short_description",
            "regular_price",
            "sale_price",
            "stock",
            "variant_label",
            "variants",
            "status",
            "featured",
            "best_seller",
            "new_arrival",
            "sold",
            "rating",
            "review_count",
            "created_at",
            "price",
            "compare_at",
            "discount_percent",
            "in_flash_sale",
        ]
        read_only_fields = fields

    def get_compare_at(self, obj) -> int | None:
        return display_prices(obj)["compare_at"]

    def get_discount_percent(self, obj) -> int:
        return display_prices(obj)["discount_percent"]

    def get_in_flash_sale(self, obj) -> bool:
        return obj.flash_price is not None


class ProductDetailSerializer(ProductCardSerializer):
    specifications = SpecificationSerializer(many=True, read_only=True)

    class Meta(ProductCardSerializer.Meta):
        fields = [*ProductCardSerializer.Meta.fields, "description", "features", "specifications", "warranty"]
        read_only_fields = fields


class ProductSuggestionSerializer(serializers.ModelSerializer):
    image = serializers.SerializerMethodField()
    price = serializers.IntegerField(read_only=True)

    class Meta:
        model = Product
        fields = ["id", "name", "slug", "image", "price"]

    def get_image(self, obj) -> str:
        return obj.images[0] if obj.images else ""


# ---------------------------------------------------------------------------
# Products (admin write)
# ---------------------------------------------------------------------------
class AdminProductSerializer(ProductDetailSerializer):
    """Full product including cost price; accepts nested variants on create/update."""

    brand_id = serializers.PrimaryKeyRelatedField(source="brand", queryset=Brand.objects.all())
    category_id = serializers.PrimaryKeyRelatedField(source="category", queryset=Category.objects.all())
    images = serializers.ListField(child=ImageUrlField(), max_length=12, required=False)
    features = serializers.ListField(
        child=serializers.CharField(max_length=200), max_length=30, required=False
    )
    specifications = SpecificationSerializer(many=True, required=False)
    variants = VariantSerializer(many=True, required=False)

    class Meta(ProductDetailSerializer.Meta):
        fields = [*ProductDetailSerializer.Meta.fields, "cost_price", "updated_at"]
        read_only_fields = [
            "id",
            "brand_name",
            "category_name",
            "brand_slug",
            "category_slug",
            "sold",
            "rating",
            "review_count",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {"slug": {"required": False, "allow_blank": True, "validators": []}}

    def validate_sku(self, value):
        value = value.strip()
        qs = Product.objects.filter(sku__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(f"Another product already uses the SKU {value}.")
        return value

    def validate_variants(self, value):
        names = [v["name"].strip().lower() for v in value]
        if len(names) != len(set(names)):
            raise serializers.ValidationError("Variant names must be unique.")
        return value

    def validate(self, attrs):
        regular = attrs.get("regular_price", getattr(self.instance, "regular_price", None))
        sale = attrs.get("sale_price", getattr(self.instance, "sale_price", None))
        if sale is not None and regular is not None and sale > regular:
            raise serializers.ValidationError(
                {"sale_price": "Sale price cannot be higher than the regular price."}
            )
        return attrs
