"""What a user does, in a real browser against a real server and worker.

Run with ``pytest -m e2e`` (see docs/DEVELOPMENT.md).
"""
import json
import re
import urllib.request

import pytest
from playwright.sync_api import expect

from tests.factories import edge, input_node, node, output_node

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(120)]

RUN_TIMEOUT = 15_000  # ms; the worker may be idle when a run is queued


def block(page, name):
    return page.locator(".node").filter(has=page.locator(".nm", has_text=re.compile(f"^{name}$")))


def place(page, label, x, y):
    """Drag a block from the palette onto the canvas."""
    item = page.locator(".pal-item").filter(has=page.get_by_text(label, exact=True))
    item.drag_to(page.locator("#canvas"), target_position={"x": x, "y": y})
    expect(block(page, label)).to_be_visible()


def wire(page, source, out_port, target, in_port):
    """Drag from an output dot to an input dot, the way the mouse does it."""
    block(page, source).locator(f'.dot[data-dir="out"][data-port="{out_port}"]').hover()
    page.mouse.down()
    block(page, target).locator(f'.dot[data-dir="in"][data-port="{in_port}"]').hover()
    page.mouse.up()


def expect_status(page, status):
    expect(page.locator("#h-actions .pill")).to_have_text(status, timeout=RUN_TIMEOUT)


def llm(credential, **config):
    return node("llm", "llm", "LLM", credential=credential["id"], model="gpt-4.1", **config)


def start(page, pipeline):
    """Run a pipeline without inputs from its run page."""
    page.goto(f"/pipelines/{pipeline['uuid']}/run/")
    page.get_by_role("button", name="Run pipeline").click()
    page.wait_for_url(re.compile(r"/runs/\d+/"))


def test_sign_in_build_a_pipeline_and_run_it(page, account, provider):
    page.get_by_role("button", name="log out").click()
    page.get_by_label("Username").fill(account.name)
    page.get_by_label("Password").fill(account.password)
    page.get_by_role("button", name="Sign in").click()

    # a credential for the model provider
    page.get_by_role("link", name="Credentials").click()
    page.get_by_role("button", name="+ Add credential").click()
    page.get_by_label("Provider").select_option("openai_compatible")
    page.get_by_label("Name").fill("my provider")
    page.get_by_label("API key").fill("sk-typed-in-the-form")
    page.get_by_label("Base URL").fill(provider.base_url)
    page.locator(".modal").get_by_role("button", name="Add credential").click()
    expect(page.locator(".card h3", has_text="my provider")).to_be_visible()

    # Input -> LLM -> Output on the canvas
    page.get_by_role("link", name="Pipelines").click()
    page.get_by_role("button", name="+ New pipeline").click()
    page.get_by_label("Pipeline name").fill("First pipeline")
    page.get_by_role("button", name="Create pipeline").click()
    expect(page.locator(".savestate")).to_have_text("Saved")
    place(page, "Input", 120, 200)
    place(page, "LLM", 380, 200)
    page.get_by_label("Credential").select_option(label="my provider · OpenAI-compatible")
    page.get_by_label("Model").fill("gpt-4.1")
    page.get_by_label("Model").press("Tab")
    place(page, "Output", 640, 200)
    wire(page, "Input", "value", "LLM", "prompt")
    wire(page, "LLM", "text", "Output", "value")
    expect(page.locator("path.wire")).to_have_count(2)
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.locator(".savestate")).to_have_text("Saved")
    page.reload()
    expect(page.locator("path.wire")).to_have_count(2)

    # run it and read the answer
    page.get_by_role("button", name="Run ▸").click()
    page.locator(".modal").get_by_label("Value").fill("hello there")
    page.get_by_role("button", name="Run pipeline").click()
    expect(page.locator(".modal .pill")).to_have_text("succeeded", timeout=RUN_TIMEOUT)
    page.get_by_role("link", name="Open run").click()
    expect(page.locator("#io")).to_contain_text("echo: hello there")
    assert provider.calls[-1]["auth"] == "Bearer sk-typed-in-the-form"


def test_a_reviewer_edits_and_approves(page, pipeline, credential):
    wf = pipeline("Needs review", [
        llm(credential, prompt="draft"), node("ok", "approval", "Review", message="Check the tone."),
        output_node()], [edge("llm", "text", "ok", "value"), edge("ok", "approved", "out", "value")])
    start(page, wf)
    expect_status(page, "waiting")

    card = page.locator(".approvalcard")
    expect(card).to_contain_text("Check the tone.")
    expect(card.locator("textarea")).to_have_value("echo: draft")
    card.locator("textarea").fill("a friendlier draft")
    # reviewers take their time: the page refreshes the run every 1.5 s meanwhile
    with page.expect_response(re.compile(r"/api/runs/\d+/$")):
        pass
    with page.expect_response(re.compile(r"/api/runs/\d+/$")):
        pass
    expect(card.locator("textarea")).to_have_value("a friendlier draft")
    card.get_by_role("button", name="Approve").click()

    expect_status(page, "succeeded")
    expect(page.locator("#io")).to_contain_text("a friendlier draft")


def test_a_spent_budget_pauses_the_run(page, pipeline, credential):
    wf = pipeline("Costs money", [llm(credential, prompt="spend"), output_node()],
                  [edge("llm", "text", "out", "value")])
    page.goto("/usage/")
    page.get_by_placeholder("USD / month").fill("0.25")
    page.get_by_role("button", name="Set cap").click()
    expect(page.locator("#budgets")).to_contain_text("$0.00 / $0.25")

    start(page, wf)  # $0.28: allowed, because nothing was spent before it
    expect_status(page, "succeeded")
    start(page, wf)
    expect_status(page, "waiting")
    card = page.locator(".approvalcard")
    expect(card).to_contain_text("Budget gate")
    expect(card).to_contain_text("Spent $0.28 of $0.25")
    card.get_by_role("button", name="Approve & continue").click()
    expect_status(page, "succeeded")


def test_a_template_says_which_credential_is_missing(page, account):
    page.locator(".nav-link", has_text="Templates").click()
    card = page.locator(".card").filter(has_text="Summarize a document")
    card.get_by_role("button", name="Use template").click()
    page.wait_for_url(re.compile("/edit/"))
    expect(block(page, "Summarize")).to_be_visible()
    page.get_by_role("button", name="Validate").click()
    expect(page.locator(".modal")).to_contain_text("Summarize: select a credential")


def test_a_webhook_call_appears_in_the_runs_list(page, pipeline):
    wf = pipeline("Hooked", [input_node(), output_node()], [edge("in", "value", "out", "value")])
    page.goto(f"/pipelines/{wf['uuid']}/edit/")
    page.get_by_role("button", name="Deploy").click()
    page.get_by_role("button", name="Webhook").click()
    page.get_by_role("button", name="Create webhook").click()
    shown = page.locator(".codebox pre").inner_text()
    url = re.search(r"http://\S+/hooks/\S+", shown)[0]

    page.goto("/runs/")
    expect(page.locator("#tbl")).to_contain_text("No runs yet")
    request = urllib.request.Request(url, json.dumps({"value": "from outside"}).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as reply:  # another machine: no session
        assert reply.status == 202

    row = page.locator("#tbl tbody tr")  # the open page picks it up by itself
    expect(row).to_contain_text("Hooked", timeout=RUN_TIMEOUT)
    expect(row).to_contain_text("webhook")
    expect(row.locator(".pill")).to_have_text("succeeded", timeout=RUN_TIMEOUT)
    row.click()
    expect(page.locator("#io")).to_contain_text("from outside")


def test_a_file_goes_through_a_pipeline_and_back(page, pipeline):
    field = {"key": "doc", "type": "file", "label": "Document", "required": True}
    wf = pipeline("Reads files", [node("in", "input", "Input", fields=[field]), node("t", "file_text"), output_node()],
                  [edge("in", "doc", "t", "file"), edge("t", "text", "out", "value")])
    page.goto(f"/pipelines/{wf['uuid']}/run/")
    page.get_by_label("Document").set_input_files(
        {"name": "note.txt", "mimeType": "text/plain", "buffer": b"words from a file"})
    page.get_by_role("button", name="Run pipeline").click()
    page.wait_for_url(re.compile(r"/runs/\d+/"))
    expect_status(page, "succeeded")
    expect(page.locator("#io")).to_contain_text("words from a file")


def test_every_editor_dialog_opens(page, pipeline):
    """Mostly for the script checks in ``no_script_errors``."""
    wf = pipeline("Dialogs", [input_node(), output_node()], [edge("in", "value", "out", "value")])
    page.goto(f"/pipelines/{wf['uuid']}/edit/")
    modal = page.locator(".modal")
    page.get_by_role("button", name="Validate").click()
    expect(modal).to_contain_text("No problems found")
    modal.get_by_role("button", name="✕").click()
    page.get_by_role("button", name="Versions").click()
    expect(modal).to_contain_text("captured on every graph save")
    modal.get_by_role("button", name="✕").click()
    page.get_by_role("button", name="Variables").click()
    modal.get_by_role("button", name="+ Pipeline variable").click()
    expect(modal.get_by_placeholder("key")).to_be_visible()
    modal.get_by_role("button", name="✕").last.click()
    expect(modal.get_by_placeholder("key")).to_have_count(0)


@pytest.mark.parametrize("path, button", [
    ("/credentials/", "+ Add credential"), ("/knowledge/", "+ New knowledge base"), ("editor", "Validate")])
def test_buttons_wait_for_the_data_they_need(page, pipeline, path, button):
    """On a slow connection a click must not open a dialog with empty lists, or do nothing."""
    if path == "editor":
        path = f"/pipelines/{pipeline('Slow', [input_node()], [])['uuid']}/edit/"
    held = []
    page.route("**/api/**", lambda route: held.append(route))
    page.goto(path)
    target = page.get_by_role("button", name=button)
    expect(target).to_be_disabled()
    for route in held:
        route.continue_()
    page.unroute("**/api/**")
    target.click()
    expect(page.locator(".modal")).to_be_visible()
    if path == "/credentials/":
        page.get_by_label("Provider").select_option("openai_compatible", timeout=5_000)
