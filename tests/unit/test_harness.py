"""Step 0: the harness itself is isolated and the factories are sound."""
import os

import pytest
from django.conf import settings
from django.db import connection

from pipelines.views import validate_workflow
from tests.factories import CredentialFactory, build_workflow, edge, input_node, node, output_node


@pytest.mark.django_db
def test_settings_isolated():
    assert settings.TASKS_EAGER is True
    assert settings.HUEY["immediate"] is True
    # DATABASE_URL is blanked; only AIFLOW_TEST_DATABASE_URL may choose another database
    expected = "postgresql" if os.environ.get("AIFLOW_TEST_DATABASE_URL") else "sqlite3"
    assert settings.DATABASES["default"]["ENGINE"].endswith(expected)
    # pytest-django swaps in a throwaway test database, never data/db.sqlite3
    assert "data/db.sqlite3" not in str(connection.settings_dict["NAME"])


def test_stub_provider_registered(stub_provider):
    from connectors.registry import get_provider

    assert get_provider("stub") is stub_provider


@pytest.mark.django_db
def test_factory_graph_validates(user):
    cred = CredentialFactory(user=user)
    wf = build_workflow(
        user,
        [input_node(), node("llm", "llm", credential=cred.id, model="stub-model", prompt="{{input.prompt}}"),
         output_node()],
        [edge("in", "value", "llm", "prompt"), edge("llm", "text", "out", "value")],
    )
    assert validate_workflow(wf)["errors"] == []
