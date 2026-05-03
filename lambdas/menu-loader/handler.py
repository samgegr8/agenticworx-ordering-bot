"""
Menu loader Lambda — admin API for managing tenant menus.

Supports two operations via the 'action' field in the event:

1. upsert_config: Store/update a full BusinessConfig in DynamoDB
   Event: { "action": "upsert_config", "tenant_id": "...", "config": { ...BusinessConfig... } }

2. load_from_s3: Fetch a menu file from S3, extract items using Bedrock vision,
   and merge into existing config (Phase 1 feature — stub in Phase 0)
   Event: { "action": "load_from_s3", "tenant_id": "...", "s3_key": "..." }

Response: { "status": "ok" | "error", "tenant_id": "...", "message": "..." }
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import boto3
from aws_lambda_powertools.utilities.typing import LambdaContext
from pydantic import ValidationError

from shared.config_loader import BusinessConfig, invalidate_cache, load_config
from shared.ddb_helpers import float_to_decimal
from shared.logging_config import get_logger, get_tracer

logger = get_logger("menu-loader")
tracer = get_tracer("menu-loader")

_TENANTS_TABLE = os.environ.get("TENANTS_TABLE", "")
_PHONE_MAPPINGS_TABLE = os.environ.get("PHONE_MAPPINGS_TABLE", "")


@logger.inject_lambda_context
@tracer.capture_lambda_handler
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Menu loader entry point."""
    action: str = event.get("action", "")
    tenant_id: str = event.get("tenant_id", "")

    logger.info(
        "menu_loader_invoked",
        tenant_id=tenant_id,
        action=action,
    )

    if not tenant_id:
        logger.warning(
            "menu_loader_missing_tenant_id",
            tenant_id="unknown",
            action=action,
        )
        return {
            "status": "error",
            "tenant_id": tenant_id,
            "message": "tenant_id is required",
        }

    if action == "upsert_config":
        return _handle_upsert_config(tenant_id, event.get("config", {}))
    elif action == "load_from_s3":
        return _handle_load_from_s3(tenant_id, event.get("s3_key", ""))
    else:
        logger.warning(
            "menu_loader_unknown_action",
            tenant_id=tenant_id,
            action=action,
        )
        return {
            "status": "error",
            "tenant_id": tenant_id,
            "message": f"Unknown action: '{action}'. Supported: upsert_config, load_from_s3",
        }


def _handle_upsert_config(
    tenant_id: str,
    raw_config: dict[str, Any],
) -> dict[str, Any]:
    """Validate, enrich, and persist a BusinessConfig to DynamoDB."""
    # 1. Validate with Pydantic
    try:
        config = BusinessConfig.model_validate(raw_config)
    except ValidationError as exc:
        logger.warning(
            "menu_loader_validation_failed",
            tenant_id=tenant_id,
            errors=exc.error_count(),
            detail=str(exc),
        )
        return {
            "status": "error",
            "tenant_id": tenant_id,
            "message": f"Config validation failed: {exc}",
        }

    # 2. Determine if this is a create or update, then set timestamps
    now_iso = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    existing_created_at: str | None = None
    if _TENANTS_TABLE:
        try:
            existing = _try_load_existing(tenant_id)
            existing_created_at = existing.created_at if existing else None
        except Exception:
            existing_created_at = None

    config_dict = config.model_dump()
    config_dict["created_at"] = existing_created_at or now_iso
    config_dict["updated_at"] = now_iso

    # 3. Write to DynamoDB
    if not _TENANTS_TABLE:
        logger.warning(
            "menu_loader_no_table_configured",
            tenant_id=tenant_id,
        )
        return {
            "status": "error",
            "tenant_id": tenant_id,
            "message": "TENANTS_TABLE environment variable not configured",
        }

    try:
        dynamodb = boto3.resource("dynamodb", region_name="ap-southeast-2")
        table = dynamodb.Table(_TENANTS_TABLE)
        table.put_item(Item=float_to_decimal(config_dict))
    except Exception as exc:
        logger.exception(
            "menu_loader_ddb_write_failed",
            tenant_id=tenant_id,
            error=str(exc),
        )
        return {
            "status": "error",
            "tenant_id": tenant_id,
            "message": f"DynamoDB write failed: {exc}",
        }

    # 4. Write PhoneNumberMapping if phone_number is set
    if config.phone_number and _PHONE_MAPPINGS_TABLE:
        _upsert_phone_mapping(config.phone_number, tenant_id, config.business_name)

    # 5. Invalidate warm-start cache
    invalidate_cache(tenant_id)

    logger.info(
        "menu_loader_upsert_complete",
        tenant_id=tenant_id,
        business_name=config.business_name,
        business_type=config.business_type,
        menu_categories=len(config.menu),
        phone_number=config.phone_number,
        created_at=config_dict["created_at"],
        updated_at=config_dict["updated_at"],
    )

    return {
        "status": "ok",
        "tenant_id": tenant_id,
        "message": f"Config upserted for '{config.business_name}' ({tenant_id})",
    }


def _handle_load_from_s3(tenant_id: str, s3_key: str) -> dict[str, Any]:
    """Phase 1 stub — Bedrock vision menu extraction is not yet implemented."""
    logger.info(
        "menu_loader_s3_stub_called",
        tenant_id=tenant_id,
        s3_key=s3_key,
    )
    return {
        "status": "ok",
        "tenant_id": tenant_id,
        "message": "Phase 1 feature — not yet implemented",
    }


def _try_load_existing(tenant_id: str) -> BusinessConfig | None:
    """Return existing BusinessConfig for tenant, or None if not found."""
    try:
        return load_config(tenant_id, _TENANTS_TABLE)
    except Exception:
        return None


def _upsert_phone_mapping(
    phone_number: str,
    tenant_id: str,
    business_name: str,
) -> None:
    """Write/update the phone_number -> tenant_id mapping row."""
    try:
        dynamodb = boto3.resource("dynamodb", region_name="ap-southeast-2")
        table = dynamodb.Table(_PHONE_MAPPINGS_TABLE)
        table.put_item(
            Item={
                "phone_number": phone_number,
                "tenant_id": tenant_id,
                "business_name": business_name,
                "updated_at": datetime.now(tz=timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
            }
        )
        logger.info(
            "phone_mapping_upserted",
            tenant_id=tenant_id,
            phone_number=phone_number,
        )
    except Exception as exc:
        logger.warning(
            "phone_mapping_write_failed",
            tenant_id=tenant_id,
            phone_number=phone_number,
            error=str(exc),
        )
