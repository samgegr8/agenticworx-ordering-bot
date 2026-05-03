# Deployment Runbook

## AWS account prerequisites checklist

Before running any deploy command, confirm these are in place:

- [ ] **Bedrock model access** — Go to AWS Console → Amazon Bedrock → Model access → Request access for Claude Sonnet 4 (and any other models you plan to use). Access is per-region; enable in `ap-southeast-2`.
- [ ] **Amazon Connect instance** — Create an instance in `ap-southeast-2` (or use an existing one). Note the instance ARN — you will need it for connect-stack parameters.
- [ ] **SES production access** — If using email order delivery (`order_delivery_method: email`), request SES production access. The sandbox restricts sending to verified addresses only.
- [ ] **SSM Parameter Store** — The core-stack creates the SSM parameters automatically on first deploy. No manual setup needed.
- [ ] **AWS CLI profile** — Run `aws sts get-caller-identity` to confirm the CLI is pointing at the correct account and region.
- [ ] **SAM CLI** — `sam --version` should return 1.100+ or higher.
- [ ] **jq** — `jq --version`. Required by seed and swap-model scripts.

## First-time setup

```bash
# 1. Clone the repo and install local dev tools
git clone <repo-url> ordering-bot
cd ordering-bot
make bootstrap

# 2. Review and update infra/parameters/dev.json
#    Set ConnectInstanceArn, AlertEmail, and any other environment-specific values
cat infra/parameters/dev.json

# 3. Deploy all four stacks
make deploy ENV=dev

# 4. Confirm the Tenants, CallSessions, and PhoneNumberMappings tables were created
aws dynamodb list-tables --region ap-southeast-2 --query 'TableNames[?starts_with(@, `orderbot`)]'

# 5. Confirm SSM parameters were created
aws ssm get-parameters-by-path --path /orderbot/dev/ --region ap-southeast-2

# 6. Load the three demo restaurant configs
make seed-tenants ENV=dev

# 7. Run the smoke test to confirm Bedrock is reachable
make smoke ENV=dev TENANT=pizza_demo
# Expect: {"status": "ok", "model_id": "anthropic.claude-sonnet-4-20250514", ...}

# 8. (Optional) Claim a phone number in the Connect console and associate
#    it with the OrderBot contact flow. Then update PhoneNumberMappings:
aws lambda invoke \
  --function-name orderbot-menu-loader-dev \
  --region ap-southeast-2 \
  --payload '{"action":"upsert_config","tenant_id":"pizza_demo","config":{...}}' \
  --cli-binary-format raw-in-base64-out \
  /tmp/loader_out.json
```

## Ongoing deployments

### Deploy changes to just one stack

```bash
# Lambda code changes only
sam build --config-env dev --config-file infra/samconfig.toml
sam deploy --config-env dev --config-file infra/samconfig.toml

# Core infrastructure changes (DynamoDB, IAM, SSM)
aws cloudformation deploy \
  --template-file infra/templates/core-stack.yaml \
  --stack-name orderbot-core-dev \
  --parameter-overrides file://infra/parameters/dev.json \
  --capabilities CAPABILITY_NAMED_IAM \
  --region ap-southeast-2

# Monitoring changes (alarms, dashboards)
aws cloudformation deploy \
  --template-file infra/templates/monitoring-stack.yaml \
  --stack-name orderbot-monitoring-dev \
  --parameter-overrides Environment=dev LambdaStackName=orderbot-lambda-dev AlertEmail=ops@example.com \
  --capabilities CAPABILITY_IAM \
  --region ap-southeast-2
```

### Deploy to prod

```bash
# Always deploy dev first, run smoke, then prod
make deploy ENV=dev
make smoke ENV=dev TENANT=pizza_demo
make deploy ENV=prod
make smoke ENV=prod TENANT=pizza_demo
```

### Update a tenant config without a full redeploy

```bash
# Edit configs/pizza_demo.json, then re-seed just that tenant
aws lambda invoke \
  --function-name orderbot-menu-loader-dev \
  --region ap-southeast-2 \
  --payload "$(jq -n --arg tid pizza_demo --slurpfile c configs/pizza_demo.json \
    '{"action":"upsert_config","tenant_id":$tid,"config":$c[0]}')" \
  --cli-binary-format raw-in-base64-out \
  /tmp/loader_out.json && jq . /tmp/loader_out.json
```

## Rollback procedure

### CloudFormation rollback

CloudFormation rolls back automatically on deploy failure. To trigger a manual rollback to the previous stable state:

```bash
# Check current stack status
aws cloudformation describe-stacks \
  --stack-name orderbot-lambda-dev \
  --query 'Stacks[0].StackStatus' \
  --region ap-southeast-2

# If stuck in UPDATE_ROLLBACK_FAILED, continue rollback
aws cloudformation continue-update-rollback \
  --stack-name orderbot-lambda-dev \
  --region ap-southeast-2
```

### Model rollback

If a model swap causes degraded quality or errors, roll back immediately:

```bash
# Revert the default model
make swap-model ENV=dev MODEL=anthropic.claude-sonnet-4-20250514

# Or revert a single tenant
make swap-model-tenant ENV=dev TENANT=pizza_demo MODEL=anthropic.claude-sonnet-4-20250514
```

The `swap-model.sh` script runs a smoke test automatically. Confirm `"status": "ok"` before considering the rollback complete.

## Troubleshooting

### Bedrock access denied

**Symptom:** Smoke test returns `"status": "error"` with `AccessDeniedException`.

**Cause:** Bedrock model access not enabled for the model in `ap-southeast-2`, or the Lambda execution role lacks `bedrock:InvokeModel` permission.

**Fix:**
1. Go to AWS Console → Bedrock → Model access and enable the model.
2. Check the Lambda execution role in IAM: it must have `bedrock:InvokeModel` on the model ARN.
3. Wait 1–2 minutes after enabling access before retrying.

```bash
# Confirm the role has Bedrock permissions
aws iam get-role-policy \
  --role-name orderbot-lambda-execution-dev \
  --policy-name BedrockPolicy \
  --query PolicyDocument
```

### Connect Lambda permission denied

**Symptom:** Connect contact flow logs show `AccessDenied` when invoking the call-handler Lambda.

**Cause:** Amazon Connect service principal is not granted `lambda:InvokeFunction` on the call-handler.

**Fix:** Add a resource-based policy to the Lambda:

```bash
aws lambda add-permission \
  --function-name orderbot-call-handler-dev \
  --statement-id AllowConnect \
  --action lambda:InvokeFunction \
  --principal connect.amazonaws.com \
  --source-arn arn:aws:connect:ap-southeast-2:ACCOUNT_ID:instance/INSTANCE_ID \
  --region ap-southeast-2
```

This should be handled automatically by the connect-stack template. If it was skipped, add it manually and then redeploy connect-stack to codify the change.

### DynamoDB throttling

**Symptom:** Lambda logs show `ProvisionedThroughputExceededException`.

**Cause:** All tables use on-demand billing, so this indicates an extremely high traffic burst or misconfigured table mode.

**Fix:**
1. Confirm the table billing mode is `PAY_PER_REQUEST`:

```bash
aws dynamodb describe-table \
  --table-name orderbot-tenants-dev \
  --query 'Table.BillingModeSummary.BillingMode' \
  --region ap-southeast-2
```

2. If the table was accidentally created in provisioned mode, update it:

```bash
aws dynamodb update-table \
  --table-name orderbot-tenants-dev \
  --billing-mode PAY_PER_REQUEST \
  --region ap-southeast-2
```

3. Check CloudWatch for a sustained traffic spike — if legitimate, on-demand will auto-scale within seconds. If caused by a runaway client, investigate and throttle the source.

### SSM parameter missing (model falls back to hardcoded default)

**Symptom:** Smoke test shows `model_id: anthropic.claude-sonnet-4-20250514` even after running `swap-model.sh`.

**Cause:** SSM parameter `/orderbot/dev/default_model_id` does not exist or the Lambda execution role lacks `ssm:GetParameter`.

**Fix:**

```bash
# Manually create the parameter
aws ssm put-parameter \
  --name /orderbot/dev/default_model_id \
  --value anthropic.claude-sonnet-4-20250514 \
  --type String \
  --region ap-southeast-2

# Confirm the Lambda role can read it
aws iam simulate-principal-policy \
  --policy-source-arn arn:aws:iam::ACCOUNT_ID:role/orderbot-lambda-execution-dev \
  --action-names ssm:GetParameter \
  --resource-arns arn:aws:ssm:ap-southeast-2:ACCOUNT_ID:parameter/orderbot/dev/default_model_id
```
