"""Safe expression evaluator for Conditional blocks and the calculator tool.

Whitelists a small AST subset: literals, names (resolved from a provided
namespace), comparisons, boolean ops, arithmetic, unary ops, subscripts on
dict/list values, attribute access is NOT allowed, no calls except a small
function whitelist (len, str, int, float, abs, round, min, max, lower, upper,
contains, startswith, endswith).
"""
import ast

_ALLOWED_FUNCS = {
    "len": len, "str": str, "int": int, "float": float, "abs": abs,
    "round": round, "min": min, "max": max, "bool": bool,
    "lower": lambda s: str(s).lower(),
    "upper": lambda s: str(s).upper(),
    "contains": lambda a, b: b in a if isinstance(a, (str, list, dict)) else False,
    "startswith": lambda a, b: str(a).startswith(str(b)),
    "endswith": lambda a, b: str(a).endswith(str(b)),
}

MAX_EXPONENT = 100          # |b| in a ** b
MAX_SEQUENCE_LEN = 100_000  # len("ab" * n) / len([0] * n)


def _pow(a, b):
    if isinstance(b, (int, float)) and abs(b) > MAX_EXPONENT:
        raise UnsafeExpression(f"exponent larger than {MAX_EXPONENT} not allowed")
    return a ** b


def _mul(a, b):
    for seq, n in ((a, b), (b, a)):
        if isinstance(seq, (str, list, tuple)) and isinstance(n, int) and len(seq) * n > MAX_SEQUENCE_LEN:
            raise UnsafeExpression(f"result longer than {MAX_SEQUENCE_LEN} not allowed")
    return a * b


_BIN_OPS = {
    ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
    ast.Mult: _mul, ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
    ast.Pow: _pow,
}

_CMP_OPS = {
    ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
    ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
}


class UnsafeExpression(ValueError):
    pass


def _ev(node, ns):
    if isinstance(node, ast.Expression):
        return _ev(node.body, ns)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in ns:
            return ns[node.id]
        if node.id in ("true", "false", "null", "none"):
            return {"true": True, "false": False}.get(node.id)
        raise UnsafeExpression(f"unknown name: {node.id}")
    if isinstance(node, ast.List):
        return [_ev(e, ns) for e in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(_ev(e, ns) for e in node.elts)
    if isinstance(node, ast.Dict):
        return {_ev(k, ns): _ev(v, ns) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.UnaryOp):
        v = _ev(node.operand, ns)
        if isinstance(node.op, ast.Not):
            return not v
        if isinstance(node.op, ast.USub):
            return -v
        if isinstance(node.op, ast.UAdd):
            return +v
        raise UnsafeExpression("unary operator not allowed")
    if isinstance(node, ast.BoolOp):
        vals = [_ev(v, ns) for v in node.values]
        return all(vals) if isinstance(node.op, ast.And) else any(vals)
    if isinstance(node, ast.BinOp):
        fn = _BIN_OPS.get(type(node.op))
        if not fn:
            raise UnsafeExpression("operator not allowed")
        return fn(_ev(node.left, ns), _ev(node.right, ns))
    if isinstance(node, ast.Compare):
        left = _ev(node.left, ns)
        for op, comp in zip(node.ops, node.comparators):
            fn = _CMP_OPS.get(type(op))
            if not fn:
                raise UnsafeExpression("comparison not allowed")
            right = _ev(comp, ns)
            if not fn(left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Subscript):
        base = _ev(node.value, ns)
        key = _ev(node.slice, ns)
        try:
            return base[key]
        except (KeyError, IndexError, TypeError):
            return None
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_FUNCS:
            raise UnsafeExpression("function calls limited to a small whitelist")
        if node.keywords:
            raise UnsafeExpression("keyword arguments not allowed")
        return _ALLOWED_FUNCS[node.func.id](*[_ev(a, ns) for a in node.args])
    if isinstance(node, ast.IfExp):
        return _ev(node.body, ns) if _ev(node.test, ns) else _ev(node.orelse, ns)
    raise UnsafeExpression(f"expression element not allowed: {type(node).__name__}")


def safe_eval(expr, namespace=None):
    """Evaluate `expr` against `namespace` (a dict). Raises UnsafeExpression."""
    if len(expr) > 2000:
        raise UnsafeExpression("expression too long")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise UnsafeExpression(f"syntax error: {e.msg}") from e
    return _ev(tree, dict(namespace or {}))
