"""Introduction shown at the top of /api/docs/."""
API_DESCRIPTION = """\
REST API behind the AIFlow UI, plus the two surfaces for calling a deployed pipeline.

**Authentication.** `/api/*` uses the browser session (unsafe methods need the `X-CSRFToken`
header). `/api/run/{workflow_uuid}/` uses a per-pipeline `X-API-Key`. `/hooks/{token}/` is
authenticated by its secret URL.

**Errors.** Every error body is JSON in one of two shapes:

- `Error`: `{"detail": "message"}`. A pipeline that can't run also carries
  `validation`, listing the problems per block.
- `FieldErrors`: `{"field": ["message", ...]}` when a request body or query parameter
  fails validation; `non_field_errors` holds problems that belong to no single field.

**Pagination.** `GET /api/runs/` returns `{next, previous, results}`. Follow the `next` and
`previous` URLs as they are; cursors are opaque.
"""
