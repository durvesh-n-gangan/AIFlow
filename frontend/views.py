"""Server-rendered shells. Pages hydrate themselves from /api/* with vanilla
JS — there is deliberately no build step and no CDN dependency."""
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, render

from pipelines.models import Workflow


def _own_workflow(request, uuid):
    return get_object_or_404(Workflow, uuid=uuid, user=request.user)


@login_required
def index(request):
    return render(request, "pipelines/list.html")


@login_required
def editor(request, uuid):
    wf = _own_workflow(request, uuid)
    return render(request, "pipelines/editor.html", {"wf": wf})


@login_required
def run_form(request, uuid):
    wf = _own_workflow(request, uuid)
    return render(request, "pipelines/run_form.html", {"wf": wf})


@login_required
def runs(request):
    return render(request, "runs/list.html")


@login_required
def run_detail(request, run_id):
    return render(request, "runs/detail.html", {"run_id": run_id})


@login_required
def credentials(request):
    return render(request, "credentials/list.html")


@login_required
def knowledge(request):
    return render(request, "kb/list.html")


@login_required
def kb_detail(request, kb_id):
    return render(request, "kb/detail.html", {"kb_id": kb_id})


@login_required
def templates_page(request):
    return render(request, "templates_library/list.html")


@login_required
def usage_page(request):
    return render(request, "usage/summary.html")


@login_required
def settings_page(request):
    return render(request, "settings.html")
