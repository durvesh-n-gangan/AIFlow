"""Step 2: core/ helpers (cronlite, safe_eval, templating, textsplit, hashvec)."""
from datetime import datetime, timezone

import numpy as np
import pytest

from core import cronlite, hashvec, templating
from core.safe_eval import UnsafeExpression, safe_eval
from core.textsplit import chunk_text

# ---- cronlite -------------------------------------------------------------------------


def dt(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)


@pytest.mark.parametrize("expr, when, expected", [
    ("* * * * *", dt(2026, 1, 1, 0, 0), True),
    ("*/15 * * * *", dt(2026, 1, 1, 0, 45), True),
    ("*/15 * * * *", dt(2026, 1, 1, 0, 46), False),
    ("0 9-17 * * *", dt(2026, 1, 1, 17, 0), True),
    ("0 9-17 * * *", dt(2026, 1, 1, 18, 0), False),
    ("5,10 * * * *", dt(2026, 1, 1, 3, 10), True),
    ("0 0 * * 0", dt(2026, 11, 15, 0, 0), True),   # Sunday
    ("0 0 * * 7", dt(2026, 11, 15, 0, 0), True),   # 7 is also Sunday
    ("0 0 1 * 1", dt(2026, 11, 16, 0, 0), True),   # dom OR dow when both restricted (Monday)
    ("0 0 1 * 1", dt(2026, 11, 17, 0, 0), False),
    ("0 12 * 6 *", dt(2026, 6, 3, 12, 0), True),
])
def test_cron_matches(expr, when, expected):
    assert cronlite.matches(expr, when) is expected


@pytest.mark.parametrize("bad", ["* * * *", "60 * * * *", "*/0 * * * *", "5-1 * * * *", "a * * * *",
                                 "1-x * * * *", "*/y * * * *", "1,,2 * * * *"])
def test_cron_invalid_raises_cron_error(bad):
    with pytest.raises(cronlite.CronError):
        cronlite.validate(bad)


def test_cron_validate_ok():
    assert cronlite.validate("0 6 * * 1-5") is True


# ---- safe_eval --------------------------------------------------------------------------

@pytest.mark.parametrize("expr, ns, expected", [
    ("value == 'go'", {"value": "go"}, True),
    ("value > 3 and value < 10", {"value": 5}, True),
    ("not flag", {"flag": False}, True),
    ("x in [1, 2, 3]", {"x": 2}, True),
    ("x not in (1, 2)", {"x": 3}, True),
    ("1 < x <= 3", {"x": 3}, True),
    ("data['k']", {"data": {"k": 7}}, 7),
    ("data['missing']", {"data": {}}, None),
    ("len(s) + 1", {"s": "abc"}, 4),
    ("lower(s) == 'abc'", {"s": "ABC"}, True),
    ("contains(s, 'b')", {"s": "abc"}, True),
    ("'big' if n > 1 else 'small'", {"n": 2}, "big"),
    ("value == true", {"value": True}, True),
    ("{'a': 1}['a'] * 2 - -1", {}, 3),
    ("2 ** 10", {}, 1024),
    ("7 // 2 + 7 % 2 + 1 / 2", {}, 4.5),
    ("+x", {"x": 1}, 1),
])
def test_safe_eval_allowed(expr, ns, expected):
    assert safe_eval(expr, ns) == expected


@pytest.mark.parametrize("expr", [
    "x.__class__", "().__class__", "open('f')", "__import__('os')", "[i for i in range(3)]",
    "lambda: 1", "len(s, key=1)", "unknown_name", "1 << 2", "~1", "x(1)", "a.b",
])
def test_safe_eval_rejects(expr):
    with pytest.raises(UnsafeExpression):
        safe_eval(expr, {"x": 1, "s": "a", "a": {}})


def test_safe_eval_rejects_syntax_and_length():
    with pytest.raises(UnsafeExpression):
        safe_eval("1 +")
    with pytest.raises(UnsafeExpression):
        safe_eval("1" * 2001)


@pytest.mark.timeout(5)
@pytest.mark.parametrize("expr", ["9**9**9", "2 ** 100000", "'a' * 10**9", "[0] * 10**8"])
def test_safe_eval_caps_resource_hungry_expressions(expr):
    with pytest.raises(UnsafeExpression):
        safe_eval(expr)


# ---- templating -------------------------------------------------------------------------

def test_render_resolution_order():
    out = templating.render("{{input.q}}|{{trigger.t}}|{{var.v}}|{{v}}|{{q}}|{{missing}}",
                            inputs={"q": "I"}, trigger={"t": "T"}, variables={"v": "V"})
    assert out == "I|T|V|V|I|{{missing}}"


def test_render_paths_and_types():
    out = templating.render("{{input.items.1}} {{input.obj}} {{input.none}}",
                            inputs={"items": ["a", "b"], "obj": {"k": 1}, "none": None})
    assert out == 'b {"k": 1} '


def test_render_non_string_and_deep():
    assert templating.render(5) == 5
    deep = templating.render_deep({"a": ["{{x}}", {"b": "{{x}}!"}], "n": 1}, variables={"x": "y"})
    assert deep == {"a": ["y", {"b": "y!"}], "n": 1}


def test_render_bad_index_left_visible():
    assert templating.render("{{input.items.9}}", inputs={"items": []}) == "{{input.items.9}}"


# ---- textsplit --------------------------------------------------------------------------

def test_chunk_empty():
    assert chunk_text("") == [] and chunk_text(None) == []


def test_chunk_paragraph_packing_with_overlap():
    text = "\n\n".join(f"Paragraph {i} " + "word " * 40 for i in range(10))
    chunks = chunk_text(text, chunk_size=300, overlap=50)
    assert len(chunks) > 1
    assert all(len(c) <= 300 + 50 + 2 for c in chunks)
    assert chunks[1][:20] in chunks[0] or chunks[0][-50:].strip()[:10] in chunks[1]


def test_chunk_hard_splits_oversized_paragraph_and_clamps_settings():
    text = "x" * 1000
    chunks = chunk_text(text, chunk_size=10, overlap=500)  # clamped to 100 / 50
    assert all(len(c) <= 100 for c in chunks)
    assert "".join(c[:50] for c in chunks).startswith("x" * 50)


# ---- hashvec ----------------------------------------------------------------------------

def test_hashvec_deterministic_and_normalised():
    a, b = hashvec.embed(["The cat sat", "The cat sat"])
    assert np.allclose(a, b)
    assert abs(float(np.linalg.norm(a)) - 1.0) < 1e-5
    assert np.linalg.norm(hashvec.embed_one("")) == 0
    assert hashvec.embed([]).shape == (0, hashvec.DIM)


def test_cosine_top_k_orders_best_first():
    docs = hashvec.embed(["dogs bark loudly", "cats purr softly", "the cat sat on the mat"])
    hits = hashvec.cosine_top_k(hashvec.embed_one("cat mat"), docs, k=2)
    assert hits[0][0] == 2 and hits[0][1] >= hits[1][1]
    assert hashvec.cosine_top_k(docs[0], np.zeros((0, hashvec.DIM), dtype=np.float32)) == []


def test_normalise_rows_handles_zero_rows():
    out = hashvec.normalise_rows(np.array([[3.0, 4.0], [0.0, 0.0]]))
    assert np.allclose(out[0], [0.6, 0.8]) and np.allclose(out[1], [0, 0])
