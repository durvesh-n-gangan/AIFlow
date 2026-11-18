"""Characterization of the core run path (owned by Step 1)."""
import pytest

from tests.factories import linear_workflow, run_sync


@pytest.mark.django_db
@pytest.mark.xfail(strict=True, reason="D1: engine crashes on the first wired node (fixed in Step 1)")
def test_linear_input_output_run_succeeds(user):
    wf = linear_workflow(user)
    run = run_sync(user, wf, inputs={"value": "hello"})
    assert run.status == "succeeded", run.error
    assert run.outputs == {"result": "hello"}
