"""OpenAPI for the deployment surfaces (``/api/run/<uuid>/`` and ``/hooks/<token>/``).

These are plain Django views with their own auth, so drf-spectacular can't see
them. ``pipeline_openapi`` describes one concrete pipeline from its Input and
Output blocks; ``add_public_endpoints`` adds the generic form to ``/api/schema/``.
"""
from __future__ import annotations

from blocks.builtin.io import InputBlock, OutputBlock, _coerce

from .models import Run

API_KEY_SCHEME = {
    "type": "apiKey", "in": "header", "name": "X-API-Key",
    "description": "Per-pipeline key, created in the editor under Deploy → API.",
}

# Input-block field type → JSON Schema. An empty schema accepts any JSON value.
FIELD_SCHEMAS = {
    "text": {"type": "string"},
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "list": {"type": "array", "items": {}},
    "json": {},
    "file": {
        "type": "object",
        "description": "The object returned by POST /api/runs/upload/, which needs a signed-in session.",
        "properties": {k: {"type": "string"} for k in ("id", "name", "mime", "url")},
        "required": ["id"],
    },
}
_PYTHON_TYPES = {"text": str, "number": (int, float), "boolean": bool, "list": list}


def _ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def _json(schema, description):
    return {"description": description, "content": {"application/json": {"schema": schema}}}


# ---- one pipeline's contract -------------------------------------------------------------------

def input_contract(graph) -> dict:
    """The raw contract served by ``GET /api/run/<uuid>/``."""
    fields, outputs = [], []
    for node in graph.get("nodes", []):
        if node.get("type") == "input":
            fields.extend(InputBlock.runtime_fields(node.get("config") or {}))
        elif node.get("type") == "output":
            outputs.append(OutputBlock.output_key(node))
    return {"inputs": fields, "outputs": outputs}


def _field_schema(field) -> dict:
    ftype = field.get("type") or "text"
    schema = dict(FIELD_SCHEMAS.get(ftype, {}))
    if field.get("label"):
        schema["title"] = str(field["label"])
    if field.get("required") and ftype == "text":
        schema["minLength"] = 1  # the Input block rejects an empty required value
    raw = field.get("default")
    if raw not in (None, "") and ftype != "file":
        value = _coerce(raw, ftype)
        expected = _PYTHON_TYPES.get(ftype, object)
        is_bool_as_number = ftype == "number" and isinstance(value, bool)
        unparsed_json = ftype == "json" and isinstance(raw, str) and value == raw
        if isinstance(value, expected) and not is_bool_as_number and not unparsed_json:
            schema["default"] = value
    return schema


def inputs_schema(fields) -> dict:
    properties, required = {}, []
    for field in fields:
        key = field["key"]
        properties.setdefault(key, _field_schema(field))
        # a default satisfies a required field at run time, so callers may omit it
        if field.get("required") and field.get("default") in (None, "") and key not in required:
            required.append(key)
    schema = {
        "type": "object",
        "description": "Extra keys are accepted and reach the blocks as {{trigger.<key>}}.",
        "properties": properties,
        "additionalProperties": True,
    }
    if required:
        schema["required"] = required
    return schema


# ---- shared operations -------------------------------------------------------------------------

def _schemas(inputs, outputs) -> dict:
    status = {"type": "string", "enum": [value for value, _ in Run.STATUS]}
    run_ids = {"run_id": {"type": "integer"}, "uuid": {"type": "string", "format": "uuid"}, "status": status}
    return {
        "Inputs": inputs,
        "Outputs": outputs,
        "RunAccepted": {"type": "object", "properties": run_ids, "required": list(run_ids)},
        "RunResult": {
            "type": "object",
            "properties": {
                **run_ids,
                "outputs": _ref("Outputs"),
                "error": {"type": "string", "description": "Empty unless the run failed."},
                "usage": {
                    "type": "object",
                    "properties": {"prompt_tokens": {"type": "integer"}, "completion_tokens": {"type": "integer"},
                                   "cost": {"type": "number", "description": "Estimated USD."}},
                    "required": ["prompt_tokens", "completion_tokens", "cost"],
                },
            },
            "required": [*run_ids, "outputs", "error", "usage"],
        },
    }


_LIMITED = {
    **_json(_ref("Error"), "Too many requests, or the pipeline has its maximum number of active runs."),
    "headers": {"Retry-After": {"description": "Seconds to wait.", "schema": {"type": "integer"}}},
}
_AUTH_ERRORS = {
    "401": _json(_ref("Error"), "Missing X-API-Key header."),
    "403": _json(_ref("Error"), "The key is not valid for this pipeline."),
    "404": _json(_ref("Error"), "Unknown pipeline."),
    "429": _LIMITED,
}


def _run_operation(body_required) -> dict:
    return {
        "operationId": "run_pipeline",
        "summary": "Run the pipeline",
        "description": "Starts a run with the JSON body as inputs. Without `sync` the reply comes back "
                       "as soon as the run is queued.",
        "security": [{"PipelineApiKey": []}],
        "parameters": [{
            "name": "sync", "in": "query", "schema": {"type": "string", "enum": ["1", "true", "yes"]},
            "description": "Wait for the run to finish and return its outputs.",
        }],
        "requestBody": {"required": body_required, "content": {"application/json": {"schema": _ref("Inputs")}}},
        "responses": {
            "200": _json(_ref("RunResult"), "sync: the run succeeded."),
            "202": _json(_ref("RunAccepted"), "Run accepted."),
            "207": _json(_ref("RunResult"), "sync: the run failed, was cancelled, is waiting for an approval, "
                                            "or is still going after the server's time limit. Check `status`."),
            "400": _json(_ref("Error"), "The body is not a JSON object, or the pipeline has errors."),
            **_AUTH_ERRORS,
        },
    }


def pipeline_openapi(workflow, base_url) -> dict:
    """A standalone OpenAPI 3.1 document for calling this one pipeline."""
    contract = input_contract(workflow.graph())
    inputs = inputs_schema(contract["inputs"])
    outputs = {
        "type": "object",
        "description": "A key is missing when its branch did not run.",
        "properties": {key: {} for key in contract["outputs"]},
    }
    version = workflow.versions.first()
    info = {"title": workflow.name, "version": str(version.number if version else 0)}
    if workflow.description:
        info["description"] = workflow.description
    return {
        "openapi": "3.1.0",
        "info": info,
        "servers": [{"url": base_url}],
        "paths": {f"/api/run/{workflow.uuid}/": {"post": _run_operation("required" in inputs)}},
        "components": {
            "securitySchemes": {"PipelineApiKey": API_KEY_SCHEME},
            "schemas": {
                **_schemas(inputs, outputs),
                "Error": {
                    "type": "object",
                    "properties": {
                        "detail": {"type": "string"},
                        "validation": {"type": "object", "description": "Pipeline problems, per block."},
                    },
                    "required": ["detail"],
                },
            },
        },
    }


def add_public_endpoints(result, generator, request, public):
    """Schema hook: document the two deployment surfaces in /api/schema/."""
    any_object = {"type": "object", "additionalProperties": {}}
    result["components"]["schemas"].update(_schemas(any_object, any_object))
    result["components"].setdefault("securitySchemes", {})["PipelineApiKey"] = API_KEY_SCHEME

    # parameters sit on each operation: drf-spectacular's final pass reads every
    # value under a path as an operation
    uuid_param = {"name": "workflow_uuid", "in": "path", "required": True,
                  "schema": {"type": "string", "format": "uuid"}}
    token_param = {"name": "token", "in": "path", "required": True, "schema": {"type": "string"}}
    key_auth, tags = [{"PipelineApiKey": []}], ["deployed pipelines"]
    contract = {
        "type": "object",
        "properties": {
            "pipeline": {"type": "string"}, "uuid": {"type": "string", "format": "uuid"},
            "inputs": {"type": "array", "items": any_object}, "outputs": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["pipeline", "uuid", "inputs", "outputs"],
    }
    run = _run_operation(False)
    result["paths"].update({
        "/api/run/{workflow_uuid}/": {
            "get": {"operationId": "pipeline_contract", "summary": "List the pipeline's inputs and outputs",
                    "tags": tags, "security": key_auth, "parameters": [uuid_param],
                    "responses": {"200": _json(contract, "The contract."), **_AUTH_ERRORS}},
            "post": {**run, "tags": tags, "parameters": [uuid_param, *run["parameters"]]},
        },
        "/api/run/{workflow_uuid}/openapi.json": {
            "get": {"operationId": "pipeline_openapi", "summary": "OpenAPI document for this one pipeline",
                    "tags": tags, "security": key_auth, "parameters": [uuid_param],
                    "responses": {"200": _json(any_object, "An OpenAPI 3.1 document."), **_AUTH_ERRORS}},
        },
        "/api/files/{file_id}/": {
            "get": {"operationId": "download_file", "summary": "Download a file a run used or produced",
                    "description": "Needs the owner's session, or the API key of the pipeline that produced it.",
                    "tags": ["runs"], "security": [{"cookieAuth": []}, {"PipelineApiKey": []}],
                    "parameters": [{"name": "file_id", "in": "path", "required": True,
                                    "schema": {"type": "string", "format": "uuid"}}],
                    "responses": {"200": {"description": "The file.", "content": {"*/*": {"schema": {}}}},
                                  "403": _json(_ref("Error"), "No session and no API key."),
                                  "404": _json(_ref("Error"), "No such file for this caller.")}},
        },
        "/hooks/{token}/": {
            "post": {
                "operationId": "trigger_webhook", "summary": "Trigger a pipeline from a webhook",
                "description": "The body becomes the trigger payload. A JSON value that is not an object "
                               "arrives as `{\"value\": ...}`.",
                "tags": tags, "security": [], "parameters": [token_param],
                "requestBody": {"content": {"application/json": {"schema": {}},
                                            "application/x-www-form-urlencoded": {"schema": any_object}}},
                "responses": {"202": _json(_ref("RunAccepted"), "Run accepted."),
                              "400": _json(_ref("Error"), "Invalid JSON, or the pipeline has errors."),
                              "404": _json(_ref("Error"), "Unknown or disabled webhook."), "429": _LIMITED},
            },
        },
    })
    return result
