"""Tests for SummarizationEngine (spec §8.10, design §6.2, DD-02/03)."""

import threading
from dataclasses import replace

import pytest

from doccondenser.domain.errors import CancelledError, EmptyDocumentError
from doccondenser.domain.models import (
    AppConfig,
    LengthTarget,
    ProviderConfig,
)
from doccondenser.engine.summarizer import SummarizationEngine
from doccondenser.text.word_counter import VisibleWordCounter


class FakeLLM:
    """Scripted LLM: pops canned responses per call, records prompts.

    Entries are either markdown strings (popped in order) or callables
    receiving the call record and returning markdown.
    """

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def chat_completion(self, provider, model_id, system_prompt, user_prompt,
                        timeout_sec, cancel_event, session_id=None):
        call = {
            "system": system_prompt,
            "user": user_prompt,
            "provider": provider,
            "model_id": model_id,
            "session_id": session_id,
        }
        self.calls.append(call)
        if cancel_event.is_set():
            raise CancelledError("cancelled")
        if not self.responses:
            raise AssertionError("FakeLLM ran out of scripted responses")
        response = self.responses[0]
        if not callable(response):
            self.responses.pop(0)
        else:
            response = response(call)
        return response


_BASE_CONFIG = AppConfig(
    schema_version=2,
    active_provider="openrouter",
    model_id="vendor/test-model",  # mirror of the active provider's model
    last_folder="",
    last_ratios=[10],
    ratio_tolerance_pct=15,
    max_ratio_retries=2,
    context_window_tokens=32000,
    request_timeout_sec=120,
    providers={
        "openrouter": ProviderConfig(
            id="openrouter", label="OpenRouter",
            base_url="https://openrouter.ai/api/v1", api_key="",
            model_id="vendor/test-model",
        ),
        "opencode_go": ProviderConfig(
            id="opencode_go", label="OpenCode Go",
            base_url="https://opencode.ai/inference/go/openai/v1", api_key="",
            model_id="glm-5.3-flash",
        ),
    },
)


def make_config(**overrides):

    return replace(_BASE_CONFIG, **overrides)


def md_with_words(n: int, heading: str = "# Summary") -> str:
    """Markdown whose *visible* word count is exactly n (heading counts)."""
    heading_words = len(heading.replace("#", " ").split())
    body = " ".join(f"word{i}" for i in range(max(0, n - heading_words)))
    return f"{heading}\n\n{body}"


@pytest.fixture()
def counter():
    return VisibleWordCounter()


@pytest.fixture()
def engine_factory(counter):
    def make(responses):
        fake = FakeLLM(responses)
        return SummarizationEngine(fake, counter), fake

    return make


class TestSinglePass:
    def test_in_tolerance_one_call(self, engine_factory):
        engine, fake = engine_factory([md_with_words(10)])
        result = engine.summarize(
            "word " * 100, 100, LengthTarget.from_ratio(10), make_config(), threading.Event()
        )
        assert result.actual_visible_words == 10
        assert result.target_visible_words == 10
        assert result.within_tolerance is True
        assert result.attempts_used == 1
        assert result.chunks_used == 1
        assert len(fake.calls) == 1

    def test_target_floor_for_tiny_docs(self, engine_factory):
        engine, _ = engine_factory([md_with_words(10)])
        result = engine.summarize(
            "word " * 30, 30, LengthTarget.from_ratio(20), make_config(), threading.Event()
        )
        assert result.target_visible_words == 10

    def test_prompt_carries_target_and_text(self, engine_factory):
        engine, fake = engine_factory([md_with_words(10)])
        engine.summarize(
            "unique document words here", 4, LengthTarget.from_ratio(5), make_config(), threading.Event()
        )
        user_prompt = fake.calls[0]["user"]
        assert "10 visible words" in user_prompt
        assert "unique document words here" in user_prompt
        assert fake.calls[0]["model_id"] == "vendor/test-model"


class TestProviderModelAndSession:
    """Model IDs and session IDs are per-provider/per-conversation (#provider-fix)."""

    def test_uses_active_providers_model(self, engine_factory):
        engine, fake = engine_factory([md_with_words(10)])
        engine.summarize(
            "word " * 100, 100, LengthTarget.from_ratio(10), make_config(), threading.Event()
        )
        assert fake.calls[0]["model_id"] == "vendor/test-model"  # openrouter provider's model

        config_go = replace(make_config(), active_provider="opencode_go", model_id="glm-5.3-flash")
        engine_go, fake_go = engine_factory([md_with_words(10)])
        engine_go.summarize(
            "word " * 100, 100, LengthTarget.from_ratio(10), config_go, threading.Event()
        )
        assert fake_go.calls[0]["model_id"] == "glm-5.3-flash"  # bare Go ID, not vendor/test-model

    def test_one_stable_session_across_all_calls_of_a_run(self, engine_factory, counter):
        config = make_config(context_window_tokens=4096)
        paragraph = " ".join(["sentence"] * 200)
        text = "\n\n".join([paragraph] * 30)  # forces chunking
        source_words = counter.count_plain_words(text)
        responses = [md_with_words(100)] * 8 + [md_with_words(600)]
        engine, fake = engine_factory(responses)
        engine.summarize(text, source_words, LengthTarget.from_ratio(10), config, threading.Event())
        assert len(fake.calls) > 2
        sessions = {call["session_id"] for call in fake.calls}
        assert len(sessions) == 1
        assert all(str(s).startswith("ses_") for s in sessions)

    def test_distinct_sessions_for_distinct_runs(self, engine_factory):
        engine, fake = engine_factory([md_with_words(10), md_with_words(10)])
        for _ in range(2):
            engine.summarize(
                "word " * 100, 100, LengthTarget.from_ratio(10), make_config(), threading.Event()
            )
        assert len(fake.calls) == 2
        assert fake.calls[0]["session_id"] != fake.calls[1]["session_id"]


class TestRatioRetryLoop:
    def test_corrective_call_lands_in_tolerance(self, engine_factory):
        # target 100: first draft 50 (out), corrective 100 (in).
        engine, fake = engine_factory([md_with_words(50), md_with_words(100)])
        result = engine.summarize(
            "word " * 1000, 1000, LengthTarget.from_ratio(10), make_config(), threading.Event()
        )
        assert result.actual_visible_words == 100
        assert result.within_tolerance is True
        assert result.attempts_used == 2

    def test_keeps_closest_candidate_on_drift(self, engine_factory):
        # target 100: drafts 50 → 150 (no better) → 110 (better) → keep 110.
        engine, fake = engine_factory(
            [md_with_words(50), md_with_words(150), md_with_words(110)]
        )
        result = engine.summarize(
            "word " * 1000, 1000, LengthTarget.from_ratio(10), make_config(), threading.Event()
        )
        assert result.actual_visible_words == 110
        assert result.attempts_used == 3

    def test_retries_exhausted_returns_best(self, engine_factory):
        engine, fake = engine_factory(
            [md_with_words(50), md_with_words(51), md_with_words(52)]
        )
        result = engine.summarize(
            "word " * 1000, 1000, LengthTarget.from_ratio(10), make_config(), threading.Event()
        )
        assert result.actual_visible_words == 52  # closest of 50/51/52
        assert result.within_tolerance is False
        assert len(fake.calls) == 3

    def test_adjust_prompt_mentions_counts(self, engine_factory):
        engine, fake = engine_factory([md_with_words(50), md_with_words(100)])
        engine.summarize(
            "word " * 1000, 1000, LengthTarget.from_ratio(10), make_config(), threading.Event()
        )
        adjust_prompt = fake.calls[1]["user"]
        assert "50" in adjust_prompt
        assert "100" in adjust_prompt

    def test_adjust_call_carries_current_summary(self, engine_factory):
        # The corrective call must revise the existing draft, not ask the
        # model to expand/condense a summary that was never sent.
        draft = md_with_words(50, heading="# BestDraft")
        engine, fake = engine_factory([draft, md_with_words(100)])
        engine.summarize(
            "word " * 1000, 1000, LengthTarget.from_ratio(10), make_config(), threading.Event()
        )
        adjust_prompt = fake.calls[1]["user"]
        assert "BestDraft" in adjust_prompt
        assert draft in adjust_prompt

    def test_later_adjust_call_carries_kept_best_candidate(self, engine_factory):
        # When a corrective draft is worse it is discarded, so the next
        # adjustment must start from the retained best draft.
        engine, fake = engine_factory(
            [
                md_with_words(50, heading="# BestDraft"),
                md_with_words(150, heading="# RejectedDraft"),
                md_with_words(110),
            ]
        )
        engine.summarize(
            "word " * 1000, 1000, LengthTarget.from_ratio(10), make_config(), threading.Event()
        )
        second_adjust_prompt = fake.calls[2]["user"]
        assert "BestDraft" in second_adjust_prompt
        assert "RejectedDraft" not in second_adjust_prompt


class TestChunking:
    def test_oversized_document_chunked(self, engine_factory, counter):
        # 30 paragraphs of ~1800 chars ≈ 15k tokens > 40% of a 4096-token budget.
        config = make_config(context_window_tokens=4096)
        paragraph = " ".join(["sentence"] * 200)  # 200 words ≈ 1800 chars
        text = "\n\n".join([paragraph] * 30)
        source_words = counter.count_plain_words(text)
        # Small-enough partials keep the combined result within budget (no recursion):
        # 8 chunk calls + 1 synthesis landing inside ±15% of target 600.
        responses = [md_with_words(100, heading=f"## Part {i}") for i in range(8)]
        responses.append(md_with_words(600))
        engine, fake = engine_factory(responses)

        result = engine.summarize(
            text, source_words, LengthTarget.from_ratio(10), config, threading.Event()
        )
        assert result.chunks_used > 1
        chunk_calls = len(fake.calls) - 1  # last is synthesis
        assert chunk_calls == result.chunks_used
        # Final synthesis targeted the doc-level target.
        assert result.target_visible_words == max(10, round(source_words / 10))

    def test_recursive_reduce_when_partials_oversized(self, engine_factory, counter):
        config = make_config(context_window_tokens=4096)
        paragraph = " ".join(["sentence"] * 200)
        text = "\n\n".join([paragraph] * 30)
        source_words = counter.count_plain_words(text)

        # First-level chunk partials come back far too large → combined exceeds
        # the input budget → the engine must recursively reduce. Later section
        # calls (nested level) return small partials that converge.
        section_calls = 0

        def scripted(call):
            nonlocal section_calls
            if "SECTION:" in call["user"]:
                section_calls += 1
                if section_calls <= 8:
                    return md_with_words(5000, heading=f"## Part {section_calls}")
                return md_with_words(100)
            return md_with_words(20)  # synthesis calls

        engine, fake = engine_factory([scripted])
        result = engine.summarize(
            text, source_words, LengthTarget.from_ratio(10), config, threading.Event()
        )
        # Proves nested reduction happened: far more LLM calls than chunk count.
        assert len(fake.calls) > result.chunks_used + 1
        assert result.chunks_used > 1

    def test_cancel_mid_chunks_raises(self, engine_factory, counter):
        config = make_config(context_window_tokens=4096)
        paragraph = " ".join(["sentence"] * 200)
        text = "\n\n".join([paragraph] * 30)
        source_words = counter.count_plain_words(text)
        responses = [md_with_words(300)] * 10
        engine, fake = engine_factory(responses)
        cancel = threading.Event()

        original = engine._call_llm

        def cancel_after_first(*args, **kwargs):
            result_md = original(*args, **kwargs)
            cancel.set()
            return result_md

        engine._call_llm = cancel_after_first
        with pytest.raises(CancelledError):
            engine.summarize(text, source_words, LengthTarget.from_ratio(10), config, cancel)


class TestErrors:
    def test_empty_text_raises(self, engine_factory):
        engine, _ = engine_factory([])
        with pytest.raises(EmptyDocumentError):
            engine.summarize("", 0, LengthTarget.from_ratio(10), make_config(), threading.Event())

    def test_precancelled(self, engine_factory):
        engine, _ = engine_factory([md_with_words(10)])
        event = threading.Event()
        event.set()
        with pytest.raises(CancelledError):
            engine.summarize(
                "word " * 100, 100, LengthTarget.from_ratio(10), make_config(), event
            )


class TestWordTargets:
    """Absolute word-count targets (design §2.2): length independent of source."""

    def test_words_target_ignores_source_length(self, engine_factory):
        engine, fake = engine_factory([md_with_words(50)])
        result = engine.summarize(
            "word " * 1000,
            1000,
            LengthTarget.from_words(50),
            make_config(),
            threading.Event(),
        )
        assert result.target_visible_words == 50
        assert "50 visible words" in fake.calls[0]["user"]

    def test_words_target_chunking_reaches_doc_target(self, engine_factory, counter):
        config = make_config(context_window_tokens=4096)
        paragraph = " ".join(["sentence"] * 200)
        text = "\n\n".join([paragraph] * 30)
        source_words = counter.count_plain_words(text)
        responses = [md_with_words(100, heading=f"## Part {i}") for i in range(8)]
        responses.append(md_with_words(60))
        engine, fake = engine_factory(responses)

        result = engine.summarize(
            text, source_words, LengthTarget.from_words(60), config, threading.Event()
        )
        assert result.chunks_used > 1
        assert result.target_visible_words == 60
        # Synthesis call asks for the absolute target, not a ratio share.
        assert "60 visible words" in fake.calls[-1]["user"]
