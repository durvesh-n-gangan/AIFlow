"""Pieces shared by every REST app: the error envelope, query-parameter checks
and the schema hook that documents both (see SPECTACULAR_SETTINGS)."""
from rest_framework import serializers


class ProblemSerializer(serializers.Serializer):
    code = serializers.CharField()
    message = serializers.CharField()
    node = serializers.CharField(required=False, help_text="uid of the block concerned")


class ValidationReportSerializer(serializers.Serializer):
    errors = ProblemSerializer(many=True)
    warnings = ProblemSerializer(many=True)


class ErrorSerializer(serializers.Serializer):
    detail = serializers.CharField()
    validation = ValidationReportSerializer(required=False)


def int_query_param(request, name):
    """``?name=`` as an int, None when absent/blank, 400 when not a number."""
    raw = request.query_params.get(name)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise serializers.ValidationError({name: ["A whole number is required."]})


_REASONS = {"201": "Created.", "204": "Deleted.", "400": "The request is not valid.", "404": "Not found."}


def _relax_unions(node):
    """drf-spectacular writes blank/nullable fields as ``oneOf`` with branches
    that overlap (``""`` matches both), which strict validators reject."""
    if isinstance(node, dict):
        if "oneOf" in node:
            node["anyOf"] = node.pop("oneOf")
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            _relax_unions(child)


def document_errors(result, generator, request, public):
    """Schema hook: add the error responses DRF produces for every session
    endpoint, so views only declare the ones they raise themselves."""
    _relax_unions(result)
    result["components"]["schemas"]["FieldErrors"] = {
        "type": "object",
        "description": "Validation messages keyed by field name.",
        "additionalProperties": {},
    }
    error = {"$ref": "#/components/schemas/Error"}
    invalid = {"anyOf": [error, {"$ref": "#/components/schemas/FieldErrors"}]}

    def add(responses, code, description, schema):
        responses.setdefault(code, {"description": description,
                                    "content": {"application/json": {"schema": schema}}})

    for path, operations in result["paths"].items():
        for operation in operations.values():
            responses = operation["responses"]
            queries = {p["name"] for p in operation.get("parameters", []) if p["in"] == "query"}
            if "requestBody" in operation or "workflow" in queries:  # ?workflow= goes through int_query_param
                add(responses, "400", "The request is not valid.", invalid)
            add(responses, "403", "Not signed in, or not allowed.", error)
            if "{" in path:
                add(responses, "404", "No such object in your account.", error)
            if "cursor" in queries:
                add(responses, "404", "Invalid cursor.", error)
            add(responses, "429", "Too many requests; wait for Retry-After seconds.", error)
            for code, response in responses.items():
                response["description"] = response.get("description") or _REASONS.get(code, "Success.")
    return result
