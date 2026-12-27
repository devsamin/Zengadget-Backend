"""Branded customer emails: text and HTML versions, logo, safe output."""

import pytest
from django.conf import settings as django_settings

from apps.core.templatetags.email_extras import public_image, taka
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
    assert "&lt;b&gt;Rahim" in html and "<b>Rahim" not in html  # customer input stays text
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
    settings.FRONTEND_URL = "http://localhost:3000"
    assert public_image("/images/a.jpg") == ""
    settings.FRONTEND_URL = "https://shop.example"
    assert public_image("/images/a.jpg") == "https://shop.example/images/a.jpg"
    assert public_image("") == ""
