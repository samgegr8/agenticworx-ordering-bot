#!/usr/bin/env bash
set -euo pipefail

ENV=${1:-dev}
REGION="ap-southeast-2"
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)

echo "==> Deploying OrderBot AU to environment: $ENV (account: $ACCOUNT_ID)"

# 1. core-stack (CloudFormation, no SAM)
echo "==> [1/4] Deploying core-stack..."
aws cloudformation deploy \
  --template-file infra/templates/core-stack.yaml \
  --stack-name "orderbot-core-$ENV" \
  --parameter-overrides file://infra/parameters/$ENV.json \
  --capabilities CAPABILITY_NAMED_IAM \
  --region $REGION \
  --no-fail-on-empty-changeset

# 2. lambda-stack (SAM)
echo "==> [2/4] Building and deploying lambda-stack..."
sam build --config-env $ENV --config-file infra/samconfig.toml
sam deploy --config-env $ENV --config-file infra/samconfig.toml

# 3. connect-stack (placeholder)
echo "==> [3/4] Deploying connect-stack (placeholder)..."
aws cloudformation deploy \
  --template-file infra/templates/connect-stack.yaml \
  --stack-name "orderbot-connect-$ENV" \
  --parameter-overrides Environment=$ENV \
  --region $REGION \
  --no-fail-on-empty-changeset

# 4. monitoring-stack
echo "==> [4/4] Deploying monitoring-stack..."
aws cloudformation deploy \
  --template-file infra/templates/monitoring-stack.yaml \
  --stack-name "orderbot-monitoring-$ENV" \
  --parameter-overrides Environment=$ENV LambdaStackName=orderbot-lambda-$ENV AlertEmail=${ALERT_EMAIL:-ops@example.com} \
  --capabilities CAPABILITY_IAM \
  --region $REGION \
  --no-fail-on-empty-changeset

echo "==> All stacks deployed successfully."
echo "Next: run 'make seed-tenants ENV=$ENV' to load example tenant configs."
