from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "marketing"

router = SimpleRouter()
router.register("admin/coupons", views.CouponViewSet, basename="admin-coupon")
router.register("admin/discounts", views.DiscountRuleViewSet, basename="admin-discount")
router.register("admin/banners", views.BannerViewSet, basename="admin-banner")
router.register("admin/subscribers", views.SubscriberViewSet, basename="admin-subscriber")

urlpatterns = [
    path("newsletter/subscribe/", views.NewsletterSubscribeView.as_view(), name="newsletter-subscribe"),
    path("admin/flash-sale/", views.FlashSaleView.as_view(), name="admin-flash-sale"),
    *router.urls,
]
