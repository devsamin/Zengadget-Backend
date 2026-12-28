"""
Load the frontend's demo store (55 products, 140 orders, reviews, coupons, content...) so the
real API starts with exactly the data the Next.js demo shows.

The data file `data/demo_seed.json` is an export of `createSeedDatabase()` from
`Frontend/data/seed.ts`. Regenerate it with the frontend's own code if that data changes.

Timestamps are shifted by whole days so the newest demo order is "today": the dashboard,
reports and "new arrivals" then look alive whenever the seed is run.

    python manage.py seed_demo                 # empty database only
    python manage.py seed_demo --reset         # wipe store data first (DEBUG only)
    python manage.py seed_demo --no-accounts   # skip the demo login accounts

Everything is written with bulk queries inside one transaction (about 30 round trips), which
matters when the database is far away.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.cart.models import Cart, WishlistItem
from apps.catalog.models import Brand, Category, Product, ProductVariant
from apps.content.models import ContactMessage, HomeSection, SiteContent, StoreSettings
from apps.core.models import Activity
from apps.inventory.models import InventoryLog
from apps.marketing.models import (
    Banner,
    Coupon,
    CouponRedemption,
    DiscountRule,
    FlashSale,
    FlashSaleItem,
    Subscriber,
)
from apps.orders.models import Order, OrderEvent, OrderItem
from apps.payments.models import Payment
from apps.reviews.models import Review
from apps.users.models import Customer, Role, User
from utils import cache as zcache
from utils.settings_validation import is_remote_host

DATA_FILE = Path(__file__).resolve().parent / "data" / "demo_seed.json"
DEFAULT_PASSWORD = "ZenGadget#2026"  # noqa: S105 - local demo accounts only, printed on purpose

# One account per role. The customer account owns the frontend's demo customer (c-1), so it
# already has order history.
DEMO_STAFF = [
    ("admin@zengadget.example", "Store Owner", Role.ADMIN),
    ("manager@zengadget.example", "Store Manager", Role.MANAGER),
    ("staff@zengadget.example", "Store Staff", Role.STAFF),
]


class Command(BaseCommand):
    help = "Load the ZenGadget frontend demo data (products, orders, reviews, content)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset", action="store_true", help="Delete existing store data first (DEBUG only)."
        )
        parser.add_argument(
            "--no-accounts", action="store_true", help="Do not create the demo login accounts."
        )
        parser.add_argument("--password", default=DEFAULT_PASSWORD, help="Password for the demo accounts.")
        parser.add_argument(
            "--remote-host",
            metavar="HOST",
            help="Required when the database is not local: type its host name to confirm.",
        )
        parser.add_argument("--no-shift", action="store_true", help="Keep the original seed dates.")

    # ------------------------------------------------------------------
    def _refuse_real_databases(self, confirmed_host: str | None) -> None:
        """Demo accounts have a public password and --reset wipes the store: never on live data."""
        if settings.IS_PRODUCTION:
            raise CommandError("seed_demo never runs with production settings.")
        host = connection.settings_dict["HOST"]
        if is_remote_host(host) and confirmed_host != host:
            raise CommandError(
                "This database is not on your computer, so it may be the live store. If it is a "
                "separate development database, confirm with --remote-host <its host name>."
            )

    def handle(self, *args, **opts):
        self._refuse_real_databases(opts["remote_host"])
        if opts["reset"] and not settings.DEBUG:
            raise CommandError("--reset deletes store data and is only allowed with DEBUG=true.")
        if not opts["reset"] and Product.objects.exists():
            raise CommandError("The store already has products. Use --reset to replace them (DEBUG only).")

        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        seed_now = parse_datetime(data["seedNow"])
        shift = timedelta(0) if opts["no_shift"] else timedelta(days=(timezone.now() - seed_now).days)
        self.ts = lambda value: parse_datetime(value) + shift  # noqa: E731

        with transaction.atomic():
            if opts["reset"]:
                self._reset(data)
            counts = self._load(data)
            if not opts["no_accounts"]:
                accounts = self._accounts(data, opts["password"])
            zcache.bump_after_commit(zcache.CATALOG, zcache.CONTENT, zcache.DASHBOARD)

        for name, n in counts.items():
            self.stdout.write(f"  {name:<16} {n}")
        if not opts["no_accounts"]:
            self.stdout.write(
                self.style.WARNING("\nDemo accounts (change these passwords outside local dev):")
            )
            for email, role in accounts:
                self.stdout.write(f"  {role:<9} {email}")
            self.stdout.write(f"  password  {opts['password']}")
        self.stdout.write(self.style.SUCCESS(f"\nDemo data loaded (dates shifted by {shift.days} days)."))

    # ------------------------------------------------------------------
    def _reset(self, data):
        """Delete in foreign-key order. Only store data; real staff accounts are kept."""
        for model in (OrderEvent, OrderItem, Payment, CouponRedemption):
            model.objects.all().delete()
        Order.objects.all().delete()
        for model in (Review, Cart, WishlistItem, InventoryLog, FlashSaleItem, DiscountRule, HomeSection):
            model.objects.all().delete()
        Product.objects.all().delete()  # variants cascade
        while Category.objects.exists():  # parent FK is PROTECT: delete leaves first
            Category.objects.filter(children__isnull=True).delete()
        for model in (
            Brand,
            Coupon,
            Banner,
            Subscriber,
            Activity,
            ContactMessage,
            FlashSale,
            SiteContent,
            StoreSettings,
        ):
            model.objects.all().delete()
        Customer.objects.all().delete()
        User.objects.filter(email__in=[e for e, _, _ in DEMO_STAFF] + [data["demoCustomerEmail"]]).delete()

    def _backdate(self, objs, values):
        """auto_now_add ignores what we set on insert, so write created_at afterwards."""
        for obj, value in zip(objs, values, strict=True):
            obj.created_at = value
        if objs:
            type(objs[0]).objects.bulk_update(objs, ["created_at"], batch_size=500)

    # ------------------------------------------------------------------
    def _load(self, d) -> dict[str, int]:
        ts = self.ts

        # Brands & categories ------------------------------------------------
        brands = Brand.objects.bulk_create(
            Brand(
                name=b["name"],
                slug=b["slug"],
                description=b["description"],
                logo=b["logo"],
                active=b["active"],
            )
            for b in d["brands"]
        )
        brand_id = {b["id"]: obj.pk for b, obj in zip(d["brands"], brands, strict=True)}

        cats = Category.objects.bulk_create(
            Category(
                name=c["name"],
                slug=c["slug"],
                description=c["description"],
                image=c["image"],
                icon=c["icon"],
                visible=c["visible"],
                position=i,
            )
            for i, c in enumerate(d["categories"])
        )
        cat_obj = {c["id"]: obj for c, obj in zip(d["categories"], cats, strict=True)}
        children = []
        for c in d["categories"]:
            if c["parentId"]:
                cat_obj[c["id"]].parent = cat_obj[c["parentId"]]
                children.append(cat_obj[c["id"]])
        Category.objects.bulk_update(children, ["parent"])
        cat_id = {k: v.pk for k, v in cat_obj.items()}

        # Products & variants ----------------------------------------------
        reviews_by_product = defaultdict(list)
        for r in d["reviews"]:
            if r["status"] == "approved":
                reviews_by_product[r["productId"]].append(r["rating"])

        def rating(pid):
            values = reviews_by_product.get(pid) or []
            if not values:
                return Decimal("0")
            return (Decimal(sum(values)) / len(values)).quantize(Decimal("0.01"), ROUND_HALF_UP)

        products = Product.objects.bulk_create(
            Product(
                name=p["name"],
                slug=p["slug"],
                sku=p["sku"],
                brand_id=brand_id[p["brandId"]],
                category_id=cat_id[p["categoryId"]],
                images=p["images"],
                short_description=p["shortDescription"],
                description=p["description"],
                features=p["features"],
                specifications=p["specifications"],
                warranty=p["warranty"],
                regular_price=p["regularPrice"],
                sale_price=p["salePrice"],
                cost_price=p["costPrice"],
                stock=p["stock"],
                variant_label=p["variantLabel"],
                status=p["status"],
                featured=p["featured"],
                best_seller=p["bestSeller"],
                new_arrival=p["newArrival"],
                sold=p["sold"],
                rating=rating(p["id"]),
                review_count=len(reviews_by_product.get(p["id"]) or []),
            )
            for p in d["products"]
        )
        self._backdate(products, [ts(p["createdAt"]) for p in d["products"]])
        product_id = {p["id"]: obj.pk for p, obj in zip(d["products"], products, strict=True)}

        variant_src = [(p, v, i) for p in d["products"] for i, v in enumerate(p["variants"])]
        variants = ProductVariant.objects.bulk_create(
            ProductVariant(
                product_id=product_id[p["id"]],
                name=v["name"],
                price_delta=v["priceDelta"],
                stock=v["stock"],
                position=i,
            )
            for p, v, i in variant_src
        )
        variant_id = {v["id"]: obj.pk for (_, v, _), obj in zip(variant_src, variants, strict=True)}

        # Customers --------------------------------------------------------
        customers = Customer.objects.bulk_create(
            Customer(
                name=c["name"],
                email=c["email"],
                phone=c["phone"],
                city=c["city"],
                address=c["address"],
                status=c["status"],
                created_at=ts(c["joinedAt"]),
            )
            for c in d["customers"]
        )
        customer_id = {c["id"]: obj.pk for c, obj in zip(d["customers"], customers, strict=True)}
        self.customer_objs = {c["id"]: obj for c, obj in zip(d["customers"], customers, strict=True)}

        # Orders, items, history -------------------------------------------
        orders = Order.objects.bulk_create(
            Order(
                number=o["id"],
                customer_id=customer_id[o["customerId"]],
                ship_name=o["shipping"]["name"],
                ship_phone=o["shipping"]["phone"],
                ship_email=o["shipping"]["email"],
                ship_address=o["shipping"]["address"],
                ship_city=o["shipping"]["city"],
                ship_area=o["shipping"]["area"],
                ship_note=o["shipping"]["note"],
                subtotal=o["subtotal"],
                discount=o["discount"],
                delivery=o["delivery"],
                total=o["total"],
                coupon_code=o["couponCode"],
                payment_method=o["paymentMethod"],
                paid=o["paid"],
                paid_at=ts(o["history"][-1]["at"]) if o["paid"] else None,
                status=o["status"],
            )
            for o in d["orders"]
        )
        self._backdate(orders, [ts(o["createdAt"]) for o in d["orders"]])

        items = []
        events, event_times = [], []
        for o, order in zip(d["orders"], orders, strict=True):
            for it in o["items"]:
                items.append(
                    OrderItem(
                        order=order,
                        product_id=product_id.get(it["productId"]),
                        variant_id=variant_id.get(it["variantId"]) if it["variantId"] else None,
                        name=it["name"],
                        image=it["image"],
                        variant_name=it["variantName"],
                        price=it["price"],
                        cost=it["cost"],
                        qty=it["qty"],
                    )
                )
            for h in o["history"]:
                events.append(OrderEvent(order=order, status=h["status"], note=h["note"]))
                event_times.append(ts(h["at"]))
        OrderItem.objects.bulk_create(items, batch_size=500)
        events = OrderEvent.objects.bulk_create(events, batch_size=500)
        self._backdate(events, event_times)

        # Reviews ----------------------------------------------------------
        reviews = Review.objects.bulk_create(
            Review(
                product_id=product_id[r["productId"]],
                author=r["author"],
                rating=r["rating"],
                title=r["title"],
                comment=r["comment"],
                status=r["status"],
                verified=r["verified"],
            )
            for r in d["reviews"]
        )
        self._backdate(reviews, [ts(r["createdAt"]) for r in d["reviews"]])

        # Marketing --------------------------------------------------------
        Coupon.objects.bulk_create(
            Coupon(
                code=c["code"].upper(),
                description=c["description"],
                type=c["type"],
                value=c["value"],
                min_spend=c["minSpend"],
                max_discount=c["maxDiscount"],
                expires_at=date.fromisoformat(c["expiresAt"]),
                active=c["active"],
                used=c["used"],
            )
            for c in d["coupons"]
        )
        DiscountRule.objects.bulk_create(
            DiscountRule(
                name=r["name"],
                scope=r["scope"],
                percent=r["percent"],
                active=r["active"],
                category_id=cat_id.get(r["targetId"]) if r["scope"] == "category" else None,
                brand_id=brand_id.get(r["targetId"]) if r["scope"] == "brand" else None,
            )
            for r in d["discounts"]
        )
        fs = d["flashSale"]
        flash = FlashSale.objects.create(
            pk=1,
            active=fs["active"],
            title=fs["title"],
            subtitle=fs["subtitle"],
            ends_at=self.ts(fs["endsAt"]),
        )
        FlashSaleItem.objects.bulk_create(
            FlashSaleItem(
                flash_sale=flash, product_id=product_id[it["productId"]], price=it["price"], position=i
            )
            for i, it in enumerate(fs["items"])
        )
        Banner.objects.bulk_create(
            Banner(
                placement=b["placement"],
                eyebrow=b["eyebrow"],
                title=b["title"],
                subtitle=b["subtitle"],
                cta_label=b["ctaLabel"],
                href=b["href"],
                image=b["image"],
                theme=b["theme"],
                active=b["active"],
                order=b["order"],
            )
            for b in d["banners"]
        )
        subscribers = Subscriber.objects.bulk_create(Subscriber(email=s["email"]) for s in d["subscribers"])
        self._backdate(subscribers, [ts(s["createdAt"]) for s in d["subscribers"]])

        # Content & settings -----------------------------------------------
        content = d["content"]
        SiteContent.objects.create(
            pk=1,
            announcement_active=content["announcement"]["active"],
            announcement_messages=content["announcement"]["messages"],
            footer=content["footer"],
        )
        HomeSection.objects.bulk_create(
            HomeSection(
                type=s["type"],
                title=s["title"],
                category_id=cat_id.get(s["categoryId"]) if s["categoryId"] else None,
                active=s["active"],
                position=i,
            )
            for i, s in enumerate(content["homeSections"])
        )
        st = d["settings"]
        StoreSettings.objects.create(
            pk=1,
            store_name=st["storeName"],
            tagline=st["tagline"],
            logo=st["logo"],
            email=st["email"],
            phone=st["phone"],
            whatsapp=st["whatsapp"],
            address=st["address"],
            hours=st["hours"],
            currency=st["currency"],
            delivery_inside=st["delivery"]["inside"],
            delivery_outside=st["delivery"]["outside"],
            free_delivery_threshold=st["delivery"]["freeThreshold"],
            payment_cod=st["payments"]["cod"],
            payment_bkash=st["payments"]["bkash"],
            payment_nagad=st["payments"]["nagad"],
            payment_card=st["payments"]["card"],
            return_policy=st["returnPolicy"],
            refund_policy=st["refundPolicy"],
            privacy_policy=st["privacyPolicy"].replace(
                "\n\nThis demo keeps everything in your own browser and sends nothing to a server.", ""
            ),
            terms=st["terms"],
            social=st["social"],
            seo=st["seo"],
            admin=st["admin"],
        )

        # Inventory history & notifications ----------------------------------
        logs = InventoryLog.objects.bulk_create(
            InventoryLog(
                product_id=product_id[g["productId"]],
                variant_id=variant_id.get(g["variantId"]) if g["variantId"] else None,
                change=g["change"],
                stock_after=g["stockAfter"],
                reason=g["reason"],
            )
            for g in d["inventoryLog"]
        )
        self._backdate(logs, [ts(g["createdAt"]) for g in d["inventoryLog"]])
        activities = Activity.objects.bulk_create(
            Activity(type=a["type"], message=a["message"], read=a["read"]) for a in d["activities"]
        )
        self._backdate(activities, [ts(a["createdAt"]) for a in d["activities"]])

        return {
            "brands": len(brands),
            "categories": len(cats),
            "products": len(products),
            "variants": len(variants),
            "customers": len(customers),
            "orders": len(orders),
            "order items": len(items),
            "reviews": len(reviews),
            "coupons": len(d["coupons"]),
            "banners": len(d["banners"]),
            "flash items": len(fs["items"]),
            "home sections": len(content["homeSections"]),
            "subscribers": len(subscribers),
        }

    # ------------------------------------------------------------------
    def _accounts(self, d, password: str) -> list[tuple[str, str]]:
        created = []
        for email, name, role in DEMO_STAFF:
            user = User(
                email=email,
                full_name=name,
                role=role,
                is_email_verified=True,
                is_superuser=role == Role.ADMIN,
            )
            user.set_password(password)
            user.save()
            created.append((email, role))

        # The frontend's demo shopper (c-1) becomes a real login with their order history.
        source = next(c for c in d["customers"] if c["email"] == d["demoCustomerEmail"])
        customer = self.customer_objs[source["id"]]
        user = User(email=customer.email, full_name=customer.name, role=Role.CUSTOMER, is_email_verified=True)
        user.set_password(password)
        user.save()
        customer.user = user
        customer.save(update_fields=["user"])
        created.append((user.email, Role.CUSTOMER))
        return created
