# ZenGadget API

The Django REST backend for the ZenGadget storefront and admin panel (`../../Frontend`).
Responses use the same field names as the frontend's TypeScript types (camelCase).

**Stack:** Django 5.2, DRF, Simple JWT, PostgreSQL (Neon), Redis, Celery, Cloudinary, SSLCommerz,
drf-spectacular (Swagger), and Docker.

## Run it

Everything runs in Docker. You do not need Python on your machine.

```bash
cp .env.example .env        # set DATABASE_URL, Cloudinary and a DJANGO_SECRET_KEY
docker compose up --build   # api :8000, redis, celery worker, celery beat
docker compose exec api python manage.py seed_demo   # load the frontend's demo store (once)
```

| URL | What |
|---|---|
| http://localhost:8000/api/docs/ | Swagger UI: every endpoint, try them out |
| http://localhost:8000/api/redoc/ | ReDoc |
| http://localhost:8000/api/schema/ | OpenAPI 3 schema (generate frontend types from it) |
| http://localhost:8000/admin/ | Django admin |

`seed_demo` loads the frontend's demo data: 55 products, 140 orders, reviews, coupons, the flash
sale and site content. It also creates one login per role, all with the password
`ZenGadget#2026`:
- `admin@zengadget.example`
- `manager@zengadget.example`
- `staff@zengadget.example`
- `tanvir.ahmed@example.com` (customer)

Use them only in development.

In Swagger, call `POST /api/v1/auth/login/` with `{"identifier": "...", "password": "..."}`. Copy
the `access` token into **Authorize**.

## Roles

| Role | Can do |
|---|---|
| Guest | Browse, cart, checkout, track an order (number + phone), pay online |
| Customer | Everything a guest can, plus account, order history, cancel a Pending order, wishlist, reviews |
| Staff | Orders and status changes, customers (read), inventory, review moderation, dashboard, notifications |
| Manager | Everything staff can, plus products, categories, brands, marketing, content, reports and CSV, blocking customers, uploads |
| Admin | Everything, plus store settings and staff accounts |

The role is read from the database on every request. The `role` claim in the JWT is only a hint
for the UI.

## How the first response stays fast

- **Redis response cache.** Public catalogue and content endpoints are cached as finished JSON.
  The `X-Cache: HIT|MISS` header shows which you got. Admin changes invalidate the cache by
  bumping a version number after the database commit. A Celery task then re-warms the home
  page, categories and settings, so the next visitor gets a cache hit.
- **Public endpoints skip authentication**, and the cart uses stateless JWT, so neither looks up
  the user in the database.
- **Few queries per page.** Prices are computed in SQL (`apps/catalog/pricing.py`). The home page
  is one product query, and list cards skip long text columns.
- **Persistent database connections.** The dev server runs gunicorn, not `runserver`, so each
  worker thread reuses its connection. A new TLS connection to Neon from Dhaka costs about 2.5 s.
- **GZip** on every response.
- **Region:** each query to a database in another region costs about 250 ms. In production, run
  the API in the same region as the database.

## Background jobs (Celery beat)

| Every | Job |
|---|---|
| 1 min | Start/stop the flash sale on time (prices, cache) |
| 10 min | Cancel unpaid online orders after 30 min and restock them (checks the gateway first) |
| 15 min | Reconcile pending SSLCommerz payments (in case an IPN was missed) |
| hourly | Abandoned-cart reminder emails |
| daily | Low-stock digest, daily sales report, expire coupons, purge stale carts, OTPs and tokens |

All emails are Celery tasks on their own `emails` queue. Each is deduplicated, so a retry never
sends the same email twice.

Customer emails (codes, orders, cart reminder) share the branded layout in
`apps/core/templates/email/base.html`. Each has a `.txt` and an `.html` template side by side. The
logo is attached to the email (`apps/core/assets/email-logo.png`); a logo uploaded in the admin
settings replaces it. Product pictures appear once `FRONTEND_URL` is a public https address.

## Payments (SSLCommerz)

1. `POST /api/v1/checkout/` with `paymentMethod: bkash|nagad|card` creates the order and returns
   `payment.redirectUrl`.
2. The browser goes to SSLCommerz to pay.
3. SSLCommerz calls `/api/v1/payments/sslcommerz/ipn/`. The server checks the payment with
   SSLCommerz's validation API (status, amount, currency, tran_id) before it marks the order paid.
   This step is idempotent.
4. The success, fail and cancel URLs redirect to `FRONTEND_URL/checkout/success?order=…&payment=…`.

Set `SSLCOMMERZ_STORE_ID`, `SSLCOMMERZ_STORE_PASSWORD`, `SSLCOMMERZ_SANDBOX=true` and a public
`BACKEND_URL` (a tunnel in development) so the IPN can reach the API. Cash on Delivery needs none
of this.

## Common commands

```bash
docker compose run --rm test                         # pytest on a throwaway local Postgres (never Neon)
docker compose run --rm --no-deps test ruff check .  # lint
docker compose exec api python manage.py makemigrations
docker compose exec api python manage.py createsuperuser
docker compose logs -f api worker beat
docker compose -f docker-compose.prod.yml up --build -d   # production-like stack
```

## Layout

```
apps/
  users/      accounts, JWT, OTP, customers (incl. guests), staff
  catalog/    categories, brands, products, variants, pricing, uploads
  inventory/  stock moves (row-locked), history, low-stock alerts
  marketing/  coupons, discount rules, flash sale, banners, newsletter
  content/    home page, store settings, announcement/footer, contact
  cart/       guest + account carts, wishlist, totals
  orders/     checkout, status flow, tracking
  payments/   SSLCommerz sessions, IPN, reconciliation
  reviews/    reviews, moderation, ratings
  dashboard/  KPIs, reports, CSV export, notifications, admin search
utils/        cache, camelCase, permissions, pagination, errors, integrations
```

Production settings refuse to start with unsafe values, such as `DEBUG`, a weak secret key, the
console email backend or non-https URLs. The error lists what is wrong without printing any
secret.
