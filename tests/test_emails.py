"""Branded customer emails: text and HTML versions, logo, safe output."""

import pytest
from django.conf import settings as django_settings

from apps.core.templatetags.email_extras import person_name, public_image, taka, without_links
from apps.orders.models import Order, OrderItem, OrderStatus
from apps.orders.services import CUSTOMER_EMAILS, _email_customer
from apps.users.models import Customer, OneTimePassword
from apps.users.services import send_otp

pytestmark = pytest.mark.django_db


def html_of(message) -> str:
    return next(a.content for a in message.alternatives if a.mimetype == "text/html")


@pytest.fixture
def order():
    order = Order.objects.create(
        number="ZG-99001",
        customer=Customer.objects.create(name="Rahim", phone="+8801712345678"),
        ship_name="<b>Rahim</b>",
        ship_phone="+8801712345678",
        ship_email="rahim@example.com",
        ship_address="House 7, Road 3",
        ship_city="Dhaka",
        ship_area="inside",
        subtotal=1580,
        delivery=70,
        total=1650,
        payment_method="cod",
    )
    OrderItem.objects.create(order=order, name="USB-C Cable", price=790, qty=2, image="/images/a.jpg")
    return order


@pytest.mark.parametrize("purpose", OneTimePassword.Purpose.values)
def test_code_emails_are_branded(user, purpose, mailoutbox, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        send_otp(user, purpose)
    message = mailoutbox[-1]
    code = message.body.split("code is: ")[1][: django_settings.OTP_LENGTH]
    html = html_of(message)
    assert code in html
    assert 'src="cid:logo"' in html

    sent = message.message()
    assert sent.get_content_type() == "multipart/related"
    logo = next(part for part in sent.walk() if part.get_content_type() == "image/png")
    assert logo["Content-ID"] == "<logo>"


@pytest.mark.parametrize("event", CUSTOMER_EMAILS)
def test_every_order_email_is_branded(order, event, mailoutbox, django_capture_on_commit_callbacks):
    if event not in ("placed", "paid"):
        order.status = OrderStatus(event.capitalize())
    with django_capture_on_commit_callbacks(execute=True):
        _email_customer(order, event)
    message = mailoutbox[-1]
    html = html_of(message)
    for text in (order.number, CUSTOMER_EMAILS[event][1], "USB-C Cable", "৳1,650"):
        assert text in html
    assert "৳1,580" in message.body
    assert "Rahim" in html and "<b>Rahim" not in html  # customer input stays text
    assert ("Shipped</p>" in html) is (event not in ("cancelled", "returned"))


def test_uploaded_logo_replaces_the_built_in_one(user, mailoutbox, django_capture_on_commit_callbacks):
    from apps.content.models import StoreSettings

    store = StoreSettings.load()
    store.logo = "https://res.cloudinary.com/demo/logo.png"
    store.save()
    with django_capture_on_commit_callbacks(execute=True):
        send_otp(user, OneTimePassword.Purpose.PASSWORD_RESET)
    assert store.logo in html_of(mailoutbox[-1])
    assert not any(p.get_content_type() == "image/png" for p in mailoutbox[-1].message().walk())


def test_filters(settings):
    assert taka(1850) == "৳1,850"
    assert taka(150000) == "৳1,50,000"  # grouped like the storefront
    assert taka(None) == "৳0"
    settings.FRONTEND_URL = "http://localhost:3000"
    assert public_image("/images/a.jpg") == ""
    settings.FRONTEND_URL = "https://shop.example"
    assert public_image("/images/a.jpg") == "https://shop.example/images/a.jpg"
    assert public_image("") == ""


@pytest.mark.parametrize(
    "social",
    [
        {"facebook": "https://[broken", "youtube": "https://youtube.com/@zengadget"},
        {"facebook": "http://facebook.com/zengadget", "youtube": "https://youtube.com/@zengadget"},
        {"facebook": "javascript:alert(1)//x", "youtube": "https://youtube.com/@zengadget"},
        {"facebook": 5, "youtube": "https://youtube.com/@zengadget"},
    ],
)
def test_unusable_social_link_is_left_out(user, social, mailoutbox, django_capture_on_commit_callbacks):
    from apps.content.models import StoreSettings

    StoreSettings.load()
    StoreSettings.objects.update(social=social)
    with django_capture_on_commit_callbacks(execute=True):
        send_otp(user, OneTimePassword.Purpose.PASSWORD_RESET)
    html = html_of(mailoutbox[-1])
    assert "https://youtube.com/@zengadget" in html
    assert "Facebook" not in html


def test_broken_branding_still_sends_the_text_email(
    user, mailoutbox, monkeypatch, django_capture_on_commit_callbacks
):
    def broken():
        raise ValueError("bad store settings")

    monkeypatch.setattr("utils.email._brand", broken)
    with django_capture_on_commit_callbacks(execute=True):
        send_otp(user, OneTimePassword.Purpose.PASSWORD_RESET)
    assert "code is: " in mailoutbox[-1].body
    assert not mailoutbox[-1].alternatives


@pytest.mark.parametrize(
    ("method", "event", "text"),
    [
        ("bkash", "cancelled", "No payment received"),
        ("cod", "cancelled", "Not charged"),
        ("cod", "returned", "Not charged"),
    ],
)
def test_unpaid_wording(order, method, event, text, mailoutbox, django_capture_on_commit_callbacks):
    """An online payment can still arrive after the order was cancelled: never promise "Not charged"."""
    order.payment_method, order.status = method, OrderStatus(event.capitalize())
    with django_capture_on_commit_callbacks(execute=True):
        _email_customer(order, event)
    html = html_of(mailoutbox[-1])
    assert text in html
    assert ("Not charged" in html) is (method == "cod")


@pytest.mark.parametrize(
    ("typed", "shown"),
    [
        ("Rahim Uddin", "Rahim Uddin"),
        ("Md.Rahim  Al-Amin", "Md. Rahim Al-Amin"),
        ("মোঃ রহিম উদ্দিন", "মোঃ রহিম উদ্দিন"),
        ("Zoë D'Costa", "Zoë D'Costa"),
        ("<b>Rahim</b>", "b Rahim b"),
        ("Rahim evil.com", "Rahim evil. com"),
        ("Win at https://evil.com/x", ""),
        ("www.evil.com", ""),
        ("help@evil.com", ""),
        ("Rahim\n\nCall 01700000000", "Rahim Call"),
        (None, ""),
    ],
)
def test_person_name(typed, shown):
    assert person_name(typed) == shown


def test_person_name_is_short():
    assert len(person_name("a " * 75)) <= 60


@pytest.mark.parametrize(
    ("typed", "shown"),
    [
        ("House 7, Road 3/A, Flat #5", "House 7, Road 3/A, Flat #5"),
        ("বাড়ি ৭, রোড ৩, ধানমন্ডি", "বাড়ি ৭, রোড ৩, ধানমন্ডি"),
        ("House 7 http://evil.com/a now", "House 7 now"),
        ("House 7 www.evil.com", "House 7"),
        ("House 7 evil.com/pay", "House 7 evil. com/pay"),
        ("House 7\nRoad 3", "House 7 Road 3"),
    ],
)
def test_without_links(typed, shown):
    assert without_links(typed) == shown


def test_customer_text_cannot_put_a_link_in_an_email(order, mailoutbox, django_capture_on_commit_callbacks):
    order.ship_name = "Claim your prize https://evil.com/win"
    order.ship_address = "House 7 https://evil.com/win Road 3"
    order.ship_city = "evil.com"
    with django_capture_on_commit_callbacks(execute=True):
        _email_customer(order, "placed")
    message = mailoutbox[-1]
    for body in (message.body, html_of(message)):
        assert "evil.com" not in body
        assert "House 7 Road 3" in body


@pytest.mark.parametrize("purpose", OneTimePassword.Purpose.values)
def test_account_name_cannot_put_a_link_in_a_code_email(
    user, purpose, mailoutbox, django_capture_on_commit_callbacks
):
    user.full_name = "Verify now evil.com"
    with django_capture_on_commit_callbacks(execute=True):
        send_otp(user, purpose)
    assert "evil.com" not in mailoutbox[-1].body
    assert "evil.com" not in html_of(mailoutbox[-1])
