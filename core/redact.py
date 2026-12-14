"""Remove secrets from text that people or log files will see."""
import base64
import re
from urllib.parse import quote, quote_plus

MASK = "[redacted]"

_PATTERNS = [
    (re.compile(r"\b([Bb]earer|[Bb]asic)\s+(?=\S*[0-9A-Z])[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {MASK}"),
    (re.compile(r"\b(?:sk|pk|rk|gsk|hf|xox[a-z]|gh[a-z])[-_][A-Za-z0-9_-]{12,}"), MASK),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}"), MASK),
    (re.compile(r"([?&](?:[a-z0-9_.-]*(?:key|token|secret|password|signature)|sig|auth)=)[^&\s\"'<>]+", re.I),
     rf"\1{MASK}"),
    (re.compile(r"(://[^/\s:@\"']*:)[^/\s@\"']+@"), rf"\1{MASK}@"),
    # webhook URLs are passwords: ours (/hooks/…), Slack's (/services/…), Discord's (/webhooks/…)
    (re.compile(r"(/(?:hooks|webhooks|services/T\w+)/)[^\s\"'?]+"), rf"\1{MASK}"),
]


def _spellings(secret):
    """The forms a secret takes inside a URL or a Basic-auth header."""
    yield secret
    yield quote(secret, safe="")
    yield quote_plus(secret)
    yield base64.b64encode(secret.encode()).decode()


def redact(text, secrets=()):
    """Mask the given secrets wherever they appear, then anything that looks
    like a credential."""
    text = str(text)
    for secret in secrets:
        if len(secret or "") >= 4:  # masking "a" or "none" would shred ordinary text
            for form in _spellings(secret):
                text = text.replace(form, MASK)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text
