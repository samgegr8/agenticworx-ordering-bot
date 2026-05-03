"""Unit tests for config_loader.py"""
from __future__ import annotations

import decimal
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import shared.config_loader as config_loader
from shared.config_loader import (
    BusinessConfig,
    ConfigNotFoundError,
    MenuCategory,
    MenuItem,
    _decimal_to_python,
    invalidate_cache,
    load_config,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

MINIMAL_CATEGORY = {
    "id": "mains",
    "name": "Mains",
    "items": [
        {
            "id": "margherita",
            "name": "Margherita",
            "price_aud": 16.0,
        }
    ],
}

MINIMAL_CONFIG: dict[str, Any] = {
    "tenant_id": "pizza_demo",
    "business_name": "Tony's Pizza",
    "business_type": "pizza",
    "menu": [MINIMAL_CATEGORY],
}


def _make_ddb_item(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a DynamoDB-style item (may contain Decimals)."""
    item: dict[str, Any] = {
        **MINIMAL_CONFIG,
        "price_aud": decimal.Decimal("16.00"),
    }
    if overrides:
        item.update(overrides)
    return item


# ── _decimal_to_python ────────────────────────────────────────────────────────

class TestDecimalToPython:
    def test_integer_decimal(self) -> None:
        assert _decimal_to_python(decimal.Decimal("3")) == 3
        assert isinstance(_decimal_to_python(decimal.Decimal("3")), int)

    def test_float_decimal(self) -> None:
        result = _decimal_to_python(decimal.Decimal("3.5"))
        assert isinstance(result, float)

    def test_dict(self) -> None:
        inp: dict[str, Any] = {"x": decimal.Decimal("1")}
        assert _decimal_to_python(inp) == {"x": 1}

    def test_list(self) -> None:
        inp: list[Any] = [decimal.Decimal("2"), "hello"]
        assert _decimal_to_python(inp) == [2, "hello"]

    def test_passthrough(self) -> None:
        assert _decimal_to_python("str") == "str"
        assert _decimal_to_python(None) is None


# ── BusinessConfig validation ─────────────────────────────────────────────────

class TestBusinessConfig:
    def test_minimal_valid(self) -> None:
        config = BusinessConfig.model_validate(MINIMAL_CONFIG)
        assert config.tenant_id == "pizza_demo"
        assert config.timezone == "Australia/Sydney"
        assert config.languages == ["en-AU"]
        assert config.model_id is None

    def test_defaults(self) -> None:
        config = BusinessConfig.model_validate(MINIMAL_CONFIG)
        assert config.order_delivery_method == "sms"
        assert config.model_temperature == 0.3
        assert config.feature_flags == {}

    def test_menu_structure(self) -> None:
        config = BusinessConfig.model_validate(MINIMAL_CONFIG)
        assert len(config.menu) == 1
        assert config.menu[0].name == "Mains"
        assert config.menu[0].items[0].price_aud == 16.0

    def test_model_id_override(self) -> None:
        data = {**MINIMAL_CONFIG, "model_id": "anthropic.claude-haiku-4-5-20251001"}
        config = BusinessConfig.model_validate(data)
        assert config.model_id == "anthropic.claude-haiku-4-5-20251001"

    def test_menu_item_defaults(self) -> None:
        item = MenuItem(id="x", name="X", price_aud=10.0)
        assert item.aliases == []
        assert item.dietary_flags == []
        assert item.available is True


# ── load_config ───────────────────────────────────────────────────────────────

class TestLoadConfig:
    def setup_method(self) -> None:
        # Clear the module-level cache before each test
        config_loader._config_cache.clear()

    @patch("shared.config_loader.boto3")
    def test_loads_from_ddb(self, mock_boto3: MagicMock) -> None:
        table = MagicMock()
        table.get_item.return_value = {"Item": MINIMAL_CONFIG}
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        config = load_config("pizza_demo", "orderbot-tenants-dev")
        assert config.tenant_id == "pizza_demo"
        assert config.business_name == "Tony's Pizza"

    @patch("shared.config_loader.boto3")
    def test_caches_on_second_call(self, mock_boto3: MagicMock) -> None:
        table = MagicMock()
        table.get_item.return_value = {"Item": MINIMAL_CONFIG}
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        load_config("pizza_demo", "orderbot-tenants-dev")
        load_config("pizza_demo", "orderbot-tenants-dev")

        # DynamoDB should only be hit once
        assert table.get_item.call_count == 1

    @patch("shared.config_loader.boto3")
    def test_raises_config_not_found(self, mock_boto3: MagicMock) -> None:
        table = MagicMock()
        table.get_item.return_value = {}  # no "Item" key
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        with pytest.raises(ConfigNotFoundError) as exc_info:
            load_config("ghost_tenant", "orderbot-tenants-dev")

        assert "ghost_tenant" in str(exc_info.value)
        assert exc_info.value.tenant_id == "ghost_tenant"

    @patch("shared.config_loader.boto3")
    def test_converts_decimals(self, mock_boto3: MagicMock) -> None:
        item: dict[str, Any] = {
            **MINIMAL_CONFIG,
            "model_temperature": decimal.Decimal("0.5"),
        }
        table = MagicMock()
        table.get_item.return_value = {"Item": item}
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        config = load_config("pizza_demo", "orderbot-tenants-dev")
        assert isinstance(config.model_temperature, float)
        assert abs(config.model_temperature - 0.5) < 0.001


# ── invalidate_cache ──────────────────────────────────────────────────────────

class TestInvalidateCache:
    def setup_method(self) -> None:
        config_loader._config_cache.clear()

    @patch("shared.config_loader.boto3")
    def test_forces_reload(self, mock_boto3: MagicMock) -> None:
        table = MagicMock()
        table.get_item.return_value = {"Item": MINIMAL_CONFIG}
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        load_config("pizza_demo", "table")
        invalidate_cache("pizza_demo")
        load_config("pizza_demo", "table")

        # DynamoDB hit twice after invalidation
        assert table.get_item.call_count == 2

    def test_invalidate_unknown_tenant_is_safe(self) -> None:
        # Should not raise even if tenant was never cached
        invalidate_cache("nonexistent_tenant")
