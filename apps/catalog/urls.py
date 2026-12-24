from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "catalog"

router = SimpleRouter()
router.register("admin/products", views.AdminProductViewSet, basename="admin-product")
router.register("admin/categories", views.AdminCategoryViewSet, basename="admin-category")
router.register("admin/brands", views.AdminBrandViewSet, basename="admin-brand")

urlpatterns = [
    path("categories/", views.CategoryListView.as_view(), name="category-list"),
    path("categories/<slug:slug>/", views.CategoryDetailView.as_view(), name="category-detail"),
    path("brands/", views.BrandListView.as_view(), name="brand-list"),
    path("brands/<slug:slug>/", views.BrandDetailView.as_view(), name="brand-detail"),
    path("products/", views.ProductListView.as_view(), name="product-list"),
    path("products/suggest/", views.ProductSuggestView.as_view(), name="product-suggest"),
    path("products/<slug:slug>/", views.ProductDetailView.as_view(), name="product-detail"),
    path("products/<slug:slug>/related/", views.RelatedProductsView.as_view(), name="product-related"),
    path("admin/uploads/", views.ImageUploadView.as_view(), name="admin-upload"),
    *router.urls,
]
