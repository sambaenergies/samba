# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Unit tests for samba.tariff.endogenous tier decomposition helpers.

Covers:
- month_hour_indices() — correct lengths and index ranges
- build_tier_specs() for tiered, monthly_tiered, and seasonal_tiered
- solver_tier_specs() — which tariffs the solver can price by the month
"""

from __future__ import annotations

import math

import pytest

from samba.scenario.models import BuyRate, SeasonalTiers, TierLevel
from samba.tariff.endogenous import (
    build_tier_specs,
    month_hour_indices,
    solver_tier_specs,
)

# ---------------------------------------------------------------------------
# month_hour_indices
# ---------------------------------------------------------------------------

_DAYS_IN_MONTH = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]


class TestMonthHourIndices:
    def test_january_has_744_hours(self) -> None:
        assert len(month_hour_indices(0)) == 31 * 24

    def test_february_has_672_hours_nonleap(self) -> None:
        assert len(month_hour_indices(1)) == 28 * 24

    def test_july_has_744_hours(self) -> None:
        assert len(month_hour_indices(6)) == 31 * 24

    def test_december_has_744_hours(self) -> None:
        assert len(month_hour_indices(11)) == 31 * 24

    def test_all_months_total_8760_hours(self) -> None:
        total = sum(len(month_hour_indices(m)) for m in range(12))
        assert total == 8760

    def test_months_are_contiguous_and_non_overlapping(self) -> None:
        all_hours: list[int] = []
        for m in range(12):
            all_hours.extend(month_hour_indices(m))
        assert sorted(all_hours) == list(range(8760))

    def test_january_indices_start_at_zero(self) -> None:
        assert month_hour_indices(0)[0] == 0

    def test_december_indices_end_at_8759(self) -> None:
        assert month_hour_indices(11)[-1] == 8759

    def test_invalid_month_raises(self) -> None:
        with pytest.raises(ValueError, match="month must be in \\[0, 11\\]"):
            month_hour_indices(12)

    def test_negative_month_raises(self) -> None:
        with pytest.raises(ValueError):
            month_hour_indices(-1)

    def test_each_month_has_correct_length(self) -> None:
        for m, days in enumerate(_DAYS_IN_MONTH):
            assert len(month_hour_indices(m)) == days * 24


# ---------------------------------------------------------------------------
# build_tier_specs — tiered
# ---------------------------------------------------------------------------


def _make_tiered_buy(rates: list[float], limits: list[float | None] | None = None) -> BuyRate:
    """Create a simple tiered BuyRate.  Last tier has limit_kwh=None."""
    if limits is None:
        # Auto-generate equal-width tiers, final one unbounded
        limits = [500.0 * (i + 1) for i in range(len(rates) - 1)] + [None]
    tiers = [
        TierLevel(limit_kwh=lim, rate_per_kwh=r) for lim, r in zip(limits, rates, strict=False)
    ]
    return BuyRate(type="tiered", tiers=tiers)


class TestBuildTierSpecsTiered:
    def test_returns_12_specs(self) -> None:
        buy = _make_tiered_buy([0.10, 0.15, 0.20])
        specs = build_tier_specs(buy)
        assert len(specs) == 12

    def test_month_indices_correct(self) -> None:
        buy = _make_tiered_buy([0.10, 0.20])
        specs = build_tier_specs(buy)
        for m, spec in enumerate(specs):
            assert spec.month == m

    def test_all_months_identical_for_flat_tiered(self) -> None:
        buy = _make_tiered_buy([0.10, 0.15, 0.20])
        specs = build_tier_specs(buy)
        assert all(s.rates == specs[0].rates for s in specs)
        assert all(s.boundaries == specs[0].boundaries for s in specs)

    def test_rates_correct(self) -> None:
        buy = _make_tiered_buy([0.08, 0.14, 0.22])
        specs = build_tier_specs(buy)
        assert specs[0].rates == [0.08, 0.14, 0.22]

    def test_boundaries_correct(self) -> None:
        buy = _make_tiered_buy([0.10, 0.20], limits=[500.0, None])
        specs = build_tier_specs(buy)
        assert specs[0].boundaries[0] == pytest.approx(500.0)
        assert math.isinf(specs[0].boundaries[1])

    def test_last_boundary_is_inf(self) -> None:
        buy = _make_tiered_buy([0.10, 0.15, 0.20])
        specs = build_tier_specs(buy)
        for spec in specs:
            assert math.isinf(spec.boundaries[-1])


# ---------------------------------------------------------------------------
# build_tier_specs — monthly_tiered
# ---------------------------------------------------------------------------


class TestBuildTierSpecsMonthlyTiered:
    def _make_buy(self) -> BuyRate:
        # Jan–Jun low rates, Jul–Dec high rates
        low_tiers = [TierLevel(limit_kwh=500, rate_per_kwh=0.08), TierLevel(rate_per_kwh=0.12)]
        high_tiers = [TierLevel(limit_kwh=400, rate_per_kwh=0.12), TierLevel(rate_per_kwh=0.18)]
        monthly = [low_tiers] * 6 + [high_tiers] * 6
        return BuyRate(type="monthly_tiered", monthly_tiers=monthly)

    def test_returns_12_specs(self) -> None:
        specs = build_tier_specs(self._make_buy())
        assert len(specs) == 12

    def test_summer_months_have_higher_rates(self) -> None:
        specs = build_tier_specs(self._make_buy())
        # January (index 0) should have lower rates than July (index 6)
        assert specs[0].rates[0] < specs[6].rates[0]

    def test_each_month_has_own_boundaries(self) -> None:
        specs = build_tier_specs(self._make_buy())
        assert specs[0].boundaries[0] == pytest.approx(500.0)
        assert specs[6].boundaries[0] == pytest.approx(400.0)


# ---------------------------------------------------------------------------
# build_tier_specs — seasonal_tiered
# ---------------------------------------------------------------------------


class TestBuildTierSpecsSeasonalTiered:
    def _make_buy(self) -> BuyRate:
        winter_tiers = [TierLevel(limit_kwh=600, rate_per_kwh=0.09), TierLevel(rate_per_kwh=0.14)]
        summer_tiers = [TierLevel(limit_kwh=350, rate_per_kwh=0.13), TierLevel(rate_per_kwh=0.21)]
        return BuyRate(
            type="seasonal_tiered",
            seasonal_tiers=[
                SeasonalTiers(name="winter", months=[1, 2, 3, 10, 11, 12], tiers=winter_tiers),
                SeasonalTiers(name="summer", months=[4, 5, 6, 7, 8, 9], tiers=summer_tiers),
            ],
        )

    def test_returns_12_specs(self) -> None:
        specs = build_tier_specs(self._make_buy())
        assert len(specs) == 12

    def test_winter_months_have_lower_rates(self) -> None:
        specs = build_tier_specs(self._make_buy())
        # January (index 0) = winter; April (index 3) = summer
        assert specs[0].rates[0] < specs[3].rates[0]

    def test_summer_months_have_lower_boundaries(self) -> None:
        specs = build_tier_specs(self._make_buy())
        assert specs[3].boundaries[0] == pytest.approx(350.0)
        assert specs[0].boundaries[0] == pytest.approx(600.0)

    def test_unsupported_type_raises(self) -> None:
        buy = BuyRate(type="flat", rate_per_kwh=0.15)
        with pytest.raises(ValueError, match="unsupported tariff type"):
            build_tier_specs(buy)


# ---------------------------------------------------------------------------
# Tiers that cannot be used
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tiers", "boundaries", "rates"),
    [
        ([(500, 0.1), (500, 0.9), (None, 0.2)], [500.0, math.inf], [0.1, 0.2]),
        ([(500, 0.1), (300, 0.9), (None, 0.2)], [500.0, math.inf], [0.1, 0.2]),
        ([(None, 0.1), (300, 0.9), (None, 0.2)], [math.inf], [0.1]),
        ([(0, 0.9), (None, 0.2)], [math.inf], [0.2]),
        ([(300, 0.1), (500, 0.2)], [300.0, math.inf], [0.1, 0.2]),
    ],
    ids=["same-limit", "lower-limit", "after-unlimited", "zero-limit", "last-has-limit"],
)
def test_unreachable_tiers_are_dropped(
    tiers: list[tuple[float | None, float]], boundaries: list[float], rates: list[float]
) -> None:
    levels = [TierLevel(limit_kwh=limit, rate_per_kwh=rate) for limit, rate in tiers]
    spec = build_tier_specs(BuyRate(type="monthly_tiered", monthly_tiers=[levels] * 12))[0]
    assert (spec.boundaries, spec.rates) == (boundaries, rates)


# ---------------------------------------------------------------------------
# solver_tier_specs
# ---------------------------------------------------------------------------


def _monthly(*rates: float) -> list[TierLevel]:
    limits = [*(500.0 * (i + 1) for i in range(len(rates) - 1)), None]
    return [TierLevel(limit_kwh=k, rate_per_kwh=r) for k, r in zip(limits, rates, strict=True)]


class TestSolverTierSpecs:
    @pytest.mark.parametrize("rates", [(0.1, 0.2, 0.3), (0.15, 0.15), (0.12,)])
    def test_rates_that_do_not_fall_are_priced_by_the_solver(self, rates: tuple[float]) -> None:
        specs = solver_tier_specs(BuyRate(type="tiered", tiers=_monthly(*rates)))
        assert specs is not None
        assert specs[11].rates == list(rates)

    def test_one_month_with_a_falling_rate_is_enough_to_refuse(self) -> None:
        months = [_monthly(0.1, 0.2)] * 11 + [_monthly(0.1, 0.2, 0.15)]
        assert solver_tier_specs(BuyRate(type="monthly_tiered", monthly_tiers=months)) is None

    def test_a_tariff_without_tiers_has_none(self) -> None:
        assert solver_tier_specs(BuyRate(type="flat", rate_per_kwh=0.15)) is None


# ---------------------------------------------------------------------------
# Warning for tiers the solver cannot price
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rates", "grid", "warned"),
    [
        ((0.3, 0.1), {}, True),
        ((0.1, 0.3), {}, False),
        ((0.3, 0.1), {"enabled": False}, False),
    ],
    ids=["falling", "rising", "no-grid"],
)
def test_metadata_warns_about_falling_tiers(
    rates: tuple[float, ...], grid: dict[str, bool], warned: bool
) -> None:
    from samba.run_result.writer import build_metadata
    from samba.scenario.models import Scenario
    from samba.solver import SolverConfig

    scenario = Scenario.model_validate(
        {
            "project": {"name": "tiers", "discount_rate_nominal": 0.08},
            "location": {"latitude": 0.0, "longitude": 0.0, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": {"source": "hourly_csv", "csv_path": "unused.csv"},
            "components": {
                "inverter": {"capex_per_kw": 100.0},
                "pv": {"capex_per_kw": 1000.0},
                "grid": {"capacity_kw": 10.0} | grid,
            },
            "tariff": {"buy": BuyRate(type="tiered", tiers=_monthly(*rates)).model_dump()},
        }
    )
    warning = build_metadata(scenario, SolverConfig(), 0.0, run_id="run")["warning"]
    assert (warning is not None and "cheaper in a higher tier" in warning) is warned


@pytest.mark.parametrize("old", [True, False])
def test_the_old_switch_is_ignored(old: bool) -> None:
    """Every scenario saved by 6.x contains it."""
    tiers = {"type": "tiered", "tiers": [{"rate_per_kwh": 0.1}]}
    assert BuyRate.model_validate(tiers | {"endogenous_tiering": old}) == BuyRate(**tiers)
