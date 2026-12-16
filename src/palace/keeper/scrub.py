"""Ingest scrubbing (INV-12, L13): runs BEFORE anything is written. Own patterns (gitleaks-style, vendored later)."""
import hashlib
import re

SECRET_PATTERNS = [
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
    r"\bsk-ant-[A-Za-z0-9_\-]{10,}", r"\bsk-[A-Za-z0-9_\-]{20,}", r"\bAKIA[0-9A-Z]{16}\b",
    r"\bgh[pousr]_[A-Za-z0-9]{30,}", r"\bxox[abprs]-[A-Za-z0-9\-]{10,}", r"\bAIza[0-9A-Za-z_\-]{30,}",
    r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}",
    r"\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:[^\s@/]+@[^\s]+",  # connection strings with credentials
    r"(?i)\b(?:api[_-]?key|secret|token|passwd|password|authorization)\b\s*[:=]\s*[\"']?[^\s\"']{8,}",
    r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}",
]
_SECRET = [re.compile(p) for p in SECRET_PATTERNS]
_PRIVATE = re.compile(r"<private>[\s\S]*?(?:</private>|$)", re.I)
_MEMORY = re.compile(r"<memory-data nonce=\"[^\"]*\"[^>]*>[\s\S]*?</memory-data nonce=\"[^\"]*\">")
_MEM_ID = re.compile(r"id=\"([0-9A-Z]{26})\"")
CRED_FILES = re.compile(r"(^|/)(\.env[^/]*|credentials(\.json)?|\.netrc|id_rsa|id_ed25519|.*\.pem|.*\.p12|login\.keychain.*|\.aws/credentials|\.npmrc)$")
HEAD = 4096


def scrub(text: str, protected_paths: tuple[str, ...] = ()) -> str:
    text = _PRIVATE.sub("", text)

    def memrep(m: re.Match[str]) -> str:
        ids = _MEM_ID.findall(m.group(0))
        return "[palace-memory " + " ".join(ids) + "]"

    text = _MEMORY.sub(memrep, text)
    for p in _SECRET:
        text = p.sub("[REDACTED]", text)
    for pp in protected_paths:  # never capture vault or index paths
        text = text.replace(pp, "[palace-path]")
    return text


def is_credential_path(path: str) -> bool:
    return bool(CRED_FILES.search(path))


def cut(text: str, limit: int = 8192) -> str:
    """Tool results over 8 KB: head + tail + hash of the whole."""
    if len(text.encode()) <= limit:
        return text
    h = hashlib.sha256(text.encode()).hexdigest()[:16]
    return f"{text[:HEAD]}\n…[cut {len(text)} chars, sha256:{h}]…\n{text[-HEAD:]}"


def redact_secrets(text: str) -> str:
    """Secrets only (for imported notes): keeps the owner's own prose, drops keys and tokens."""
    for p in _SECRET:
        text = p.sub("[REDACTED]", text)
    return text
