"""Local request-size estimates; provider usage remains the accounting authority.

Tokenize the entire serialized request, including schemas and opaque continuation
items, and add a protocol margin. This is an estimate, not an exact provider count.
Source text that resembles special tokens is ordinary untrusted text.
"""

from __future__ import annotations

from importlib.metadata import version
from typing import Any

import tiktoken

from pipeline.research.runtime import canonical_bytes

CODEX_IMAGE_TOKEN_ALLOWANCE = 8192


def codex_image_token_estimate(image_count: int) -> int:
    """Provisional image allowance; reserve the full input guard at dispatch.

    This is neither a native tokenizer nor a guarantee about image token usage.
    Actual provider usage remains authoritative and excess stops the campaign.
    """
    if type(image_count) is not int or not 0 <= image_count <= 3:
        raise ValueError("Codex image estimate supports zero to three images")
    return CODEX_IMAGE_TOKEN_ALLOWANCE * image_count


class ResearchTokenCounter:
    def __init__(self, model: str) -> None:
        # Unknown models fail before dispatch rather than silently guessing an encoding.
        self.encoding = tiktoken.encoding_for_model(model)
        self.model = model
        self.protocol_margin = 4096

    def record(self) -> dict[str, Any]:
        return {
            "mode": "serialized_json_token_estimate_plus_margin",
            "library": "tiktoken",
            "library_version": version("tiktoken"),
            "encoding": self.encoding.name,
            "model": self.model,
            "protocol_margin": self.protocol_margin,
            "exact_provider_count": False,
        }

    def __call__(self, body: dict[str, Any]) -> int:
        text = canonical_bytes(body).decode("utf-8")
        return len(self.encoding.encode(text, disallowed_special=())) + self.protocol_margin


class CodexTokenEstimate(ResearchTokenCounter):
    """Explicit fixed-encoding estimate for Codex, not a claimed native tokenizer.

    Codex adds its own context and does not expose exact preflight counting here.
    The adapter records/calibrates actual usage separately and stops on excess.
    """

    def __init__(self, model: str) -> None:
        self.encoding = tiktoken.get_encoding("o200k_base")
        self.model = model
        self.protocol_margin = 8192

    def record(self) -> dict[str, Any]:
        return {
            **super().record(),
            "mode": "codex_fixed_encoding_estimate_plus_margin",
            "model_native_tokenizer_verified": False,
            "provider_usage_authoritative": True,
        }
