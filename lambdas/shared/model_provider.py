"""
Model abstraction layer for OrderBot AU.

Resolution order for model selection:
  1. Per-tenant override in Tenants DDB table (`model_id` field)
  2. Per-environment SSM default  (/orderbot/{env}/default_model_id)
  3. Hardcoded fallback           (anthropic.claude-sonnet-4-20250514)

Provider is chosen by model_id prefix:
  anthropic.*  → BedrockAnthropicProvider
  amazon.*     → BedrockAmazonProvider
  meta.*       → BedrockMetaProvider
  mistral.*    → BedrockMistralProvider

Capability matrix (as of 2026-05):
  ┌─────────────────────────────────────────┬──────────┬────────┬──────────┬──────────────┐
  │ Model                                   │ Tool use │ Vision │ Streaming│ Multilingual │
  ├─────────────────────────────────────────┼──────────┼────────┼──────────┼──────────────┤
  │ anthropic.claude-sonnet-4-20250514      │ Native   │ Yes    │ Yes      │ Excellent    │
  │ anthropic.claude-haiku-4-5-20251001     │ Native   │ Yes    │ Yes      │ Good         │
  │ anthropic.claude-opus-4-7               │ Native   │ Yes    │ Yes      │ Excellent    │
  │ amazon.nova-lite-v1:0                   │ Native   │ Yes    │ Yes      │ Good         │
  │ amazon.nova-micro-v1:0                  │ Native   │ No     │ Yes      │ Good         │
  │ meta.llama3-70b-instruct-v1:0           │ Emulated │ No     │ Yes      │ Fair         │
  │ mistral.mistral-large-2402-v1:0         │ Native   │ No     │ Yes      │ Good         │
  └─────────────────────────────────────────┴──────────┴────────┴──────────┴──────────────┘

"Emulated" tool use: provider converts tool specs to a JSON-extraction prompt
and parses the text response — callers see the same ModelResponse either way.
"""

from __future__ import annotations

import json
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterator

import boto3
from aws_lambda_powertools import Logger

logger = Logger(service="orderbot-model-provider")

# ── Data contracts ─────────────────────────────────────────────────────────────

@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ToolCall:
    tool_use_id: str
    name: str
    input: dict[str, Any]


@dataclass
class ModelResponse:
    text: str
    tool_calls: list[ToolCall]
    input_tokens: int
    output_tokens: int
    model_id: str
    latency_ms: float
    stop_reason: str  # "end_turn" | "tool_use" | "max_tokens"

    @property
    def estimated_cost_aud(self) -> float:
        """Rough AUD cost estimate. Updated via COST_TABLE; not billing-accurate."""
        rate = COST_TABLE.get(self.model_id, COST_TABLE["_default"])
        usd = (self.input_tokens / 1_000_000 * rate["input_mtok"]) + (
            self.output_tokens / 1_000_000 * rate["output_mtok"]
        )
        return usd * AUD_RATE


@dataclass
class ModelStreamEvent:
    delta_text: str = ""
    tool_call_delta: dict[str, Any] = field(default_factory=dict)
    is_final: bool = False
    final_response: ModelResponse | None = None


# USD per million tokens; multiply by AUD_RATE for AUD
AUD_RATE = 1.56  # approximate; update periodically
COST_TABLE: dict[str, dict[str, float]] = {
    "anthropic.claude-sonnet-4-20250514": {"input_mtok": 3.0, "output_mtok": 15.0},
    "anthropic.claude-haiku-4-5-20251001": {"input_mtok": 0.25, "output_mtok": 1.25},
    "anthropic.claude-opus-4-7": {"input_mtok": 15.0, "output_mtok": 75.0},
    "amazon.nova-lite-v1:0": {"input_mtok": 0.06, "output_mtok": 0.24},
    "amazon.nova-micro-v1:0": {"input_mtok": 0.035, "output_mtok": 0.14},
    "meta.llama3-70b-instruct-v1:0": {"input_mtok": 0.99, "output_mtok": 0.99},
    "mistral.mistral-large-2402-v1:0": {"input_mtok": 4.0, "output_mtok": 12.0},
    "_default": {"input_mtok": 3.0, "output_mtok": 15.0},
}

FALLBACK_MODEL = "au.anthropic.claude-sonnet-4-6"


# ── Abstract base ──────────────────────────────────────────────────────────────

class ModelProvider(ABC):
    def __init__(self, model_id: str, region: str) -> None:
        self.model_id = model_id
        self.region = region
        self._client = boto3.client("bedrock-runtime", region_name=region)

    @abstractmethod
    def invoke(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> ModelResponse:
        ...

    @abstractmethod
    def invoke_stream(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> Iterator[ModelStreamEvent]:
        ...

    def _log_invocation(self, response: ModelResponse, tenant_id: str) -> None:
        logger.info(
            "bedrock_invocation",
            tenant_id=tenant_id,
            model_id=response.model_id,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            latency_ms=response.latency_ms,
            estimated_cost_aud=response.estimated_cost_aud,
            stop_reason=response.stop_reason,
        )


# ── Anthropic (Claude) ─────────────────────────────────────────────────────────

class BedrockAnthropicProvider(ModelProvider):
    """Claude family via Bedrock's native Anthropic API."""

    def invoke(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> ModelResponse:
        body: dict[str, Any] = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system_prompt,
            "messages": messages,
        }
        if tools:
            body["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.input_schema,
                }
                for t in tools
            ]

        t0 = time.monotonic()
        raw = self._client.invoke_model(
            modelId=self.model_id,
            body=json.dumps(body),
            contentType="application/json",
            accept="application/json",
        )
        latency_ms = (time.monotonic() - t0) * 1000

        resp = json.loads(raw["body"].read())
        text_parts = [b["text"] for b in resp["content"] if b["type"] == "text"]
        tool_calls = [
            ToolCall(
                tool_use_id=b["id"],
                name=b["name"],
                input=b["input"],
            )
            for b in resp["content"]
            if b["type"] == "tool_use"
        ]
        return ModelResponse(
            text=" ".join(text_parts),
            tool_calls=tool_calls,
            input_tokens=resp["usage"]["input_tokens"],
            output_tokens=resp["usage"]["output_tokens"],
            model_id=self.model_id,
            latency_ms=latency_ms,
            stop_reason=resp.get("stop_reason", "end_turn"),
        )

    def invoke_stream(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> Iterator[ModelStreamEvent]:
        body: dict[str, Any] = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system_prompt,
            "messages": messages,
        }
        if tools:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in tools
            ]

        t0 = time.monotonic()
        raw = self._client.invoke_model_with_response_stream(
            modelId=self.model_id,
            body=json.dumps(body),
            contentType="application/json",
            accept="application/json",
        )

        full_text = ""
        input_tokens = 0
        output_tokens = 0
        stop_reason = "end_turn"

        for event in raw["body"]:
            chunk = json.loads(event["chunk"]["bytes"])
            event_type = chunk.get("type", "")

            if event_type == "content_block_delta":
                delta = chunk.get("delta", {})
                if delta.get("type") == "text_delta":
                    text = delta.get("text", "")
                    full_text += text
                    yield ModelStreamEvent(delta_text=text)

            elif event_type == "message_delta":
                stop_reason = chunk.get("delta", {}).get("stop_reason", stop_reason)
                usage = chunk.get("usage", {})
                output_tokens = usage.get("output_tokens", output_tokens)

            elif event_type == "message_start":
                usage = chunk.get("message", {}).get("usage", {})
                input_tokens = usage.get("input_tokens", 0)

        latency_ms = (time.monotonic() - t0) * 1000
        final = ModelResponse(
            text=full_text,
            tool_calls=[],
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            model_id=self.model_id,
            latency_ms=latency_ms,
            stop_reason=stop_reason,
        )
        yield ModelStreamEvent(is_final=True, final_response=final)


# ── Amazon Nova ────────────────────────────────────────────────────────────────

class BedrockAmazonProvider(ModelProvider):
    """Amazon Nova family (lite, micro, pro) via Converse API."""

    def _converse(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None,
        max_tokens: int,
        temperature: float,
    ) -> tuple[dict[str, Any], float]:
        converse_messages = [
            {"role": m["role"], "content": [{"text": m["content"]}]}
            if isinstance(m["content"], str)
            else m
            for m in messages
        ]
        kwargs: dict[str, Any] = {
            "modelId": self.model_id,
            "system": [{"text": system_prompt}],
            "messages": converse_messages,
            "inferenceConfig": {"maxTokens": max_tokens, "temperature": temperature},
        }
        if tools:
            kwargs["toolConfig"] = {
                "tools": [
                    {
                        "toolSpec": {
                            "name": t.name,
                            "description": t.description,
                            "inputSchema": {"json": t.input_schema},
                        }
                    }
                    for t in tools
                ]
            }
        t0 = time.monotonic()
        resp = self._client.converse(**kwargs)
        return resp, (time.monotonic() - t0) * 1000

    def invoke(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> ModelResponse:
        resp, latency_ms = self._converse(system_prompt, messages, tools, max_tokens, temperature)
        output = resp["output"]["message"]["content"]
        text = " ".join(b["text"] for b in output if "text" in b)
        tool_calls = [
            ToolCall(
                tool_use_id=b["toolUse"]["toolUseId"],
                name=b["toolUse"]["name"],
                input=b["toolUse"]["input"],
            )
            for b in output
            if "toolUse" in b
        ]
        usage = resp.get("usage", {})
        return ModelResponse(
            text=text,
            tool_calls=tool_calls,
            input_tokens=usage.get("inputTokens", 0),
            output_tokens=usage.get("outputTokens", 0),
            model_id=self.model_id,
            latency_ms=latency_ms,
            stop_reason=resp.get("stopReason", "end_turn"),
        )

    def invoke_stream(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> Iterator[ModelStreamEvent]:
        converse_messages = [
            {"role": m["role"], "content": [{"text": m["content"]}]}
            if isinstance(m["content"], str)
            else m
            for m in messages
        ]
        kwargs: dict[str, Any] = {
            "modelId": self.model_id,
            "system": [{"text": system_prompt}],
            "messages": converse_messages,
            "inferenceConfig": {"maxTokens": max_tokens, "temperature": temperature},
        }
        t0 = time.monotonic()
        stream_resp = self._client.converse_stream(**kwargs)

        full_text = ""
        input_tokens = 0
        output_tokens = 0
        stop_reason = "end_turn"

        for event in stream_resp["stream"]:
            if "contentBlockDelta" in event:
                delta = event["contentBlockDelta"].get("delta", {})
                text = delta.get("text", "")
                if text:
                    full_text += text
                    yield ModelStreamEvent(delta_text=text)
            elif "metadata" in event:
                usage = event["metadata"].get("usage", {})
                input_tokens = usage.get("inputTokens", 0)
                output_tokens = usage.get("outputTokens", 0)
            elif "messageStop" in event:
                stop_reason = event["messageStop"].get("stopReason", stop_reason)

        latency_ms = (time.monotonic() - t0) * 1000
        final = ModelResponse(
            text=full_text,
            tool_calls=[],
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            model_id=self.model_id,
            latency_ms=latency_ms,
            stop_reason=stop_reason,
        )
        yield ModelStreamEvent(is_final=True, final_response=final)


# ── Meta Llama ─────────────────────────────────────────────────────────────────

_TOOL_EMULATION_SUFFIX = """

You must respond ONLY with valid JSON in this exact format (no explanation, no markdown):
{{"tool_name": "<name>", "arguments": {{...}}}}

If no tool is needed, respond with:
{{"tool_name": null, "arguments": {{}}, "text": "<your response>"}}
"""


class BedrockMetaProvider(ModelProvider):
    """
    Llama family. Tool use is emulated via JSON extraction prompt because
    Llama on Bedrock does not expose a native tool-use API surface.
    """

    def _build_prompt(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None,
    ) -> str:
        system = system_prompt
        if tools:
            tool_descs = "\n".join(
                f"- {t.name}: {t.description}\n  Schema: {json.dumps(t.input_schema)}"
                for t in tools
            )
            system += f"\n\nAvailable tools:\n{tool_descs}{_TOOL_EMULATION_SUFFIX}"

        parts = [f"<|system|>\n{system}\n<|end|>"]
        for m in messages:
            role = m["role"]
            content = m["content"] if isinstance(m["content"], str) else str(m["content"])
            parts.append(f"<|{role}|>\n{content}\n<|end|>")
        parts.append("<|assistant|>")
        return "\n".join(parts)

    def invoke(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> ModelResponse:
        prompt = self._build_prompt(system_prompt, messages, tools)
        body = {
            "prompt": prompt,
            "max_gen_len": max_tokens,
            "temperature": temperature,
        }
        t0 = time.monotonic()
        raw = self._client.invoke_model(
            modelId=self.model_id,
            body=json.dumps(body),
            contentType="application/json",
            accept="application/json",
        )
        latency_ms = (time.monotonic() - t0) * 1000
        resp = json.loads(raw["body"].read())
        generated = resp.get("generation", "")

        tool_calls: list[ToolCall] = []
        text = generated
        if tools:
            try:
                parsed = json.loads(generated.strip())
                if parsed.get("tool_name"):
                    tool_calls = [
                        ToolCall(
                            tool_use_id=f"emulated-{int(time.time()*1000)}",
                            name=parsed["tool_name"],
                            input=parsed.get("arguments", {}),
                        )
                    ]
                    text = ""
                else:
                    text = parsed.get("text", generated)
            except (json.JSONDecodeError, KeyError):
                pass  # Llama didn't follow format — treat as plain text

        prompt_tokens = resp.get("prompt_token_count", 0)
        gen_tokens = resp.get("generation_token_count", 0)
        return ModelResponse(
            text=text,
            tool_calls=tool_calls,
            input_tokens=prompt_tokens,
            output_tokens=gen_tokens,
            model_id=self.model_id,
            latency_ms=latency_ms,
            stop_reason="tool_use" if tool_calls else "end_turn",
        )

    def invoke_stream(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> Iterator[ModelStreamEvent]:
        # Llama streaming doesn't support tool emulation mid-stream; buffer and yield at end.
        response = self.invoke(system_prompt, messages, tools, max_tokens, temperature)
        if response.text:
            yield ModelStreamEvent(delta_text=response.text)
        yield ModelStreamEvent(is_final=True, final_response=response)


# ── Mistral ────────────────────────────────────────────────────────────────────

class BedrockMistralProvider(ModelProvider):
    """Mistral Large via Bedrock. Native function calling supported."""

    def invoke(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> ModelResponse:
        mistral_messages = [{"role": "system", "content": system_prompt}] + [
            {"role": m["role"], "content": m["content"]} for m in messages
        ]
        body: dict[str, Any] = {
            "messages": mistral_messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in tools
            ]

        t0 = time.monotonic()
        raw = self._client.invoke_model(
            modelId=self.model_id,
            body=json.dumps(body),
            contentType="application/json",
            accept="application/json",
        )
        latency_ms = (time.monotonic() - t0) * 1000
        resp = json.loads(raw["body"].read())
        choice = resp["choices"][0]
        msg = choice["message"]
        text = msg.get("content") or ""
        tool_calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc["function"]
            args = fn.get("arguments", "{}")
            tool_calls.append(
                ToolCall(
                    tool_use_id=tc.get("id", f"mistral-{int(time.time()*1000)}"),
                    name=fn["name"],
                    input=json.loads(args) if isinstance(args, str) else args,
                )
            )
        usage = resp.get("usage", {})
        return ModelResponse(
            text=text,
            tool_calls=tool_calls,
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
            model_id=self.model_id,
            latency_ms=latency_ms,
            stop_reason=choice.get("finish_reason", "stop"),
        )

    def invoke_stream(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> Iterator[ModelStreamEvent]:
        # Buffer — Mistral streaming on Bedrock returns SSE bytes; simplify for Phase 0.
        response = self.invoke(system_prompt, messages, tools, max_tokens, temperature)
        if response.text:
            yield ModelStreamEvent(delta_text=response.text)
        yield ModelStreamEvent(is_final=True, final_response=response)


# ── SSM cache ──────────────────────────────────────────────────────────────────
# Cache SSM reads for the Lambda lifetime. A model swap updates SSM; the next
# cold start picks it up. Warm Lambdas keep the old model for up to ~15 min
# (typical warm lifetime) — acceptable tradeoff vs. per-invocation SSM cost.

_ssm_cache: dict[str, str] = {}


def _get_ssm(name: str) -> str:
    if name not in _ssm_cache:
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_REGION", "ap-southeast-2"))
        _ssm_cache[name] = ssm.get_parameter(Name=name)["Parameter"]["Value"]
    return _ssm_cache[name]


# ── Factory ────────────────────────────────────────────────────────────────────

_CROSS_REGION_PREFIXES = ("au.", "us.", "eu.", "apac.", "global.")

def _provider_for_model(model_id: str, region: str) -> ModelProvider:
    # Strip cross-region inference profile prefix (e.g. "au.", "us.", "apac.")
    routing_id = model_id
    for prefix in _CROSS_REGION_PREFIXES:
        if model_id.startswith(prefix):
            routing_id = model_id[len(prefix):]
            break
    if routing_id.startswith("anthropic."):
        return BedrockAnthropicProvider(model_id, region)
    if routing_id.startswith("amazon."):
        return BedrockAmazonProvider(model_id, region)
    if routing_id.startswith("meta."):
        return BedrockMetaProvider(model_id, region)
    if routing_id.startswith("mistral."):
        return BedrockMistralProvider(model_id, region)
    raise ValueError(f"No provider registered for model_id prefix: {model_id}")


def get_provider(
    tenant_id: str,
    tenant_model_override: str | None = None,
    task: str = "default",
) -> ModelProvider:
    """
    Returns the correct ModelProvider for the given tenant and task.

    Args:
        tenant_id:            Used for logging and SSM path construction.
        tenant_model_override: The `model_id` field from the Tenants DDB item,
                              if already fetched (avoids a second DDB read).
        task:                 One of "default", "menu_extraction", "language_detection".
                              Selects the appropriate SSM parameter when no tenant
                              override is present.
    """
    env = os.environ.get("ENVIRONMENT", "dev")
    region = os.environ.get("AWS_REGION", "ap-southeast-2")

    ssm_key_map = {
        "default": f"/orderbot/{env}/default_model_id",
        "menu_extraction": f"/orderbot/{env}/menu_extraction_model_id",
        "language_detection": f"/orderbot/{env}/language_detection_model_id",
    }

    if tenant_model_override and task == "default":
        model_id = tenant_model_override
        logger.debug("model_selected", source="tenant_override", model_id=model_id, tenant_id=tenant_id)
    else:
        ssm_key = ssm_key_map.get(task, ssm_key_map["default"])
        try:
            model_id = _get_ssm(ssm_key)
            logger.debug("model_selected", source="ssm", ssm_key=ssm_key, model_id=model_id, tenant_id=tenant_id)
        except Exception:
            model_id = FALLBACK_MODEL
            logger.warning("model_ssm_fallback", model_id=model_id, tenant_id=tenant_id)

    return _provider_for_model(model_id, region)
