#!/usr/bin/env bash
set -euo pipefail

# Usage:
#   ./scripts/swap-model.sh dev MODEL=anthropic.claude-haiku-4-5-20251001
#   ./scripts/swap-model.sh dev MODEL=anthropic.claude-haiku-4-5-20251001 TENANT=pizza_demo

ENV=${1:-dev}
REGION="ap-southeast-2"
MODEL=""
TENANT=""

# Parse key=value args
for arg in "${@:2}"; do
  key="${arg%%=*}"
  val="${arg#*=}"
  case "$key" in
    MODEL) MODEL="$val" ;;
    TENANT) TENANT="$val" ;;
  esac
done

if [ -z "$MODEL" ]; then
  echo "ERROR: MODEL is required. Example: ./scripts/swap-model.sh dev MODEL=anthropic.claude-haiku-4-5-20251001"
  exit 1
fi

if [ -n "$TENANT" ]; then
  echo "==> Swapping model for tenant '$TENANT' to: $MODEL"
  # Update the model_id field in DynamoDB directly
  TENANTS_TABLE="orderbot-tenants-$ENV"
  aws dynamodb update-item \
    --table-name "$TENANTS_TABLE" \
    --key "{\"tenant_id\": {\"S\": \"$TENANT\"}}" \
    --update-expression "SET model_id = :m, updated_at = :t" \
    --expression-attribute-values "{\":m\": {\"S\": \"$MODEL\"}, \":t\": {\"S\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\"}}" \
    --region "$REGION"
  echo "  --> Tenant '$TENANT' will use model: $MODEL (other tenants unchanged)"
else
  echo "==> Swapping DEFAULT model to: $MODEL (all tenants without override)"
  SSM_KEY="/orderbot/$ENV/default_model_id"
  aws ssm put-parameter \
    --name "$SSM_KEY" \
    --value "$MODEL" \
    --type String \
    --overwrite \
    --region "$REGION"
  echo "  --> SSM $SSM_KEY updated to: $MODEL"
  echo "  Note: warm Lambda instances keep the old model until cold start (up to ~15 min)"
fi

# Run smoke test to confirm
SMOKE_TENANT="${TENANT:-pizza_demo}"
echo "==> Running smoke test for tenant '$SMOKE_TENANT'..."
FUNCTION_NAME="orderbot-smoke-test-$ENV"
aws lambda invoke \
  --function-name "$FUNCTION_NAME" \
  --region "$REGION" \
  --payload "{\"tenant_id\": \"$SMOKE_TENANT\"}" \
  --cli-binary-format raw-in-base64-out \
  /tmp/smoke_response.json

jq . /tmp/smoke_response.json
MODEL_USED=$(jq -r '.model_id' /tmp/smoke_response.json)
echo ""
echo "==> Smoke test complete. Model used: $MODEL_USED"
