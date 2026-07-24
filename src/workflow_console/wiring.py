from __future__ import annotations

from .classifier import (
    ModelBackedClassifier,
    ReviewOnClassifierError,
    RuleClassifier,
    StructuredClassifier,
)
from .config import Settings
from .integrations import (
    ActionAdapter,
    DryRunActionAdapter,
    SignedWebhookActionAdapter,
    SignedWebhookJsonModelClient,
)


def build_classifier(settings: Settings) -> StructuredClassifier:
    if settings.classifier_provider == "rules":
        return RuleClassifier()
    if settings.classifier_provider == "signed_webhook":
        if not settings.classifier_webhook_url or not settings.classifier_webhook_secret:
            raise ValueError(
                "signed_webhook classifier requires "
                "WORKFLOW_CLASSIFIER_WEBHOOK_URL and "
                "WORKFLOW_CLASSIFIER_WEBHOOK_SECRET"
            )
        client = SignedWebhookJsonModelClient(
            url=settings.classifier_webhook_url,
            secret=settings.classifier_webhook_secret,
            timeout_seconds=settings.outbound_timeout_seconds,
        )
        return ReviewOnClassifierError(ModelBackedClassifier(client))
    raise ValueError(f"unsupported classifier provider: {settings.classifier_provider}")


def build_action_adapter(settings: Settings) -> ActionAdapter:
    if settings.action_provider == "dry_run":
        return DryRunActionAdapter()
    if settings.action_provider == "signed_webhook":
        if not settings.action_webhook_url or not settings.action_webhook_secret:
            raise ValueError(
                "signed_webhook action provider requires "
                "WORKFLOW_ACTION_WEBHOOK_URL and WORKFLOW_ACTION_WEBHOOK_SECRET"
            )
        return SignedWebhookActionAdapter(
            url=settings.action_webhook_url,
            secret=settings.action_webhook_secret,
            timeout_seconds=settings.outbound_timeout_seconds,
        )
    raise ValueError(f"unsupported action provider: {settings.action_provider}")
