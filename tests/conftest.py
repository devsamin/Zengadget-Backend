import re
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.users.models import Customer, Role, User
from apps.users.services import issue_tokens

DEFAULT_PASSWORD = "Str0ng-Passw0rd!"


@pytest.fixture(autouse=True)
def _clear_cache():
    # Throttle counters and the response cache live in the cache; isolate them between tests.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def api_client() -> APIClient:
    return APIClient()


def client_for(user: User | None) -> APIClient:
    client = APIClient()
    if user is not None:
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_tokens(user)['access']}")
    return client


@pytest.fixture
def make_user(db):
    def _make_user(email="user@example.com", password=DEFAULT_PASSWORD, phone=None, **extra) -> User:
        extra.setdefault("is_email_verified", True)
        extra.setdefault("full_name", "Jane Doe")
        user = User.objects.create_user(email=email, password=password, **extra)
        if phone:
            Customer.objects.create(user=user, name=user.full_name, email=user.email, phone=phone)
        return user

    return _make_user


@pytest.fixture
def user(make_user) -> User:
    return make_user(phone="01711111111")


@pytest.fixture
def staff_user(make_user) -> User:
    return make_user(email="staff@example.com", role=Role.STAFF, full_name="Sam Staff")


@pytest.fixture
def manager_user(make_user) -> User:
    return make_user(email="manager@example.com", role=Role.MANAGER, full_name="Mia Manager")


@pytest.fixture
def admin_user(make_user) -> User:
    return make_user(email="admin@example.com", role=Role.ADMIN, is_superuser=True, full_name="Ada Admin")


@pytest.fixture
def auth_client(user) -> APIClient:
    return client_for(user)


@pytest.fixture
def staff_client(staff_user) -> APIClient:
    return client_for(staff_user)


@pytest.fixture
def manager_client(manager_user) -> APIClient:
    return client_for(manager_user)


@pytest.fixture
def admin_client(admin_user) -> APIClient:
    return client_for(admin_user)


def extract_otp(message) -> str:
    """Pull the numeric code out of an OTP email."""
    match = re.search(r"code is: (\d+)", message.body)
    assert match, "No OTP found in email body"
    return match.group(1)


# ---------------------------------------------------------------------------
# Store data
# ---------------------------------------------------------------------------
@pytest.fixture
def store(db):
    """A tiny catalogue: two categories, two brands, three products (one with variants)."""
    from apps.catalog.models import Brand, Category, Product, ProductVariant
    from apps.content.models import StoreSettings

    StoreSettings.load()  # delivery 70 / 130, free from 5000, all payment methods on
    audio = Category.objects.create(name="Audio", slug="audio")
    headphones = Category.objects.create(name="Headphones", slug="headphones", parent=audio)
    power = Category.objects.create(name="Power", slug="power")
    sony = Brand.objects.create(name="Sony", slug="sony")
    anker = Brand.objects.create(name="Anker", slug="anker")

    xm4 = Product.objects.create(
        name="Sony XM4",
        slug="sony-xm4",
        sku="SON-1",
        brand=sony,
        category=headphones,
        regular_price=34990,
        sale_price=29990,
        cost_price=20000,
        stock=6,
        variant_label="Color",
        images=["/images/xm4.jpg"],
        featured=True,
    )
    black = ProductVariant.objects.create(product=xm4, name="Black", stock=4, position=0)
    blue = ProductVariant.objects.create(product=xm4, name="Blue", price_delta=500, stock=2, position=1)
    bank = Product.objects.create(
        name="Anker PowerCore",
        slug="anker-powercore",
        sku="ANK-1",
        brand=anker,
        category=power,
        regular_price=4500,
        cost_price=3000,
        stock=10,
        best_seller=True,
    )
    draft = Product.objects.create(
        name="Secret Draft",
        slug="secret-draft",
        sku="SON-2",
        brand=sony,
        category=headphones,
        regular_price=1000,
        stock=5,
        status=Product.Status.DRAFT,
    )
    return type(
        "Store",
        (),
        dict(
            audio=audio,
            headphones=headphones,
            power=power,
            sony=sony,
            anker=anker,
            xm4=xm4,
            black=black,
            blue=blue,
            bank=bank,
            draft=draft,
        ),
    )


@pytest.fixture
def make_coupon(db):
    from apps.marketing.models import Coupon

    def _make(code="SAVE10", **extra):
        extra.setdefault("type", Coupon.Type.PERCENT)
        extra.setdefault("value", 10)
        extra.setdefault("expires_at", (timezone.localdate() + timedelta(days=30)))
        return Coupon.objects.create(code=code, **extra)

    return _make


SHIPPING = {
    "name": "Rahim Uddin",
    "phone": "01799999999",
    "email": "rahim@example.com",
    "address": "House 7, Road 3, Dhanmondi",
    "city": "Dhaka",
    "area": "inside",
    "note": "",
}


def add_to_cart(client: APIClient, product, variant=None, qty=1, token=None) -> str:
    payload = {"productId": product.pk, "qty": qty}
    if variant is not None:
        payload["variantId"] = variant.pk
    headers = {"HTTP_X_CART_TOKEN": token} if token else {}
    response = client.post("/api/v1/cart/items/", payload, format="json", **headers)
    assert response.status_code == 201, response.json()
    return response.headers.get("X-Cart-Token")


def checkout(client: APIClient, token=None, method="cod", key="k-1", shipping=None):
    headers = {"HTTP_IDEMPOTENCY_KEY": key}
    if token:
        headers["HTTP_X_CART_TOKEN"] = token
    return client.post(
        "/api/v1/checkout/",
        {"shipping": shipping or SHIPPING, "paymentMethod": method},
        format="json",
        **headers,
    )
