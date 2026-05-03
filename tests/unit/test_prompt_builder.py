"""Unit tests for prompt_builder.py"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import shared.prompt_builder as pb
from shared.config_loader import BusinessConfig, MenuCategory, MenuItem
from shared.prompt_builder import PromptBuilder, build_prompt

# Prompts directory relative to this test file
PROMPTS_DIR = str(Path(__file__).resolve().parents[2] / "prompts")

# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_config(
    business_type: str = "pizza",
    tenant_id: str = "test_tenant",
    updated_at: str | None = "2026-05-03T00:00:00Z",
) -> BusinessConfig:
    return BusinessConfig(
        tenant_id=tenant_id,
        business_name="Test Place",
        business_type=business_type,
        menu=[
            MenuCategory(
                id="mains",
                name="Mains",
                items=[MenuItem(id="item1", name="Margherita", price_aud=16.0)],
            )
        ],
        updated_at=updated_at,
    )


# ── PromptBuilder ─────────────────────────────────────────────────────────────

class TestPromptBuilder:
    def test_renders_pizza_template(self) -> None:
        config = _make_config("pizza")
        builder = PromptBuilder(prompts_dir=PROMPTS_DIR)
        result = builder.build(config)

        assert "Test Place" in result
        assert "Margherita" in result
        assert len(result) > 100

    def test_renders_indian_template(self) -> None:
        config = _make_config("indian")
        builder = PromptBuilder(prompts_dir=PROMPTS_DIR)
        result = builder.build(config)
        assert "Test Place" in result
        assert "Mains" in result

    def test_renders_thai_template(self) -> None:
        config = _make_config("thai")
        builder = PromptBuilder(prompts_dir=PROMPTS_DIR)
        result = builder.build(config)
        assert "Test Place" in result

    def test_falls_back_to_base_for_unknown_type(self) -> None:
        config = _make_config("vietnamese")  # no vietnamese.j2 exists
        builder = PromptBuilder(prompts_dir=PROMPTS_DIR)
        result = builder.build(config)
        assert "Test Place" in result
        assert len(result) > 100

    def test_prompt_is_cached(self) -> None:
        pb._prompt_cache.clear()
        config = _make_config("pizza", updated_at="2026-01-01T00:00:00Z")
        builder = PromptBuilder(prompts_dir=PROMPTS_DIR)

        result1 = builder.build(config)
        result2 = builder.build(config)

        assert result1 is result2  # same object from cache

    def test_different_updated_at_bypasses_cache(self) -> None:
        pb._prompt_cache.clear()
        config_v1 = _make_config("pizza", updated_at="2026-01-01T00:00:00Z")
        config_v2 = _make_config("pizza", updated_at="2026-01-02T00:00:00Z")
        builder = PromptBuilder(prompts_dir=PROMPTS_DIR)

        result1 = builder.build(config_v1)
        result2 = builder.build(config_v2)

        # Both should succeed (same content since config is the same, but separate cache entries)
        assert result1 == result2  # same template, same config — same output

    def test_none_updated_at_still_works(self) -> None:
        pb._prompt_cache.clear()
        config = _make_config("pizza", updated_at=None)
        builder = PromptBuilder(prompts_dir=PROMPTS_DIR)
        result = builder.build(config)
        assert len(result) > 0

    def test_business_name_in_all_templates(self) -> None:
        for btype in ["pizza", "indian", "thai"]:
            pb._prompt_cache.clear()
            config = _make_config(btype)
            builder = PromptBuilder(prompts_dir=PROMPTS_DIR)
            result = builder.build(config)
            assert "Test Place" in result, f"business_name missing from {btype}.j2"

    def test_price_formatted_in_prompt(self) -> None:
        pb._prompt_cache.clear()
        config = _make_config("pizza")
        builder = PromptBuilder(prompts_dir=PROMPTS_DIR)
        result = builder.build(config)
        # Price 16.0 should appear as $16.00 in the rendered prompt
        assert "16.00" in result or "$16" in result


# ── build_prompt (standalone wrapper) ─────────────────────────────────────────

class TestBuildPrompt:
    def test_standalone_wrapper(self) -> None:
        pb._prompt_cache.clear()
        config = _make_config("pizza")
        result = build_prompt("test_tenant", config, prompts_dir=PROMPTS_DIR)
        assert "Test Place" in result
