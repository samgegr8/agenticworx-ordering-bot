.DEFAULT_GOAL := help
ENV ?= dev
TENANT ?= pizza_demo
MODEL ?= au.anthropic.claude-sonnet-4-6
REGION := ap-southeast-2

.PHONY: help bootstrap build deploy test seed-tenants smoke swap-model swap-model-tenant lint fmt

help:
	@echo "OrderBot AU — Available targets:"
	@echo "  make bootstrap               Install dependencies"
	@echo "  make build                   SAM build"
	@echo "  make deploy ENV=dev          Deploy all stacks"
	@echo "  make test                    Run pytest with coverage"
	@echo "  make lint                    Run ruff + mypy"
	@echo "  make fmt                     Run ruff format"
	@echo "  make seed-tenants ENV=dev    Load example configs to DynamoDB"
	@echo "  make smoke ENV=dev TENANT=pizza_demo    Run smoke test Lambda"
	@echo "  make swap-model ENV=dev MODEL=...       Flip default model"
	@echo "  make swap-model-tenant ENV=dev TENANT=pizza_demo MODEL=...   Per-tenant swap"

bootstrap:
	pip install -r lambdas/shared/requirements.txt
	pip install pytest pytest-cov mypy ruff boto3-stubs[essential]
	@echo "Bootstrap complete. Configure AWS CLI profile before deploying."

build:
	sam build --config-env $(ENV) --config-file infra/samconfig.toml

deploy:
	@bash scripts/deploy.sh $(ENV)

test:
	pytest tests/ \
	  --cov=lambdas/shared \
	  --cov-report=term-missing \
	  --cov-fail-under=80 \
	  --cov-config=.coveragerc \
	  -v

lint:
	ruff check lambdas/
	mypy lambdas/shared/ --strict --ignore-missing-imports

fmt:
	ruff format lambdas/

seed-tenants:
	@bash scripts/seed-tenants.sh $(ENV)

smoke:
	@echo "==> Running smoke test: ENV=$(ENV) TENANT=$(TENANT)"
	@aws lambda invoke \
	  --function-name orderbot-smoke-test-$(ENV) \
	  --region $(REGION) \
	  --payload '{"tenant_id": "$(TENANT)"}' \
	  --cli-binary-format raw-in-base64-out \
	  /tmp/smoke_out.json && jq . /tmp/smoke_out.json

swap-model:
	@bash scripts/swap-model.sh $(ENV) MODEL=$(MODEL)

swap-model-tenant:
	@bash scripts/swap-model.sh $(ENV) MODEL=$(MODEL) TENANT=$(TENANT)
