# Model Switching

## Two-level override system

Resolution order for every invocation:

```
┌─────────────────────────────────────────────────────────────────────┐
│  get_provider(tenant_id, tenant_model_override, task)               │
│                                                                     │
│  1. Per-tenant DynamoDB override (tenant_model_override != None)    │
│     └─► DynamoDB: Tenants[tenant_id].model_id                      │
│         Set by: make swap-model-tenant TENANT=pizza_demo MODEL=...  │
│         Scope:  this tenant only                                    │
│                                                                     │
│  2. SSM environment default (no per-tenant override)                │
│     └─► SSM: /orderbot/{env}/default_model_id                      │
│         Set by: make swap-model MODEL=...                           │
│         Scope:  all tenants without a DynamoDB override             │
│                                                                     │
│  3. Hardcoded fallback (SSM parameter missing or inaccessible)      │
│     └─► anthropic.claude-sonnet-4-20250514                         │
└─────────────────────────────────────────────────────────────────────┘
```

**Task-specific SSM keys** (used when `task != "default"`):

| task | SSM key |
|---|---|
| `default` | `/orderbot/{env}/default_model_id` |
| `menu_extraction` | `/orderbot/{env}/menu_extraction_model_id` |
| `language_detection` | `/orderbot/{env}/language_detection_model_id` |

The per-tenant DynamoDB override only applies to `task="default"`. Task-specific models always come from SSM.

## Adding a new model family

Follow these five steps to register a new provider:

**Step 1 — Subclass `ModelProvider`** in `lambdas/shared/model_provider.py`:

```python
class BedrockCohereProvider(ModelProvider):
    """Cohere Command family via Bedrock."""
    ...
```

**Step 2 — Implement `invoke` and `invoke_stream`.**

Both must return `ModelResponse` / yield `ModelStreamEvent`. Copy the Anthropic provider as a template and adapt the request/response shapes to match the target model's Bedrock API.

**Step 3 — Register the prefix** in `_provider_for_model`:

```python
def _provider_for_model(model_id: str, region: str) -> ModelProvider:
    ...
    if model_id.startswith("cohere."):
        return BedrockCohereProvider(model_id, region)
    ...
```

**Step 4 — Add IAM permissions** in `infra/templates/core-stack.yaml` under `BedrockPolicy`:

```yaml
- Effect: Allow
  Action: bedrock:InvokeModel
  Resource:
    - arn:aws:bedrock:ap-southeast-2::foundation-model/cohere.command-r-plus-v1:0
```

**Step 5 — Test with smoke test:**

```bash
make swap-model ENV=dev MODEL=cohere.command-r-plus-v1:0
make smoke ENV=dev TENANT=pizza_demo
```

Verify `"status": "ok"` and confirm `model_id` in the response matches the new model.

## Capability matrix

As of 2026-05. "Native" tool use = the model's actual function-calling API. "Emulated" = JSON extraction prompt used as a workaround.

| Model | Tool use | Vision | Streaming | Multilingual quality |
|---|---|---|---|---|
| anthropic.claude-sonnet-4-20250514 | Native | Yes | Yes | Excellent |
| anthropic.claude-haiku-4-5-20251001 | Native | Yes | Yes | Good |
| anthropic.claude-opus-4-7 | Native | Yes | Yes | Excellent |
| amazon.nova-lite-v1:0 | Native | Yes | Yes | Good |
| amazon.nova-micro-v1:0 | Native | No | Yes | Good |
| meta.llama3-70b-instruct-v1:0 | Emulated | No | Yes | Fair |
| mistral.mistral-large-2402-v1:0 | Native | No | Yes | Good |

## Model selection guidance

| Use case | Recommended model | Reason |
|---|---|---|
| Language detection | `claude-haiku-4-5` or `nova-micro` | Simple classification, lowest latency, lowest cost |
| Simple menu queries ("what sizes do you have?") | `claude-haiku-4-5` or `nova-micro` | Fast, cheap, adequate quality |
| Conversation handling (main ordering flow) | `claude-sonnet-4` | Best balance of speed, cost, and accuracy |
| Complex order resolution (edge cases, ambiguous modifiers) | `claude-opus-4` | Highest reasoning quality when accuracy matters most |
| Menu extraction from PDF/image | `claude-sonnet-4` (vision) | Reliable structured extraction at reasonable cost |

## Cost, latency, and quality tradeoffs

Approximate figures for a 500-token conversation turn (350 input + 150 output). AUD costs use AUD_RATE = 1.56.

| Model | Input USD/1M tok | Output USD/1M tok | Est. AUD/turn | Typical latency |
|---|---|---|---|---|
| claude-haiku-4-5 | $0.25 | $1.25 | ~$0.0003 | 300–600 ms |
| claude-sonnet-4 | $3.00 | $15.00 | ~$0.0043 | 800–1500 ms |
| claude-opus-4 | $15.00 | $75.00 | ~$0.0213 | 1500–3000 ms |
| nova-micro | $0.035 | $0.14 | ~$0.00005 | 200–400 ms |
| nova-lite | $0.06 | $0.24 | ~$0.00009 | 300–600 ms |
| llama3-70b | $0.99 | $0.99 | ~$0.0006 | 600–1200 ms |
| mistral-large | $4.00 | $12.00 | ~$0.0034 | 700–1400 ms |

Latency figures are for ap-southeast-2 under normal load. Actual latency varies.

## Rollout pattern: shadow-testing a new model on 5% of calls

Use the `feature_flags` field in `BusinessConfig` to gate new model traffic per tenant:

1. Add the flag to the tenant config:

```json
{
  "feature_flags": {
    "shadow_model_enabled": true,
    "shadow_model_id": "anthropic.claude-opus-4-7",
    "shadow_model_traffic_pct": 5
  }
}
```

2. In the conversation handler (Phase 1), read the flag and route a random sample:

```python
import random

shadow_pct = int(config.feature_flags.get("shadow_model_traffic_pct", 0))
use_shadow = (
    config.feature_flags.get("shadow_model_enabled", False)
    and random.randint(1, 100) <= shadow_pct
)
shadow_model_id = config.feature_flags.get("shadow_model_id") if use_shadow else None
provider = get_provider(tenant_id, shadow_model_id or config.model_id)
```

3. Compare quality by filtering CloudWatch logs on `"shadow_model_enabled": true`. Both the primary and shadow responses are logged; the shadow response is not returned to the caller.

4. When confident, promote the shadow model: `make swap-model-tenant TENANT=... MODEL=...` and remove the feature flag.
