from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("kb", views.KnowledgeBaseViewSet, basename="kb")

urlpatterns = router.urls
