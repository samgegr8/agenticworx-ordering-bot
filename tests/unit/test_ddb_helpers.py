"""Unit tests for ddb_helpers.py"""
from __future__ import annotations

import decimal
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from shared.ddb_helpers import (
    decimal_to_float,
    float_to_decimal,
    get_item,
    paginated_query,
    put_item,
    update_item,
)
import shared.ddb_helpers as ddb_helpers_mod


# ── decimal_to_float ──────────────────────────────────────────────────────────

class TestDecimalToFloat:
    def test_integer_decimal(self) -> None:
        assert decimal_to_float(decimal.Decimal("5")) == 5
        assert isinstance(decimal_to_float(decimal.Decimal("5")), int)

    def test_fractional_decimal(self) -> None:
        result = decimal_to_float(decimal.Decimal("3.14"))
        assert isinstance(result, float)
        assert abs(result - 3.14) < 0.001

    def test_nested_dict(self) -> None:
        inp: dict[str, Any] = {"price": decimal.Decimal("19.90"), "qty": decimal.Decimal("2")}
        out = decimal_to_float(inp)
        assert out == {"price": 19.9, "qty": 2}

    def test_nested_list(self) -> None:
        inp: list[Any] = [decimal.Decimal("1"), decimal.Decimal("2.5")]
        out = decimal_to_float(inp)
        assert out == [1, 2.5]

    def test_deeply_nested(self) -> None:
        inp: dict[str, Any] = {"a": {"b": [decimal.Decimal("7")]}}
        assert decimal_to_float(inp) == {"a": {"b": [7]}}

    def test_passthrough_non_decimal(self) -> None:
        assert decimal_to_float("hello") == "hello"
        assert decimal_to_float(42) == 42
        assert decimal_to_float(None) is None


# ── float_to_decimal ──────────────────────────────────────────────────────────

class TestFloatToDecimal:
    def test_float(self) -> None:
        result = float_to_decimal(3.14)
        assert isinstance(result, decimal.Decimal)
        assert result == decimal.Decimal("3.14")

    def test_nested_dict(self) -> None:
        inp: dict[str, Any] = {"price": 9.99}
        out = float_to_decimal(inp)
        assert out == {"price": decimal.Decimal("9.99")}

    def test_nested_list(self) -> None:
        inp: list[Any] = [1.5, 2.5]
        out = float_to_decimal(inp)
        assert out == [decimal.Decimal("1.5"), decimal.Decimal("2.5")]

    def test_roundtrip(self) -> None:
        original = {"price": 19.9, "qty": 2.0}
        roundtripped = decimal_to_float(float_to_decimal(original))
        assert abs(roundtripped["price"] - 19.9) < 0.001  # type: ignore[operator]

    def test_passthrough_non_float(self) -> None:
        assert float_to_decimal("str") == "str"
        assert float_to_decimal(5) == 5


# ── get_item ──────────────────────────────────────────────────────────────────

class TestGetItem:
    def _make_table_mock(self, item: dict[str, Any] | None) -> MagicMock:
        table = MagicMock()
        table.get_item.return_value = {"Item": item} if item else {}
        resource = MagicMock()
        resource.Table.return_value = table
        return resource

    @patch("shared.ddb_helpers._ddb_resource", {})
    @patch("shared.ddb_helpers.boto3")
    def test_returns_item(self, mock_boto3: MagicMock) -> None:
        expected = {"tenant_id": "t1", "name": "Test"}
        mock_boto3.resource.return_value = self._make_table_mock(expected)
        result = get_item("my-table", {"tenant_id": "t1"})
        assert result == expected

    @patch("shared.ddb_helpers._ddb_resource", {})
    @patch("shared.ddb_helpers.boto3")
    def test_returns_none_when_missing(self, mock_boto3: MagicMock) -> None:
        mock_boto3.resource.return_value = self._make_table_mock(None)
        result = get_item("my-table", {"tenant_id": "ghost"})
        assert result is None


# ── put_item ──────────────────────────────────────────────────────────────────

class TestPutItem:
    @patch("shared.ddb_helpers._ddb_resource", {})
    @patch("shared.ddb_helpers.boto3")
    def test_converts_floats_before_write(self, mock_boto3: MagicMock) -> None:
        table = MagicMock()
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        put_item("my-table", {"price": 9.99, "tenant_id": "t1"})

        call_kwargs = table.put_item.call_args[1]
        written_item = call_kwargs["Item"]
        assert isinstance(written_item["price"], decimal.Decimal)
        assert written_item["tenant_id"] == "t1"


# ── update_item ───────────────────────────────────────────────────────────────

class TestUpdateItem:
    @patch("shared.ddb_helpers._ddb_resource", {})
    @patch("shared.ddb_helpers.boto3")
    def test_builds_set_expression(self, mock_boto3: MagicMock) -> None:
        table = MagicMock()
        table.update_item.return_value = {"Attributes": {"status": "confirmed"}}
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        result = update_item("orders", {"tenant_id": "t1", "order_id": "o1"}, {"status": "confirmed"})

        assert result == {"status": "confirmed"}
        call_kwargs = table.update_item.call_args[1]
        assert "SET" in call_kwargs["UpdateExpression"]
        assert call_kwargs["ReturnValues"] == "ALL_NEW"

    @patch("shared.ddb_helpers._ddb_resource", {})
    @patch("shared.ddb_helpers.boto3")
    def test_empty_updates_returns_early(self, mock_boto3: MagicMock) -> None:
        table = MagicMock()
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        result = update_item("orders", {"tenant_id": "t1"}, {})
        assert result == {}
        table.update_item.assert_not_called()


# ── paginated_query ───────────────────────────────────────────────────────────

class TestPaginatedQuery:
    @patch("shared.ddb_helpers._ddb_resource", {})
    @patch("shared.ddb_helpers.boto3")
    def test_single_page(self, mock_boto3: MagicMock) -> None:
        table = MagicMock()
        table.query.return_value = {"Items": [{"tenant_id": "t1", "order_id": "o1"}]}
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        result = paginated_query("orders", "tenant_id", "t1")
        assert len(result) == 1
        assert result[0]["order_id"] == "o1"

    @patch("shared.ddb_helpers._ddb_resource", {})
    @patch("shared.ddb_helpers.boto3")
    def test_multi_page(self, mock_boto3: MagicMock) -> None:
        table = MagicMock()
        table.query.side_effect = [
            {"Items": [{"order_id": "o1"}], "LastEvaluatedKey": {"order_id": "o1"}},
            {"Items": [{"order_id": "o2"}]},
        ]
        resource = MagicMock()
        resource.Table.return_value = table
        mock_boto3.resource.return_value = resource

        result = paginated_query("orders", "tenant_id", "t1")
        assert len(result) == 2
        assert table.query.call_count == 2
