"""Unit tests for model_provider.py"""
from __future__ import annotations

import json
import os
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import shared.model_provider as mp
from shared.model_provider import (
    AUD_RATE,
    COST_TABLE,
    FALLBACK_MODEL,
    BedrockAnthropicProvider,
    BedrockAmazonProvider,
    BedrockMetaProvider,
    BedrockMistralProvider,
    ModelResponse,
    ToolCall,
    ToolSpec,
    _provider_for_model,
    get_provider,
)


# ── ModelResponse ──────────────────────────────────────────────────────────────

class TestModelResponse:
    def _make_response(self, model_id: str = "anthropic.claude-sonnet-4-20250514") -> ModelResponse:
        return ModelResponse(
            text="Hello",
            tool_calls=[],
            input_tokens=100,
            output_tokens=50,
            model_id=model_id,
            latency_ms=250.0,
            stop_reason="end_turn",
        )

    def test_estimated_cost_aud_sonnet(self) -> None:
        resp = self._make_response("anthropic.claude-sonnet-4-20250514")
        rate = COST_TABLE["anthropic.claude-sonnet-4-20250514"]
        expected_usd = (100 / 1_000_000 * rate["input_mtok"]) + (50 / 1_000_000 * rate["output_mtok"])
        expected_aud = expected_usd * AUD_RATE
        assert abs(resp.estimated_cost_aud - expected_aud) < 0.0001

    def test_estimated_cost_aud_unknown_model_uses_default(self) -> None:
        resp = self._make_response("unknown.model")
        # Should not raise — uses _default rate
        assert resp.estimated_cost_aud > 0

    def test_haiku_cheaper_than_sonnet(self) -> None:
        sonnet = self._make_response("anthropic.claude-sonnet-4-20250514")
        haiku = self._make_response("anthropic.claude-haiku-4-5-20251001")
        assert haiku.estimated_cost_aud < sonnet.estimated_cost_aud


# ── _provider_for_model ───────────────────────────────────────────────────────

class TestProviderForModel:
    def test_anthropic_prefix(self) -> None:
        with patch("shared.model_provider.boto3"):
            provider = _provider_for_model("anthropic.claude-sonnet-4-20250514", "ap-southeast-2")
        assert isinstance(provider, BedrockAnthropicProvider)

    def test_amazon_prefix(self) -> None:
        with patch("shared.model_provider.boto3"):
            provider = _provider_for_model("amazon.nova-lite-v1:0", "ap-southeast-2")
        assert isinstance(provider, BedrockAmazonProvider)

    def test_meta_prefix(self) -> None:
        with patch("shared.model_provider.boto3"):
            provider = _provider_for_model("meta.llama3-70b-instruct-v1:0", "ap-southeast-2")
        assert isinstance(provider, BedrockMetaProvider)

    def test_mistral_prefix(self) -> None:
        with patch("shared.model_provider.boto3"):
            provider = _provider_for_model("mistral.mistral-large-2402-v1:0", "ap-southeast-2")
        assert isinstance(provider, BedrockMistralProvider)

    def test_unknown_prefix_raises(self) -> None:
        with pytest.raises(ValueError, match="No provider registered"):
            _provider_for_model("openai.gpt-4", "ap-southeast-2")


# ── BedrockAnthropicProvider ──────────────────────────────────────────────────

def _anthropic_response_body(
    text: str = "Large pepperoni coming right up!",
    input_tokens: int = 200,
    output_tokens: int = 50,
    stop_reason: str = "end_turn",
    tool_calls: list[dict[str, Any]] | None = None,
) -> bytes:
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]
    if tool_calls:
        content.extend(tool_calls)
    return json.dumps({
        "content": content,
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        "stop_reason": stop_reason,
    }).encode()


class TestBedrockAnthropicProvider:
    def _make_provider(self) -> BedrockAnthropicProvider:
        with patch("shared.model_provider.boto3"):
            return BedrockAnthropicProvider("anthropic.claude-sonnet-4-20250514", "ap-southeast-2")

    def test_invoke_returns_model_response(self) -> None:
        provider = self._make_provider()
        body_mock = MagicMock()
        body_mock.read.return_value = _anthropic_response_body()
        provider._client.invoke_model.return_value = {"body": body_mock}

        resp = provider.invoke("You are a helpful assistant.", [{"role": "user", "content": "Hi"}])

        assert resp.model_id == "anthropic.claude-sonnet-4-20250514"
        assert "pepperoni" in resp.text
        assert resp.input_tokens == 200
        assert resp.output_tokens == 50
        assert resp.stop_reason == "end_turn"
        assert resp.tool_calls == []

    def test_invoke_with_tool_calls(self) -> None:
        provider = self._make_provider()
        tool_content = [{"type": "tool_use", "id": "tu_001", "name": "get_order", "input": {"order_id": "o1"}}]
        body_mock = MagicMock()
        body_mock.read.return_value = _anthropic_response_body(
            text="",
            stop_reason="tool_use",
            tool_calls=tool_content,
        )
        provider._client.invoke_model.return_value = {"body": body_mock}

        tools = [ToolSpec(name="get_order", description="Get order", input_schema={"type": "object", "properties": {}})]
        resp = provider.invoke("sys", [{"role": "user", "content": "check order"}], tools=tools)

        assert len(resp.tool_calls) == 1
        assert resp.tool_calls[0].name == "get_order"
        assert resp.tool_calls[0].tool_use_id == "tu_001"
        assert resp.stop_reason == "tool_use"

    def test_invoke_includes_tools_in_body(self) -> None:
        provider = self._make_provider()
        body_mock = MagicMock()
        body_mock.read.return_value = _anthropic_response_body()
        provider._client.invoke_model.return_value = {"body": body_mock}

        tools = [ToolSpec("t1", "desc", {"type": "object", "properties": {}})]
        provider.invoke("sys", [{"role": "user", "content": "hi"}], tools=tools)

        call_body = json.loads(provider._client.invoke_model.call_args[1]["body"])
        assert "tools" in call_body
        assert call_body["tools"][0]["name"] == "t1"

    def test_latency_is_positive(self) -> None:
        provider = self._make_provider()
        body_mock = MagicMock()
        body_mock.read.return_value = _anthropic_response_body()
        provider._client.invoke_model.return_value = {"body": body_mock}

        resp = provider.invoke("sys", [{"role": "user", "content": "hi"}])
        assert resp.latency_ms >= 0


# ── BedrockMetaProvider (tool emulation) ──────────────────────────────────────

class TestBedrockMetaProvider:
    def _make_provider(self) -> BedrockMetaProvider:
        with patch("shared.model_provider.boto3"):
            return BedrockMetaProvider("meta.llama3-70b-instruct-v1:0", "ap-southeast-2")

    def _body(self, generation: str, prompt_tokens: int = 100, gen_tokens: int = 30) -> MagicMock:
        body_mock = MagicMock()
        body_mock.read.return_value = json.dumps({
            "generation": generation,
            "prompt_token_count": prompt_tokens,
            "generation_token_count": gen_tokens,
        }).encode()
        return body_mock

    def test_plain_text_response(self) -> None:
        provider = self._make_provider()
        provider._client.invoke_model.return_value = {"body": self._body("Got it, no problem.")}

        resp = provider.invoke("sys", [{"role": "user", "content": "hi"}])
        assert resp.text == "Got it, no problem."
        assert resp.tool_calls == []

    def test_emulated_tool_call_parsed(self) -> None:
        provider = self._make_provider()
        gen = json.dumps({"tool_name": "get_order", "arguments": {"order_id": "o1"}})
        provider._client.invoke_model.return_value = {"body": self._body(gen)}

        tools = [ToolSpec("get_order", "Get order", {"type": "object", "properties": {}})]
        resp = provider.invoke("sys", [{"role": "user", "content": "check"}], tools=tools)

        assert len(resp.tool_calls) == 1
        assert resp.tool_calls[0].name == "get_order"
        assert resp.tool_calls[0].input == {"order_id": "o1"}
        assert resp.stop_reason == "tool_use"

    def test_malformed_json_falls_back_to_text(self) -> None:
        provider = self._make_provider()
        provider._client.invoke_model.return_value = {"body": self._body("not json at all")}

        tools = [ToolSpec("t", "d", {})]
        resp = provider.invoke("sys", [{"role": "user", "content": "hi"}], tools=tools)

        assert resp.text == "not json at all"
        assert resp.tool_calls == []

    def test_invoke_stream_yields_final(self) -> None:
        provider = self._make_provider()
        provider._client.invoke_model.return_value = {"body": self._body("Hello")}

        events = list(provider.invoke_stream("sys", [{"role": "user", "content": "hi"}]))
        final_events = [e for e in events if e.is_final]
        assert len(final_events) == 1
        assert final_events[0].final_response is not None
        assert "Hello" in final_events[0].final_response.text


# ── get_provider ──────────────────────────────────────────────────────────────

class TestGetProvider:
    def setup_method(self) -> None:
        mp._ssm_cache.clear()

    @patch.dict(os.environ, {"ENVIRONMENT": "dev", "AWS_REGION": "ap-southeast-2"})
    @patch("shared.model_provider.boto3")
    def test_uses_tenant_override(self, mock_boto3: MagicMock) -> None:
        with patch("shared.model_provider._provider_for_model") as mock_factory:
            mock_factory.return_value = MagicMock()
            get_provider("t1", tenant_model_override="anthropic.claude-haiku-4-5-20251001")
            mock_factory.assert_called_once_with("anthropic.claude-haiku-4-5-20251001", "ap-southeast-2")

    @patch.dict(os.environ, {"ENVIRONMENT": "dev", "AWS_REGION": "ap-southeast-2"})
    @patch("shared.model_provider.boto3")
    def test_reads_ssm_when_no_override(self, mock_boto3: MagicMock) -> None:
        ssm_mock = MagicMock()
        ssm_mock.get_parameter.return_value = {
            "Parameter": {"Value": "anthropic.claude-sonnet-4-20250514"}
        }
        mock_boto3.client.return_value = ssm_mock

        with patch("shared.model_provider._provider_for_model") as mock_factory:
            mock_factory.return_value = MagicMock()
            get_provider("t1")
            mock_factory.assert_called_once_with("anthropic.claude-sonnet-4-20250514", "ap-southeast-2")

    @patch.dict(os.environ, {"ENVIRONMENT": "dev", "AWS_REGION": "ap-southeast-2"})
    @patch("shared.model_provider.boto3")
    def test_falls_back_to_hardcoded_on_ssm_failure(self, mock_boto3: MagicMock) -> None:
        ssm_mock = MagicMock()
        ssm_mock.get_parameter.side_effect = Exception("SSM unavailable")
        mock_boto3.client.return_value = ssm_mock

        with patch("shared.model_provider._provider_for_model") as mock_factory:
            mock_factory.return_value = MagicMock()
            get_provider("t1")
            mock_factory.assert_called_once_with(FALLBACK_MODEL, "ap-southeast-2")

    @patch.dict(os.environ, {"ENVIRONMENT": "dev", "AWS_REGION": "ap-southeast-2"})
    @patch("shared.model_provider.boto3")
    def test_task_language_detection_uses_different_ssm_key(self, mock_boto3: MagicMock) -> None:
        mp._ssm_cache.clear()
        ssm_mock = MagicMock()
        ssm_mock.get_parameter.return_value = {
            "Parameter": {"Value": "anthropic.claude-haiku-4-5-20251001"}
        }
        mock_boto3.client.return_value = ssm_mock

        with patch("shared.model_provider._provider_for_model") as mock_factory:
            mock_factory.return_value = MagicMock()
            get_provider("t1", task="language_detection")
            ssm_call_name = ssm_mock.get_parameter.call_args[1]["Name"]
            assert "language_detection" in ssm_call_name

    @patch.dict(os.environ, {"ENVIRONMENT": "dev", "AWS_REGION": "ap-southeast-2"})
    @patch("shared.model_provider.boto3")
    def test_tenant_override_ignored_for_non_default_task(self, mock_boto3: MagicMock) -> None:
        """tenant override only applies to task='default'."""
        mp._ssm_cache.clear()
        ssm_mock = MagicMock()
        ssm_mock.get_parameter.return_value = {
            "Parameter": {"Value": "anthropic.claude-haiku-4-5-20251001"}
        }
        mock_boto3.client.return_value = ssm_mock

        with patch("shared.model_provider._provider_for_model") as mock_factory:
            mock_factory.return_value = MagicMock()
            get_provider("t1", tenant_model_override="anthropic.claude-opus-4-7", task="menu_extraction")
            # Should NOT use the tenant override — task is menu_extraction
            called_with = mock_factory.call_args[0][0]
            assert called_with != "anthropic.claude-opus-4-7"
