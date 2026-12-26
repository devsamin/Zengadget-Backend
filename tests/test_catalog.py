from datetime import timedelta

import pytest
from django.utils import timezone

from apps.catalog.pricing import round_half_up
from apps.marketing.models import DiscountRule, FlashSale, FlashSaleItem

pytestmark = pytest.mark.django_db

PRODUCTS = "/api/v1/products/"


def names(response):
    return [p["name"] for p in response.json()["results"]]


class TestPricing:
    def test_sale_price_and_discount_percent(self, api_client, store):
        body = api_client.get(f"{PRODUCTS}sony-xm4/").json()
        assert body["price"] == 29990
        assert body["compareAt"] == 34990
        assert body["discountPercent"] == 14  # round(1 - 29990/34990) = 14.29 -> 14
        assert body["inFlashSale"] is False

    def test_best_discount_rule_applies_from_parent_category(self, api_client, store):
        DiscountRule.objects.create(name="Audio week", scope="category", category=store.audio, percent=20)
        DiscountRule.objects.create(name="Sony", scope="brand", brand=store.sony, percent=5)
        body = api_client.get(f"{PRODUCTS}sony-xm4/").json()
        assert body["price"] == 27992  # 34990 * 0.8 = 27992 < sale 29990

    def test_inactive_rule_is_ignored(self, api_client, store):
        DiscountRule.objects.create(name="Off", scope="brand", brand=store.anker, percent=50, active=False)
        assert api_client.get(f"{PRODUCTS}anker-powercore/").json()["price"] == 4500

    def test_live_flash_sale_wins_and_expires(self, api_client, store):
        sale = FlashSale.objects.create(pk=1, active=True, ends_at=timezone.now() + timedelta(hours=1))
        FlashSaleItem.objects.create(flash_sale=sale, product=store.bank, price=3990)
        body = api_client.get(f"{PRODUCTS}anker-powercore/").json()
        assert (body["price"], body["inFlashSale"], body["compareAt"]) == (3990, True, 4500)

        FlashSale.objects.filter(pk=1).update(ends_at=timezone.now() - timedelta(seconds=1))
        from utils import cache as zcache

        zcache.bump(zcache.CATALOG)
        assert api_client.get(f"{PRODUCTS}anker-powercore/").json()["price"] == 4500

    @pytest.mark.parametrize(("value", "expected"), [(2.5, 3), (3.5, 4), (27991.5, 27992), (10.49, 10)])
    def test_round_half_up_matches_javascript(self, value, expected):
        assert round_half_up(value) == expected


class TestProductList:
    def test_drafts_are_hidden_from_the_store(self, api_client, store):
        assert "Secret Draft" not in names(api_client.get(PRODUCTS))
        assert api_client.get(f"{PRODUCTS}secret-draft/").status_code == 404

    def test_category_filter_includes_subcategories(self, api_client, store):
        assert names(api_client.get(PRODUCTS, {"category": "audio"})) == ["Sony XM4"]

    def test_brand_price_and_flag_filters(self, api_client, store):
        assert names(api_client.get(PRODUCTS, {"brand": "anker"})) == ["Anker PowerCore"]
        assert names(api_client.get(PRODUCTS, {"maxPrice": 5000})) == ["Anker PowerCore"]
        assert names(api_client.get(PRODUCTS, {"onSale": "true"})) == ["Sony XM4"]
        assert names(api_client.get(PRODUCTS, {"bestSeller": "true"})) == ["Anker PowerCore"]

    def test_sort_by_selling_price(self, api_client, store):
        assert names(api_client.get(PRODUCTS, {"sort": "price-asc"})) == ["Anker PowerCore", "Sony XM4"]
        assert names(api_client.get(PRODUCTS, {"sort": "price-desc"})) == ["Sony XM4", "Anker PowerCore"]

    def test_search_and_suggestions(self, api_client, store):
        assert names(api_client.get(PRODUCTS, {"search": "powercore"})) == ["Anker PowerCore"]
        suggestions = api_client.get(f"{PRODUCTS}suggest/", {"q": "son"}).json()
        assert [s["name"] for s in suggestions] == ["Sony XM4"]

    def test_pagination_shape(self, api_client, store):
        body = api_client.get(PRODUCTS, {"pageSize": 1}).json()
        assert {"count", "totalPages", "page", "next", "previous", "results"} <= body.keys()
        assert body["count"] == 2 and body["totalPages"] == 2

    def test_cost_price_never_leaks_to_shoppers(self, api_client, store):
        detail = api_client.get(f"{PRODUCTS}sony-xm4/").json()
        card = api_client.get(PRODUCTS).json()["results"][0]
        assert "costPrice" not in detail and "costPrice" not in card

    def test_variants_and_specs_in_detail(self, api_client, store):
        body = api_client.get(f"{PRODUCTS}sony-xm4/").json()
        assert [(v["name"], v["priceDelta"]) for v in body["variants"]] == [("Black", 0), ("Blue", 500)]


class TestResponseCache:
    def test_list_is_cached_and_invalidated_by_admin_change(
        self, api_client, manager_client, store, django_capture_on_commit_callbacks
    ):
        first = api_client.get(f"{PRODUCTS}anker-powercore/")
        assert first.headers["X-Cache"] == "MISS"
        assert api_client.get(f"{PRODUCTS}anker-powercore/").headers["X-Cache"] == "HIT"

        with django_capture_on_commit_callbacks(execute=True):
            response = manager_client.patch(
                f"/api/v1/admin/products/{store.bank.pk}/", {"salePrice": 3999}, format="json"
            )
        assert response.status_code == 200, response.json()

        after = api_client.get(f"{PRODUCTS}anker-powercore/")
        assert after.headers["X-Cache"] == "MISS"
        assert after.json()["price"] == 3999

    def test_home_payload_in_one_call(self, api_client, store):
        body = api_client.get("/api/v1/storefront/home/").json()
        assert {"announcement", "hero", "sections"} <= body.keys()
        # The storefront hides any section not flagged active.
        assert all(section["active"] is True for section in body["sections"])


class TestAdminCatalog:
    def test_staff_can_read_but_not_write(self, staff_client, store):
        assert staff_client.get("/api/v1/admin/products/").status_code == 200
        response = staff_client.patch(f"/api/v1/admin/products/{store.bank.pk}/", {"stock": 1}, format="json")
        assert response.status_code == 403

    def test_admin_list_includes_drafts_and_cost(self, staff_client, store):
        results = staff_client.get("/api/v1/admin/products/", {"pageSize": 50}).json()["results"]
        assert "Secret Draft" in [p["name"] for p in results]
        assert "costPrice" in results[0]

    def test_create_product_with_variants_sets_stock_and_slug(self, manager_client, store):
        payload = {
            "name": "Anker Nano Charger",
            "sku": "ank-2",
            "brandId": store.anker.pk,
            "categoryId": store.power.pk,
            "regularPrice": 1990,
            "variantLabel": "Color",
            "variants": [{"name": "White", "stock": 3}, {"name": "Black", "stock": 4}],
            "specifications": [{"label": "Output", "value": "20W"}],
        }
        response = manager_client.post("/api/v1/admin/products/", payload, format="json")
        assert response.status_code == 201, response.json()
        body = response.json()
        assert body["slug"] == "anker-nano-charger"
        assert body["stock"] == 7

    def test_duplicate_sku_is_rejected_case_insensitively(self, manager_client, store):
        payload = {
            "name": "Copy",
            "sku": "son-1",
            "brandId": store.sony.pk,
            "categoryId": store.power.pk,
            "regularPrice": 10,
        }
        response = manager_client.post("/api/v1/admin/products/", payload, format="json")
        assert response.status_code == 400
        assert "sku" in response.json()["error"]["details"]

    def test_sale_price_above_regular_is_rejected(self, manager_client, store):
        response = manager_client.patch(
            f"/api/v1/admin/products/{store.bank.pk}/", {"salePrice": 9000}, format="json"
        )
        assert response.status_code == 400

    def test_category_with_products_cannot_be_deleted(self, manager_client, store):
        response = manager_client.delete(f"/api/v1/admin/categories/{store.power.pk}/")
        assert response.status_code == 409
