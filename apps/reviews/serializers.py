from rest_framework import serializers

from .models import Review


class ReviewSerializer(serializers.ModelSerializer):
    """Frontend `Review` shape."""

    product_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = Review
        fields = [
            "id",
            "product_id",
            "author",
            "rating",
            "title",
            "comment",
            "status",
            "verified",
            "created_at",
        ]
        read_only_fields = fields


class ReviewCreateSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    title = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    comment = serializers.CharField(min_length=10, max_length=2000)


class AdminReviewSerializer(ReviewSerializer):
    product_name = serializers.CharField(source="product.name", read_only=True)
    product_slug = serializers.CharField(source="product.slug", read_only=True)

    class Meta(ReviewSerializer.Meta):
        fields = [*ReviewSerializer.Meta.fields, "product_name", "product_slug"]
        read_only_fields = fields


class ReviewStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Review.Status.choices)
