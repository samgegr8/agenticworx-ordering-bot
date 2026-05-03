"""Loads and caches BusinessConfig from DynamoDB for OrderBot AU."""
from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

import boto3
from pydantic import BaseModel

from .logging_config import get_logger

logger = get_logger("config-loader")

# ---------------------------------------------------------------------------
# Module-level warm-start cache  {tenant_id -> BusinessConfig}
# ---------------------------------------------------------------------------

_config_cache: dict[str, BusinessConfig] = {}


# ---------------------------------------------------------------------------
# Custom exception
# ---------------------------------------------------------------------------


class ConfigNotFoundError(Exception):
    """Raised when no BusinessConfig row exists for the requested tenant."""

    def __init__(self, tenant_id: str) -> None:
        super().__init__(f"BusinessConfig not found for tenant_id='{tenant_id}'")
        self.tenant_id = tenant_id


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class MenuModifier(BaseModel):
    id: str
    name: str
    price_aud: float = 0.0
    available: bool = True


class MenuItem(BaseModel):
    id: str
    name: str
    aliases: list[str] = []
    price_aud: float
    available_modifiers: list[str] = []
    pronunciation: str | None = None
    dietary_flags: list[str] = []
    available: bool = True


class MenuCategory(BaseModel):
    id: str
    name: str
    items: list[MenuItem]


class UpsellRule(BaseModel):
    trigger_item_ids: list[str]
    suggest_item_id: str
    phrase: str


class HoursOfOperation(BaseModel):
    # day: "monday" etc., value: "HH:MM-HH:MM" or "closed"
    schedule: dict[str, str]
    timezone: str = "Australia/Sydney"


class EscalationRule(BaseModel):
    trigger: str  # "no_answer_3_turns" | "customer_request" | "payment_issue"
    action: str  # "transfer_to_human" | "sms_manager" | "voicemail"
    destination: str | None = None


class BusinessConfig(BaseModel):
    tenant_id: str
    business_name: str
    business_type: str  # "pizza" | "indian" | "thai" | "chinese" | "vietnamese"
    phone_number: str | None = None
    timezone: str = "Australia/Sydney"
    languages: list[str] = ["en-AU"]
    greeting_template: str = (
        "Thank you for calling {business_name}. How can I help you today?"
    )
    closing_template: str = (
        "Thank you for your order! We will have it ready shortly. Goodbye!"
    )
    hold_phrase: str = "One moment please."
    menu: list[MenuCategory]
    modifiers: list[MenuModifier] = []
    upsell_rules: list[UpsellRule] = []
    hours_of_operation: HoursOfOperation | None = None
    holiday_overrides: dict[str, str] = {}  # "YYYY-MM-DD": "closed" | "HH:MM-HH:MM"
    order_delivery_method: str = "sms"  # "sms" | "email" | "webhook"
    order_destination: str | None = None  # phone, email, or webhook URL
    escalation_rules: list[EscalationRule] = []
    model_id: str | None = None  # overrides SSM default for this tenant
    model_temperature: float = 0.3
    feature_flags: dict[str, bool] = {}
    created_at: str | None = None
    updated_at: str | None = None


# ---------------------------------------------------------------------------
# Decimal helper
# ---------------------------------------------------------------------------


def _decimal_to_python(obj: Any) -> Any:
    """Recursively convert Decimal values from DynamoDB to int or float."""
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    if isinstance(obj, dict):
        return {k: _decimal_to_python(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_decimal_to_python(v) for v in obj]
    return obj


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load_config(tenant_id: str, dynamodb_table_name: str) -> BusinessConfig:
    """Load BusinessConfig for *tenant_id* from DynamoDB, with warm-start caching.

    Raises
    ------
    ConfigNotFoundError
        If no item exists for the given tenant_id.
    """
    if tenant_id in _config_cache:
        logger.info("Config cache hit", extra={"tenant_id": tenant_id})
        return _config_cache[tenant_id]

    logger.info(
        "Config cache miss — loading from DynamoDB",
        extra={"tenant_id": tenant_id, "table": dynamodb_table_name},
    )
    t0 = time.monotonic()

    dynamodb = boto3.resource("dynamodb", region_name="ap-southeast-2")
    table = dynamodb.Table(dynamodb_table_name)
    response = table.get_item(Key={"tenant_id": tenant_id})

    elapsed_ms = (time.monotonic() - t0) * 1000

    item = response.get("Item")
    if item is None:
        logger.warning(
            "BusinessConfig not found",
            extra={"tenant_id": tenant_id, "load_ms": round(elapsed_ms, 2)},
        )
        raise ConfigNotFoundError(tenant_id)

    # Convert DynamoDB Decimal types before Pydantic validation
    cleaned: dict[str, Any] = _decimal_to_python(item)  # type: ignore[assignment]
    config = BusinessConfig.model_validate(cleaned)
    _config_cache[tenant_id] = config

    logger.info(
        "BusinessConfig loaded and cached",
        extra={
            "tenant_id": tenant_id,
            "business_name": config.business_name,
            "load_ms": round(elapsed_ms, 2),
        },
    )
    return config


def invalidate_cache(tenant_id: str) -> None:
    """Remove a tenant's cached config (call after menu/config updates)."""
    removed = _config_cache.pop(tenant_id, None)
    logger.info(
        "Config cache invalidated",
        extra={"tenant_id": tenant_id, "was_cached": removed is not None},
    )
