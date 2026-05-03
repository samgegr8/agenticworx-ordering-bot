# Architecture

## System diagram

```mermaid
graph LR
    Caller["Caller\n(mobile/landline)"]
    Connect["Amazon Connect\nContact Flow"]
    CallHandler["call-handler Lambda\n(ap-southeast-2)"]
    Bedrock["Amazon Bedrock\nClaude / Nova / Llama"]
    Tenants[("DynamoDB\nTenants")]
    Sessions[("DynamoDB\nCallSessions")]
    PhoneMappings[("DynamoDB\nPhoneNumberMappings")]
    SSM["SSM Parameter Store\n/orderbot/{env}/..."]
    SES["Amazon SES\nOrder email"]
    SNS["Amazon SNS\nOrder SMS"]
    MenuLoader["menu-loader Lambda\n(admin API)"]
    SmokeTest["smoke-test Lambda\n(health check)"]

    Caller -->|PSTN| Connect
    Connect -->|Sync invoke| CallHandler
    CallHandler -->|get_item| Tenants
    CallHandler -->|get_item| PhoneMappings
    CallHandler -->|put/update_item| Sessions
    CallHandler -->|get_parameter| SSM
    CallHandler -->|InvokeModel| Bedrock
    CallHandler -->|publish| SNS
    CallHandler -->|sendEmail| SES
    CallHandler -->|response text| Connect
    Connect -->|TTS → PSTN| Caller

    MenuLoader -->|put_item| Tenants
    MenuLoader -->|put_item| PhoneMappings
    SmokeTest -->|get_item| Tenants
    SmokeTest -->|InvokeModel| Bedrock
```

## Data flow: a single call

1. **Caller dials** the restaurant's Connect phone number (claimed in connect-stack).
2. **Connect contact flow** invokes `call-handler` Lambda synchronously with `action=start_session`.
3. **call-handler** looks up the phone number in `PhoneNumberMappings` to resolve `tenant_id`.
4. **call-handler** fetches `BusinessConfig` from `Tenants` DynamoDB table (warm-start cached in Lambda memory).
5. **call-handler** resolves the model: per-tenant DynamoDB override → SSM default → hardcoded fallback.
6. **call-handler** creates a `CallSessions` record (TTL = now + 7200 s) and returns the greeting to Connect.
7. **Connect** converts the greeting to TTS and plays it to the caller.
8. **Caller speaks**; Connect transcribes via Amazon Transcribe and invokes `call-handler` again with `action=process_input` and the transcribed text.
9. **call-handler** builds the conversation history, calls Bedrock, parses the model response (may include tool calls for order confirmation or escalation).
10. **On order confirmation**: call-handler publishes to SNS (SMS) or calls SES (email), logs the order to DynamoDB, and returns the closing phrase to Connect.

## DynamoDB access patterns

| Table | Operation | PK | SK | Use case |
|---|---|---|---|---|
| Tenants | GetItem | `tenant_id` | — | Load BusinessConfig for incoming call |
| Tenants | PutItem | `tenant_id` | — | Upsert config via menu-loader |
| Tenants | UpdateItem | `tenant_id` | — | Per-tenant model swap (swap-model.sh) |
| PhoneNumberMappings | GetItem | `phone_number` | — | Resolve tenant from Connect system phone |
| PhoneNumberMappings | PutItem | `phone_number` | — | Register phone when config is upserted |
| CallSessions | PutItem | `session_id` | — | Create session on call start |
| CallSessions | UpdateItem | `session_id` | — | Append turn, update status, close on end |
| CallSessions | GetItem | `session_id` | — | Resume mid-conversation (Phase 1) |

All tables use on-demand billing. `CallSessions` has a TTL attribute (`ttl`) to auto-expire sessions after 2 hours.

## Stack dependency diagram

```
orderbot-core-{env}
  Exports:
    - TenantsTableName
    - TenantsTableArn
    - CallSessionsTableName
    - PhoneMappingsTableName
    - LambdaExecutionRoleArn
    - SharedLayerBucketName
        │
        ▼
orderbot-lambda-{env}   (SAM, imports core exports)
  Exports:
    - SmokeTestFunctionArn
    - CallHandlerFunctionArn
    - MenuLoaderFunctionArn
        │
        ▼
orderbot-connect-{env}  (imports CallHandlerFunctionArn)
  Exports:
    - ConnectInstanceArn
    - ContactFlowId
        │
        ▼
orderbot-monitoring-{env}  (imports lambda-stack exports, references log groups)
  No exports
```

Deploy order: core → lambda → connect → monitoring. Tear-down order is the reverse.

## Cost model: estimated AUD per call

The following estimates assume a 3-minute call with 6 conversation turns (Sonnet as default model) and one SMS order confirmation.

| Component | Unit cost | Per-call estimate |
|---|---|---|
| Amazon Connect | ~$0.018 AUD/min | ~$0.054 (3 min) |
| Bedrock Claude Sonnet (6 turns × ~500 tokens) | ~$0.0043 AUD/turn | ~$0.026 |
| DynamoDB (GetItem + UpdateItem × 8 ops) | ~$0.001 AUD/call | ~$0.001 |
| Lambda (6 invocations × 500 ms × 512 MB) | negligible (free tier covers most) | ~$0.000 |
| Amazon SNS SMS (order confirmation) | ~$0.04 AUD/SMS | ~$0.040 |
| Amazon Transcribe (Connect built-in) | included in Connect per-min | — |
| **Total** | | **~$0.12 AUD/call** |

Using Haiku instead of Sonnet reduces the Bedrock line to ~$0.002, saving ~$0.024/call — meaningful at scale. Opus increases it to ~$0.13, for a total of ~$0.22/call.
