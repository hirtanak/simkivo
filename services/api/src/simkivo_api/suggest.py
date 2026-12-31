"""Next designs from a study's results: Bayesian optimisation with Gaussian processes.

numpy and scipy only. Inputs are scaled to the search ranges ([0, 1] per parameter); every
objective is turned into one to minimise (a "higher is better" KPI is negated) and scaled to
[0, 1] over the observed runs.

- One objective: a Gaussian process (Matern 5/2, one length scale per parameter, fitted by
  maximum likelihood) and expected improvement (EI).
- Several objectives: ParEGO. Each suggestion draws random weights and scalarises the scaled
  objectives (augmented Chebyshev), so the suggestions aim at different parts of the front.
- q suggestions at once: each chosen design is added with its predicted values ("kriging
  believer") before the next is chosen, and candidates closer than MIN_GAP to a known or
  chosen design are skipped.
- Constraints on result KPIs (g <= 0 where they hold): one GP per constraint, and EI is
  multiplied by the probability that all hold (constrained EI). The incumbent is the best
  feasible run; while no run is feasible, the most probably feasible design is chosen.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.optimize import minimize
from scipy.stats import norm

MIN_GAP = 0.03  # in scaled units: closer designs teach the model little
N_CANDIDATES = 4096


def matern52(a: np.ndarray, b: np.ndarray, ls: np.ndarray) -> np.ndarray:
    d = np.sqrt(np.maximum(((a[:, None, :] - b[None, :, :]) / ls) ** 2, 0).sum(-1))
    s5 = np.sqrt(5.0) * d
    return (1 + s5 + s5 ** 2 / 3) * np.exp(-s5)


@dataclass
class GP:
    """Zero-mean GP on standardised targets."""

    x: np.ndarray
    y: np.ndarray
    ls: np.ndarray
    sig: float
    noise: float

    @classmethod
    def fit(cls, x: np.ndarray, y: np.ndarray, rng: np.random.Generator) -> GP:
        mu, sd = float(y.mean()), float(y.std()) or 1.0
        z = (y - mu) / sd
        n, d = x.shape

        def nll(theta: np.ndarray) -> float:
            ls, sig, noise = np.exp(theta[:d]), np.exp(theta[d]), np.exp(theta[d + 1])
            k = sig ** 2 * matern52(x, x, ls) + (noise ** 2 + 1e-8) * np.eye(n)
            try:
                c = cho_factor(k, lower=True)
            except np.linalg.LinAlgError:
                return 1e10
            alpha = cho_solve(c, z)
            return float(0.5 * z @ alpha + np.log(np.diag(c[0])).sum() + 0.5 * n * np.log(2 * np.pi))

        bounds = [(np.log(0.03), np.log(5.0))] * d + [(np.log(0.1), np.log(10.0)),
                                                      (np.log(1e-3), np.log(1.0))]
        best = None
        for start in [np.r_[np.full(d, np.log(0.3)), 0.0, np.log(0.05)],
                      *(np.array([rng.uniform(lo, hi) for lo, hi in bounds]) for _ in range(3))]:
            r = minimize(nll, start, method="L-BFGS-B", bounds=bounds)
            if best is None or r.fun < best.fun:
                best = r
        th = best.x
        return cls.restore(x, z, np.exp(th[:d]), float(np.exp(th[d])), float(np.exp(th[d + 1])), mu, sd)

    @classmethod
    def restore(cls, x: np.ndarray, z: np.ndarray, ls: np.ndarray, sig: float, noise: float,
                mu: float, sd: float) -> GP:
        """A fitted GP from its data and hyperparameters (z = standardised targets)."""
        gp = cls(x, z, ls, sig, noise)
        gp._mu, gp._sd = mu, sd
        k = sig ** 2 * matern52(x, x, ls) + (noise ** 2 + 1e-8) * np.eye(len(x))
        gp._c = cho_factor(k, lower=True)
        gp._alpha = cho_solve(gp._c, z)
        return gp

    def predict(self, xs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Mean and standard deviation, in the units of the training targets."""
        ks = self.sig ** 2 * matern52(xs, self.x, self.ls)
        mean = ks @ self._alpha
        v = cho_solve(self._c, ks.T)
        var = np.maximum(self.sig ** 2 - (ks * v.T).sum(1), 1e-12)
        return mean * self._sd + self._mu, np.sqrt(var) * self._sd


def expected_improvement(mean: np.ndarray, sd: np.ndarray, best: float) -> np.ndarray:
    """For minimisation."""
    z = (best - mean) / sd
    return (best - mean) * norm.cdf(z) + sd * norm.pdf(z)


@dataclass
class Suggestion:
    x: np.ndarray  # scaled to [0, 1]
    ei: float
    mean: list[float]  # per objective, in the minimised (sign-adjusted) units
    sd: list[float]
    feasible_p: float | None = None  # probability that all constraints hold; None = no constraints


def feasibility(models: Sequence[GP], xs: np.ndarray,
                kinds: Sequence[tuple[str, str]] | None = None) -> np.ndarray:
    """Probability that every constraint holds (g <= 0). kinds: (KPI, "<=" or ">=") per constraint;
    those of one KPI share its distribution (an interval), different KPIs are taken as independent."""
    kinds = kinds or [(str(j), "<=") for j in range(len(models))]
    sides: dict[str, dict[str, np.ndarray]] = {}
    for gp, (kpi, op) in zip(models, kinds, strict=True):
        mean, sd = gp.predict(xs)
        p = norm.cdf(-mean / sd)
        side = sides.setdefault(kpi, {})
        side[op] = np.minimum(side[op], p) if op in side else p
    out = np.ones(len(xs))
    for side in sides.values():  # P(lo <= y <= hi) = P(y <= hi) + P(y >= lo) - 1
        out *= np.maximum(sum(side.values()) - (len(side) - 1), 0.0)
    return out


def suggest(x: np.ndarray, y: np.ndarray, q: int, seed: int = 1,
            valid: Callable[[np.ndarray], bool] | None = None,
            g: np.ndarray | None = None,
            kinds: Sequence[tuple[str, str]] | None = None) -> list[Suggestion]:
    """q new points in [0, 1]^d for observations x (n, d) and objectives y (n, m), all minimised;
    g (n, k): constraint margins of the observations, <= 0 where a constraint holds; kinds: see
    feasibility."""
    rng = np.random.default_rng(seed)
    n, d = x.shape
    m = y.shape[1]
    lo, hi = y.min(0), y.max(0)
    span = np.where(hi > lo, hi - lo, 1.0)
    models = [GP.fit(x, y[:, j], rng) for j in range(m)]  # for the predictions shown
    cons = [GP.fit(x, g[:, j], rng) for j in range(g.shape[1])] if g is not None and g.size else []
    ok = (g <= 0).all(1) if cons else np.ones(n, bool)
    xs, ys = x.copy(), (y - lo) / span  # scaled objectives, grown with believed points
    out: list[Suggestion] = []
    for _ in range(q):
        if m == 1:
            s = ys[:, 0]
        else:
            w = rng.dirichlet(np.ones(m))
            s = (ys * w).max(1) + 0.05 * (ys @ w)
        gp = GP.fit(xs, s, rng)
        # incumbent: the best feasible observation (believed points count as feasible: they
        # were chosen as probably feasible); none feasible yet -> look for feasibility only
        known = np.r_[ok, np.ones(len(xs) - n, bool)]
        best = float(s[known].min()) if known[:n].any() else None

        def acq(p: np.ndarray, gp: GP = gp, best: float | None = best) -> np.ndarray:
            pf = feasibility(cons, p, kinds) if cons else 1.0
            return pf if best is None else expected_improvement(*gp.predict(p), best) * pf

        cand = rng.random((N_CANDIDATES, d))
        ei = acq(cand)
        # refine the most promising candidates locally
        for i in np.argsort(-ei)[:5]:
            r = minimize(lambda p: -float(acq(p[None])[0]), cand[i], method="L-BFGS-B",
                         bounds=[(0.0, 1.0)] * d)
            cand = np.vstack([cand, r.x])
            ei = np.append(ei, -r.fun)
        gap = np.sqrt(((cand[:, None, :] - xs[None, :, :]) ** 2).sum(-1)).min(1)
        ei = np.where(gap < MIN_GAP, -np.inf, ei)
        chosen = None
        for i in np.argsort(-ei):
            if not np.isfinite(ei[i]):
                break
            if valid is None or valid(cand[i]):
                chosen = i
                break
        if chosen is None:
            break
        p = cand[chosen]
        preds = [mdl.predict(p[None]) for mdl in models]
        out.append(Suggestion(p, float(ei[chosen]), [float(mu[0]) for mu, _ in preds],
                              [float(sd[0]) for _, sd in preds],
                              float(feasibility(cons, p[None], kinds)[0]) if cons else None))
        believed = (np.array([mu[0] for mu, _ in preds]) - lo) / span
        xs, ys = np.vstack([xs, p]), np.vstack([ys, believed])
    return out


def min_runs(n_params: int) -> int:
    """Completed runs needed before a model is worth fitting."""
    return max(5, 2 * n_params)


def scale(values: Sequence[float], lo: float, hi: float) -> list[float]:
    return [(v - lo) / (hi - lo) if hi > lo else 0.5 for v in values]
