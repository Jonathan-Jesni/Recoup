import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from recoup.policy import evaluate

NOW = datetime(2026, 8, 30, 12, 0, tzinfo=timezone.utc)


def gate(**kw):
    base = dict(amount_paise=10000, action_id="retry_same_cooldown",
                attempts_so_far=0, last_attempt_at=None, now=NOW)
    base.update(kw)
    return evaluate(**base)


def test_below_minimum_blocked_always():
    r = gate(amount_paise=4999)
    assert not r.allowed and r.reason == "below_minimum"
    assert gate(amount_paise=5000).allowed  # boundary: exactly ₹50 allowed


def test_max_two_attempts_then_stop():
    assert gate(attempts_so_far=1).allowed
    r = gate(attempts_so_far=2)
    assert not r.allowed and r.reason == "escalate_and_stop"


def test_cooldown_thirty_minutes():
    r = gate(last_attempt_at=NOW - timedelta(minutes=29))
    assert not r.allowed and r.reason == "cooldown_active"
    assert gate(last_attempt_at=NOW - timedelta(minutes=30)).allowed


def test_invalid_action_rejected_before_anything_else():
    r = gate(action_id="refund_everything", amount_paise=1)
    assert not r.allowed and r.reason == "invalid_action"


def test_escalation_allowed_even_after_attempts_exhausted():
    r = gate(action_id="escalate_human", attempts_so_far=2)
    assert r.allowed


def test_escalation_still_blocked_below_minimum():
    r = gate(action_id="escalate_human", amount_paise=100)
    assert not r.allowed and r.reason == "below_minimum"


def test_emi_blocked_below_three_thousand_rupees():
    r = gate(action_id="offer_emi", amount_paise=299999)
    assert not r.allowed and r.reason == "emi_below_minimum"
    assert gate(action_id="offer_emi", amount_paise=300000).allowed  # boundary: exactly ₹3,000
    assert gate(action_id="recovery_nudge", amount_paise=299999).allowed


def test_small_emi_offer_is_blocked_and_reported(tmp_path, monkeypatch):
    """The LLM suggests EMI on a small order: no link, and it shows as an exception."""
    from recoup import cli
    from recoup.schemas import Diagnosis

    events = json.loads(Path("data/events.json").read_text(encoding="utf-8"))
    event = next(e for e in events if 5000 <= e["amount_paise"] < 300000
                 and e["error_reason"] == "insufficient_funds")
    (tmp_path / "events.json").write_text(json.dumps([event]), encoding="utf-8")
    offer = Diagnosis(root_cause="low balance", action_id="offer_emi", justification="spread the cost", confidence=1.0)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "diagnose", lambda *a, **k: (offer, False))

    cli.run(policy="agent", events_path=str(tmp_path / "events.json"), limit=0,
            only_checkout="", dry_run=True, force_fail_checkout="", run_id="t")

    summary = json.loads((tmp_path / "runs/t/run.json").read_text(encoding="utf-8"))
    assert summary["links_created"] == 0
    assert summary["exceptions"] == {"emi_below_minimum": [event["checkout_id"]]}
