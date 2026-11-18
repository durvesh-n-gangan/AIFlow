"""Minimal 5-field cron expression matcher (minute hour dom month dow).

Supports: "*", "*/n", "a", "a,b,c", "a-b", "a-b/n" and combinations via commas.
Day-of-week: 0-6 where 0=Sunday (7 also accepted as Sunday).
Standard cron semantics: if both dom and dow are restricted, either may match.
"""

FIELD_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]


class CronError(ValueError):
    pass


def _expand(part, lo, hi):
    try:
        return _expand_unchecked(part, lo, hi)
    except CronError:
        raise
    except ValueError as exc:  # int() on a non-numeric token
        raise CronError(f"invalid cron field {part!r}: {exc}") from exc


def _expand_unchecked(part, lo, hi):
    values = set()
    for token in part.split(","):
        token = token.strip()
        if not token:
            raise CronError("empty cron token")
        step = 1
        if "/" in token:
            token, step_s = token.split("/", 1)
            step = int(step_s)
            if step < 1:
                raise CronError("cron step must be >= 1")
        if token == "*":
            start, end = lo, hi
        elif "-" in token:
            a, b = token.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = end = int(token)
        if start > end:
            raise CronError(f"cron range reversed: {token}")
        for v in range(start, end + 1, step):
            if v == 7 and lo == 0 and hi == 6:  # allow 7 as Sunday
                v = 0
            if not (lo <= v <= hi):
                raise CronError(f"cron value {v} out of range {lo}-{hi}")
            values.add(v)
    return values


def parse(expr):
    parts = expr.split()
    if len(parts) != 5:
        raise CronError("cron expression must have 5 fields: minute hour day month weekday")
    return [
        _expand(part, lo, hi)
        for part, (lo, hi) in zip(parts, FIELD_RANGES)
    ]


def matches(expr, dt):
    """True if datetime `dt` matches the cron expression."""
    minute, hour, dom, month, dow = parse(expr)
    weekday = (dt.weekday() + 1) % 7  # python Mon=0 -> cron Sun=0
    parts = expr.split()
    dom_restricted = parts[2] != "*"
    dow_restricted = parts[4] != "*"
    if dom_restricted and dow_restricted:
        day_ok = dt.day in dom or weekday in dow
    else:
        day_ok = dt.day in dom and weekday in dow
    return dt.minute in minute and dt.hour in hour and day_ok and dt.month in month


def validate(expr):
    parse(expr)
    return True
