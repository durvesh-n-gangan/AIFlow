"""Step 6 / S1 + S3: pipelines read only files their owner uploaded, and files
are only served to their owner or to the pipeline that made them."""
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from blocks.base import REGISTRY, load_builtin
from blocks.context import BlockError, Ctx
from execution.engine import build_services
from execution.models import Run, RunFile
from tests.factories import CredentialFactory, build_workflow, edge, input_node, node, output_node, run_sync

pytestmark = pytest.mark.django_db
load_builtin()


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    (tmp_path / "media").mkdir()
    (tmp_path / ".env").write_text("SECRET_KEY=top-secret")
    return tmp_path / "media"


def upload(client, name="a.txt", data=b"hello file", mime="text/plain"):
    resp = client.post("/api/runs/upload/", {"file": SimpleUploadedFile(name, data, mime)}, format="multipart")
    assert resp.status_code == 201, resp.content
    return resp.json()


def run_block(user, key, inputs, **config):
    ctx = Ctx(run=None, node={"uid": "n", "type": key, "config": config}, inputs=inputs, variables={},
              services=build_services(None, user))
    return REGISTRY[key].run(ctx)


# ---- what blocks can read ------------------------------------------------------------------------

PAYLOADS = ["/etc/passwd", "../.env", "../../.env", "%2e%2e/.env", "..%2f.env", "run_uploads/../../.env", "link", "",
            None, 7, {"x": 1}, "00000000-0000-0000-0000-000000000000"]


@pytest.mark.parametrize("payload", PAYLOADS)
@pytest.mark.parametrize("field", ["path", "id"])
def test_traversal_is_rejected_by_every_file_reader(user, stub_provider, media, field, payload):
    (media / "link").symlink_to(media.parent / ".env")
    cred = CredentialFactory(user=user)
    value = {field: payload, "name": "a.txt", "mime": "image/png"}
    with pytest.raises(BlockError):
        run_block(user, "file_text", {"file": value})
    with pytest.raises(BlockError):
        run_block(user, "llm", {"image": value}, credential=cred.id, model="m", prompt="describe")
    assert stub_provider.chat_calls() == []  # nothing left the server


def test_owner_can_read_an_upload_and_others_cannot(api_client, user, other_user):
    value = upload(api_client)
    assert set(value) == {"id", "name", "mime", "url"}  # no server path is ever handed out
    assert run_block(user, "file_text", {"file": value})["text"] == "hello file"
    with pytest.raises(BlockError, match="Unknown file"):
        run_block(other_user, "file_text", {"file": value})


def test_a_stored_symlink_out_of_media_is_not_followed(api_client, client, user, media):
    value = upload(api_client)
    client.force_login(user)
    stored = media / RunFile.objects.get(id=value["id"]).file.name
    stored.unlink()
    stored.symlink_to(media.parent / ".env")
    with pytest.raises(BlockError):
        run_block(user, "file_text", {"file": value})
    assert client.get(value["url"]).status_code == 404


def test_generated_image_feeds_the_next_block(user, stub_provider):
    cred = CredentialFactory(user=user)
    wf = build_workflow(user, [
        node("gen", "image_generate", credential=cred.id, prompt="cat"),
        node("see", "llm", credential=cred.id, model="m", prompt="describe"), output_node(),
    ], [edge("gen", "image", "see", "image"), edge("see", "text", "out", "value")])
    assert run_sync(user, wf).status == "succeeded"
    part = [p for p in stub_provider.chat_calls()[0]["messages"][-1]["content"] if p["type"] == "image"][0]
    assert part["media_type"] == "image/png" and part["data"] == "aGVsbG8="


# ---- who can download ------------------------------------------------------------------------------

def test_download_needs_the_owner(api_client, client, user, other_user):
    value = upload(api_client)
    assert client.get(value["url"]).status_code == 403
    client.force_login(user)
    resp = client.get(value["url"])
    assert resp.status_code == 200 and b"".join(resp.streaming_content) == b"hello file"
    client.force_login(other_user)
    assert client.get(value["url"]).status_code == 404
    assert client.get("/media/" + RunFile.objects.get().file.name).status_code == 404  # no direct route


def test_uploaded_html_is_never_rendered_on_our_origin(api_client, client, user):
    client.force_login(user)
    page = client.get(upload(api_client, "x.html", b"<script>alert(1)</script>", "text/html")["url"])
    assert page["Content-Disposition"].startswith("attachment")
    assert page["X-Content-Type-Options"] == "nosniff" and "sandbox" in page["Content-Security-Policy"]
    svg = client.get(upload(api_client, "x.svg", b"<svg/>", "image/svg+xml")["url"])
    assert svg["Content-Disposition"].startswith("attachment")
    image = client.get(upload(api_client, "x.png", b"png", "image/png")["url"])
    assert image["Content-Disposition"].startswith("inline") and image["Content-Type"] == "image/png"


def test_api_callers_can_fetch_what_their_pipeline_made(client, api_client, user):
    cred = CredentialFactory(user=user)
    wf = build_workflow(user, [node("gen", "image_generate", credential=cred.id, prompt="cat"), output_node()],
                        [edge("gen", "image", "out", "value")])
    other = build_workflow(user, [input_node(), output_node()], [edge("in", "value", "out", "value")], name="other")
    keys = [api_client.post(f"/api/workflows/{w.id}/apikeys/", {}, format="json").json()["key"] for w in (wf, other)]
    resp = client.post(f"/api/run/{wf.uuid}/?sync=1", "{}", content_type="application/json", HTTP_X_API_KEY=keys[0])
    url = resp.json()["outputs"]["result"]["url"]
    assert client.get(url, HTTP_X_API_KEY=keys[0]).status_code == 200
    assert client.get(url, HTTP_X_API_KEY=keys[1]).status_code == 404  # another pipeline's key
    assert client.get(url, HTTP_X_API_KEY="pk_wrong").status_code == 404
    private = upload(api_client)["url"]
    assert client.get(private, HTTP_X_API_KEY=keys[0]).status_code == 404  # uploads stay with the owner


def test_files_made_by_a_sub_workflow_belong_to_the_caller_run(user):
    from execution.files import save_run_file

    parent = Run.objects.create(user=user)
    child = Run.objects.create(user=user, parent_run=parent, mode="sub")
    value = save_run_file(user, "x.png", "image/png", b"x", run=child)
    assert RunFile.objects.get(id=value["id"]).run == parent


def test_nginx_can_send_the_file(api_client, client, user, settings):
    value = upload(api_client)
    client.force_login(user)
    settings.AIFLOW = {**settings.AIFLOW, "X_ACCEL_PREFIX": "/protected-media/"}
    resp = client.get(value["url"])
    assert resp["X-Accel-Redirect"] == "/protected-media/" + RunFile.objects.get().file.name
    assert resp.content == b"" and resp["Content-Type"] == "text/plain"


def test_kb_uploads_get_unguessable_names(api_client):
    from knowledge_base.models import Document

    kb = api_client.post("/api/kb/", {"name": "kb"}, format="json").json()
    api_client.post(f"/api/kb/{kb['id']}/documents/", {"file": SimpleUploadedFile("salaries.txt", b"text here")},
                    format="multipart")
    doc = Document.objects.get()
    assert doc.status == "ready" and doc.title == "salaries.txt" and "salaries" not in doc.file.name
