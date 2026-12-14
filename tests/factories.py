"""factory_boy factories + graph helpers.

Graphs always use the *real* port keys of the blocks (Input field key ->
Output ``value``), never the ``out``/``in`` defaults of core.dag.
"""
import factory
from django.contrib.auth import get_user_model

from connectors.models import Credential
from pipelines.models import Workflow
from pipelines.services import replace_graph


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = get_user_model()
        django_get_or_create = ("username",)
        skip_postgeneration_save = True

    username = factory.Sequence(lambda n: f"user{n}")

    @factory.post_generation
    def password(obj, create, extracted, **kwargs):
        obj.set_password(extracted or "pw-123456")
        if create:
            obj.save()


class CredentialFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Credential
        skip_postgeneration_save = True

    user = factory.SubFactory(UserFactory)
    name = factory.Sequence(lambda n: f"stub-key-{n}")
    provider = "stub"

    @factory.post_generation
    def secret(obj, create, extracted, **kwargs):
        obj.set_secret(extracted or "sk-test-1234")
        if create:
            obj.save()


class WorkflowFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Workflow

    user = factory.SubFactory(UserFactory)
    name = factory.Sequence(lambda n: f"workflow {n}")


def node(uid, type_, name="", **config):
    return {"uid": uid, "type": type_, "name": name, "x": 0, "y": 0, "config": config}


def edge(source, source_port, target, target_port, uid=None):
    return {"uid": uid or f"{source}.{source_port}-{target}.{target_port}"[:40],
            "source": source, "source_port": source_port,
            "target": target, "target_port": target_port}


def input_node(uid="in", *keys):
    keys = keys or ("value",)
    return node(uid, "input", fields=[{"key": k, "type": "text", "label": k, "required": False}
                                      for k in keys])


def output_node(uid="out", key="result"):
    return node(uid, "output", key=key)


def build_workflow(user, nodes, edges, name="test workflow"):
    wf = Workflow.objects.create(user=user, name=name)
    replace_graph(wf, nodes, edges)
    return wf


def linear_workflow(user):
    """Input(value) -> Output(result)."""
    return build_workflow(user, [input_node(), output_node()], [edge("in", "value", "out", "value")])


def run_sync(user, workflow, inputs=None, mode="manual"):
    """Start a run (eager mode executes inline) and return it refreshed."""
    from execution.services import start_run

    run = start_run(user, workflow, mode=mode, inputs=inputs or {})
    run.refresh_from_db()
    return run
