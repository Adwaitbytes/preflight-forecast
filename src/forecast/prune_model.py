"""A light prune-risk model for the reference miner, after the backtest's best one.

`backtest/uid_models.py` found gradient boosting on about 22 chain features beat the
chain's own pruning rule by a wide margin (Brier skill +0.41 against +0.16 at 7 days).
This is the light version a miner can run with no dependencies: the strongest of those
features, read from a `SourceView`, and an L2-regularised logistic regression fitted by
Newton's method in pure Python on the miner's own trailing history.

Features, each at the forecast block t, for the UID an instance names:
    position in the pruning order and how many UIDs are prunable
    registrations on the subnet over the last 1 and 7 days
    the chain rule: expected registrations over the horizon / position from the bottom
    UIDs leaving immunity within the horizon (each lands below or above this one)
    incentive now and its change over a day
    age since registration, and how stale its last update is
    the subnet's burn (log TAO) and fill
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from .source import BLOCKS_PER_DAY, RAO_PER_TAO, SourceView
from .targets.base import Instance
from .targets.prune import prune_order

FEATURES = (
    "position",
    "log_prunable",
    "log_regs_1d",
    "log_regs_7d",
    "log_rule",
    "log_leaving_immunity",
    "incentive",
    "incentive_change_1d",
    "log_age_days",
    "stale_days",
    "log_burn",
    "fill",
)


def features(view: SourceView, instance: Instance, block: int, horizon_blocks: int) -> list[float] | None:
    """The feature vector of `instance` at `block`, or None when the UID changed hands or
    the state is missing."""
    state = view.neurons(instance.netuid, block)
    subnets = view.subnets(block)
    if state is None or subnets is None or instance.uid is None or instance.netuid not in subnets:
        return None
    me = state.holder(instance.uid)
    if me is None or me.hotkey != instance.hotkey:
        return None
    order = prune_order(state, block)
    position = next((i for i, n in enumerate(order) if n.uid == instance.uid), len(order))
    ages = [block - n.block_at_registration for n in state.neurons]
    regs_1d = sum(1 for a in ages if 0 <= a < BLOCKS_PER_DAY)
    regs_7d = sum(1 for a in ages if 0 <= a < 7 * BLOCKS_PER_DAY)
    expected = regs_7d * horizon_blocks / (7 * BLOCKS_PER_DAY)
    leaving = sum(
        1 for a in ages if 0 <= a < state.immunity_period <= a + horizon_blocks
    )
    earlier = view.neurons(instance.netuid, block - BLOCKS_PER_DAY)
    before = earlier.holder(instance.uid) if earlier is not None else None
    incentive_then = before.incentive if before is not None and before.hotkey == me.hotkey else me.incentive
    subnet = subnets[instance.netuid]
    stale = (block - me.last_update) / BLOCKS_PER_DAY if me.last_update else 30.0
    return [
        float(position),
        math.log1p(len(order)),
        math.log1p(regs_1d),
        math.log1p(regs_7d),
        math.log1p(expected / (position + 1)),
        math.log1p(leaving),
        me.incentive * 100.0,
        (me.incentive - incentive_then) * 100.0,
        math.log1p(max(0, block - me.block_at_registration) / BLOCKS_PER_DAY),
        min(max(stale, 0.0), 30.0) / 30.0,
        math.log(subnet.burn_rao / RAO_PER_TAO + 1e-6),
        subnet.num_uids / max(1, subnet.max_uids),
    ]


@dataclass(frozen=True)
class Logistic:
    """p = sigmoid(w0 + sum_j w_j * (x_j - mean_j) / scale_j)."""

    weights: tuple[float, ...]
    means: tuple[float, ...]
    scales: tuple[float, ...]

    def predict(self, x: Sequence[float]) -> float:
        z = self.weights[0] + math.fsum(
            w * (v - m) / s for w, v, m, s in zip(self.weights[1:], x, self.means, self.scales, strict=True)
        )
        return 1.0 / (1.0 + math.exp(-min(max(z, -35.0), 35.0)))


def solve_linear(matrix: list[list[float]], vector: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting, for the small Newton systems here."""
    n = len(vector)
    a = [[*row, vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        a[col], a[pivot] = a[pivot], a[col]
        if abs(a[col][col]) < 1e-12:
            raise ArithmeticError("singular Newton system")
        for r in range(col + 1, n):
            factor = a[r][col] / a[col][col]
            for c in range(col, n + 1):
                a[r][c] -= factor * a[col][c]
    out = [0.0] * n
    for r in range(n - 1, -1, -1):
        out[r] = (a[r][n] - sum(a[r][c] * out[c] for c in range(r + 1, n))) / a[r][r]
    return out


def _objective(xs: Sequence[Sequence[float]], ys: Sequence[float], w: Sequence[float], l2: float) -> float:
    """The penalised negative log-likelihood Newton minimises (intercept not penalised)."""
    terms: list[float] = []
    for x, y in zip(xs, ys, strict=True):
        z = math.fsum(wi * xi for wi, xi in zip(w, x, strict=True))
        # log(1 + e^z) - y z, without overflow on either side
        softplus = z + math.log1p(math.exp(-z)) if z > 0 else math.log1p(math.exp(z))
        terms.append(softplus - y * z)
    total = math.fsum(terms)
    return total + 0.5 * l2 * math.fsum(wi * wi for wi in w[1:])


def fit_logistic(
    rows: Sequence[Sequence[float]],
    labels: Sequence[bool],
    *,
    l2: float = 1.0,
    iterations: int = 100,
    tolerance: float = 1e-10,
) -> Logistic:
    """Maximum a posteriori logistic regression on standardised features (the intercept is
    not penalised), by damped Newton: each step is halved until the penalised
    log-likelihood improves. Undamped steps overshoot on real chain features (rare
    positives, heavy tails) and diverge within two iterations."""
    if not rows or len(rows) != len(labels):
        raise ValueError("need as many labels as rows, and at least one")
    d = len(rows[0])
    n = len(rows)
    means = [math.fsum(r[j] for r in rows) / n for j in range(d)]
    scales = [
        math.sqrt(math.fsum((r[j] - means[j]) ** 2 for r in rows) / n) or 1.0 for j in range(d)
    ]
    xs = [[1.0, *((r[j] - means[j]) / scales[j] for j in range(d))] for r in rows]
    ys = [1.0 if y else 0.0 for y in labels]
    w = [0.0] * (d + 1)
    rate = sum(ys) / n
    w[0] = math.log(max(rate, 1e-4) / max(1 - rate, 1e-4))
    current = _objective(xs, ys, w, l2)
    for _ in range(iterations):
        grad = [0.0] * (d + 1)
        hess = [[0.0] * (d + 1) for _ in range(d + 1)]
        for x, y in zip(xs, ys, strict=True):
            z = min(max(sum(wi * xi for wi, xi in zip(w, x, strict=True)), -35.0), 35.0)
            p = 1.0 / (1.0 + math.exp(-z))
            g = p - y
            h = p * (1.0 - p)
            for i in range(d + 1):
                grad[i] += g * x[i]
                hx = h * x[i]
                row = hess[i]
                for j in range(i, d + 1):
                    row[j] += hx * x[j]
        for i in range(d + 1):
            for j in range(i):
                hess[i][j] = hess[j][i]
            if i > 0:
                grad[i] += l2 * w[i]
                hess[i][i] += l2
        step = solve_linear(hess, grad)
        # Backtracking: halve the Newton step until the objective does not get worse.
        scale = 1.0
        while True:
            trial = [wi - scale * si for wi, si in zip(w, step, strict=True)]
            value = _objective(xs, ys, trial, l2)
            if value <= current or scale < 1e-10:
                break
            scale *= 0.5
        if value > current:
            break  # no descent along the Newton direction: at the optimum to precision
        improvement = current - value
        w, current = trial, value
        if max(abs(scale * si) for si in step) < 1e-9 or improvement <= tolerance * max(1.0, abs(current)):
            break
    return Logistic(weights=tuple(w), means=tuple(means), scales=tuple(scales))
