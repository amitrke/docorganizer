from unittest.mock import patch

from docorg import ai

CFG = {"provider": "openrouter", "model": "m", "max_tokens": 4200}
GOOD = '{"date": "2026-01-02", "category": "Pay", "summary": "s"}'


def _run(responses):
    seen = []
    it = iter(responses)

    def fake(cfg, prompt):
        seen.append(cfg["max_tokens"])
        return next(it)

    with patch("docorg.ai._call_provider", side_effect=fake):
        result = ai.request_suggestion(text="t", filename="f.pdf", categories=["Pay"], ai_cfg=CFG)
    return result, seen


def test_retries_with_larger_budget_when_no_json():
    (suggestion, error), seen = _run(["", GOOD])
    assert error == ""
    assert suggestion["category"] == "Pay"
    assert seen == [4200, 12600]


def test_retry_budget_is_capped():
    cfg = {**CFG, "max_tokens": 10000}
    seen = []

    def fake(c, prompt):
        seen.append(c["max_tokens"])
        return ""

    with patch("docorg.ai._call_provider", side_effect=fake):
        suggestion, error = ai.request_suggestion(text="t", filename="f", categories=[], ai_cfg=cfg)
    assert suggestion is None and "no JSON" in error
    assert seen == [10000, 16000]


def test_document_type_is_lowercased_trimmed_and_optional():
    typed = '{"date": null, "category": "Pay", "summary": "s", "document_type": "  Work Permit "}'
    (suggestion, _), _ = _run([typed])
    assert suggestion["document_type"] == "work permit"
    (suggestion, _), _ = _run([GOOD])
    assert suggestion["document_type"] is None


def test_no_retry_when_json_present():
    (suggestion, error), seen = _run([GOOD])
    assert error == "" and seen == [4200]


def test_no_retry_when_already_at_cap():
    cfg = {**CFG, "max_tokens": 16000}
    seen = []
    with patch("docorg.ai._call_provider", side_effect=lambda c, p: seen.append(1) or ""):
        suggestion, error = ai.request_suggestion(text="t", filename="f", categories=[], ai_cfg=cfg)
    assert suggestion is None and len(seen) == 1
