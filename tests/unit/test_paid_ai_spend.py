"""Daily spend cap for paid OpenRouter models (ADR-086). No network: the HTTP post is faked."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from tests.conftest import SHIPPED_CONFIGS
from trader.assistant import free_review as fr
from trader.assistant.spend import PaidAiSettings, SpendGuard, guard_for, is_free
from trader.perps import review_agents as ra

PAID, FREE = "anthropic/claude-haiku-5.5", "nvidia/nemotron-3-ultra-550b-a55b:free"
NOW = datetime(2026, 12, 17, 19, 0, tzinfo=UTC)


class Ans(BaseModel):
    ok: bool


class Post:
    """Answers every request with a valid reply that costs ``cost`` (None: no cost field)."""

    def __init__(self, cost: float | None, usage: dict[str, Any] | None = None) -> None:
        self.cost, self.usage, self.bodies = cost, usage, []  # type: ignore[var-annotated]

    def __call__(
        self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        self.bodies.append(body)
        usage = dict(self.usage or {})
        if self.cost is not None:
            usage["cost"] = self.cost
        return {
            "model": body["models"][0],
            "choices": [{"message": {"content": '{"ok": true}'}}],
            "usage": usage,
        }


def _guard(tmp_path: Path, cap: float = 0.01, now: datetime = NOW) -> SpendGuard:
    cfg = PaidAiSettings(
        enabled=True, daily_spend_cap_usd=cap, prices_usd_per_mtok={PAID: (0.1, 0.5)}
    )
    return SpendGuard(tmp_path / "state" / "ai-spend.json", cfg, now=lambda: now)


def _client(post: Post, guard: SpendGuard | None) -> fr.FreeReviewer:
    cfg = ra.FreeTradeReviews(enabled=True, models=[PAID, FREE], retries=0)
    return fr.FreeReviewer("k", cfg, post, spend=guard)


def test_shipped_config_puts_paid_models_first_with_a_free_fallback() -> None:
    s = ra.load_assistant_settings(SHIPPED_CONFIGS)
    t = s.ai_trade_decisions
    assert s.paid_ai.enabled and 0 < s.paid_ai.daily_spend_cap_usd <= 1.0
    # Trade calls on Haiku; the challenger is another family (ADR-061).
    assert "haiku" in t.models[0] and "haiku" in t.panel.orchestrator_models[0]
    assert "flash-lite" in t.panel.challenger_models[0]
    for models in (
        t.models,
        t.panel.challenger_models,
        t.panel.macro_models,
        t.panel.orchestrator_models,
        t.panel.ta_analyst.models,
        s.free_trade_reviews.models,
    ):
        assert not is_free(models[0]) and is_free(models[-1]), models


def test_under_the_cap_sends_the_full_list_and_records_the_cost(tmp_path: Path) -> None:
    g, post = _guard(tmp_path), Post(0.004)
    a, model, n, why = _client(post, g).ask("sys", {}, [PAID, FREE], Ans)
    assert a is not None and model == PAID and n == 1 and why == ""
    assert post.bodies[0]["models"] == [PAID, FREE]
    led = json.loads(g.path.read_text())["days"]["2026-12-17"]
    assert led["calls"] == 1 and abs(led["usd"] - 0.004) < 1e-9
    assert led["by_model"][PAID]["calls"] == 1


def test_at_the_cap_only_free_models_are_sent(tmp_path: Path) -> None:
    g, post = _guard(tmp_path, cap=0.005), Post(0.006)
    c = _client(post, g)
    c.ask("sys", {}, [PAID, FREE], Ans)
    assert g.spent_today() >= 0.005
    c.ask("sys", {}, [PAID, FREE], Ans)
    assert post.bodies[-1]["models"] == [FREE] and post.bodies[-1]["model"] == FREE


def test_at_the_cap_with_no_free_model_skips_without_a_request(tmp_path: Path) -> None:
    g, post = _guard(tmp_path, cap=0.0), Post(0.0)
    a, _, n, why = _client(post, g).ask("sys", {}, [PAID], Ans)
    assert a is None and n == 0 and post.bodies == [] and "spend cap" in why


def test_cost_is_estimated_when_the_reply_has_none(tmp_path: Path) -> None:
    g = _guard(tmp_path)
    usage = {"prompt_tokens": 10_000, "completion_tokens": 2_000}
    assert abs(g.cost_of(PAID, {"usage": usage}) - 0.002) < 1e-9
    assert g.cost_of(FREE, {"usage": usage}) == 0.0
    # Unknown paid model: the conservative default price; no numbers: a typical request.
    assert abs(g.cost_of("x/unknown", {"usage": usage}) - 0.06) < 1e-9
    assert g.cost_of(PAID, {}) > 0


def test_a_new_day_starts_at_zero_and_old_days_are_pruned(tmp_path: Path) -> None:
    g = _guard(tmp_path, cap=1.0)
    for d in range(40):
        g.now = lambda d=d: NOW + timedelta(days=d)  # type: ignore[misc]
        g.record(PAID, {"usage": {"cost": 0.5}})
    days = json.loads(g.path.read_text())["days"]
    assert len(days) == 31
    g.now = lambda: NOW + timedelta(days=41)  # type: ignore[method-assign]
    assert g.spent_today() == 0.0


def test_disabled_or_unreadable_ledger_never_blocks(tmp_path: Path) -> None:
    assert guard_for(PaidAiSettings(), tmp_path) is None
    g = _guard(tmp_path, cap=1.0)
    g.path.parent.mkdir(parents=True)
    g.path.write_text("not json")
    assert g.spent_today() == 0.0 and g.allowed([PAID]) == ([PAID], "")
    post = Post(0.001)
    a, *_ = _client(post, None).ask("sys", {}, [PAID, FREE], Ans)  # no guard: plain list
    assert a is not None and post.bodies[0]["models"] == [PAID, FREE]


def test_a_ledger_that_cannot_be_written_keeps_the_answer_and_the_cap(tmp_path: Path) -> None:
    g, post = _guard(tmp_path, cap=0.005), Post(0.006)

    def boom(model: str, cost: float) -> None:
        raise PermissionError("read-only")

    g._write = boom  # type: ignore[method-assign]
    c = _client(post, g)
    a, model, n, _ = c.ask("sys", {}, [PAID, FREE], Ans)
    assert a is not None and model == PAID and n == 1  # not re-bought, not lost
    c.ask("sys", {}, [PAID, FREE], Ans)
    assert post.bodies[-1]["models"] == [FREE]  # this process's own total still caps it


def test_a_ledger_of_the_wrong_shape_never_raises(tmp_path: Path) -> None:
    g = _guard(tmp_path, cap=1.0)
    g.path.parent.mkdir(parents=True)
    for bad in (
        "[]",
        "null",
        '{"days": {"2026-12-17": "x"}}',
        '{"days": {"2026-12-17": {"usd": "?"}}}',
    ):
        g.path.write_text(bad)
        assert g.allowed([PAID]) == ([PAID], "")
        g.record(PAID, {"usage": {"cost": 0.001}})
    assert json.loads(g.path.read_text())["days"]["2026-12-17"]["calls"] >= 1


class RefusingPost(Post):
    """Refuses any request that includes a paid model, like a key with a $0 limit."""

    def __call__(
        self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        if any(not is_free(m) for m in body["models"]):
            self.bodies.append(body)
            raise RuntimeError(
                'HTTP 403: {"error":{"message":"Key limit exceeded (monthly limit)"}}'
            )
        return super().__call__(url, headers, body, timeout)


def test_a_key_limit_refusal_falls_back_to_free_at_once_and_stays_there() -> None:
    post = RefusingPost(None)
    c = _client(post, None)
    a, model, n, _ = c.ask("sys", {}, [PAID, FREE], Ans)
    assert a is not None and model == FREE and n == 2
    assert post.bodies[-1]["models"] == [FREE]
    a, model, n, _ = c.ask("sys", {}, [PAID, FREE], Ans)  # no paid attempt while blocked
    assert a is not None and n == 1 and post.bodies[-1]["models"] == [FREE]
    c.paid_blocked_until = 0.0  # the hour passed: paid is tried again
    c.ask("sys", {}, [PAID, FREE], Ans)
    assert post.bodies[-2]["models"] == [PAID, FREE]


def test_a_key_limit_refusal_with_no_free_model_skips() -> None:
    post = RefusingPost(None)
    a, _, n, why = _client(post, None).ask("sys", {}, [PAID], Ans)
    assert a is None and n == 1 and "Key limit" in why
    a, _, n, why = _client(post, None).ask("sys", {}, [PAID], Ans)
    assert a is None


def test_other_errors_do_not_block_paid_models() -> None:
    class Fail(Post):
        def __call__(
            self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
        ) -> dict[str, Any]:
            self.bodies.append(body)
            raise RuntimeError("HTTP 500: upstream error")

    post = Fail(None)
    c = _client(post, None)
    c.ask("sys", {}, [PAID, FREE], Ans)
    assert c.paid_blocked_until == 0.0
