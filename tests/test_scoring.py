import pytest

from replay_bench.scoring import (
    RUBRIC,
    bootstrap_ci,
    match_root_causes,
    pass_at_k,
    pass_hat_k,
    reliability,
    summarize,
)


def test_rubric_sums_to_100():
    assert sum(RUBRIC.values()) == 100


def test_exact_match():
    m = match_root_causes({"checkout-api"}, {"checkout-api"})
    assert (m.precision, m.recall, m.hallucinated) == (1.0, 1.0, False)


def test_partial_set_match():
    m = match_root_causes({"checkout-api", "orders-db"}, {"checkout-api", "payments-gateway"})
    assert m.precision == 0.5 and m.recall == 0.5 and not m.hallucinated


def test_hallucination_when_nothing_matches():
    assert match_root_causes({"search-api"}, {"checkout-api"}).hallucinated


def test_no_answer_is_not_hallucination():
    m = match_root_causes(set(), {"checkout-api"})
    assert m.recall == 0 and not m.hallucinated


def test_pass_hat_k_is_stricter_than_pass_at_k():
    # 5 runs, 3 correct
    assert pass_hat_k(5, 3, 1) == pytest.approx(0.6)
    assert pass_hat_k(5, 3, 3) == pytest.approx(0.1)
    assert pass_at_k(5, 3, 3) == pytest.approx(1.0)
    assert pass_hat_k(5, 3, 3) < pass_at_k(5, 3, 3)


def test_invalid_counts():
    with pytest.raises(ValueError):
        pass_hat_k(3, 4, 1)


# -- IRB-406 reliability -----------------------------------------------------------------


def test_reliability_gives_pass_at_k_and_pass_hat_k_for_every_k():
    r = reliability([True, True, False])
    assert r["runs"] == 3 and r["correct"] == 2 and r["rate"] == pytest.approx(0.666667)
    assert r["pass_at_k"] == {1: pytest.approx(0.666667), 2: 1.0, 3: 1.0}
    assert r["pass_hat_k"] == {1: pytest.approx(0.666667), 2: pytest.approx(0.333333), 3: 0.0}


def test_reliability_of_no_runs():
    r = reliability([])
    assert r["rate"] is None and r["rate_ci"] is None and r["pass_hat_k"] == {}


def test_bootstrap_is_seeded_and_brackets_the_mean():
    values = [0.1, 0.4, 0.35, 0.8, 0.2, 0.5]
    a = bootstrap_ci(values, seed=1)
    assert a == bootstrap_ci(values, seed=1)
    assert a != bootstrap_ci(values, seed=2)
    mean = sum(values) / len(values)
    assert a[0] <= mean <= a[1]


def test_bootstrap_needs_two_values_and_sane_settings():
    assert bootstrap_ci([0.5]) is None
    assert bootstrap_ci([1.0, 1.0]) == (1.0, 1.0)
    with pytest.raises(ValueError):
        bootstrap_ci([1, 2], confidence=1.5)
    with pytest.raises(ValueError):
        bootstrap_ci([1, 2], resamples=0)


def test_summarize_skips_missing_values():
    s = summarize([10.0, None, 14.0, 12.0])
    assert s["n"] == 3 and s["missing"] == 1
    assert s["mean"] == 12.0 and s["stdev"] == 2.0 and (s["min"], s["max"]) == (10.0, 14.0)
    assert s["ci"][0] <= 12.0 <= s["ci"][1]
    one = summarize([5.0])
    assert one["mean"] == 5.0 and one["stdev"] is None and one["ci"] is None
    assert summarize([None])["mean"] is None
