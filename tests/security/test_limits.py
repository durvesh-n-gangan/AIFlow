"""Step 6 / S6: rate limits on every surface that costs money or guards a
password, and a cap on runs going on at once."""
import pytest

from execution.models import Run
from execution.services import RunLimitReached, start_run
from pipelines.models import WebhookTrigger
from tests.factories import linear_workflow

pytestmark = pytest.mark.django_db


@pytest.fixture
def limits(settings):
    def apply(runs=None, **rates):
        settings.AIFLOW = {**settings.AIFLOW,
                           "THROTTLE_RATES": {**settings.AIFLOW["THROTTLE_RATES"], **rates},
                           "MAX_CONCURRENT_RUNS": runs or settings.AIFLOW["MAX_CONCURRENT_RUNS"]}
    return apply


@pytest.fixture
def deployed(user, api_client):
    wf = linear_workflow(user)
    key = api_client.post(f"/api/workflows/{wf.id}/apikeys/", {}, format="json").json()["key"]
    hook = WebhookTrigger.objects.create(workflow=wf, token="hook-token-123456")
    return wf, key, f"/hooks/{hook.token}/"


def assert_throttled(resp):
    assert resp.status_code == 429
    assert int(resp["Retry-After"]) > 0
    assert list(resp.json()) == ["detail"]


def post(client, url, **headers):
    return client.post(url, "{}", content_type="application/json", **headers)


def test_public_api_is_limited_per_key(client, deployed, limits, api_client):
    limits(public_run="2/min")
    wf, key, _ = deployed
    url = f"/api/run/{wf.uuid}/"
    assert post(client, url, HTTP_X_API_KEY=key).status_code == 202
    assert client.get(url + "openapi.json", HTTP_X_API_KEY=key).status_code == 200  # shares the same budget
    assert_throttled(post(client, url, HTTP_X_API_KEY=key))
    assert_throttled(client.get(url + "openapi.json", HTTP_X_API_KEY=key))
    assert Run.objects.count() == 1
    other = api_client.post(f"/api/workflows/{wf.id}/apikeys/", {}, format="json").json()["key"]
    assert post(client, url, HTTP_X_API_KEY=other).status_code == 202


def test_webhooks_are_limited_per_hook(client, deployed, limits):
    limits(webhook="1/min")
    _, _, hook = deployed
    assert post(client, hook).status_code == 202
    assert_throttled(post(client, hook))
    assert Run.objects.count() == 1


def test_session_api_is_limited_per_user(api_client, other_client, limits):
    limits(api="2/min")
    assert [api_client.get("/api/runs/").status_code for _ in range(2)] == [200, 200]
    assert_throttled(api_client.get("/api/runs/"))
    assert other_client.get("/api/runs/").status_code == 200


def test_default_session_limit_leaves_room_for_polling(settings):
    count, period = settings.AIFLOW["THROTTLE_RATES"]["api"].split("/")
    assert period == "min" and int(count) >= 300  # the editor polls once a second per open tab


@pytest.mark.parametrize("url", ["/login/", "/admin/login/"])
def test_password_guessing_is_slowed(client, user, limits, url):
    limits(login="2/min")
    guess = {"username": "alice", "password": "wrong"}
    assert [client.post(url, guess).status_code for _ in range(2)] == [200, 200]
    resp = client.post(url, {**guess, "username": " ALICE "})
    assert resp.status_code == 429 and int(resp["Retry-After"]) > 0
    assert client.get(url).status_code == 200  # the page itself still loads
    assert client.post(url, {"username": "bob", "password": "wrong"}).status_code == 200


def test_login_limit_uses_the_address_the_proxy_saw(client, user, limits, settings):
    limits(login="1/min")
    guess = {"username": "alice", "password": "wrong"}

    def attempt(forwarded):
        return client.post("/login/", guess, HTTP_X_FORWARDED_FOR=forwarded).status_code

    # no proxy configured: the header is the client's own claim, so it must not reset the limit
    assert [attempt("1.1.1.1"), attempt("2.2.2.2")] == [200, 429]
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "NUM_PROXIES": 1}
    # one proxy: only the last hop is genuine, whatever the client put before it
    assert [attempt("6.6.6.6, 3.3.3.3"), attempt("7.7.7.7, 3.3.3.3"), attempt("8.8.8.8")] == [200, 429, 200]


def test_a_rate_can_be_switched_off(client, deployed, limits):
    limits(webhook="")
    assert {post(client, deployed[2]).status_code for _ in range(70)} == {202}


# ---- concurrent runs -------------------------------------------------------------------------------

def test_external_callers_hit_the_run_cap(client, deployed, limits, user):
    limits(runs=2)
    wf, key, hook = deployed
    for status in ("queued", "running", "waiting", "succeeded"):
        Run.objects.create(user=user, workflow=wf, status=status)
    assert_throttled(post(client, f"/api/run/{wf.uuid}/", HTTP_X_API_KEY=key))
    assert_throttled(post(client, hook))
    assert Run.objects.count() == 4
    Run.objects.filter(status="queued").update(status="succeeded")  # a slot frees up
    assert post(client, hook).status_code == 202


def test_cap_is_per_pipeline_and_does_not_stop_the_owner(deployed, limits, user):
    limits(runs=1)
    wf, _, _ = deployed
    Run.objects.create(user=user, workflow=wf, status="running")
    with pytest.raises(RunLimitReached):
        start_run(user, wf, mode="webhook")
    assert start_run(user, wf, mode="manual").pk
    assert start_run(user, wf, mode="schedule").pk
    assert start_run(user, linear_workflow(user), mode="webhook").pk
