"""Centralised logging setup for OrderBot AU."""
from __future__ import annotations

from aws_lambda_powertools import Logger, Metrics, Tracer

# ---------------------------------------------------------------------------
# Metric name constants
# ---------------------------------------------------------------------------

CALL_DURATION_MS: str = "CallDurationMs"
ORDER_PLACED: str = "OrderPlaced"
BEDROCK_COST_AUD: str = "BedrockCostAUD"
LANGUAGE_DETECTED: str = "LanguageDetected"
CALL_ABANDONED: str = "CallAbandoned"


# ---------------------------------------------------------------------------
# Factory helpers
# ---------------------------------------------------------------------------


def get_logger(service: str) -> Logger:
    """Return a Logger scoped to the given service name."""
    return Logger(service=f"orderbot-{service}")


def get_tracer(service: str) -> Tracer:
    """Return a Tracer scoped to the given service name."""
    return Tracer(service=f"orderbot-{service}")


def get_metrics(service: str) -> Metrics:
    """Return a Metrics instance scoped to the OrderBotAU namespace."""
    return Metrics(namespace="OrderBotAU", service=f"orderbot-{service}")
