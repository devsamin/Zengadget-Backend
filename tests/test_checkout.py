import threading

import pytest
from django.db import connection

from apps.catalog.models import Product, ProductVariant
from apps.inventory.models import InventoryLog
from apps.marketing.models import Coupon, CouponRedemption
from apps.orders.models import Order
from apps.users.models import Customer

from .conftest import SHIPPING, add_to_cart, checkout, client_for

pytestmark = pytest.mark.django_db

CART = "/api/v1/cart/"


class TestCart:
    def test_guest_cart_token_and_totals(self, api_client, store):
        token = add_to_cart(api_client, store.bank, qty=2)
        body = api_client.get(CART, HTTP_X_CART_TOKEN=token).json()
        assert body["cartToken"] == token
        assert (body["subtotal"], body["delivery"], body["total"]) == (9000, 0, 9000)  # free from 5000
        assert body["itemCount"] == 2

    def test_delivery_charge_by_area(self, api_client, store):
        Product.objects.filter(pk=store.bank.pk).update(regular_price=1000)
        token = add_to_cart(api_client, store.bank)
        inside = api_client.get(CART, HTTP_X_CART_TOKEN=token).json()
        outside = api_client.get(CART, {"area": "outside"}, HTTP_X_CART_TOKEN=token).json()
        assert (inside["delivery"], outside["delivery"]) == (70, 130)
        assert inside["untilFreeDelivery"] == 4000

    def test_product_with_variants_needs_a_variant(self, api_client, store):
        response = api_client.post(f"{CART}items/", {"productId": store.xm4.pk}, format="json")
        assert response.status_code == 400
        token = add_to_cart(api_client, store.xm4, variant=store.blue)
        line = api_client.get(CART, HTTP_X_CART_TOKEN=token).json()["items"][0]
        assert line["unitPrice"] == 30490  # sale 29990 + 500 variant delta

    def test_quantity_is_capped_at_stock(self, api_client, store):
        token = add_to_cart(api_client, store.xm4, variant=store.blue, qty=5)
        assert api_client.get(CART, HTTP_X_CART_TOKEN=token).json()["items"][0]["qty"] == 2

    def test_draft_products_cannot_be_added(self, api_client, store):
        response = api_client.post(f"{CART}items/", {"productId": store.draft.pk}, format="json")
        assert response.status_code == 404

    def test_merge_guest_cart_on_login(self, api_client, auth_client, store):
        token = add_to_cart(api_client, store.bank, qty=2)
        response = auth_client.post(f"{CART}merge/", HTTP_X_CART_TOKEN=token)
        assert response.status_code == 200
        assert response.json()["itemCount"] == 2
        assert auth_client.get(CART).json()["itemCount"] == 2


class TestCoupons:
    def test_percent_coupon_with_cap(self, api_client, store, make_coupon):
        make_coupon("BIG", value=10, max_discount=500)
        token = add_to_cart(api_client, store.xm4, variant=store.black)
        body = api_client.put(
            f"{CART}coupon/", {"code": "big"}, format="json", HTTP_X_CART_TOKEN=token
        ).json()
        assert body["discount"] == 500
        assert body["coupon"] == {"code": "BIG", "valid": True, "message": "BIG applied: you save ৳500."}
        assert body["total"] == 29990 - 500

    def test_min_spend_expired_and_inactive(self, api_client, store, make_coupon):
        from datetime import date

        make_coupon("MIN", min_spend=10000)
        make_coupon("OLD", expires_at=date(2020, 1, 1))
        make_coupon("OFF", active=False)
        token = add_to_cart(api_client, store.bank)
        for code, text in [("MIN", "Spend at least"), ("OLD", "expired"), ("OFF", "no longer active")]:
            response = api_client.put(
                f"{CART}coupon/", {"code": code}, format="json", HTTP_X_CART_TOKEN=token
            )
            assert response.status_code == 400
            assert text in str(response.json()["error"]["details"])

    def test_usage_limit(self, api_client, store, make_coupon):
        make_coupon("ONCE", usage_limit=1, used=1)
        token = add_to_cart(api_client, store.bank)
        response = api_client.put(f"{CART}coupon/", {"code": "ONCE"}, format="json", HTTP_X_CART_TOKEN=token)
        assert response.status_code == 400


class TestCheckout:
    def test_guest_cod_order(self, api_client, store, mailoutbox, django_capture_on_commit_callbacks):
        token = add_to_cart(api_client, store.bank)
        with django_capture_on_commit_callbacks(execute=True):
            response = checkout(api_client, token)
        assert response.status_code == 201, response.json()
        order = response.json()["order"]
        assert order["id"].startswith("ZG-")
        assert (order["subtotal"], order["delivery"], order["total"]) == (4500, 70, 4570)
        assert order["status"] == "Pending" and order["paid"] is False
        assert response.json()["payment"] is None

        store.bank.refresh_from_db()
        assert (store.bank.stock, store.bank.sold) == (9, 1)
        assert InventoryLog.objects.filter(product=store.bank, change=-1).exists()
        assert api_client.get(CART, HTTP_X_CART_TOKEN=token).json()["itemCount"] == 0
        assert Customer.objects.get(phone=SHIPPING["phone"], user__isnull=True).name == SHIPPING["name"]
        assert any(SHIPPING["email"] in m.to for m in mailoutbox)

    def test_order_numbers_come_from_the_sequence(self, api_client, store):
        first = checkout(api_client, add_to_cart(api_client, store.bank), key="a").json()["order"]["id"]
        second = checkout(api_client, add_to_cart(api_client, store.bank), key="b").json()["order"]["id"]
        assert int(second[3:]) == int(first[3:]) + 1

    def test_prices_are_recalculated_on_the_server(self, api_client, store):
        token = add_to_cart(api_client, store.bank)
        Product.objects.filter(pk=store.bank.pk).update(regular_price=4000)
        order = checkout(api_client, token).json()["order"]
        assert order["subtotal"] == 4000

    def test_coupon_is_redeemed_once(self, auth_client, user, store, make_coupon):
        coupon = make_coupon("SAVE10")
        add_to_cart(auth_client, store.bank)
        auth_client.put(f"{CART}coupon/", {"code": "SAVE10"}, format="json")
        order = checkout(auth_client).json()["order"]
        assert (order["discount"], order["total"], order["couponCode"]) == (450, 4120, "SAVE10")
        coupon.refresh_from_db()
        assert coupon.used == 1
        assert CouponRedemption.objects.filter(coupon=coupon, order__number=order["id"]).exists()

    def test_idempotency_key_returns_the_same_order(self, api_client, store):
        token = add_to_cart(api_client, store.bank)
        first = checkout(api_client, token, key="same")
        second = checkout(api_client, token, key="same")
        assert (first.status_code, second.status_code) == (201, 200)
        assert first.json()["order"]["id"] == second.json()["order"]["id"]
        assert Order.objects.count() == 1
        store.bank.refresh_from_db()
        assert store.bank.stock == 9

    def test_empty_cart(self, api_client, store):
        assert checkout(api_client).status_code == 400

    def test_stock_gone_before_checkout(self, api_client, store):
        token = add_to_cart(api_client, store.xm4, variant=store.blue, qty=2)
        ProductVariant.objects.filter(pk=store.blue.pk).update(stock=1)
        response = checkout(api_client, token)
        assert response.status_code == 400
        assert Order.objects.count() == 0
        store.blue.refresh_from_db()
        assert store.blue.stock == 1  # nothing was reserved

    def test_disabled_payment_method(self, api_client, store):
        from apps.content.models import StoreSettings

        StoreSettings.objects.filter(pk=1).update(payment_bkash=False)
        response = checkout(api_client, add_to_cart(api_client, store.bank), method="bkash")
        assert response.status_code == 400

    def test_blocked_customer_cannot_order_as_guest(self, api_client, store):
        Customer.objects.create(name="Bad", phone=SHIPPING["phone"], status="blocked")
        response = checkout(api_client, add_to_cart(api_client, store.bank))
        assert response.status_code == 403

    def test_invalid_shipping(self, api_client, store):
        token = add_to_cart(api_client, store.bank)
        response = checkout(api_client, token, shipping={**SHIPPING, "phone": "12345", "address": "short"})
        assert response.status_code == 400
        assert {"phone", "address"} <= response.json()["error"]["details"]["shipping"].keys()


@pytest.mark.django_db(transaction=True)
def test_two_buyers_race_for_the_last_unit(store):
    """Row locks make exactly one checkout win; the other gets 'out of stock'."""
    Product.objects.filter(pk=store.bank.pk).update(stock=1)
    clients = [client_for(None), client_for(None)]
    tokens = [add_to_cart(c, store.bank) for c in clients]
    shipping = [SHIPPING, {**SHIPPING, "phone": "01788888888"}]
    results = []
    barrier = threading.Barrier(2)

    def buy(i):
        try:
            barrier.wait()
            results.append(checkout(clients[i], tokens[i], key=f"race-{i}", shipping=shipping[i]).status_code)
        finally:
            connection.close()

    threads = [threading.Thread(target=buy, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results) == [201, 400]
    store.bank.refresh_from_db()
    assert store.bank.stock == 0
    assert Order.objects.count() == 1


class TestMyOrders:
    def _place(self, client, store, key="m"):
        return checkout(client, add_to_cart(client, store.bank), key=key).json()["order"]["id"]

    def test_customer_sees_only_own_orders(self, auth_client, make_user, store):
        mine = self._place(auth_client, store)
        other = client_for(make_user(email="other@example.com", phone="01733333333"))
        theirs = checkout(
            other, add_to_cart(other, store.bank), key="o", shipping={**SHIPPING, "phone": "01733333333"}
        ).json()["order"]["id"]

        assert [o["id"] for o in auth_client.get("/api/v1/orders/").json()["results"]] == [mine]
        assert auth_client.get(f"/api/v1/orders/{theirs}/").status_code == 404

    def test_cancel_pending_order_restocks(self, auth_client, store):
        number = self._place(auth_client, store)
        response = auth_client.post(f"/api/v1/orders/{number}/cancel/")
        assert response.status_code == 200
        assert response.json()["status"] == "Cancelled"
        store.bank.refresh_from_db()
        assert (store.bank.stock, store.bank.sold) == (10, 0)

    def test_track_with_number_and_phone(self, api_client, store):
        number = checkout(api_client, add_to_cart(api_client, store.bank)).json()["order"]["id"]
        ok = api_client.post(
            "/api/v1/orders/track/", {"orderNumber": number[3:], "phone": SHIPPING["phone"]}, format="json"
        )
        assert ok.status_code == 200
        assert "address" not in str(ok.json())
        wrong = api_client.post(
            "/api/v1/orders/track/", {"orderNumber": number, "phone": "01700000001"}, format="json"
        )
        assert wrong.status_code == 404


class TestAdminOrders:
    def _order(self, api_client, store, method="cod"):
        return checkout(api_client, add_to_cart(api_client, store.bank), method=method).json()["order"]["id"]

    def test_status_flow_and_events(self, api_client, staff_client, store):
        number = self._order(api_client, store)
        url = f"/api/v1/admin/orders/{number}/status/"
        for status_ in ("Confirmed", "Shipped", "Delivered"):
            assert staff_client.post(url, {"status": status_}, format="json").status_code == 200
        order = staff_client.get(f"/api/v1/admin/orders/{number}/").json()
        assert order["paid"] is True  # COD is paid on delivery
        assert [h["status"] for h in order["history"]] == ["Pending", "Confirmed", "Shipped", "Delivered"]
        assert order["allowedStatuses"] == ["Returned"]

    def test_backwards_transition_is_rejected(self, api_client, staff_client, store):
        number = self._order(api_client, store)
        url = f"/api/v1/admin/orders/{number}/status/"
        staff_client.post(url, {"status": "Shipped"}, format="json")
        assert staff_client.post(url, {"status": "Confirmed"}, format="json").status_code == 400

    def test_return_puts_stock_back(self, api_client, staff_client, store):
        number = self._order(api_client, store)
        url = f"/api/v1/admin/orders/{number}/status/"
        staff_client.post(url, {"status": "Delivered"}, format="json")
        staff_client.post(url, {"status": "Returned"}, format="json")
        store.bank.refresh_from_db()
        assert store.bank.stock == 10

    def test_filters(self, api_client, staff_client, store):
        number = self._order(api_client, store)
        assert staff_client.get("/api/v1/admin/orders/", {"search": number}).json()["count"] == 1
        assert staff_client.get("/api/v1/admin/orders/", {"status": "Delivered"}).json()["count"] == 0
        assert staff_client.get("/api/v1/admin/orders/", {"paymentMethod": "cod"}).json()["count"] == 1

    def test_customers_cannot_use_admin_orders(self, auth_client, api_client):
        assert auth_client.get("/api/v1/admin/orders/").status_code == 403
        assert api_client.get("/api/v1/admin/orders/").status_code == 401


def test_coupon_model_stores_upper_case(make_coupon):
    assert make_coupon("lower").code == "LOWER"
    assert Coupon.objects.filter(code="LOWER").exists()


@pytest.mark.parametrize("with_variant", [False, True])
def test_cart_line_quantity_can_be_changed(with_variant, api_client, store):
    product, variant = (store.xm4, store.blue) if with_variant else (store.bank, None)
    type(product).objects.filter(pk=product.pk).update(stock=10)
    if variant:
        type(variant).objects.filter(pk=variant.pk).update(stock=10)
    headers = {"HTTP_X_CART_TOKEN": add_to_cart(api_client, product, variant)}
    line = api_client.get("/api/v1/cart/", **headers).json()["items"][0]
    response = api_client.patch(f"/api/v1/cart/items/{line['id']}/", {"qty": 3}, format="json", **headers)
    assert response.status_code == 200, response.content
    assert response.json()["items"][0]["qty"] == 3


class TestBuyingPartOfTheCart:
    """The shopper ticks some lines; only those are totalled, ordered and removed."""

    @pytest.fixture
    def cart(self, api_client, store):
        token = add_to_cart(api_client, store.bank)
        add_to_cart(api_client, store.xm4, variant=store.blue, token=token)
        items = api_client.get(CART, HTTP_X_CART_TOKEN=token).json()["items"]
        return token, {i["name"]: i["id"] for i in items}

    def order(self, client, token, item_ids, **headers):
        body = {"shipping": SHIPPING, "paymentMethod": "cod"}
        if item_ids is not None:
            body["itemIds"] = item_ids
        return client.post("/api/v1/checkout/", body, format="json", HTTP_X_CART_TOKEN=token, **headers)

    def test_same_key_and_lines_return_the_same_order(self, api_client, cart):
        token, ids = cart
        chosen = [ids["Anker PowerCore"]]
        first = self.order(api_client, token, chosen, HTTP_IDEMPOTENCY_KEY="same")
        second = self.order(api_client, token, chosen, HTTP_IDEMPOTENCY_KEY="same")
        assert (first.status_code, second.status_code) == (201, 200)
        assert first.json()["order"]["id"] == second.json()["order"]["id"]

    @pytest.mark.parametrize("again", [["Sony XM4"], ["Anker PowerCore", "Sony XM4"], None])
    def test_same_key_for_other_lines_is_refused(self, api_client, cart, again):
        token, ids = cart
        first = self.order(api_client, token, [ids["Anker PowerCore"]], HTTP_IDEMPOTENCY_KEY="same")
        assert first.status_code == 201
        wanted = [ids[name] for name in again] if again else None
        response = self.order(api_client, token, wanted, HTTP_IDEMPOTENCY_KEY="same")
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "idempotency_key_reused"
        assert Order.objects.count() == 1
        # A new key orders the remaining line.
        left = [ids["Sony XM4"]]
        assert self.order(api_client, token, left, HTTP_IDEMPOTENCY_KEY="new").status_code == 201

    def test_same_key_for_fewer_lines_is_refused(self, api_client, cart):
        token, ids = cart
        both = list(ids.values())
        assert self.order(api_client, token, both, HTTP_IDEMPOTENCY_KEY="same").status_code == 201
        assert self.order(api_client, token, both[:1], HTTP_IDEMPOTENCY_KEY="same").status_code == 409

    def test_kept_lines_can_be_reminded_about_again(self, auth_client, user, store, mailoutbox):
        from datetime import timedelta

        from django.utils import timezone

        from apps.cart.models import Cart
        from apps.cart.tasks import send_abandoned_cart_reminders

        add_to_cart(auth_client, store.bank)
        add_to_cart(auth_client, store.xm4, variant=store.blue)
        Cart.objects.filter(user=user).update(reminder_sent_at=timezone.now())
        ids = {i["name"]: i["id"] for i in auth_client.get(CART).json()["items"]}
        body = {"shipping": SHIPPING, "paymentMethod": "cod", "itemIds": [ids["Anker PowerCore"]]}
        assert auth_client.post("/api/v1/checkout/", body, format="json").status_code == 201

        cart = Cart.objects.get(user=user)
        assert cart.reminder_sent_at is None
        Cart.objects.filter(pk=cart.pk).update(updated_at=timezone.now() - timedelta(days=1))
        assert send_abandoned_cart_reminders() == 1

    def test_only_chosen_lines_are_ordered(self, api_client, store, cart):
        token, ids = cart
        chosen = ids["Anker PowerCore"]
        preview = api_client.get(CART, {"items": chosen}, HTTP_X_CART_TOKEN=token).json()
        assert (preview["subtotal"], preview["delivery"], preview["itemCount"]) == (4500, 70, 1)

        response = self.order(api_client, token, [chosen])
        assert response.status_code == 201, response.json()
        order = response.json()["order"]
        assert [i["name"] for i in order["items"]] == ["Anker PowerCore"]
        assert order["total"] == preview["total"]
        left = api_client.get(CART, HTTP_X_CART_TOKEN=token).json()["items"]
        assert [i["name"] for i in left] == ["Sony XM4"]
        store.blue.refresh_from_db()
        assert store.blue.stock == 2  # the line kept for later reserves nothing

    def test_coupon_minimum_counts_chosen_lines_only(self, api_client, cart, make_coupon):
        make_coupon("MIN", min_spend=10000)
        token, ids = cart
        url = f"{CART}coupon/"
        body = {"code": "MIN", "itemIds": [ids["Anker PowerCore"]]}
        assert api_client.put(url, body, format="json", HTTP_X_CART_TOKEN=token).status_code == 400
        body["itemIds"] = [ids["Sony XM4"]]
        assert api_client.put(url, body, format="json", HTTP_X_CART_TOKEN=token).status_code == 200
        # Applied for the headphones, it cannot then be used on the power bank alone.
        assert self.order(api_client, token, [ids["Anker PowerCore"]]).status_code == 400

    def test_lines_of_another_cart_are_refused(self, api_client, store, cart):
        token, ids = cart
        other = add_to_cart(client_for(None), store.bank)
        assert self.order(api_client, other, [ids["Anker PowerCore"]]).status_code == 400
        assert self.order(api_client, token, []).status_code == 400
        assert Order.objects.count() == 0

    def test_unavailable_line_kept_for_later_does_not_block(self, api_client, store, cart):
        token, ids = cart
        Product.objects.filter(pk=store.xm4.pk).update(status=Product.Status.DRAFT)
        assert self.order(api_client, token, [ids["Anker PowerCore"]]).status_code == 201

    def test_bad_ids_in_the_query(self, api_client, cart):
        assert api_client.get(CART, {"items": "1,x"}, HTTP_X_CART_TOKEN=cart[0]).status_code == 400
