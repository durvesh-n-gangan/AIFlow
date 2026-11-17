from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("workflows", views.WorkflowViewSet, basename="workflow")
router.register("variables", views.VariableViewSet, basename="variable")

urlpatterns = [
    path("blocks/", views.blocks_spec),
    path("", include(router.urls)),
]
