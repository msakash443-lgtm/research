from __future__ import annotations

import json
import time
from typing import Any

import httpx
import jsonschema
from httpx import HTTPStatusError, TransportError
from pydantic import SecretStr

from app.config import Settings

# X.109: a dropped connection, a timeout, rate limiting or a gateway error is retried a few times
# before the step fails loudly; a request the service refuses (bad key, bad request) is not.
TRANSIENT_ATTEMPTS = 3
TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
BACKOFF_SECONDS = 1.0
MAX_RETRY_AFTER_SECONDS = 30.0
_sleep = time.sleep


class LLMConfigurationError(RuntimeError):
    pass


class LLMAccessDenied(RuntimeError):
    """The person this call runs for may no longer use the project; the call was not made."""


class LLMResponseError(RuntimeError):
    pass


class LLMQuotaError(LLMResponseError):
    """The standard provider explicitly refused a request for lack of quota or credits."""


class LLMSchemaError(LLMResponseError):
    """The model never produced output that satisfies the required schema."""


def _message_text(content: Any) -> str:
    """Normalize the common OpenAI-compatible message response shapes."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts).strip()
    return ""


def _parse_json(text: str) -> Any:
    """Parse the model's reply as JSON, tolerating one surrounding ```json fence."""
    body = text.strip()
    if body.startswith("```"):
        lines = body.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            body = "\n".join(lines[1:-1])
    return json.loads(body)


def _violation(output: str, schema: dict[str, Any]) -> tuple[Any, str | None]:
    """Return (parsed value, None) if valid, else (None, short reason)."""
    try:
        value = _parse_json(output)
    except ValueError:
        return None, "the reply was not valid JSON"
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(value))
    if error is not None:
        where = "/".join(str(part) for part in error.absolute_path) or "(top level)"
        return None, f"at {where}: {error.message[:200]}"
    return value, None


def _transient(exc: Exception) -> bool:
    if isinstance(exc, HTTPStatusError):
        if exc.response.status_code == 429 and _api_error_code(exc.response) in {
            "credit_balance_exhausted",
            "insufficient_quota",
            "organization_usage_limit_exceeded",
            "organization_spend_limit_exceeded",
            "project_spend_limit_exceeded",
        }:
            return False
        return exc.response.status_code in TRANSIENT_STATUS_CODES
    return isinstance(exc, TransportError)


def _api_error_code(response: httpx.Response) -> str | None:
    """Read a provider error code without echoing response content or credentials."""
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    return code if isinstance(code, str) else None


def _quota_exhausted(response: httpx.Response) -> bool:
    return response.status_code == 429 and _api_error_code(response) in {
        "credit_balance_exhausted",
        "insufficient_quota",
        "organization_usage_limit_exceeded",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
    }


def _http_error_message(exc: HTTPStatusError) -> str:
    """Return a short, actionable failure that is safe to persist and show to users."""
    code = _api_error_code(exc.response)
    if code == "credit_balance_exhausted":
        return "The configured LLM API account has no credits remaining. Add API credits, then retry."
    if code in {"organization_usage_limit_exceeded", "organization_spend_limit_exceeded", "project_spend_limit_exceeded"}:
        return "The configured LLM API account has reached a usage or spend limit. Review its API billing limits, then retry."
    if code == "insufficient_quota":
        return "The configured LLM API account has run out of quota. Check its billing plan, then retry."
    if exc.response.status_code in {400, 404, 422}:
        return "The configured LLM service rejected the request (unknown model, endpoint or parameters). Check the model name and settings, then retry."
    if exc.response.status_code in {401, 403}:
        return "The configured LLM API rejected its credentials or model access. Check the API key and model permissions."
    if exc.response.status_code >= 500:
        return "The configured LLM service returned a server error after retries. Try again later or contact the provider."
    return "The configured LLM service could not be reached."


def _retry_delay(exc: Exception, attempt: int) -> float:
    """A numeric `Retry-After` (capped), else doubling backoff from BACKOFF_SECONDS."""
    if isinstance(exc, HTTPStatusError):
        try:
            return min(max(float(exc.response.headers["retry-after"]), 0.0), MAX_RETRY_AFTER_SECONDS)
        except (KeyError, ValueError):
            pass
    return BACKOFF_SECONDS * 2 ** (attempt - 1)


def failure_outcome(exc: BaseException) -> str:
    """How a failed call ended, for its provenance record (X.281): the kind of failure, never its text."""
    if isinstance(exc, LLMQuotaError):
        return "quota"
    if isinstance(exc, (LLMConfigurationError, LLMAccessDenied)):
        return "refused"  # includes a project that has used its token budget
    if isinstance(exc, LLMResponseError):
        cause = exc.__cause__
        if isinstance(cause, HTTPStatusError):
            return "http_error"
        if isinstance(cause, httpx.HTTPError):
            return "unreachable"
        if isinstance(cause, ValueError):
            return "invalid_json"
    return "error"


_UNSET = object()


class OpenAICompatibleLLM:
    """Small adapter for a configured OpenAI-compatible chat-completions endpoint.

    Keeping the HTTP request here lets the product remain provider-neutral. The
    endpoint, model, and API key are deployment secrets, not user input.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        api_key: SecretStr | None = _UNSET,  # type: ignore[assignment]
        api_base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        require_api_key: bool = True,
        allow_local_quota_fallback: bool | None = None,
        meter: Any = None,
    ):
        self.settings = settings
        self._api_key = settings.llm_api_key if api_key is _UNSET else api_key
        self._api_base_url = api_base_url if api_base_url is not None else settings.llm_api_base_url
        self._model = model if model is not None else settings.llm_model
        self._timeout_seconds = timeout_seconds if timeout_seconds is not None else settings.llm_timeout_seconds
        self._require_api_key = require_api_key
        self._allow_local_quota_fallback = (
            settings.llm_quota_fallback_to_local
            if allow_local_quota_fallback is None
            else allow_local_quota_fallback
        )
        # optional: .before_call() and .check_access() may refuse, .after_call(model, response) records usage
        self._meter = meter
        self._last_model = self._model
        self._last_call_id = None  # the `ai_calls` row of the latest call, so a schema verdict can point at it

    @classmethod
    def for_participant_data(cls, settings: Settings, *, meter: Any = None) -> "OpenAICompatibleLLM":
        """An adapter for prompts that may contain participant/sensitive data.

        Use this instead of the plain constructor for consent text, raw responses,
        transcripts, or anything else a participant provided. It points at the
        local/self-hosted endpoint (`LOCAL_LLM_API_BASE_URL`/`LOCAL_LLM_MODEL`) and
        never falls back to the third-party `LLM_API_BASE_URL` silently: if no local
        model is configured and `PARTICIPANT_DATA_REQUIRES_LOCAL_MODEL` is true (the
        default), it fails loudly instead (plan rule 22 — no silent substitution).
        Most local servers (Ollama, LM Studio, vLLM without `--api-key`) need no key,
        so one is not required here even though it is for the default constructor.
        Pass the project's `meter` (M0.9.1) so these calls count toward its token budget too.
        """
        if settings.local_llm_api_base_url and settings.local_llm_model:
            return cls(
                settings,
                api_key=settings.local_llm_api_key,
                api_base_url=settings.local_llm_api_base_url,
                model=settings.local_llm_model,
                timeout_seconds=settings.local_llm_timeout_seconds,
                require_api_key=False,
                allow_local_quota_fallback=False,
                meter=meter,
            )
        if settings.participant_data_requires_local_model:
            raise LLMConfigurationError(
                "Participant data requires a locally configured model. Set "
                "LOCAL_LLM_API_BASE_URL and LOCAL_LLM_MODEL, or set "
                "PARTICIPANT_DATA_REQUIRES_LOCAL_MODEL=false to explicitly allow the "
                "third-party model configured in LLM_API_BASE_URL to see participant data."
            )
        return cls(settings, allow_local_quota_fallback=False, meter=meter)

    @classmethod
    def local(cls, settings: Settings, *, meter: Any = None) -> "OpenAICompatibleLLM":
        """An adapter for the local/self-hosted endpoint only. Fails loudly, never falls back to the third-party model."""
        if not (settings.local_llm_api_base_url and settings.local_llm_model):
            raise LLMConfigurationError(
                "This project is set to use only the local model, but none is configured. Set "
                "LOCAL_LLM_API_BASE_URL and LOCAL_LLM_MODEL, or change the project's model route."
            )
        return cls(
            settings,
            api_key=settings.local_llm_api_key,
            api_base_url=settings.local_llm_api_base_url,
            model=settings.local_llm_model,
            timeout_seconds=settings.local_llm_timeout_seconds,
            require_api_key=False,
            allow_local_quota_fallback=False,
            meter=meter,
        )

    @property
    def model(self) -> str:
        """The model that supplied the latest reply, recorded with every AI output."""
        return self._last_model

    def complete(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 1800) -> str:
        try:
            return self._complete(system_prompt, user_prompt, max_tokens=max_tokens)
        except LLMQuotaError:
            if not self._allow_local_quota_fallback:
                raise
            fallback = self.local(self.settings, meter=self._meter)
            answer = fallback.complete(system_prompt, user_prompt, max_tokens=max_tokens)
            self._last_model = fallback.model
            self._last_call_id = fallback._last_call_id
            return answer

    def _complete(self, system_prompt: str, user_prompt: str, *, max_tokens: int) -> str:
        self.validate_configuration()
        self._last_model = self._model
        self._last_call_id = None

        base_url = self._api_base_url.rstrip("/")
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            "max_tokens": max_tokens,
        }
        ticket = usage_id = None
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key.get_secret_value()}"

        def record(outcome: str, *, error: BaseException | None = None, answer: str | None = None) -> None:
            """One provenance row per call (X.281): what ran and how it ended, never the text itself."""
            if self._meter is not None:
                self._last_call_id = self._meter.record_call(
                    kind="chat", endpoint=url, model=self._model,
                    parameters={"temperature": payload["temperature"], "max_tokens": max_tokens},
                    system_prompt=system_prompt, input_text=user_prompt, output_text=answer,
                    outcome=outcome, error=error,
                    usage_id=usage_id if outcome in ("success", "unexpected_response", "empty_answer") else None,
                )

        try:
            ticket = self._meter.before_call(max_tokens) if self._meter is not None else None
            for attempt in range(1, TRANSIENT_ATTEMPTS + 1):
                if self._meter is not None:
                    self._meter.check_access()  # again before each retry: the wait can be long
                try:
                    with httpx.Client(timeout=self._timeout_seconds, follow_redirects=False) as client:
                        response = client.post(url, headers=headers, json=payload)
                        response.raise_for_status()
                        data = response.json()
                    break
                except httpx.HTTPError as exc:
                    if attempt < TRANSIENT_ATTEMPTS and _transient(exc):
                        _sleep(_retry_delay(exc, attempt))
                        continue
                    if isinstance(exc, HTTPStatusError):
                        if _quota_exhausted(exc.response):
                            raise LLMQuotaError(_http_error_message(exc)) from exc
                        raise LLMResponseError(_http_error_message(exc)) from exc
                    raise LLMResponseError("The configured LLM service could not be reached.") from exc
                except ValueError as exc:
                    raise LLMResponseError("The configured LLM service returned invalid JSON.") from exc
        except BaseException as exc:
            # No usage to record: give the reservation back so the budget is not held by a call that never answered.
            if self._meter is not None:
                self._meter.abort_call(ticket)
                record(failure_outcome(exc), error=exc)
            raise

        if self._meter is not None:
            usage_id = self._meter.after_call(self._model, data, ticket)
        try:
            answer = _message_text(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            record("unexpected_response")
            raise LLMResponseError("The configured LLM service returned an unexpected response.") from exc
        if not answer:
            record("empty_answer")
            raise LLMResponseError("The configured LLM service returned an empty answer.")
        record("success", answer=answer)
        return answer

    def validate_configuration(self) -> None:
        """Raise when this adapter does not have the configuration needed to call its model."""
        if (self._require_api_key and not self._api_key) or not self._api_base_url or not self._model:
            raise LLMConfigurationError(
                "The agent is not connected to an LLM yet. Configure LLM_API_KEY, LLM_API_BASE_URL, and LLM_MODEL."
            )

    def _record_validation(self, output: str, *, accepted: bool) -> None:
        """Say whether the latest answer passed schema validation, as a row pointing at that call (X.281)."""
        if self._meter is not None and self._last_call_id is not None:
            self._meter.record_validation(
                call_id=self._last_call_id, model=self._last_model, output_text=output, accepted=accepted
            )

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: dict[str, Any],
        max_attempts: int | None = None,
        *,
        max_tokens: int = 1800,
    ) -> Any:
        """Call the model until its reply is JSON that satisfies `schema`.

        Every attempt sends the schema as text after the user prompt (X.347): not every compatible server
        accepts a `response_format`, and the system prompt must stay exactly as registered, because its
        digest identifies the prompt version in `ai_calls`.

        A violating reply is rejected and the model is asked again, told what was
        wrong. After `max_attempts` the step fails with LLMSchemaError: there is
        no default value and no repair of the output (plan rule 22). The invalid
        reply itself is not included in the error, only the violation.
        """
        jsonschema.Draft202012Validator.check_schema(schema)
        attempts = max_attempts if max_attempts is not None else self.settings.llm_schema_max_attempts
        if attempts < 1:
            raise LLMConfigurationError("llm_schema_max_attempts must be at least 1.")
        request = (
            f"{user_prompt}\n\nReply with only JSON that matches this JSON Schema:\n"
            f"{json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}"
        )
        prompt = request
        reason = ""
        for _ in range(attempts):
            self._last_call_id = None
            # Keep the original call shape for adapters/test doubles when using the existing default.
            output = (
                self.complete(system_prompt, prompt)
                if max_tokens == 1800
                else self.complete(system_prompt, prompt, max_tokens=max_tokens)
            )
            value, reason = _violation(output, schema)
            self._record_validation(output, accepted=reason is None)
            if reason is None:
                return value
            prompt = (
                f"{request}\n\nYour previous reply was rejected: {reason}. "
                "Reply again with only JSON that matches the required schema."
            )
        raise LLMSchemaError(
            f"The model's reply did not match the required format after {attempts} attempts ({reason})."
        )
