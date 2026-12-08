"""Private service configuration and application-level errors."""
import json
import math
import os
from pathlib import Path
import secrets
import stat
import tempfile
from dataclasses import dataclass, field


ROOT = Path(__file__).resolve().parents[1]


class ServiceError(Exception):
    def __init__(self, status, code, message, retryable=False):
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable
        super().__init__(message)

    def body(self, request_id=None):
        return dict(request_id=request_id, code=self.code, message=self.message, retryable=self.retryable)


def strict_json(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError("Expected standard JSON")

    return json.loads(text, object_pairs_hook=unique, parse_constant=reject_constant)


def positive_int(name, default):
    value = int(os.getenv(name, str(default)))
    if value <= 0:
        raise ValueError(f"{name} must be positive.")
    return value


def setting_flag(name):
    raw = os.getenv(name, "false").strip().lower()
    if raw not in {"true", "false", "1", "0"}:
        raise ValueError(f"{name} must be true or false.")
    return raw in {"true", "1"}


@dataclass(frozen=True)
class Settings:
    provider: str
    model: str
    api_key: str = field(repr=False)
    token_file: Path
    knowledge_dir: Path
    knowledge_mode: str
    timeout: float
    output_tokens: int
    max_document: int
    max_selection: int
    max_context: int
    max_prompt: int
    max_result: int
    max_request: int
    include_excerpts: bool

    @classmethod
    def from_env(cls):
        provider = os.getenv("RM_PROVIDER", "openai").strip()
        if provider not in {"openai", "mock"}:
            raise ValueError("RM_PROVIDER must be openai or mock.")
        if setting_flag("RM_ENABLE_FOLLOWUPS"):
            raise ValueError("Follow-up sessions are unavailable in this release.")
        timeout = float(os.getenv("RM_TIMEOUT_SECONDS", "120"))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("RM_TIMEOUT_SECONDS must be finite and positive.")
        return cls(
            provider=provider,
            model=os.getenv("RM_MODEL", "").strip() if provider == "openai" else "",
            api_key=os.getenv("OPENAI_API_KEY", "").strip() if provider == "openai" else "",
            token_file=ROOT / os.getenv("RM_ACCESS_TOKEN_FILE", ".runtime/access-token"),
            knowledge_dir=ROOT / os.getenv("RM_KNOWLEDGE_DIR", "knowledge"),
            knowledge_mode=os.getenv("RM_KNOWLEDGE_MODE", "candidate_demo"),
            timeout=timeout, output_tokens=positive_int("RM_MAX_OUTPUT_TOKENS", 2048),
            max_document=positive_int("RM_MAX_DOCUMENT_CHARS", 20000),
            max_selection=positive_int("RM_MAX_SELECTION_CHARS", 2000),
            max_context=positive_int("RM_MAX_CONTEXT_CHARS", 4000),
            max_prompt=positive_int("RM_MAX_KNOWLEDGE_CHARS", 16000),
            max_result=positive_int("RM_MAX_RESULT_BYTES", 65536),
            max_request=positive_int("RM_MAX_REQUEST_BYTES", 65536),
            include_excerpts=setting_flag("RM_INCLUDE_HISTORICAL_EXCERPTS"),
        )

    @property
    def mode(self):
        return "live" if self.provider == "openai" else "mock"


def access_token(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        # Link the fully written token into place without replacing another process's file.
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".new-access-token") as pending:
            pending.write(secrets.token_urlsafe(32).encode("ascii") + b"\n")
            pending.flush()
            try:
                os.link(pending.name, path)
            except FileExistsError:
                pass
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError("Use a private, owner-readable app token file with mode 0600.")
        value = source.read(1025).strip()
    if not 24 <= len(value) <= 512 or not value.isascii() or any(c < 33 or c > 126 for c in value) or value.startswith(b"sk-"):
        raise ValueError("Provide a separate random, URL-safe application token in the private token file.")
    return value
