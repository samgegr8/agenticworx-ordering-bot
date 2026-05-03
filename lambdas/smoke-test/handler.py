"""
Smoke test Lambda — validates Bedrock connectivity and model switching.

Event:
  { "tenant_id": "pizza_demo" }   (defaults to "pizza_demo" if missing)

Response:
  {
    "status": "ok" | "error",
    "tenant_id": "...",
    "model_id": "...",
    "latency_ms": 123.4,
    "input_tokens": 42,
    "output_tokens": 87,
    "estimated_cost_aud": 0.0023,
    "response_text": "...",
    "error": null | "..."
  }
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools.utilities.typing import LambdaContext

from shared.config_loader import load_config
from shared.logging_config import get_logger, get_tracer
from shared.model_provider import get_provider
from shared.prompt_builder import build_prompt

logger = get_logger("smoke-test")
tracer = get_tracer("smoke-test")

_TEST_MESSAGE = "I'd like a large pepperoni pizza please."
_TENANTS_TABLE = os.environ.get("TENANTS_TABLE", "")


@logger.inject_lambda_context
@tracer.capture_lambda_handler
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Smoke test entry point."""
    tenant_id: str = event.get("tenant_id", "pizza_demo")

    logger.info(
        "smoke_test_start",
        tenant_id=tenant_id,
        test_message=_TEST_MESSAGE,
    )

    try:
        return _run_smoke_test(tenant_id)
    except Exception as exc:
        logger.exception(
            "smoke_test_failed",
            tenant_id=tenant_id,
            error=str(exc),
        )
        return {
            "status": "error",
            "tenant_id": tenant_id,
            "model_id": None,
            "latency_ms": None,
            "input_tokens": None,
            "output_tokens": None,
            "estimated_cost_aud": None,
            "response_text": None,
            "error": str(exc),
        }


def _run_smoke_test(tenant_id: str) -> dict[str, Any]:
    """Core smoke-test logic, separated for clean exception handling."""
    # 1. Load config from DynamoDB
    config = load_config(tenant_id, _TENANTS_TABLE)
    logger.info(
        "smoke_test_config_loaded",
        tenant_id=tenant_id,
        business_name=config.business_name,
        model_id=config.model_id,
    )

    # 2. Build system prompt
    system_prompt = build_prompt(tenant_id, config)
    logger.info(
        "smoke_test_prompt_built",
        tenant_id=tenant_id,
        prompt_length=len(system_prompt),
    )

    # 3. Resolve model provider
    provider = get_provider(tenant_id, config.model_id)
    model_id = provider.model_id
    logger.info(
        "smoke_test_provider_resolved",
        tenant_id=tenant_id,
        model_id=model_id,
    )

    # 4. Invoke model with test message
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": _TEST_MESSAGE}
    ]
    response = provider.invoke(
        system_prompt=system_prompt,
        messages=messages,
        max_tokens=512,
        temperature=config.model_temperature,
    )

    # 5. Log all key metrics
    response_snippet = response.text[:200] if response.text else ""
    logger.info(
        "smoke_test_complete",
        tenant_id=tenant_id,
        model_id=response.model_id,
        latency_ms=round(response.latency_ms, 2),
        input_tokens=response.input_tokens,
        output_tokens=response.output_tokens,
        estimated_cost_aud=round(response.estimated_cost_aud, 6),
        response_snippet=response_snippet,
        stop_reason=response.stop_reason,
    )

    return {
        "status": "ok",
        "tenant_id": tenant_id,
        "model_id": response.model_id,
        "latency_ms": round(response.latency_ms, 2),
        "input_tokens": response.input_tokens,
        "output_tokens": response.output_tokens,
        "estimated_cost_aud": round(response.estimated_cost_aud, 6),
        "response_text": response_snippet,
        "error": None,
    }
