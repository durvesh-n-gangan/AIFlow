"""Step 0b / S5: default-config RCE via signup + Code block."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.test import override_settings

from blocks.base import REGISTRY, load_builtin
from blocks.context import BlockError, Ctx, Services

ROOT = Path(__file__).resolve().parents[2]


def _settings_aiflow(**env):
    """Import settings in a clean subprocess and return settings.AIFLOW."""
    clean = {"PATH": os.environ.get("PATH", ""), "AIFLOW_SKIP_DOTENV": "1",
             "SECRET_KEY": "x" * 60, "DJANGO_SETTINGS_MODULE": "config.settings", **env}
    code = ("import django, json; django.setup(); from django.conf import settings; "
            "print(json.dumps(settings.AIFLOW))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=clean, capture_output=True,
                         text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_production_defaults_disable_signup_and_code_block():
    flags = _settings_aiflow(DEBUG="false")
    assert flags["ALLOW_SIGNUP"] is False
    assert flags["ENABLE_CODE_BLOCK"] is False


def test_debug_defaults_keep_dev_convenience():
    flags = _settings_aiflow(DEBUG="true")
    assert flags["ALLOW_SIGNUP"] is True
    assert flags["ENABLE_CODE_BLOCK"] is True


def test_explicit_env_still_wins():
    flags = _settings_aiflow(DEBUG="false", ALLOW_SIGNUP="true", ENABLE_CODE_BLOCK="true")
    assert flags["ALLOW_SIGNUP"] is True and flags["ENABLE_CODE_BLOCK"] is True


@pytest.mark.django_db
def test_signup_404_when_disabled(client, settings):
    settings.AIFLOW = {**settings.AIFLOW, "ALLOW_SIGNUP": False}
    assert client.get("/signup/").status_code == 404


def _run_code(code, value=None):
    load_builtin()
    services = Services(llm_call=None, embed=None, generate_image=None, kb_search=None,
                        get_credential=None, record_usage=None, check_budget=None,
                        run_subworkflow=None, send_email=None)
    node = {"uid": "c", "type": "code", "config": {"code": code, "timeout": 5}}
    ctx = Ctx(run=None, node=node, inputs={"value": value}, variables={}, services=services)
    return REGISTRY["code"].run(ctx)


def test_code_block_disabled_flag():
    with override_settings(AIFLOW={"ENABLE_CODE_BLOCK": False}):
        with pytest.raises(BlockError, match="disabled"):
            _run_code("result = 1")


def test_code_block_still_does_useful_work():
    out = _run_code(
        "import_free = json.dumps({'n': math.sqrt(16)})\n"
        "m = re.search(r'(\\d+)', 'abc 42')\n"
        "d = datetime.timedelta(days=1).days\n"
        "r = random.randint(1, 1)\n"
        "result = [json.loads(import_free)['n'], m.group(1), d, r, value * 2]\n",
        value=21,
    )
    assert out["value"] == [4.0, "42", 1, 1, 42]


ESCAPES = [
    "result = random._os.getcwd()",
    "result = json.dumps.__globals__",
    "result = ().__class__.__base__.__subclasses__()",
    "result = print.__globals__['__builtins__']",
    "import os\nresult = os.getcwd()",
    "result = __import__('os')",
    "result = re.enum.sys.modules",
    "g = (g.gi_frame.f_back.f_back for _ in [1])\nresult = [*g][0]",
    "result = '{0.__class__}'.format(1)",
    "result = type(1).mro()",
    "e = None\ntry:\n    1/0\nexcept Exception as exc:\n    e = exc\nresult = e.__traceback__",
    "match 1:\n    case int(__class__=c):\n        result = c",
    "result = f'{json.dumps.__globals__}'",
    "result = (lambda: 0).__code__",
    "async def f():\n    pass\nresult = f().cr_frame",
    "result = '{x.__class__}'.format_map({'x': 1})",
    "result = list(map(str.format, ['{0.__class__}'], [1]))",
    "result = getattr(1, '__cla' + 'ss__')",
    "result = vars(json)",
    "result = globals()",
    "result = open('/etc/passwd').read()",
    "result = eval('1')",
    "global __builtins__\nresult = __builtins__",
    "class A:\n    pass\nresult = A",
]


@pytest.mark.parametrize("code", ESCAPES)
def test_introspection_escapes_are_blocked(code):
    with pytest.raises(BlockError):
        _run_code(code)
