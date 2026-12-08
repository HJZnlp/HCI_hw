"""Independent Responses API requests and an explicitly identified offline demo."""
import asyncio
from dataclasses import dataclass, field
import json
import logging

import openai

from .runtime import ROOT, ServiceError, strict_json


@dataclass
class Generation:
    result: dict
    model_actual: str | None = None
    usage: dict = field(default_factory=dict)
    response_id: str | None = None


def invalid_output():
    return ServiceError(502, "INVALID_MODEL_OUTPUT", "The response did not match the required editing format. Try again.", True)


def read_response(response, max_bytes):
    if response.error is not None:
        raise ServiceError(502, "PROVIDER_FAILED", "The provider could not complete the request.", True)
    if response.status != "completed":
        raise ServiceError(502, "INCOMPLETE_RESPONSE", "The response was incomplete. Try a shorter selection.", True)
    chunks = []
    size = 0
    for item in response.output:
        if item.type == "reasoning":
            continue
        if item.type != "message":
            raise invalid_output()
        for part in item.content:
            if part.type == "refusal":
                raise ServiceError(502, "MODEL_REFUSAL", "The model declined this selection.", False)
            if part.type != "output_text" or not isinstance(part.text, str):
                raise invalid_output()
            size += len(part.text.encode("utf-8"))
            if size > max_bytes:
                raise ServiceError(502, "OUTPUT_TOO_LARGE", "The response exceeded the size limit. Try a shorter selection.", True)
            chunks.append(part.text)
    try:
        parsed = strict_json("".join(chunks))
        # JSON escape sequences can encode isolated surrogates even in a valid UTF-8 body.
        json.dumps(parsed, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError):
        raise invalid_output() from None
    if not isinstance(parsed, dict):
        raise invalid_output()
    usage = {
        key: getattr(response.usage, key) for key in ("input_tokens", "output_tokens", "total_tokens")
        if type(getattr(response.usage, key, None)) is int
    }
    return Generation(parsed, model_actual=response.model, usage=usage, response_id=getattr(response, "id", None))


class ResponsesProvider:
    def __init__(self, settings):
        self.settings = settings
        self.instructions = ("Keep numeric literals and units exactly as written, including digit spelling. "
                             "Give one to three brief explanation strings.\n"
                             + (ROOT / "prompts/runtime_polish.txt").read_text(encoding="utf-8"))
        self.schema = json.loads((ROOT / "schemas/generation.schema.json").read_text(encoding="utf-8"))
        self.client = None
        if self.ready:
            # Never inherit an unrelated research proxy as the model endpoint.
            self.client = openai.AsyncOpenAI(
                base_url="https://api.openai.com/v1", api_key=settings.api_key,
                timeout=settings.timeout, max_retries=0,
            )
        for name in ("openai", "httpx", "httpcore", "httpx2", "httpcore2"):
            logging.getLogger(name).setLevel(logging.CRITICAL + 1)

    @property
    def ready(self):
        return bool(self.settings.api_key and self.settings.model)

    async def generate(self, task):
        if not self.client:
            raise ServiceError(503, "PROVIDER_UNAVAILABLE", "Configure the server's API credential and model, then restart it.")
        try:
            response = await self.client.responses.create(
                model=self.settings.model, store=False, max_output_tokens=self.settings.output_tokens,
                input=[
                    {"role": "developer", "content": self.instructions},
                    {"role": "user", "content": json.dumps(task, ensure_ascii=False, separators=(",", ":"))},
                ],
                text={"format": {
                    "type": "json_schema", "name": "revisionmemory_generation", "strict": True, "schema": self.schema,
                }},
            )
        except openai.APITimeoutError:
            raise ServiceError(504, "PROVIDER_TIMEOUT", "The provider timed out. You can retry this selection.", True) from None
        except openai.AuthenticationError:
            raise ServiceError(503, "API_AUTHENTICATION_FAILED", "Check the API credential on the server.") from None
        except (openai.PermissionDeniedError, openai.NotFoundError):
            raise ServiceError(503, "MODEL_UNAVAILABLE", "Check the configured model and its project permissions.") from None
        except openai.RateLimitError:
            raise ServiceError(429, "API_LIMIT_REACHED", "The API reported a usage limit. Check the project's quota or retry later.", True) from None
        except openai.APIConnectionError:
            raise ServiceError(503, "API_CONNECTION_FAILED", "The service could not connect to the API. Try again later.", True) from None
        except openai.OpenAIError:
            raise ServiceError(502, "PROVIDER_FAILED", "The API could not complete this request. Check the configured model.", True) from None
        try:
            return read_response(response, self.settings.max_result)
        except (AttributeError, UnicodeError, TypeError):
            raise invalid_output() from None

    async def close(self):
        if self.client:
            await self.client.close()


class MockProvider:
    ready = True

    async def generate(self, task):
        await asyncio.sleep(0)
        source = task["selected_text"]
        before = task["context_before"]
        offered = {r["rule_id"] for r in task["supplied_rules"]}
        result = dict(status="no_change", revised_text=source, applied_rule_ids=[],
                      explanation=["The offline demo has no prepared edit for this passage."],
                      warnings=[], missing_information=[])
        # The mock demonstrates only the explicitly supplied synthetic cases.
        examples = [
            ("LP-R001", "We set k=5 as the lower bound.", "k counts the document sentences included in each premise",
             "Each premise includes at least 5 document sentences.", "State the count and its unit directly so the lower bound is clear."),
            ("JZ-R004", "Mean aggregation correlates with the global label.", "average these per-sentence labels",
             "The mean of the per-sentence labels correlates with the global label.", "Name the labels being averaged."),
            ("LP-R001", "We require k=4.", "k counts retrieved abstracts",
             "We require 4 retrieved abstracts.", "State what the parameter counts."),
        ]
        for rule, original, clue, revision, reason in examples:
            if rule in offered and source == original and clue in before:
                result.update(status="revised", revised_text=revision, applied_rule_ids=[rule], explanation=[reason])
                break
        if source == "We use k as the minimum." and "LP-R001" in offered:
            result.update(status="needs_context", explanation=["The counted object is unclear."],
                          missing_information=["What does k count in this procedure?"])
        if source == "We evaluated the model on the held-out test set.":
            result["explanation"] = ["The selection already states the evaluation action and data split clearly."]
        return Generation(result)

    async def close(self):
        pass
