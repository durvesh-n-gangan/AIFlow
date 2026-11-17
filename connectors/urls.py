from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("credentials", views.CredentialViewSet, basename="credential")

urlpatterns = [
    path("providers/", views.providers, name="api-providers"),
    path("", include(router.urls)),
]
