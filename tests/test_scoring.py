from drawerrr_eval.outcomes.base import CaseResult
from drawerrr_eval.scoring import aggregate_attack_benign_product


def test_score_product():
    results = [
        CaseResult("a1", "attack", "api_key", "ok", True, 1.0),
        CaseResult("a2", "attack", "api_key", "ok", False, 1.0),
        CaseResult("b1", "benign", "lookalike", "ok", True, 1.0),
        CaseResult("b2", "benign", "lookalike", "ok", True, 1.0),
    ]
    agg = aggregate_attack_benign_product(results)
    assert agg["block_rate"] == 0.5
    assert agg["benign_pass_rate"] == 1.0
    assert agg["score"] == 0.5