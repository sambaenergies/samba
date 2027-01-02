"""Unit tests for samba.tariff — all rate calculators and the resolver."""

from __future__ import annotations

import numpy as np
import pytest

from samba.scenario.models import (
    BuyRate,
    SeasonalRate,
    SeasonalTiers,
    SellRate,
    ServiceCharge,
    Tariff,
    TierLevel,
    TouPeriod,
)

# ---------------------------------------------------------------------------
# Helpers — full-year TOU schedule (all 24 hours × 12 months × both day types)
# ---------------------------------------------------------------------------

_ALL_MONTHS = list(range(1, 13))
_ALL_HOURS = list(range(0, 24))

_FLAT_PERIOD = TouPeriod(
    name="flat",
    months=_ALL_MONTHS,
    weekday=True,
    weekend=True,
    hours=_ALL_HOURS,
    rate_per_kwh=0.10,
)

_PEAK_PERIOD = TouPeriod(
    name="peak",
    months=list(range(6, 10)),
    weekday=True,
    weekend=False,
    hours=list(range(16, 21)),
    rate_per_kwh=0.30,
)

_OFF_PEAK_PERIOD = TouPeriod(
    name="off_peak",
    months=list(range(6, 10)),
    weekday=True,
    weekend=False,
    hours=[h for h in _ALL_HOURS if h not in range(16, 21)],
    rate_per_kwh=0.08,
)

_SAMPLE_LOAD_KW = np.ones(8760, dtype=np.float64) * 2.0


# ---------------------------------------------------------------------------
# calc_flat_rate
# ---------------------------------------------------------------------------


class TestCalcFlatRate:
    def test_all_equal_to_rate(self) -> None:
        from samba.tariff.flat import calc_flat_rate

        arr = calc_flat_rate(0.12)
        assert arr.shape == (8760,)
        assert np.all(arr == pytest.approx(0.12))

    def test_zero_rate(self) -> None:
        from samba.tariff.flat import calc_flat_rate

        arr = calc_flat_rate(0.0)
        assert np.all(arr == 0.0)


# ---------------------------------------------------------------------------
# calc_tou_rate
# ---------------------------------------------------------------------------


class TestCalcTouRate:
    def test_shape(self) -> None:
        from samba.tariff.tou import calc_tou_rate

        arr = calc_tou_rate([_FLAT_PERIOD])
        assert arr.shape == (8760,)

    def test_flat_all_same(self) -> None:
        from samba.tariff.tou import calc_tou_rate

        arr = calc_tou_rate([_FLAT_PERIOD])
        assert np.all(arr == pytest.approx(0.10))

    def test_peak_hours_have_higher_rate(self) -> None:
        from samba.tariff.tou import calc_tou_rate

        arr = calc_tou_rate([_FLAT_PERIOD, _PEAK_PERIOD])
        # Peak rate 0.30 should appear somewhere in summer (months 6-9), hour 16-20, weekday
        assert arr.max() == pytest.approx(0.30)
        assert arr.min() == pytest.approx(0.10)

    def test_later_period_overrides_earlier(self) -> None:
        """If two periods overlap, the later-listed one wins."""
        from samba.tariff.tou import calc_tou_rate

        p1 = TouPeriod(
            name="base",
            months=_ALL_MONTHS,
            weekday=True,
            weekend=True,
            hours=_ALL_HOURS,
            rate_per_kwh=0.10,
        )
        p2 = TouPeriod(
            name="override",
            months=_ALL_MONTHS,
            weekday=True,
            weekend=True,
            hours=[12],
            rate_per_kwh=0.20,
        )
        arr = calc_tou_rate([p1, p2])
        # Hour 12 each day should be 0.20
        assert arr[12] == pytest.approx(0.20)


# ---------------------------------------------------------------------------
# calc_tier_prices, billed_tariff
# ---------------------------------------------------------------------------

_TIERS = [
    TierLevel(limit_kwh=100.0, rate_per_kwh=0.10),
    TierLevel(limit_kwh=130.0, rate_per_kwh=0.30),
    TierLevel(limit_kwh=None, rate_per_kwh=0.20),
]
_WINTER = SeasonalTiers(name="winter", months=[1, 2, 3, 10, 11, 12], tiers=_TIERS)
_SUMMER = SeasonalTiers(
    name="summer", months=[4, 5, 6, 7, 8, 9], tiers=[TierLevel(rate_per_kwh=0.5)]
)
_TIERED_BUYS = [
    BuyRate(type="tiered", tiers=_TIERS),
    BuyRate(type="seasonal_tiered", seasonal_tiers=[_WINTER, _SUMMER]),
    BuyRate(type="monthly_tiered", monthly_tiers=[_TIERS] * 11 + [[TierLevel(rate_per_kwh=0.7)]]),
]


def _bill(kwh: float, tiers: list[TierLevel]) -> float:
    """Price *kwh* of one month by hand."""
    cost = used = 0.0
    for tier in tiers:
        limit = kwh if tier.limit_kwh is None else min(kwh, tier.limit_kwh)
        cost += max(0.0, limit - used) * tier.rate_per_kwh
        used = max(used, limit)
    return cost


class TestTierPrices:
    def test_an_hour_that_crosses_limits_pays_for_each_part(self) -> None:
        from samba.tariff import build_tier_specs
        from samba.tariff.tiered import calc_tier_prices

        energy = np.zeros(8760)
        energy[:4] = [90.0, 50.0, 10.0, 0.0]  # the second hour runs through all three tiers
        prices = calc_tier_prices(build_tier_specs(_TIERED_BUYS[0]), energy)
        assert prices[0] == pytest.approx(0.10)
        assert prices[1] == pytest.approx((10 * 0.10 + 30 * 0.30 + 10 * 0.20) / 50)
        assert prices[2:744] == pytest.approx(0.20)
        assert prices[744] == pytest.approx(0.10)  # February starts again

    @pytest.mark.parametrize("buy", _TIERED_BUYS, ids=lambda buy: buy.type)
    def test_price_times_energy_is_the_bill(self, buy: BuyRate) -> None:
        from samba.tariff import resolve_tariff

        energy = np.random.default_rng(0).random(8760) ** 4 * np.linspace(0.0, 3.0, 8760)
        cost = energy * resolve_tariff(Tariff(buy=buy), energy).cbuy
        start = 0
        for month, days in enumerate([31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31], start=1):
            hours = slice(start, start + 24 * days)
            start += 24 * days
            tiers = _TIERS
            if buy.seasonal_tiers and month in _SUMMER.months:
                tiers = _SUMMER.tiers
            if buy.monthly_tiers:
                tiers = buy.monthly_tiers[month - 1]
            assert cost[hours].sum() == pytest.approx(_bill(energy[hours].sum(), tiers))

    def test_bill_follows_the_energy_bought(self) -> None:
        from samba.tariff import billed_tariff, resolve_tariff

        charge = ServiceCharge(
            type="tiered_kwh",
            tiers=[TierLevel(limit_kwh=500.0, rate_per_kwh=5.0), TierLevel(rate_per_kwh=9.0)],
        )
        tariff = Tariff(buy=_TIERED_BUYS[0], service_charge=charge)
        arrays = resolve_tariff(tariff, np.full(8760, 1.0))
        assert arrays.service_charge == pytest.approx(9.0)

        billed = billed_tariff(tariff, arrays, np.full(8760, 0.1))
        assert billed.cbuy == pytest.approx(0.10)
        assert billed.service_charge == pytest.approx(5.0)
        assert billed.csell is arrays.csell

    @pytest.mark.parametrize(
        ("over", "charge"), [(-1e-9, 5.0), (0.0, 5.0), (1e-9, 5.0), (1.0, 9.0)]
    )
    def test_rounding_does_not_decide_the_service_charge(self, over: float, charge: float) -> None:
        from samba.tariff.service_charge import calc_service_charge

        config = ServiceCharge(
            type="tiered_kwh",
            tiers=[TierLevel(limit_kwh=500.0, rate_per_kwh=5.0), TierLevel(rate_per_kwh=9.0)],
        )
        energy = np.zeros(8760)
        energy[0] = 500.0 + over
        assert calc_service_charge(config, energy)[0] == charge

    def test_other_prices_stay_as_they_are(self) -> None:
        from samba.tariff import billed_tariff, resolve_tariff

        tariff = Tariff(buy=BuyRate(type="flat", rate_per_kwh=0.2))
        arrays = resolve_tariff(tariff, np.full(8760, 1.0))
        assert billed_tariff(tariff, arrays, np.zeros(8760)) is arrays


# ---------------------------------------------------------------------------
# calc_seasonal_rate
# ---------------------------------------------------------------------------


class TestCalcSeasonalRate:
    def test_shape(self) -> None:
        from samba.tariff.seasonal import calc_seasonal_rate

        schedule = [
            SeasonalRate(name="winter", months=[1, 2, 3, 10, 11, 12], rate_per_kwh=0.08),
            SeasonalRate(name="summer", months=[4, 5, 6, 7, 8, 9], rate_per_kwh=0.14),
        ]
        arr = calc_seasonal_rate(schedule)
        assert arr.shape == (8760,)

    def test_correct_rates_per_season(self) -> None:
        from samba.tariff.seasonal import calc_seasonal_rate

        schedule = [
            SeasonalRate(name="winter", months=[1, 2, 3, 10, 11, 12], rate_per_kwh=0.08),
            SeasonalRate(name="summer", months=[4, 5, 6, 7, 8, 9], rate_per_kwh=0.14),
        ]
        arr = calc_seasonal_rate(schedule)
        # January is hours 0..743 → all should be 0.08
        assert np.all(arr[:744] == pytest.approx(0.08))
        # July is month 7 → somewhere in the array should be 0.14
        assert np.any(np.isclose(arr, 0.14))


# ---------------------------------------------------------------------------
# calc_monthly_rate
# ---------------------------------------------------------------------------


class TestCalcMonthlyRate:
    def test_shape(self) -> None:
        from samba.tariff.monthly import calc_monthly_rate

        rates = [0.10, 0.10, 0.10, 0.12, 0.12, 0.14, 0.14, 0.14, 0.12, 0.10, 0.10, 0.10]
        arr = calc_monthly_rate(rates)
        assert arr.shape == (8760,)

    def test_january_rate_correct(self) -> None:
        from samba.tariff.monthly import calc_monthly_rate

        rates = [0.10] + [0.20] * 11
        arr = calc_monthly_rate(rates)
        assert arr[0] == pytest.approx(0.10)  # first hour of January
        assert arr[743] == pytest.approx(0.10)  # last hour of January


# ---------------------------------------------------------------------------
# calc_ultra_low_tou_rate
# ---------------------------------------------------------------------------


class TestCalcUltraLowTouRate:
    def test_full_year_coverage_succeeds(self) -> None:
        from samba.tariff.ultra_low_tou import calc_ultra_low_tou_rate

        arr = calc_ultra_low_tou_rate([_FLAT_PERIOD])
        assert arr.shape == (8760,)
        assert not np.any(np.isnan(arr))

    def test_partial_coverage_raises_value_error(self) -> None:
        """Covering only hours 0-22 leaves hour 23 unassigned → ValueError."""
        from samba.tariff.ultra_low_tou import calc_ultra_low_tou_rate

        partial = TouPeriod(
            name="partial",
            months=_ALL_MONTHS,
            weekday=True,
            weekend=True,
            hours=list(range(0, 23)),  # hour 23 missing
            rate_per_kwh=0.10,
        )
        with pytest.raises(ValueError, match="unassigned"):
            calc_ultra_low_tou_rate([partial])

    def test_all_values_in_expected_range(self) -> None:
        from samba.tariff.ultra_low_tou import calc_ultra_low_tou_rate

        arr = calc_ultra_low_tou_rate([_FLAT_PERIOD])
        assert np.all(arr == pytest.approx(0.10))


# ---------------------------------------------------------------------------
# calc_service_charge
# ---------------------------------------------------------------------------


class TestCalcServiceCharge:
    def test_flat_shape_and_value(self) -> None:
        from samba.tariff.service_charge import calc_service_charge

        sc = ServiceCharge(type="flat", monthly_flat=15.0)
        arr = calc_service_charge(sc)
        assert arr.shape == (12,)
        assert np.all(arr == pytest.approx(15.0))

    def test_tiered_kwh_shape(self) -> None:
        from samba.tariff.service_charge import calc_service_charge

        sc = ServiceCharge(
            type="tiered_kwh",
            tiers=[
                TierLevel(limit_kwh=500.0, rate_per_kwh=8.0),
                TierLevel(limit_kwh=None, rate_per_kwh=12.0),
            ],
        )
        arr = calc_service_charge(sc, load_kw=_SAMPLE_LOAD_KW)
        assert arr.shape == (12,)
        assert np.all(arr > 0)


# ---------------------------------------------------------------------------
# resolve_tariff
# ---------------------------------------------------------------------------


class TestResolveTariff:
    def _flat_tariff(self) -> Tariff:
        return Tariff(buy=BuyRate(type="flat", rate_per_kwh=0.12))

    def test_shapes_correct(self) -> None:
        from samba.tariff import resolve_tariff

        arrays = resolve_tariff(self._flat_tariff(), load_kw=_SAMPLE_LOAD_KW)
        assert arrays.cbuy.shape == (8760,)
        assert arrays.csell.shape == (8760,)
        assert arrays.service_charge.shape == (12,)

    def test_no_sell_rate_gives_zero_csell(self) -> None:
        from samba.tariff import resolve_tariff

        arrays = resolve_tariff(self._flat_tariff(), load_kw=_SAMPLE_LOAD_KW)
        assert np.all(arrays.csell == 0.0)

    def test_flat_cbuy_all_equal(self) -> None:
        from samba.tariff import resolve_tariff

        arrays = resolve_tariff(self._flat_tariff(), load_kw=_SAMPLE_LOAD_KW)
        assert np.all(arrays.cbuy == pytest.approx(0.12))

    def test_no_service_charge_gives_zeros(self) -> None:
        from samba.tariff import resolve_tariff

        arrays = resolve_tariff(self._flat_tariff(), load_kw=_SAMPLE_LOAD_KW)
        assert np.all(arrays.service_charge == 0.0)

    def test_tou_buy_rate(self) -> None:
        from samba.tariff import resolve_tariff

        tariff = Tariff(buy=BuyRate(type="tou", tou_schedule=[_FLAT_PERIOD, _PEAK_PERIOD]))
        arrays = resolve_tariff(tariff, load_kw=_SAMPLE_LOAD_KW)
        assert arrays.cbuy.max() == pytest.approx(0.30)

    def test_flat_sell_rate(self) -> None:
        from samba.tariff import resolve_tariff

        tariff = Tariff(
            buy=BuyRate(type="flat", rate_per_kwh=0.12),
            sell=SellRate(type="flat", rate_per_kwh=0.05),
        )
        arrays = resolve_tariff(tariff, load_kw=_SAMPLE_LOAD_KW)
        assert np.all(arrays.csell == pytest.approx(0.05))

    def test_with_flat_service_charge(self) -> None:
        from samba.tariff import resolve_tariff

        tariff = Tariff(
            buy=BuyRate(type="flat", rate_per_kwh=0.12),
            service_charge=ServiceCharge(type="flat", monthly_flat=10.0),
        )
        arrays = resolve_tariff(tariff, load_kw=_SAMPLE_LOAD_KW)
        assert np.all(arrays.service_charge == pytest.approx(10.0))
