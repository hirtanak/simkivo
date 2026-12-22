import numpy as np
from simkivo_api.suggest import GP, min_runs, suggest


def quad(x):
    return ((x - np.array([0.7, 0.25])) ** 2).sum(1)


def test_gp_fits_and_is_unsure_far_from_data():
    rng = np.random.default_rng(0)
    x = rng.random((12, 2))
    gp = GP.fit(x, quad(x), rng)
    mean, sd = gp.predict(x)
    assert np.abs(mean - quad(x)).max() < 0.02  # interpolates its data
    _, far = gp.predict(np.array([[3.0, 3.0]]))
    assert far[0] > sd.max() * 5


def test_suggestions_beat_random_search_on_a_bowl():
    gaps_bo, gaps_rand = [], []
    for seed in range(4):
        rng = np.random.default_rng(seed)
        x = rng.random((6, 2))
        y = quad(x)[:, None]
        for _ in range(4):  # 4 rounds of 2 suggestions
            new = np.array([s.x for s in suggest(x, y, 2, seed=seed)])
            x, y = np.vstack([x, new]), np.vstack([y, quad(new)[:, None]])
        gaps_bo.append(y.min())
        r = np.random.default_rng(100 + seed).random((14, 2))
        gaps_rand.append(quad(r).min())
    assert np.mean(gaps_bo) < np.mean(gaps_rand) / 3
    assert all(0 <= v <= 1 for v in x.ravel())  # inside the search ranges


def test_two_objectives_spread_along_the_front_and_respect_validity():
    rng = np.random.default_rng(3)
    x = rng.random((10, 2))

    def objs(p):  # ZDT1-like: f1 = x0, f2 = g * (1 - sqrt(f1 / g))
        g = 1 + 9 * p[:, 1]
        return np.c_[p[:, 0], g * (1 - np.sqrt(p[:, 0] / g))]
    out = suggest(x, objs(x), 4, seed=7, valid=lambda p: p[0] < 0.9)
    pts = np.array([s.x for s in out])
    assert len(out) == 4 and (pts[:, 0] < 0.9).all()
    assert np.ptp(pts[:, 0]) > 0.2  # not all in one place
    assert all(len(s.mean) == 2 and min(s.sd) >= 0 for s in out)
    # the same data and seed give the same suggestions
    again = np.array([s.x for s in suggest(x, objs(x), 4, seed=7, valid=lambda p: p[0] < 0.9)])
    assert np.allclose(pts, again)
    assert min_runs(2) == 5 and min_runs(4) == 8


def test_constraints_steer_suggestions_to_the_feasible_side():
    # the bowl's minimum (0.7, 0.25) breaks x0 <= 0.5; the constrained optimum is (0.5, 0.25)
    def margin(p):
        return (p[:, 0] - 0.5)[:, None]
    rng = np.random.default_rng(5)
    x = rng.random((8, 2))
    y = quad(x)[:, None]
    for r in range(5):
        out = suggest(x, y, 2, seed=r, g=margin(x))
        assert all(s.feasible_p is not None and 0 <= s.feasible_p <= 1 for s in out)
        new = np.array([s.x for s in out])
        x, y = np.vstack([x, new]), np.vstack([y, quad(new)[:, None]])
    ok = margin(x)[:, 0] <= 0
    best = x[ok][np.argmin(y[ok, 0])]
    assert abs(best[0] - 0.5) < 0.1 and abs(best[1] - 0.25) < 0.1
    # suggestions without constraints carry no probability
    assert suggest(x, y, 1, seed=1)[0].feasible_p is None


def test_without_a_feasible_run_it_looks_for_feasibility():
    rng = np.random.default_rng(2)
    x = 0.6 + 0.4 * rng.random((8, 2))  # every observation has x0 > 0.6, all break x0 <= 0.3
    g = (x[:, 0] - 0.3)[:, None]
    out = suggest(x, quad(x)[:, None], 2, seed=3, g=g)
    assert all(s.x[0] < x[:, 0].min() for s in out)  # towards the feasible side
