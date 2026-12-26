"""
Builds the storefront home page payload in as few database round trips as possible.

The database (Neon) is ~250 ms away per query from Bangladesh, so instead of one query per
section we fetch every product the page could need in ONE query and slice it in Python.
The whole result is then cached in Redis (see views.HomeView).
"""

from django.db.models import Q

from apps.catalog import selectors as catalog
from apps.catalog.models import Category
from apps.catalog.serializers import BrandSerializer, CategorySerializer, ProductCardSerializer
from apps.marketing.models import Banner, FlashSale
from apps.marketing.serializers import BannerSerializer
from apps.reviews.models import Review

from .models import HomeSection, SiteContent, StoreSettings
from .serializers import AnnouncementSerializer, PublicStoreSettingsSerializer

ROW_SIZE = 8
MAX_HOME_PRODUCTS = 400


def build_home() -> dict:
    sections = list(HomeSection.objects.filter(active=True).order_by("position", "id"))
    content = SiteContent.load()
    flash = FlashSale.load()
    meta = catalog.catalog_meta()["categories"]

    families = {
        s.pk: catalog.category_family(s.category_id, meta)
        for s in sections
        if s.type == HomeSection.Type.CATEGORY
    }
    all_family_ids = {cid for family in families.values() for cid in family}

    products = list(
        catalog.card_products(catalog.base_products())
        .filter(
            Q(new_arrival=True)
            | Q(best_seller=True)
            | Q(featured=True)
            | Q(flash_price__isnull=False)
            | Q(category_id__in=all_family_ids)
        )
        .order_by("-sold", "-id")[:MAX_HOME_PRODUCTS]
    )

    def cards(items):
        return ProductCardSerializer(items[:ROW_SIZE], many=True).data

    banners = list(Banner.objects.filter(active=True).order_by("order", "id"))
    by_placement = {p: [b for b in banners if b.placement == p] for p in Banner.Placement.values}

    visible = catalog.visible_category_ids()
    top_categories = [c for c in meta if c["parent_id"] is None and c["id"] in visible]
    category_objects = {c.pk: c for c in Category.objects.filter(pk__in=[c["id"] for c in top_categories])}

    payload_sections = []
    for section in sections:
        item = {
            "id": section.pk,
            "type": section.type,
            "title": section.title,
            "category_id": section.category_id,
            "active": section.active,
        }
        if section.type == HomeSection.Type.CATEGORIES:
            item["categories"] = CategorySerializer(
                [category_objects[c["id"]] for c in top_categories if c["id"] in category_objects], many=True
            ).data
        elif section.type == HomeSection.Type.FLASH:
            if not flash.is_live:
                continue
            deals = sorted((p for p in products if p.flash_price is not None), key=lambda p: p.price)
            item.update({"subtitle": flash.subtitle, "ends_at": flash.ends_at, "products": cards(deals)})
        elif section.type == HomeSection.Type.NEW_ARRIVALS:
            item["products"] = cards(
                sorted((p for p in products if p.new_arrival), key=lambda p: p.created_at, reverse=True)
            )
        elif section.type == HomeSection.Type.BEST_SELLERS:
            item["products"] = cards([p for p in products if p.best_seller])
        elif section.type == HomeSection.Type.FEATURED:
            item["products"] = cards([p for p in products if p.featured])
        elif section.type == HomeSection.Type.CATEGORY:
            family = set(families.get(section.pk, []))
            item["products"] = cards([p for p in products if p.category_id in family])
        elif section.type == HomeSection.Type.PROMO:
            item["banners"] = BannerSerializer(by_placement["promo"], many=True).data
        elif section.type == HomeSection.Type.WIDE:
            item["banners"] = BannerSerializer(by_placement["wide"][:1], many=True).data
        elif section.type == HomeSection.Type.BRANDS:
            item["brands"] = BrandSerializer(catalog.storefront_brands(), many=True).data
        elif section.type == HomeSection.Type.REVIEWS:
            reviews = (
                Review.objects.filter(status=Review.Status.APPROVED, rating__gte=4)
                .select_related("product")
                .order_by("-created_at")[:6]
            )
            item["reviews"] = [
                {
                    "id": r.pk,
                    "author": r.author,
                    "rating": r.rating,
                    "title": r.title,
                    "comment": r.comment,
                    "verified": r.verified,
                    "product_name": r.product.name,
                    "product_slug": r.product.slug,
                    "created_at": r.created_at,
                }
                for r in reviews
            ]
        payload_sections.append(item)

    return {
        "announcement": AnnouncementSerializer(content).data,
        "hero": BannerSerializer(by_placement["hero"], many=True).data,
        "sections": payload_sections,
    }


def get_store_settings() -> StoreSettings:
    """The settings row, cached (read by every cart/checkout request for delivery charges)."""
    from django.conf import settings as dj_settings

    from utils import cache as zcache

    key = zcache.make_key((zcache.CONTENT,), "settings-row")
    value, _ = zcache.get_or_set(key, StoreSettings.load, dj_settings.CACHE_TTL_CATALOG)
    return value


def build_public_settings() -> dict:
    content = SiteContent.load()
    return {
        "settings": PublicStoreSettingsSerializer(StoreSettings.load()).data,
        "announcement": AnnouncementSerializer(content).data,
        "footer": content.footer,
    }
