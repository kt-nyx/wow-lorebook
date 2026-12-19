"""The request estimate must include tools, Unicode and continuation state."""

import pytest

from pipeline.ai.research_tokens import CodexTokenEstimate, ResearchTokenCounter


def test_complete_serialization_is_counted_without_special_token_interpretation() -> None:
    counter = ResearchTokenCounter("gpt-5.5")
    plain = {"input": [{"role": "user", "content": "Azeroth " * 5000}]}
    with_tools = {**plain, "tools": [{"parameters": {"description": "魔法 <|endoftext|> " * 1000}}]}
    with_state = {**with_tools, "input": [*plain["input"], {"type": "reasoning", "encrypted_content": "abc123" * 5000}]}
    assert counter(plain) < counter(with_tools) < counter(with_state)
    assert counter({}) >= 4096
    assert counter.record()["exact_provider_count"] is False
    assert counter.record()["encoding"] == "o200k_base"


def test_unknown_model_does_not_silently_select_an_encoding() -> None:
    with pytest.raises(KeyError):
        ResearchTokenCounter("unknown-lorebook-model")


def test_codex_estimate_explicitly_records_unverified_fixed_encoding() -> None:
    counter = CodexTokenEstimate("gpt-6.2-sol")
    assert counter({}) >= 8192
    assert counter({"context": "魔法 <|endoftext|> " * 500}) > counter({})
    assert counter.record()["model_native_tokenizer_verified"] is False
    assert counter.record()["exact_provider_count"] is False
    assert counter.record()["model"] == "gpt-6.2-sol"
