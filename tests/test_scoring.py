import pytest

from replay_bench.scoring import RUBRIC, match_root_causes, pass_at_k, pass_hat_k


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
