#!/usr/bin/env bash
set -euo pipefail

ENV=${1:-dev}
REGION="ap-southeast-2"
FUNCTION_NAME="orderbot-menu-loader-$ENV"

echo "==> Seeding tenants for environment: $ENV"

for config_file in configs/pizza_demo.json configs/indian_demo.json configs/thai_demo.json; do
  tenant_id=$(jq -r '.tenant_id' "$config_file")
  echo "  --> Seeding tenant: $tenant_id from $config_file"

  payload=$(jq -n \
    --arg action "upsert_config" \
    --arg tenant_id "$tenant_id" \
    --slurpfile config "$config_file" \
    '{"action": $action, "tenant_id": $tenant_id, "config": $config[0]}')

  result=$(aws lambda invoke \
    --function-name "$FUNCTION_NAME" \
    --region "$REGION" \
    --payload "$payload" \
    --cli-binary-format raw-in-base64-out \
    /tmp/seed_response.json)

  status=$(jq -r '.status' /tmp/seed_response.json)
  if [ "$status" != "ok" ]; then
    echo "  ERROR: Failed to seed $tenant_id"
    cat /tmp/seed_response.json
    exit 1
  fi
  echo "  --> $tenant_id seeded successfully"
done

echo "==> All tenants seeded. Run 'make smoke ENV=$ENV TENANT=pizza_demo' to verify."
