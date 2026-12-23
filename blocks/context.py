"""Execution context handed to every block's run().

Blocks never touch Django models or providers directly — they call the
closures the engine injects via `Services`. That keeps blocks unit-testable
and the task layer swappable.
"""
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from django.conf import settings as django_settings

from config import outbound
from core import templating
from core.redact import redact


class BlockError(Exception):
    """User-facing block failure (config problem, provider error...)."""


class PauseExecution(Exception):
    """Raised by a block (or the budget guard) to suspend the run.

    kind: "approval" | "budget"
    payload: shown to the user on the run page so they can decide.
    """

    def __init__(self, kind: str, payload: Optional[dict] = None):
        super().__init__(kind)
        self.kind = kind
        self.payload = payload or {}


@dataclass
class Services:
    llm_call: Callable          # (credential_id, model, messages, params) -> {text, usage, provider, model}
    embed: Callable             # (credential_id, model, texts) -> {vectors, usage, provider, model}
    generate_image: Callable    # (credential_id, model, prompt, params) -> {b64 | url, usage?, provider, model}
    kb_search: Callable         # (kb_id, query, top_k, min_score, node_uid="") -> [{text, score, document, index}]
    get_credential: Callable    # (credential_id) -> (provider_instance, secret, config) — HTTP block auth only
    record_usage: Callable      # (provider, model, usage, node_uid, credential_id) -> cost or None
    check_budget: Callable      # (run) -> None | raises PauseExecution("budget")
    run_subworkflow: Callable   # (workflow_id, inputs, depth) -> {outputs}
    send_email: Callable        # (to, subject, body) -> None
    memory: Callable = None     # (action, key, value, max_items) -> list
    redact: Callable = str      # (text) -> text without the secrets this run has used
    open_file: Callable = None  # (file_id) -> (path, name, mime); only files of the run's user
    save_file: Callable = None  # (name, mime, bytes) -> file value
    user_settings: Dict[str, Any] = field(default_factory=dict)


class Ctx:
    def __init__(self, *, run, node, inputs, variables, services: Services,
                 depth: int = 0, approval: Optional[dict] = None, settings: Optional[dict] = None):
        self.run = run
        self.node = node
        self.node_uid = node["uid"]
        self.node_name = node.get("name") or node["type"]
        self.config = node.get("config") or {}
        self.inputs = inputs or {}
        self.variables = variables or {}
        self.services = services
        self.depth = depth
        self.approval = approval  # set when resuming an approval block
        self.settings = settings or {}
        self.trigger = (getattr(run, "inputs", None) or {}) if run is not None else {}
        # accumulated by ctx.llm/embed; the engine persists these on the step
        self.tokens = {"prompt": 0, "completion": 0}
        self.cost = 0.0
        self.logs: List[str] = []

    # ---- templating ---------------------------------------------------------
    def render(self, template):
        return templating.render(template, inputs=self.inputs, trigger=self.trigger, variables=self.variables)

    def render_deep(self, value):
        return templating.render_deep(value, inputs=self.inputs, trigger=self.trigger, variables=self.variables)

    # ---- config helpers ------------------------------------------------------
    def conf(self, key, default=None, render=True):
        value = self.config.get(key, default)
        if render and isinstance(value, str):
            value = self.render(value)
        return value

    def require(self, key, message=None):
        value = self.config.get(key)
        if value in (None, ""):
            raise BlockError(message or f"“{self.node_name}”: missing required setting “{key}”.")
        return value

    # ---- AI calls (budget-guarded + usage-tracked) ----------------------------
    def llm(self, credential_id, model, messages, params=None):
        credential_id = credential_id or self.services.user_settings.get("default_chat_credential")
        model = model or self.services.user_settings.get("default_chat_model")
        if not credential_id:
            raise BlockError(f"“{self.node_name}”: no credential selected (and no default set in Settings).")
        if not model:
            raise BlockError(f"“{self.node_name}”: no model selected.")
        self.services.check_budget(self.run)
        result = self.services.llm_call(credential_id, model, messages, params or {})
        self._track(result)
        return result

    def embed_texts(self, credential_id, model, texts):
        credential_id = credential_id or self.services.user_settings.get("default_embed_credential")
        model = model or self.services.user_settings.get("default_embed_model")
        if not credential_id:
            raise BlockError(f"“{self.node_name}”: no embedding credential selected.")
        self.services.check_budget(self.run)
        result = self.services.embed(credential_id, model, texts)
        self._track(result)
        return result

    def image(self, credential_id, model, prompt, params=None):
        if not credential_id:
            raise BlockError(f"“{self.node_name}”: no credential selected.")
        self.services.check_budget(self.run)
        result = self.services.generate_image(credential_id, model, prompt, params or {})
        self._track(result)
        return result

    def _track(self, result):
        usage = result.get("usage") or {}
        self.tokens["prompt"] += int(usage.get("prompt_tokens") or 0)
        self.tokens["completion"] += int(usage.get("completion_tokens") or 0)
        cost = self.services.record_usage(
            provider=result.get("provider", ""),
            model=result.get("model", ""),
            usage=usage,
            node_uid=self.node_uid,
            credential_id=result.get("credential_id"),
        )
        if cost:
            self.cost += cost

    # ---- outbound HTTP --------------------------------------------------------
    def http(self, method, url, *, credential_id=None, headers=None, params=None, label="Request", **kwargs):
        """The way blocks reach the web: private networks are off limits, and a
        credential only goes to the hosts it allows, whoever supplied the URL."""
        if not url.lower().startswith(("http://", "https://")):
            raise BlockError(f"{label} failed: the URL must start with http:// or https://")
        headers, params, secret, hosts = dict(headers or {}), dict(params or {}), None, None
        if credential_id:
            provider, secret, config = self.services.get_credential(credential_id)
            hosts = provider.auth_hosts(config)
            if hasattr(provider, "apply_auth"):
                provider.apply_auth(secret, config, headers, params)
            elif secret:
                headers.setdefault("Authorization", f"Bearer {secret}")
        try:
            return outbound.request(method, url, headers=headers, params=params, allowed_hosts=hosts,
                                    timeout=django_settings.AIFLOW["HTTP_BLOCK_TIMEOUT"], **kwargs)
        except outbound.RequestException as exc:  # its text can hold the full URL, query secret included
            raise BlockError(redact(f"{label} failed: {exc}", [secret]))

    # ---- files ----------------------------------------------------------------
    def open_file(self, value):
        """Resolve a file value to ``(path, name, mime)``. Only its id counts: the
        rest of the dict may come from a webhook caller."""
        file_id = value.get("id") if isinstance(value, dict) else None
        if not file_id:
            raise BlockError(f"“{self.node_name}” needs an uploaded file (the object the upload returns).")
        return self.services.open_file(file_id)

    # ---- misc -----------------------------------------------------------------
    def log(self, message):
        self.logs.append(str(message)[:2000])

    def first_input(self, *keys, default=None):
        for k in keys:
            if k in self.inputs and self.inputs[k] is not None:
                return self.inputs[k]
        return default
