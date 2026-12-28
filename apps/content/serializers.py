from django.core.validators import URLValidator
from rest_framework import serializers

from apps.catalog.models import Category
from apps.catalog.serializers import ImageUrlField

from .models import ContactMessage, HomeSection, SiteContent, StoreSettings


class DeliverySerializer(serializers.Serializer):
    inside = serializers.IntegerField(source="delivery_inside", min_value=0)
    outside = serializers.IntegerField(source="delivery_outside", min_value=0)
    free_threshold = serializers.IntegerField(source="free_delivery_threshold", min_value=0)


class PaymentsSerializer(serializers.Serializer):
    cod = serializers.BooleanField(source="payment_cod")
    bkash = serializers.BooleanField(source="payment_bkash")
    nagad = serializers.BooleanField(source="payment_nagad")
    card = serializers.BooleanField(source="payment_card")


class SocialLinkField(serializers.CharField):
    """Empty (link hidden) or a complete https:// address."""

    default_validators = [
        URLValidator(schemes=["https"], message="Enter a full link starting with https://.")
    ]

    def __init__(self, **kwargs):
        super().__init__(allow_blank=True, max_length=300, **kwargs)


class SocialSerializer(serializers.Serializer):
    facebook = SocialLinkField()
    instagram = SocialLinkField()
    youtube = SocialLinkField()
    tiktok = SocialLinkField()


class SeoSerializer(serializers.Serializer):
    title = serializers.CharField(allow_blank=True, max_length=120)
    description = serializers.CharField(allow_blank=True, max_length=300)
    keywords = serializers.CharField(allow_blank=True, max_length=300)


class AdminCardSerializer(serializers.Serializer):
    name = serializers.CharField(allow_blank=True, max_length=120)
    email = serializers.EmailField(allow_blank=True)
    role = serializers.CharField(allow_blank=True, max_length=60)


class StoreSettingsSerializer(serializers.ModelSerializer):
    """Frontend `StoreSettings` shape (delivery and payments are nested objects)."""

    logo = ImageUrlField(required=False, allow_blank=True)
    delivery = DeliverySerializer(source="*", required=False)
    payments = PaymentsSerializer(source="*", required=False)
    social = SocialSerializer(required=False)
    seo = SeoSerializer(required=False)
    admin = AdminCardSerializer(required=False)

    class Meta:
        model = StoreSettings
        fields = [
            "store_name",
            "tagline",
            "logo",
            "email",
            "phone",
            "whatsapp",
            "address",
            "hours",
            "currency",
            "delivery",
            "payments",
            "return_policy",
            "refund_policy",
            "privacy_policy",
            "terms",
            "social",
            "seo",
            "admin",
            "updated_at",
        ]
        read_only_fields = ["updated_at"]

    def update(self, instance, validated_data):
        for key in ("social", "seo", "admin"):  # JSON groups: merge, so a PATCH may send one key
            if key in validated_data:
                validated_data[key] = {**getattr(instance, key), **validated_data[key]}
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save()
        return instance


class PublicStoreSettingsSerializer(StoreSettingsSerializer):
    class Meta(StoreSettingsSerializer.Meta):
        fields = [f for f in StoreSettingsSerializer.Meta.fields if f not in ("admin", "updated_at")]


class AnnouncementSerializer(serializers.Serializer):
    active = serializers.BooleanField(source="announcement_active")
    messages = serializers.ListField(
        source="announcement_messages", child=serializers.CharField(max_length=160), max_length=10
    )


class FooterLinkSerializer(serializers.Serializer):
    label = serializers.CharField(max_length=60)
    href = serializers.CharField(max_length=300)


class FooterColumnSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=60)
    links = FooterLinkSerializer(many=True)


class FooterSerializer(serializers.Serializer):
    about = serializers.CharField(allow_blank=True, max_length=600)
    columns = FooterColumnSerializer(many=True)
    copyright = serializers.CharField(allow_blank=True, max_length=200)


class SiteContentSerializer(serializers.ModelSerializer):
    announcement = AnnouncementSerializer(source="*", required=False)
    footer = FooterSerializer(required=False)

    class Meta:
        model = SiteContent
        fields = ["announcement", "footer", "updated_at"]
        read_only_fields = ["updated_at"]

    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save()
        return instance


class HomeSectionSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    category_id = serializers.PrimaryKeyRelatedField(
        source="category", queryset=Category.objects.all(), allow_null=True, required=False
    )

    class Meta:
        model = HomeSection
        fields = ["id", "type", "title", "category_id", "active"]

    def validate(self, attrs):
        if attrs.get("type") == HomeSection.Type.CATEGORY and not attrs.get("category"):
            raise serializers.ValidationError({"category_id": "Choose a category for a category row."})
        if attrs.get("type") != HomeSection.Type.CATEGORY:
            attrs["category"] = None
        return attrs


class ContactMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContactMessage
        fields = ["name", "email", "phone", "subject", "message"]
