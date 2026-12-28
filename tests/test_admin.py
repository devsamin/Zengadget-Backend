import pytest
from django.core.management import call_command

from apps.catalog.models import Product
from apps.core.models import Activity
from apps.inventory.models import InventoryLog
from apps.marketing.models import Subscriber
from apps.reviews.models import Review

from .conftest import add_to_cart, checkout, client_for

pytestmark = pytest.mark.django_db

# (url, lowest role that may GET it)
ADMIN_READS = [
    ("/api/v1/admin/dashboard/", "staff"),
    ("/api/v1/admin/orders/", "staff"),
    ("/api/v1/admin/customers/", "staff"),
    ("/api/v1/admin/inventory/", "staff"),
    ("/api/v1/admin/inventory/logs/", "staff"),
    ("/api/v1/admin/reviews/", "staff"),
    ("/api/v1/admin/notifications/", "staff"),
    ("/api/v1/admin/search/?q=a", "staff"),
    ("/api/v1/admin/products/", "staff"),
    ("/api/v1/admin/categories/", "staff"),
    ("/api/v1/admin/brands/", "staff"),
    ("/api/v1/admin/reports/", "manager"),
    ("/api/v1/admin/reports/export/?type=orders", "manager"),
    ("/api/v1/admin/coupons/", "manager"),
    ("/api/v1/admin/discounts/", "manager"),
    ("/api/v1/admin/flash-sale/", "manager"),
    ("/api/v1/admin/banners/", "manager"),
    ("/api/v1/admin/subscribers/", "manager"),
    ("/api/v1/admin/subscribers/export/", "manager"),
    ("/api/v1/admin/content/", "manager"),
    ("/api/v1/admin/home-sections/", "manager"),
    ("/api/v1/admin/settings/", "manager"),
    ("/api/v1/admin/staff/", "admin"),
]
RANK = {"customer": 0, "staff": 1, "manager": 2, "admin": 3}


@pytest.mark.parametrize(("url", "minimum"), ADMIN_READS)
def test_role_matrix(url, minimum, make_user):
    assert client_for(None).get(url).status_code == 401
    for role, rank in RANK.items():
        client = client_for(make_user(email=f"{role}@example.com", role=role))
        expected = 200 if rank >= RANK[minimum] else 403
        assert client.get(url).status_code == expected, (role, url)


def test_only_admin_can_change_store_settings(manager_client, admin_client):
    payload = {"delivery": {"inside": 80}}
    assert manager_client.patch("/api/v1/admin/settings/", payload, format="json").status_code == 403
    response = admin_client.patch("/api/v1/admin/settings/", payload, format="json")
    assert response.status_code == 200, response.json()
    assert response.json()["delivery"]["inside"] == 80


class TestDashboardAndReports:
    def test_dashboard_counts_new_orders(self, api_client, staff_client, store):
        checkout(api_client, add_to_cart(api_client, store.bank))
        body = staff_client.get("/api/v1/admin/dashboard/", {"days": 7}).json()
        assert body["summary"]["current"]["orders"] == 1
        assert body["summary"]["current"]["revenue"] == 4570

    def test_csv_export_is_safe_against_formula_injection(self, api_client, manager_client, store):
        checkout(
            api_client,
            add_to_cart(api_client, store.bank),
            shipping={
                "name": '=HYPERLINK("http://evil")',
                "phone": "01755555555",
                "email": "",
                "address": "House 7, Road 3, Dhanmondi",
                "city": "Dhaka",
                "area": "inside",
                "note": "",
            },
        )
        response = manager_client.get("/api/v1/admin/reports/export/", {"type": "orders"})
        assert response.status_code == 200
        assert response["Content-Type"].startswith("text/csv")
        text = response.content.decode("utf-8-sig")
        assert "'=HYPERLINK" in text


@pytest.mark.parametrize("scope", ["brand", "category"])
def test_discount_rules_round_trip_their_target(scope, manager_client, store):
    target = store.sony if scope == "brand" else store.audio
    url = "/api/v1/admin/discounts/"
    created = manager_client.post(
        url, {"name": "Sale", "scope": scope, "targetId": target.pk, "percent": 10}, format="json"
    )
    assert created.status_code == 201, created.content
    listed = manager_client.get(url)
    assert listed.status_code == 200
    assert listed.json()[0]["targetId"] == target.pk
    assert listed.json()[0]["targetName"] == target.name
    patched = manager_client.patch(f"{url}{created.json()['id']}/", {"active": False}, format="json")
    assert patched.status_code == 200, patched.content
    assert (patched.json()["targetId"], patched.json()["active"]) == (target.pk, False)


class TestInventory:
    def test_adjust_stock_writes_a_log(self, staff_client, staff_user, store):
        response = staff_client.post(
            "/api/v1/admin/inventory/adjust/",
            {"productId": store.bank.pk, "newStock": 25, "reason": "Supplier restock"},
            format="json",
        )
        assert response.status_code == 200, response.json()
        store.bank.refresh_from_db()
        assert store.bank.stock == 25
        log = InventoryLog.objects.get(product=store.bank)
        assert (log.change, log.stock_after, log.actor_id) == (15, 25, staff_user.pk)

    def test_variant_adjustment_updates_product_total(self, staff_client, store):
        staff_client.post(
            "/api/v1/admin/inventory/adjust/",
            {"productId": store.xm4.pk, "variantId": store.blue.pk, "newStock": 10, "reason": "Count"},
            format="json",
        )
        assert Product.objects.get(pk=store.xm4.pk).stock == 14  # 4 black + 10 blue


class TestReviews:
    URL = "/api/v1/products/sony-xm4/reviews/"

    def test_submit_is_held_for_moderation_and_marked_unverified(self, auth_client, api_client, store):
        response = auth_client.post(
            self.URL, {"rating": 5, "comment": "Great sound and comfort."}, format="json"
        )
        assert response.status_code == 201, response.json()
        assert response.json()["status"] == "pending"
        assert response.json()["verified"] is False
        assert api_client.get(self.URL).json()["count"] == 0

    def test_one_review_per_customer(self, auth_client, store):
        auth_client.post(self.URL, {"rating": 5, "comment": "Great sound and comfort."}, format="json")
        again = auth_client.post(self.URL, {"rating": 4, "comment": "Second thoughts on it."}, format="json")
        assert again.status_code == 400

    def test_guests_cannot_review(self, api_client, store):
        assert (
            api_client.post(
                self.URL, {"rating": 5, "comment": "Great sound and comfort."}, format="json"
            ).status_code
            == 401
        )

    def test_approval_updates_product_rating(
        self, auth_client, staff_client, api_client, store, django_capture_on_commit_callbacks
    ):
        review_id = auth_client.post(
            self.URL, {"rating": 4, "comment": "Great sound and comfort."}, format="json"
        ).json()["id"]
        with django_capture_on_commit_callbacks(execute=True):
            response = staff_client.patch(
                f"/api/v1/admin/reviews/{review_id}/", {"status": "approved"}, format="json"
            )
        assert response.status_code == 200
        product = api_client.get("/api/v1/products/sony-xm4/").json()
        assert (float(product["rating"]), product["reviewCount"]) == (4.0, 1)
        assert Review.objects.get(pk=review_id).status == "approved"


class TestMarketingAndContent:
    def test_newsletter_rejects_duplicates_like_the_frontend(self, api_client):
        url = "/api/v1/newsletter/subscribe/"
        assert api_client.post(url, {"email": "Fan@Example.com"}, format="json").status_code == 201
        again = api_client.post(url, {"email": "fan@example.com"}, format="json")
        assert again.status_code == 400
        assert "already subscribed" in str(again.json())
        assert Subscriber.objects.count() == 1

    def test_flash_sale_update(self, manager_client, api_client, store, django_capture_on_commit_callbacks):
        payload = {
            "active": True,
            "title": "Flash",
            "subtitle": "",
            "endsAt": "2099-01-01T00:00:00Z",
            "items": [{"productId": store.bank.pk, "price": 3500}],
        }
        with django_capture_on_commit_callbacks(execute=True):
            response = manager_client.put("/api/v1/admin/flash-sale/", payload, format="json")
        assert response.status_code == 200, response.json()
        assert api_client.get("/api/v1/products/anker-powercore/").json()["price"] == 3500

    def test_flash_price_must_be_below_regular(self, manager_client, store):
        payload = {
            "active": True,
            "title": "Flash",
            "endsAt": "2099-01-01T00:00:00Z",
            "items": [{"productId": store.bank.pk, "price": 9000}],
        }
        assert manager_client.put("/api/v1/admin/flash-sale/", payload, format="json").status_code == 400

    def test_contact_form(self, api_client, mailoutbox, django_capture_on_commit_callbacks):
        with django_capture_on_commit_callbacks(execute=True):
            response = api_client.post(
                "/api/v1/contact/",
                {
                    "name": "Rahim",
                    "email": "rahim@example.com",
                    "subject": "Hi",
                    "message": "Do you ship to Sylhet?",
                },
                format="json",
            )
        assert response.status_code == 201

    def test_notifications_mark_all_read(self, staff_client):
        Activity.objects.create(type="order", message="New order")
        assert staff_client.get("/api/v1/admin/notifications/").json()["unread"] == 1
        staff_client.post("/api/v1/admin/notifications/read-all/")
        assert staff_client.get("/api/v1/admin/notifications/").json()["unread"] == 0


def test_seed_demo_loads_the_frontend_store(settings):
    settings.DEBUG = True
    call_command("seed_demo", "--no-accounts", verbosity=0)
    assert Product.objects.count() == 55
    from apps.orders.models import Order

    assert Order.objects.count() == 140
    assert Order.objects.filter(number="ZG-10500").exists()
    # Running again without --reset refuses instead of duplicating.
    from django.core.management.base import CommandError

    with pytest.raises(CommandError):
        call_command("seed_demo", verbosity=0)


@pytest.mark.parametrize(
    "link", ["http://facebook.com/zg", "javascript:alert(1)", "https://[broken", "facebook"]
)
def test_social_links_must_be_https(admin_client, link):
    response = admin_client.patch("/api/v1/admin/settings/", {"social": {"facebook": link}}, format="json")
    assert response.status_code == 400
    assert "https://" in str(response.json()["error"]["details"]["social"]["facebook"])


def test_social_links_can_be_saved_and_cleared(admin_client):
    for link in ("https://www.youtube.com/@zengadget", ""):
        body = {"social": {"youtube": link}}
        response = admin_client.patch("/api/v1/admin/settings/", body, format="json")
        assert response.status_code == 200, response.json()
        assert response.json()["social"]["youtube"] == link
