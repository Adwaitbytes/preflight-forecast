from __future__ import annotations

import math
import random

import pytest

from forecast.prune_model import FEATURES, features, fit_logistic, solve_linear
from forecast.source import RAO_PER_TAO, SubnetNeurons
from forecast.targets.base import Instance

from .fakes import FnSource, neuron, neurons, subnet


def test_solve_linear() -> None:
    assert solve_linear([[2.0, 1.0], [1.0, 3.0]], [3.0, 5.0]) == pytest.approx([0.8, 1.4])
    with pytest.raises(ArithmeticError):
        solve_linear([[1.0, 2.0], [2.0, 4.0]], [1.0, 2.0])


def test_logistic_recovers_a_known_model() -> None:
    rng = random.Random(5)
    rows: list[list[float]] = []
    labels: list[bool] = []
    for _ in range(4_000):
        x = [rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1)]
        p = 1 / (1 + math.exp(-(-1.0 + 2.0 * x[0] - 1.0 * x[1])))
        rows.append(x)
        labels.append(rng.random() < p)
    model = fit_logistic(rows, labels, l2=0.1)
    w = [model.weights[i + 1] / model.scales[i] for i in range(3)]
    assert w[0] == pytest.approx(2.0, abs=0.2)
    assert w[1] == pytest.approx(-1.0, abs=0.15)
    assert abs(w[2]) < 0.15
    assert model.predict([3.0, 0.0, 0.0]) > 0.95 > 0.05 > model.predict([-3.0, 0.0, 0.0])


def test_logistic_survives_a_constant_feature() -> None:
    model = fit_logistic([[1.0, float(i % 2)] for i in range(50)], [i % 2 == 0 for i in range(50)])
    assert 0.0 < model.predict([1.0, 0.0]) < 1.0


def test_logistic_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        fit_logistic([], [])


def test_features_read_the_pruning_position_and_pressure() -> None:
    day = 7_200

    def rows(netuid: int, block: int) -> SubnetNeurons:
        return neurons(netuid, block, [
            neuron(0, "owner", 0.0, owner=True),
            neuron(1, "a", 1.0, incentive=0.01, last_update=block - 100),
            neuron(2, "b", 5.0, incentive=0.02 if block >= 20 * day else 0.01, last_update=block),
            neuron(3, "new", 0.0, registered=block - 10),  # immune, registered today
        ])

    view = FnSource(
        subnets_fn=lambda b: {1: subnet(1, tao=10, burn=2 * RAO_PER_TAO)},
        neurons_fn=rows,
    )
    x = features(view, Instance("prune", "k", 1, uid=2, hotkey="b", bucket=1), 20 * day, day)
    assert x is not None and len(x) == len(FEATURES)
    named = dict(zip(FEATURES, x, strict=True))
    assert named["position"] == 1.0
    assert named["log_regs_1d"] == pytest.approx(math.log(2))
    assert named["incentive_change_1d"] == pytest.approx(1.0)
    assert named["log_burn"] == pytest.approx(math.log(2 + 1e-6))
    assert features(view, Instance("prune", "k", 1, uid=2, hotkey="someone else"), 20 * day, day) is None


def backtest_like(seed: int = 52, n: int = 1_000) -> tuple[list[list[float]], list[bool]]:
    """The prune panel's shape: 3.5% positives, an incentive that is zero on half the
    seats and log-normal with sigma 4 on the rest, and staleness with rare outliers."""
    rng = random.Random(seed)
    rows: list[list[float]] = []
    labels: list[bool] = []
    for _ in range(n):
        position = float(rng.randrange(8))
        regs = rng.expovariate(1 / 6)
        idle = rng.random() < 0.5
        incentive = 0.0 if idle else math.exp(rng.gauss(-8, 4))
        stale = rng.expovariate(0.5) if rng.random() < 0.97 else rng.uniform(40, 400)
        burn = math.log(0.0005 if rng.random() < 0.7 else rng.uniform(0.05, 2))
        z = -10 - 0.6 * position + 0.3 * regs + 4 * idle + 0.02 * stale - 0.2 * burn
        rows.append([position, math.log1p(regs), incentive, stale, burn, float(idle)])
        labels.append(rng.random() < 1 / (1 + math.exp(-z)))
    return rows, labels


# sklearn 1.x LogisticRegression(C=1.0, solver="lbfgs", tol=1e-12, max_iter=10_000) on the
# same rows, standardised with the population standard deviation: intercept, then weights.
SKLEARN = (
    -6.797275950332789, -0.8856884866591753, 2.5210715400445403, -0.042674537479787236,
    1.0126418713514211, -0.39521713252271823, 1.4365640143049405,
)


def test_logistic_matches_sklearn_where_undamped_newton_diverges() -> None:
    rows, labels = backtest_like()
    assert sum(labels) == 35
    model = fit_logistic(rows, labels, l2=1.0)
    assert model.weights == pytest.approx(SKLEARN, abs=1e-4)
