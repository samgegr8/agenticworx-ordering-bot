# OrderBot AU

OrderBot AU is a multi-tenant AI phone ordering system for Australian restaurants, built on Amazon Connect + Amazon Bedrock. It takes phone orders in natural language, handles menu questions and upsells, and delivers confirmed orders via SMS, email, or webhook.

## Architecture overview

Four CloudFormation/SAM stacks, deployed in order:

| Stack | Type | Purpose |
|---|---|---|
| `orderbot-core-{env}` | CloudFormation | DynamoDB tables, SSM parameters, IAM roles, S3 bucket |
| `orderbot-lambda-{env}` | SAM | smoke-test, call-handler, menu-loader Lambdas + shared layer |
| `orderbot-connect-{env}` | CloudFormation | Amazon Connect instance, contact flows, phone number claim |
| `orderbot-monitoring-{env}` | CloudFormation | CloudWatch dashboards, alarms, SNS alert email |

## Prerequisites

- AWS account with Bedrock model access enabled for your chosen model family (request via AWS console → Bedrock → Model access)
- Amazon Connect instance created (or use an existing one)
- Python 3.12
- AWS SAM CLI (`brew install aws-sam-cli`)
- AWS CLI v2 configured with a profile that has admin access to the target account
- `jq` installed (used by seed and swap-model scripts)

## Quick start

```bash
# 1. Install local dev dependencies
make bootstrap

# 2. Deploy all four stacks to dev
make deploy ENV=dev

# 3. Load the three example restaurant configs into DynamoDB
make seed-tenants ENV=dev

# 4. Confirm end-to-end Bedrock connectivity
make smoke ENV=dev TENANT=pizza_demo
```

The smoke test prints a JSON response including `model_id`, `latency_ms`, `input_tokens`, `output_tokens`, `estimated_cost_aud`, and the first 200 chars of the model reply. A `"status": "ok"` confirms the pipeline is working.

## Model switching

### Flip the default model for all tenants

```bash
make swap-model ENV=dev MODEL=anthropic.claude-haiku-4-5-20251001
```

This updates SSM `/orderbot/dev/default_model_id`. Warm Lambda instances keep the old model for up to ~15 minutes (until cold start). The script runs a smoke test automatically after the switch.

### Override the model for a single tenant

```bash
make swap-model-tenant ENV=dev TENANT=pizza_demo MODEL=anthropic.claude-sonnet-4-20250514
```

This writes `model_id` directly into the tenant's DynamoDB row. The per-tenant override takes precedence over SSM for that tenant only.

See [docs/MODEL_SWITCHING.md](docs/MODEL_SWITCHING.md) for the full two-level override system and capability matrix.

## Directory structure

```
ordering-bot/
├── configs/                  Example BusinessConfig JSONs (pizza_demo, indian_demo, thai_demo)
├── docs/                     Architecture, deployment, and model switching docs
├── infra/
│   ├── parameters/           Per-environment CFN parameter files (dev.json, prod.json)
│   ├── samconfig.toml        SAM deploy configuration
│   └── templates/            CloudFormation YAML templates for all four stacks
├── lambdas/
│   ├── call-handler/         Amazon Connect contact flow Lambda (Phase 0 stub)
│   ├── menu-loader/          Admin Lambda for menu CRUD (upsert_config, load_from_s3)
│   ├── shared/               Lambda Layer: config_loader, model_provider, prompt_builder,
│   │                           logging_config, ddb_helpers
│   └── smoke-test/           Bedrock connectivity smoke test Lambda
├── prompts/                  Jinja2 system prompt templates (base.j2, pizza.j2, ...)
├── schemas/                  JSON schemas for BusinessConfig and menu items
├── scripts/
│   ├── deploy.sh             Deploy all four stacks in order
│   ├── seed-tenants.sh       Load example configs via menu-loader Lambda
│   └── swap-model.sh         Swap default or per-tenant model + run smoke test
├── tests/                    pytest unit and integration tests
├── Makefile                  All common targets (bootstrap, deploy, test, lint, smoke, ...)
└── README.md                 This file
```

## Development

### Running tests locally

```bash
# Full test suite with coverage
make test

# Lint (ruff + mypy --strict)
make lint

# Auto-format
make fmt
```

Tests live in `tests/`. Set `PYTHONPATH=lambdas/shared:lambdas` so imports resolve without installing the layer. Use `moto` to mock DynamoDB and `pytest-mock` to mock Bedrock calls.

### Adding a new restaurant type

1. Create `prompts/{type}.j2` (copy `prompts/base.j2` as starting point).
2. Add a sample config JSON to `configs/{type}_demo.json` following the `BusinessConfig` schema.
3. Create a DynamoDB seed entry: `make seed-tenants ENV=dev` picks up any JSON in `configs/`.
4. Run `make smoke ENV=dev TENANT={type}_demo` to validate end-to-end.

No code changes are required — `PromptBuilder` auto-selects the template by `business_type`.

## Phase roadmap

| Phase | Status | Description |
|---|---|---|
| 0 | In progress | Foundation: shared layer, smoke test, menu-loader admin, call-handler stub, four-stack infra |
| 1 | Planned | Full Connect integration: session state, Bedrock conversation loop, order capture, SMS/email delivery |
| 2 | Planned | Admin portal: web UI for menu management, analytics dashboard, live call monitoring |
| 3 | Planned | Multi-language: automatic language detection, non-English prompt templates, translated order confirmations |
| 4 | Planned | Payments and POS: Stripe/Square integration, kitchen display webhook, loyalty points |
