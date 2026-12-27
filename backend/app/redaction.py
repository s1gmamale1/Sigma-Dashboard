"""Remove common credential forms from external exception messages."""
import re

_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/?#]*@")
_AUTH_CREDENTIALS = re.compile(r"(?i)\b(Bearer|Basic)\s+[^\s,;\"']+")
_SECRET_VALUES = re.compile(
    r"""(?ix)
    (\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?token|
          refresh[_-]?token|client[_-]?secret)\b["']?\s*[:=]\s*)
    (?:\[redacted\]|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s&,;}\]"']+)
    """
)


def redact_credentials(message: str) -> str:
    """Keep useful error context without URL userinfo, secret values or auth tokens."""
    message = _URL_CREDENTIALS.sub(r"\1[redacted]@", message)
    message = _AUTH_CREDENTIALS.sub(r"\1 [redacted]", message)
    return _SECRET_VALUES.sub(r"\1[redacted]", message)
