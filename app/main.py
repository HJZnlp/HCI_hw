"""The single-worker, private Revision Memory service."""
import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import time

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from jsonschema import Draft202012Validator
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from .integrity import InputError, ResultError, prepare_selection, finalize_result
from .knowledge import KnowledgeStore, public_text
from .provider import MockProvider, ResponsesProvider
from .runtime import ROOT, ServiceError, Settings, access_token, strict_json


def schema(name):
    return Draft202012Validator(json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8")))


REQUEST = schema("polish_request.schema.json")
LOG = logging.getLogger("uvicorn.error")
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
          "img-src 'self' data:; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class PrivateRoutes:
    """Authenticate before reading private request bodies or routing to endpoints."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def secure(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["cache-control"] = "no-store"
                headers["content-security-policy"] = POLICY
                headers["x-content-type-options"] = "nosniff"
                headers["referrer-policy"] = "no-referrer"
            await send(message)

        if scope["path"] == "/api" or scope["path"].startswith("/api/"):
            headers = Headers(scope=scope).getlist("authorization")
            expected = b"Bearer " + scope["app"].state.token
            if len(headers) != 1 or not hmac.compare_digest(headers[0].encode("latin-1"), expected):
                err = ServiceError(401, "APP_AUTH_REQUIRED", "Unlock the workspace with your app token.")
                return await JSONResponse(err.body(), 401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, secure)
        return await self.app(scope, receive, secure)


async def read_request(request, settings):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise ServiceError(415, "JSON_REQUIRED", "Send the editing request as application/json.")
    buffer = bytearray()
    try:
        for header in request.headers.getlist("content-length"):
            if int(header) > settings.max_request:
                raise ServiceError(413, "INPUT_TOO_LARGE", "The editing request exceeds the configured byte limit.")
        async for chunk in request.stream():
            if len(buffer) + len(chunk) > settings.max_request:
                raise ServiceError(413, "INPUT_TOO_LARGE", "The editing request exceeds the configured byte limit.")
            buffer.extend(chunk)
        data = strict_json(buffer.decode("utf-8"))
        # Reject escaped unpaired surrogates before they reach logging, inference, or response encoding.
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError, ClientDisconnect):
        raise ServiceError(422, "INVALID_REQUEST", "Send a complete editing request encoded as UTF-8 JSON.") from None

    if isinstance(data, dict):
        rid = data.get("request_id")
        if isinstance(rid, str) and len(rid) <= 100:
            request.state.request_id = rid
        selection = data.get("selection")
        for text, limit in ((data.get("document_text"), settings.max_document),
                            (selection.get("text") if isinstance(selection, dict) else None, settings.max_selection)):
            if isinstance(text, str) and len(text) > limit:
                raise ServiceError(413, "INPUT_TOO_LARGE", f"The text exceeds the configured limit of {limit} characters.")
    if not REQUEST.is_valid(data):
        raise ServiceError(422, "INVALID_REQUEST", "The request must match the editing form and its allowed fields.")
    if type(data["document_version"]) is not int:
        raise ServiceError(422, "INVALID_REQUEST", "The draft version must be an integer.")
    return data


@dataclass
class ActiveRequest:
    request_id: str
    fingerprint: bytes
    task: asyncio.Task


class Gate:
    """Single-loop gate. An active entry exists before any provider operation is awaited."""
    def __init__(self):
        self.active = None
        self.completed = OrderedDict()

    def previous(self, request_id, fingerprint):
        if request_id in self.completed:
            old_fingerprint, value = self.completed[request_id]
            if old_fingerprint != fingerprint:
                raise ServiceError(409, "REQUEST_ID_CONFLICT", "Use a new request ID for a different selection.")
            self.completed.move_to_end(request_id)
            if isinstance(value, ServiceError):
                # Raise a fresh exception: a cached traceback could retain a draft.
                raise ServiceError(value.status, value.code, value.message, value.retryable)
            return {**value, "cached": True}
        if self.active:
            if self.active.request_id == request_id and self.active.fingerprint != fingerprint:
                raise ServiceError(409, "REQUEST_ID_CONFLICT", "This request ID already belongs to another selection.")
            raise ServiceError(429, "BACKEND_BUSY", "A suggestion is in progress. Wait for it or cancel it.", True)

    def remember(self, request_id, fingerprint, value):
        if isinstance(value, ServiceError):
            value = ServiceError(value.status, value.code, value.message, value.retryable)
        self.completed[request_id] = fingerprint, value
        if len(self.completed) > 24:
            self.completed.popitem(last=False)

    def cancel(self, request_id):
        if self.active and self.active.request_id == request_id and not self.active.task.done():
            self.active.task.cancel()
            return True
        return False


async def watch_disconnect(request):
    # The body was consumed before generation. ASGI sends http.disconnect
    # when the client leaves, so a single waiter can be cancelled cleanly.
    while (await request.receive())["type"] != "http.disconnect":
        continue


def task_payload(data, store, settings):
    profile = store.profile(data["profile_id"])
    if profile["profile_version"] != data["profile_version"]:
        raise ServiceError(409, "PROFILE_VERSION_CHANGED", "Reload the reviewer profile and select the passage again.")
    try:
        selection = prepare_selection(data["document_text"], data["selection"], max_context=settings.max_context)
    except InputError as e:
        raise ServiceError(422, e.code, str(e)) from None
    rules = store.select_rules(data["profile_id"], selection.original, selection.context_before, selection.context_after)
    task = dict(profile_id=data["profile_id"], profile_version=data["profile_version"],
                knowledge_mode=settings.knowledge_mode, review_status=profile["review_status"],
                supplied_rules=rules, selected_text=selection.selected_text,
                context_before=selection.context_before, context_after=selection.context_after,
                evidence_examples=[])
    # None of the frozen historical records authorizes provider transmission.
    # The classroom display decision concerns a different audience.
    if len(json.dumps(task, ensure_ascii=False, separators=(",", ":"))) > settings.max_prompt:
        raise ServiceError(413, "INPUT_TOO_LARGE", "The selection and its rules exceed the request budget. Select a shorter passage.")
    return profile, selection, task


async def generate(data, profile, selection, task, store, provider, settings):
    start = time.monotonic()
    try:
        async with asyncio.timeout(settings.timeout):
            generated = await provider.generate(task)
    except TimeoutError:
        raise ServiceError(504, "PROVIDER_TIMEOUT", "The suggestion timed out. You can retry with a shorter passage.", True) from None
    result = generated.result
    offered = [r["rule_id"] for r in task["supplied_rules"]]
    try:
        result, integrity, diff = finalize_result(selection, result, offered)
    except ResultError as e:
        raise ServiceError(502, e.code, str(e), True) from None
    if public_text(result["revised_text"]) != result["revised_text"] and public_text(selection.original) == selection.original:
        raise ServiceError(502, "INVALID_MODEL_OUTPUT", "The suggestion introduced a reviewer identity into the passage.", True)
    elapsed = round((time.monotonic() - start) * 1000)
    LOG.info("polish profile=%s version=%s mode=%s status=%s duration_ms=%d allow_accept=%s",
             profile["profile_id"], profile["profile_version"], settings.mode, result["status"], elapsed, integrity["allow_accept"])
    return dict(request_id=data["request_id"], document_version=data["document_version"],
                profile=profile, mode=settings.mode, provider=settings.provider,
                knowledge_mode=settings.knowledge_mode, original_text=selection.original, offered_rule_ids=offered,
                result=result, historical_excerpts_included=False, integrity=integrity, diff=diff,
                rule_evidence=store.rule_evidence(profile["profile_id"], result["applied_rule_ids"]),
                elapsed_ms=elapsed, model_requested=settings.model or None, model_actual=generated.model_actual,
                provider_response_id=generated.response_id, usage=generated.usage, cached=False)


def create_app(settings=None, provider=None):
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app):
        app.state.token = access_token(settings.token_file)
        app.state.store = KnowledgeStore(settings.knowledge_dir, mode=settings.knowledge_mode)
        app.state.provider = provider or (ResponsesProvider(settings) if settings.provider == "openai" else MockProvider())
        app.state.gate = Gate()
        try:
            yield
        finally:
            if app.state.gate.active:
                task = app.state.gate.active.task
                task.cancel()
                with suppress(asyncio.CancelledError, ServiceError):
                    await task
            await app.state.provider.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(PrivateRoutes)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"], www_redirect=False)

    @app.exception_handler(ServiceError)
    async def error(request, err):
        return JSONResponse(err.body(getattr(request.state, "request_id", None)), status_code=err.status)

    @app.get("/")
    async def index():
        return HTMLResponse((ROOT / "static/index.html").read_text(encoding="utf-8"))

    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    @app.get("/api/health")
    async def health():
        return dict(version="2.1.0-en", provider=settings.provider, mode=settings.mode, ready=app.state.provider.ready,
                    knowledge_mode=settings.knowledge_mode, model_requested=settings.model or None,
                    historical_excerpts_included=False)

    @app.get("/api/profiles")
    async def profiles():
        return {"profiles": app.state.store.list_profiles()}

    @app.get("/api/profiles/{profile_id}")
    async def detail(profile_id: str):
        try:
            return app.state.store.detail(profile_id)
        except KeyError:
            raise ServiceError(404, "PROFILE_NOT_FOUND", "The requested profile is unavailable.") from None

    @app.get("/api/demo-cases")
    async def demos():
        return {"cases": json.loads((ROOT / "fixtures/demo_cases.json").read_text(encoding="utf-8"))}

    @app.post("/api/polish/{request_id}/cancel")
    async def cancel(request_id: str):
        return {"cancelled": app.state.gate.cancel(request_id)}

    @app.post("/api/polish")
    async def polish(request: Request):
        data = await read_request(request, settings)
        request_id = data["request_id"]
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).digest()
        gate = app.state.gate
        cached = gate.previous(request_id, fingerprint)
        if cached is not None:
            return cached
        store = app.state.store
        profile, selection, payload = task_payload(data, store, settings)
        task = asyncio.create_task(generate(data, profile, selection, payload, store, app.state.provider, settings))
        gate.active = ActiveRequest(request_id, fingerprint, task)
        disconnected = asyncio.create_task(watch_disconnect(request))
        try:
            done, _ = await asyncio.wait((task, disconnected), return_when=asyncio.FIRST_COMPLETED)
            if disconnected in done or task.cancelled():
                raise ServiceError(409, "REQUEST_CANCELLED", "The suggestion was cancelled locally. Your draft is preserved.")
            value = task.result()
            gate.remember(request_id, fingerprint, value)
            return value
        except ServiceError as e:
            gate.remember(request_id, fingerprint, e)
            raise
        finally:
            task.cancel()
            disconnected.cancel()
            await asyncio.gather(task, disconnected, return_exceptions=True)
            gate.active = None

    return app


app = create_app()
