"""DynamoDB helpers: serialisation, pagination, transact helpers."""
from __future__ import annotations

import decimal
from typing import Any

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer  # noqa: F401

# ---------------------------------------------------------------------------
# Module-level resource cache keyed by region
# ---------------------------------------------------------------------------

_ddb_resource: dict[str, Any] = {}


def _get_resource(region: str) -> Any:
    """Return a cached boto3 DynamoDB resource for *region*."""
    if region not in _ddb_resource:
        _ddb_resource[region] = boto3.resource("dynamodb", region_name=region)
    return _ddb_resource[region]


# ---------------------------------------------------------------------------
# Decimal / float conversion
# ---------------------------------------------------------------------------


def decimal_to_float(obj: Any) -> Any:
    """Recursively convert :class:`decimal.Decimal` values to ``int`` or ``float``.

    DynamoDB stores all numbers as Decimal; this helper makes them JSON-safe.
    """
    if isinstance(obj, decimal.Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    if isinstance(obj, dict):
        return {k: decimal_to_float(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [decimal_to_float(v) for v in obj]
    return obj


def float_to_decimal(obj: Any) -> Any:
    """Recursively convert ``float`` values to :class:`decimal.Decimal`.

    DynamoDB rejects Python ``float``; use this before any write operation.
    """
    if isinstance(obj, float):
        return decimal.Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: float_to_decimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [float_to_decimal(v) for v in obj]
    return obj


# ---------------------------------------------------------------------------
# CRUD wrappers
# ---------------------------------------------------------------------------


def get_item(
    table_name: str,
    key: dict[str, Any],
    region: str = "ap-southeast-2",
) -> dict[str, Any] | None:
    """Fetch a single item by primary key; returns ``None`` if not found."""
    resource = _get_resource(region)
    table = resource.Table(table_name)
    response: dict[str, Any] = table.get_item(Key=key)
    item: dict[str, Any] | None = response.get("Item")
    return item


def put_item(
    table_name: str,
    item: dict[str, Any],
    region: str = "ap-southeast-2",
) -> None:
    """Write *item* to DynamoDB, converting floats to Decimal first."""
    resource = _get_resource(region)
    table = resource.Table(table_name)
    safe_item: dict[str, Any] = float_to_decimal(item)  # type: ignore[assignment]
    table.put_item(Item=safe_item)


def update_item(
    table_name: str,
    key: dict[str, Any],
    updates: dict[str, Any],
    region: str = "ap-southeast-2",
) -> dict[str, Any]:
    """Update attributes in *updates* dict for the item identified by *key*.

    Builds a SET UpdateExpression dynamically and returns the updated attributes.
    """
    if not updates:
        return {}

    resource = _get_resource(region)
    table = resource.Table(table_name)

    # Build "SET #n0 = :v0, #n1 = :v1, ..."
    set_parts: list[str] = []
    expr_attr_names: dict[str, str] = {}
    expr_attr_values: dict[str, Any] = {}

    for idx, (attr, value) in enumerate(updates.items()):
        name_token = f"#n{idx}"
        value_token = f":v{idx}"
        set_parts.append(f"{name_token} = {value_token}")
        expr_attr_names[name_token] = attr
        expr_attr_values[value_token] = float_to_decimal(value)

    update_expr = "SET " + ", ".join(set_parts)

    response: dict[str, Any] = table.update_item(
        Key=key,
        UpdateExpression=update_expr,
        ExpressionAttributeNames=expr_attr_names,
        ExpressionAttributeValues=expr_attr_values,
        ReturnValues="ALL_NEW",
    )
    attributes: dict[str, Any] = response.get("Attributes", {})
    return decimal_to_float(attributes)  # type: ignore[return-value]


def query_items(
    table_name: str,
    pk_name: str,
    pk_value: str,
    sk_prefix: str | None = None,
    index_name: str | None = None,
    limit: int = 100,
    region: str = "ap-southeast-2",
) -> list[dict[str, Any]]:
    """Query up to *limit* items matching *pk_value*, with optional SK prefix and GSI.

    Parameters
    ----------
    sk_prefix:
        When provided, adds a ``begins_with`` condition on the sort key.
        The sort key attribute name is inferred from the table/index schema at
        runtime via ``key_schema`` — pass ``None`` if no SK filter is needed.
    index_name:
        Name of a GSI/LSI to query instead of the base table.
    """
    from boto3.dynamodb.conditions import Key  # local import avoids top-level stubs

    resource = _get_resource(region)
    table = resource.Table(table_name)

    key_condition = Key(pk_name).eq(pk_value)

    if sk_prefix is not None:
        # Determine the sort key name from the active index schema
        if index_name is not None:
            gsi_list: list[dict[str, Any]] = table.global_secondary_indexes or []
            lsi_list: list[dict[str, Any]] = table.local_secondary_indexes or []
            all_indexes = gsi_list + lsi_list
            sk_name: str | None = None
            for idx in all_indexes:
                if idx.get("IndexName") == index_name:
                    for ks in idx.get("KeySchema", []):
                        if ks.get("KeyType") == "RANGE":
                            sk_name = str(ks["AttributeName"])
            if sk_name is None:
                raise ValueError(
                    f"Could not determine sort key for index '{index_name}'"
                )
        else:
            sk_name = None
            for ks in table.key_schema:
                if ks.get("KeyType") == "RANGE":
                    sk_name = str(ks["AttributeName"])
            if sk_name is None:
                raise ValueError(
                    "Table has no sort key; cannot apply sk_prefix filter."
                )
        key_condition = key_condition & Key(sk_name).begins_with(sk_prefix)

    kwargs: dict[str, Any] = {
        "KeyConditionExpression": key_condition,
        "Limit": limit,
    }
    if index_name is not None:
        kwargs["IndexName"] = index_name

    response: dict[str, Any] = table.query(**kwargs)
    items: list[dict[str, Any]] = response.get("Items", [])
    return decimal_to_float(items)  # type: ignore[return-value]


def paginated_query(
    table_name: str,
    pk_name: str,
    pk_value: str,
    region: str = "ap-southeast-2",
) -> list[dict[str, Any]]:
    """Query all items for *pk_value*, auto-paginating until the table is exhausted."""
    from boto3.dynamodb.conditions import Key  # local import avoids top-level stubs

    resource = _get_resource(region)
    table = resource.Table(table_name)

    key_condition = Key(pk_name).eq(pk_value)
    all_items: list[dict[str, Any]] = []
    last_evaluated_key: dict[str, Any] | None = None

    while True:
        kwargs: dict[str, Any] = {"KeyConditionExpression": key_condition}
        if last_evaluated_key is not None:
            kwargs["ExclusiveStartKey"] = last_evaluated_key

        response: dict[str, Any] = table.query(**kwargs)
        page_items: list[dict[str, Any]] = response.get("Items", [])
        all_items.extend(decimal_to_float(page_items))  # type: ignore[arg-type]

        last_evaluated_key = response.get("LastEvaluatedKey")
        if last_evaluated_key is None:
            break

    return all_items
