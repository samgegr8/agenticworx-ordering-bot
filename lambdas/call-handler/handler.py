"""
Call handler Lambda — Amazon Connect contact flow integration.

Phase 0: Returns a stub response so Connect doesn't error during setup.
Phase 1: Will implement full conversation management with session state.

Connect invokes this synchronously. Event shape:
  {
    "Details": {
      "ContactData": {
        "ContactId": "...",
        "CustomerEndpoint": { "Address": "+61412345678" },
        "SystemEndpoint": { "Address": "+61298001234" }
      },
      "Parameters": {
        "action": "start_session" | "process_input" | "end_session",
        "user_input": "...",
        "session_id": "..."
      }
    }
  }

Response shape (Connect reads this):
  {
    "response_text": "Thank you for calling. How can I help you today?",
    "session_id": "...",
    "action": "speak" | "transfer" | "end"
  }
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

import boto3
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared.logging_config import get_logger, get_tracer

logger = get_logger("call-handler")
tracer = get_tracer("call-handler")

_TENANTS_TABLE = os.environ.get("TENANTS_TABLE", "")
_CALL_SESSIONS_TABLE = os.environ.get("CALL_SESSIONS_TABLE", "")
_PHONE_MAPPINGS_TABLE = os.environ.get("PHONE_MAPPINGS_TABLE", "")
_SESSION_TTL_SECONDS = 7200  # 2 hours


@logger.inject_lambda_context
@tracer.capture_lambda_handler
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Connect contact flow entry point."""
    details = event.get("Details", {})
    contact_data = details.get("ContactData", {})
    parameters = details.get("Parameters", {})

    contact_id: str = contact_data.get("ContactId", "unknown")
    action: str = parameters.get("action", "start_session")
    session_id: str = parameters.get("session_id", "") or str(uuid.uuid4())
    user_input: str = parameters.get("user_input", "")

    system_phone: str = (
        contact_data.get("SystemEndpoint", {}).get("Address", "")
    )

    # Resolve tenant from phone number mapping
    tenant_id = _resolve_tenant(system_phone)

    logger.info(
        "call_handler_invoked",
        tenant_id=tenant_id,
        contact_id=contact_id,
        action=action,
        session_id=session_id,
        system_phone=system_phone,
    )

    if action == "start_session":
        return _handle_start_session(contact_id, session_id, tenant_id)
    elif action == "process_input":
        return _handle_process_input(contact_id, session_id, user_input, tenant_id)
    elif action == "end_session":
        return _handle_end_session(contact_id, session_id, tenant_id)
    else:
        logger.warning(
            "call_handler_unknown_action",
            tenant_id=tenant_id,
            contact_id=contact_id,
            action=action,
        )
        return {
            "response_text": "I'm sorry, something went wrong. Please try again.",
            "session_id": session_id,
            "action": "speak",
        }


def _resolve_tenant(system_phone: str) -> str:
    """Look up tenant_id from PhoneNumberMappings table. Returns 'unknown_tenant' if not found."""
    if not system_phone or not _PHONE_MAPPINGS_TABLE:
        return "unknown_tenant"

    try:
        dynamodb = boto3.resource("dynamodb", region_name="ap-southeast-2")
        table = dynamodb.Table(_PHONE_MAPPINGS_TABLE)
        response = table.get_item(Key={"phone_number": system_phone})
        item = response.get("Item")
        if item:
            tenant_id: str = str(item.get("tenant_id", "unknown_tenant"))
            return tenant_id
    except Exception as exc:
        logger.warning(
            "tenant_resolution_failed",
            tenant_id="unknown_tenant",
            system_phone=system_phone,
            error=str(exc),
        )

    return "unknown_tenant"


def _handle_start_session(
    contact_id: str,
    session_id: str,
    tenant_id: str,
) -> dict[str, Any]:
    """Create a CallSessions record and return the greeting."""
    ttl = int(time.time()) + _SESSION_TTL_SECONDS

    session_item: dict[str, Any] = {
        "session_id": session_id,
        "contact_id": contact_id,
        "tenant_id": tenant_id,
        "status": "active",
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "ttl": ttl,
    }

    if _CALL_SESSIONS_TABLE:
        try:
            dynamodb = boto3.resource("dynamodb", region_name="ap-southeast-2")
            table = dynamodb.Table(_CALL_SESSIONS_TABLE)
            table.put_item(Item=session_item)
            logger.info(
                "call_session_created",
                tenant_id=tenant_id,
                session_id=session_id,
                contact_id=contact_id,
                ttl=ttl,
            )
        except Exception as exc:
            logger.warning(
                "call_session_write_failed",
                tenant_id=tenant_id,
                session_id=session_id,
                error=str(exc),
            )

    greeting = "Thank you for calling. How can I help you today?"

    logger.info(
        "start_session_response",
        tenant_id=tenant_id,
        session_id=session_id,
        contact_id=contact_id,
    )

    return {
        "response_text": greeting,
        "session_id": session_id,
        "action": "speak",
    }


def _handle_process_input(
    contact_id: str,
    session_id: str,
    user_input: str,
    tenant_id: str,
) -> dict[str, Any]:
    """Phase 0 stub: log input and return holding message."""
    logger.info(
        "process_input_received",
        tenant_id=tenant_id,
        session_id=session_id,
        contact_id=contact_id,
        user_input_length=len(user_input),
        # Avoid logging raw PII; log length only in Phase 0
    )

    return {
        "response_text": (
            "I heard you, but I'm still being set up. "
            "Please call back soon."
        ),
        "session_id": session_id,
        "action": "speak",
    }


def _handle_end_session(
    contact_id: str,
    session_id: str,
    tenant_id: str,
) -> dict[str, Any]:
    """Mark session as closed in DynamoDB."""
    if _CALL_SESSIONS_TABLE:
        try:
            dynamodb = boto3.resource("dynamodb", region_name="ap-southeast-2")
            table = dynamodb.Table(_CALL_SESSIONS_TABLE)
            table.update_item(
                Key={"session_id": session_id},
                UpdateExpression="SET #s = :s, updated_at = :t",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":s": "closed",
                    ":t": _now_iso(),
                },
            )
            logger.info(
                "call_session_closed",
                tenant_id=tenant_id,
                session_id=session_id,
                contact_id=contact_id,
            )
        except Exception as exc:
            logger.warning(
                "call_session_close_failed",
                tenant_id=tenant_id,
                session_id=session_id,
                error=str(exc),
            )

    return {
        "response_text": "Thank you for calling. Goodbye!",
        "session_id": session_id,
        "action": "end",
    }


def _now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    from datetime import datetime, timezone
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
