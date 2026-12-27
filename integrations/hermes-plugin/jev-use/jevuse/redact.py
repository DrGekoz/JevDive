"""Remove common credential values from a proposed action, not its semantics."""

import re

REDACTED = "[redacted]"
_SECRET_NAME = r"[\w.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credentials?)[\w.-]*"
_AUTH_NAME = r"(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|api-key|x-auth-token)"
_REFERENCE = re.compile(r"(?:\$[\w]+|\$\{[\w]+\}|%[\w]+%|\$\([^\r\n]*\))\Z")
_SECRET_KEY = re.compile(rf"(?:{_SECRET_NAME}|{_AUTH_NAME})\Z", re.I)
_VALUE = r'''(?:"(?:\\.|[^"\\\r\n])*"|'[^'\r\n]*'|[^\s"',;}\\]+)'''
_RULES = tuple(re.compile(pattern, flags) for pattern, flags in (
    (r"(\b[a-z][\w+.-]*://[^\s:/@]+:)([^\s@/]+)(?=@)", re.I),
    (rf'''((?<![\w-]){_AUTH_NAME}["']?\s*:\s*["']?(?:(?:bearer|basic|token|digest)\s+)?)([^"'\r\n\\]+)''', re.I),
    (rf'''((?:^|\s)--?[\w-]*(?:pass(?:wd|word)?|token|api-?key|secret|auth)[\w-]*[ \t=]+)({_VALUE})''', re.I),
    (r'''((?:^|\s)(?:-u|--user)[ \t=]+["']?[^\s:"']*:)([^\s"'\\]+)''', 0),
    (rf'''(["']?{_SECRET_NAME}["']?\s*[:=]\s*)({_VALUE})''', re.I),
    (r"(sk-(?:proj-|ant-|live-|test-)?)([A-Za-z0-9_-]{16,})", 0),
    (r"(gh[pousr]_|github_pat_)([A-Za-z0-9_]{20,})", 0),
    (r"(xox[abdeporsu]-)([A-Za-z0-9-]{10,})", 0),
    (r"(AKIA)([0-9A-Z]{16})\b", 0),
    (r"(AIza)([\w-]{30,})", 0),
    (r"(eyJ)([\w-]{8,}\.[\w-]{8,}\.[\w-]+)", 0),
))
_PEM = re.compile(r"(-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----).*?(-----END [A-Z0-9 ]*PRIVATE KEY-----)", re.S)


def _mask(match: re.Match) -> str:
    prefix, value = match.groups()
    if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
        quote, plain = value[0], value[1:-1]
        if _REFERENCE.fullmatch(plain):
            return match[0]
        return f"{prefix}{quote}{REDACTED}{quote}"
    return match[0] if _REFERENCE.fullmatch(value.strip()) else prefix + REDACTED


def _redact_text(text: str) -> str:
    text = _PEM.sub(lambda match: match[1] + REDACTED + match[2], text)
    for rule in _RULES:
        text = rule.sub(_mask, text)
    return text


def redact_secrets(value):
    """Keep action input structure intact while masking credentials before JSON encoding."""
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, dict):
        return {
            _redact_text(key): (
                item if isinstance(item, str) and _REFERENCE.fullmatch(item) else REDACTED
            ) if _SECRET_KEY.fullmatch(key) else redact_secrets(item)
            for key, item in value.items()
        }
    return value
