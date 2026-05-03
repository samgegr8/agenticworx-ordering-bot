"""Renders Jinja2 prompt templates for a given BusinessConfig."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from .config_loader import BusinessConfig

# ---------------------------------------------------------------------------
# Module-level prompt cache  {(tenant_id, updated_at) -> rendered_str}
# ---------------------------------------------------------------------------

_prompt_cache: dict[tuple[str, str | None], str] = {}


class PromptBuilder:
    """Builds system prompts from BusinessConfig using Jinja2 templates."""

    def __init__(self, prompts_dir: str | None = None) -> None:
        if prompts_dir is not None:
            self._prompts_dir = Path(prompts_dir)
        else:
            # Works locally and in Lambda where the layer is mounted at /opt
            candidate_local = Path(__file__).resolve().parent.parent.parent.parent / "prompts"
            candidate_lambda = Path("/opt/prompts")
            if candidate_local.is_dir():
                self._prompts_dir = candidate_local
            elif candidate_lambda.is_dir():
                self._prompts_dir = candidate_lambda
            else:
                # Fall back to the local candidate even if it doesn't exist yet
                self._prompts_dir = candidate_local

        self._env: Environment | None = None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def build(self, config: BusinessConfig) -> str:
        """Render the system prompt for *config*.

        Template selection order:
        1. ``{business_type}.j2``
        2. ``base.j2`` (fallback)

        The fully resolved BusinessConfig is passed as ``config`` to the
        template, along with its ``dict`` representation as ``config_dict``.
        """
        cache_key = (config.tenant_id, config.updated_at)
        cached = _prompt_cache.get(cache_key)
        if cached is not None:
            return cached

        env = self._get_env()
        template_name = self._resolve_template(config.business_type, env)
        template = env.get_template(template_name)

        # Spread the live Pydantic fields (not model_dump()) so nested objects like
        # MenuCategory keep attribute access in templates (category.items works;
        # plain dicts would resolve category.items to the built-in .items() method).
        context: dict[str, Any] = {
            "config": config,
            "config_dict": config.model_dump(),
            **{k: getattr(config, k) for k in config.model_fields},
        }
        rendered: str = template.render(**context)
        _prompt_cache[cache_key] = rendered
        return rendered

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _get_env(self) -> Environment:
        """Return (or create) the Jinja2 Environment with strict undefined."""
        if self._env is None:
            self._env = Environment(
                loader=FileSystemLoader(str(self._prompts_dir)),
                autoescape=select_autoescape(enabled_extensions=()),
                undefined=StrictUndefined,
                keep_trailing_newline=True,
            )
        return self._env

    def _resolve_template(self, business_type: str, env: Environment) -> str:
        """Return the template filename to use for *business_type*."""
        specific = f"{business_type}.j2"
        try:
            env.get_template(specific)
            return specific
        except Exception:
            return "base.j2"


# ---------------------------------------------------------------------------
# Standalone convenience wrapper
# ---------------------------------------------------------------------------


def build_prompt(
    tenant_id: str,
    config: BusinessConfig,
    prompts_dir: str | None = None,
) -> str:
    """Thin wrapper: instantiate :class:`PromptBuilder` and call ``build``."""
    builder = PromptBuilder(prompts_dir=prompts_dir)
    return builder.build(config)
