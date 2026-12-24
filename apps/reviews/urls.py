from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "reviews"

router = SimpleRouter()
router.register("admin/reviews", views.AdminReviewViewSet, basename="admin-review")

urlpatterns = [
    path("products/<slug:slug>/reviews/", views.ProductReviewsView.as_view(), name="product-reviews"),
    *router.urls,
]
