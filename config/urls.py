from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from config.health import healthz
from execution import views as execution_views

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("admin/", admin.site.urls),
    path("api/", include("connectors.urls")),
    path("api/", include("pipelines.urls")),
    path("api/", include("execution.urls")),
    path("api/", include("knowledge_base.urls")),
    path("api/", include("usage.urls")),
    path("api/", include("templates_library.urls")),
    path("api/", include("accounts.api_urls")),
    # Deployment surfaces (own auth: per-pipeline API key / webhook token)
    path("api/run/<uuid:workflow_uuid>/", execution_views.public_run, name="public-run"),
    path("hooks/<str:token>/", execution_views.webhook_trigger, name="webhook-trigger"),
    path("", include("accounts.urls")),
    path("", include("frontend.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
