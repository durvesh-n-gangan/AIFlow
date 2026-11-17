from django.urls import path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("runs", views.RunViewSet, basename="run")

urlpatterns = [
    # Must precede the router so runs/<pk>/ doesn't swallow it.
    path("runs/upload/", views.upload_run_file),
    *router.urls,
]
