from __future__ import annotations

import hmac
import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .models import WorkItem


class IntegrationError(RuntimeError):
    """Raised when a configured external integration cannot complete safely."""


@dataclass(frozen=True)
class ActionResult:
    external_ref: str


class ActionAdapter(Protocol):
    """Boundary for a CRM, ticketing system, or automation orchestrator."""

    name: str
    external_actions_enabled: bool

    def execute(self, item: WorkItem, *, idempotency_key: str) -> ActionResult: ...


class DryRunActionAdapter:
    """Safe default: prove action handling without contacting another system."""

    name = "dry_run"
    external_actions_enabled = False

    def execute(self, item: WorkItem, *, idempotency_key: str) -> ActionResult:
        del idempotency_key
        return ActionResult(external_ref=f"dry-run://crm/{item.id}")


def _validated_webhook_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("webhook URL must be an absolute HTTP(S) URL")
    if parsed.username or parsed.password:
        raise ValueError("webhook URL must not contain embedded credentials")
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1"}:
        raise ValueError("webhook URL must use HTTPS outside local development")
    return url


def _post_signed_json(
    *,
    url: str,
    secret: str,
    payload: dict[str, Any],
    idempotency_key: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    signature = hmac.new(secret.encode(), body, sha256).hexdigest()
    request = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key,
            "X-RelayOps-Signature": f"sha256={signature}",
            "User-Agent": "RelayOps/0.2",
        },
    )
    try:
        with urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
            response_body = response.read()
    except HTTPError as exc:
        raise IntegrationError(f"webhook returned HTTP {exc.code}") from exc
    except (TimeoutError, URLError) as exc:
        raise IntegrationError("webhook could not be reached") from exc

    try:
        decoded = json.loads(response_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IntegrationError("webhook response was not valid JSON") from exc
    if not isinstance(decoded, dict):
        raise IntegrationError("webhook response must be a JSON object")
    return decoded


class SignedWebhookActionAdapter:
    """Send approved work to n8n, Make, Zapier, or a custom CRM gateway."""

    name = "signed_webhook"
    external_actions_enabled = True

    def __init__(self, *, url: str, secret: str, timeout_seconds: float = 8.0) -> None:
        if len(secret) < 16:
            raise ValueError("webhook secret must contain at least 16 characters")
        self.url = _validated_webhook_url(url)
        self.secret = secret
        self.timeout_seconds = timeout_seconds

    def execute(self, item: WorkItem, *, idempotency_key: str) -> ActionResult:
        response = _post_signed_json(
            url=self.url,
            secret=self.secret,
            idempotency_key=idempotency_key,
            timeout_seconds=self.timeout_seconds,
            payload={
                "event": "draft.approved",
                "work_item": {
                    "id": item.id,
                    "tenant_id": item.tenant_id,
                    "source": item.source.value,
                    "external_id": item.external_id,
                    "subject": item.subject,
                    "customer_email": str(item.customer_email)
                    if item.customer_email
                    else None,
                    "metadata": item.metadata,
                    "category": item.category.value,
                    "priority": item.priority.value,
                    "draft_reply": item.draft_reply,
                },
            },
        )
        external_ref = response.get("external_ref")
        if not isinstance(external_ref, str) or not external_ref.strip():
            raise IntegrationError("webhook response must include a non-empty external_ref")
        return ActionResult(external_ref=external_ref)


class SignedWebhookJsonModelClient:
    """Use a signed model gateway while keeping provider SDKs out of workflow logic."""

    def __init__(self, *, url: str, secret: str, timeout_seconds: float = 15.0) -> None:
        if len(secret) < 16:
            raise ValueError("model webhook secret must contain at least 16 characters")
        self.url = _validated_webhook_url(url)
        self.secret = secret
        self.timeout_seconds = timeout_seconds

    def complete_json(
        self,
        *,
        system: str,
        input_text: str,
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        schema_text = json.dumps(schema, separators=(",", ":"), sort_keys=True)
        request_key = sha256(
            f"{system}|{input_text}|{schema_text}".encode()
        ).hexdigest()
        response = _post_signed_json(
            url=self.url,
            secret=self.secret,
            idempotency_key=request_key,
            timeout_seconds=self.timeout_seconds,
            payload={
                "event": "classification.requested",
                "system": system,
                "input": input_text,
                "json_schema": schema,
            },
        )
        result = response.get("result", response)
        if not isinstance(result, dict):
            raise IntegrationError("model webhook response must contain a JSON object result")
        return result
