from django.contrib import admin
from django.contrib.auth.decorators import login_required
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerSplitView

from config.health import healthz
from config.throttling import limit_logins
from execution import views as execution_views

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("admin/login/", limit_logins(admin.site.login)),  # before admin.site.urls, to take its place
    path("admin/", admin.site.urls),
    path("api/schema/", SpectacularAPIView.as_view(), name="api-schema"),
    path("api/docs/", login_required(SpectacularSwaggerSplitView.as_view(url_name="api-schema")), name="api-docs"),
    path("api/", include("connectors.urls")),
    path("api/", include("pipelines.urls")),
    path("api/", include("execution.urls")),
    path("api/", include("knowledge_base.urls")),
    path("api/", include("usage.urls")),
    path("api/", include("templates_library.urls")),
    path("api/", include("accounts.api_urls")),
    # Deployment surfaces (own auth: per-pipeline API key / webhook token)
    path("api/run/<uuid:workflow_uuid>/", execution_views.public_run, name="public-run"),
    path("api/run/<uuid:workflow_uuid>/openapi.json", execution_views.public_run_openapi, name="public-run-openapi"),
    path("api/files/<uuid:file_id>/", execution_views.serve_file, name="run-file"),
    path("hooks/<str:token>/", execution_views.webhook_trigger, name="webhook-trigger"),
    path("", include("accounts.urls")),
    path("", include("frontend.urls")),
]
