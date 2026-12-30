# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""A tariff schedule must give a rate for every hour of the year: gaps were priced at 0."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from samba.scenario.models import BuyRate, GasSupply, Scenario

ALL_DAY = list(range(24))
ALL_YEAR = list(range(1, 13))


def _period(hours: list[int] = ALL_DAY, **fields: Any) -> dict[str, Any]:
    return {"name": "p", "hours": hours, "rate_per_kwh": 0.2, **fields}


def _scenario(
    tariff: dict[str, Any],
    components: dict[str, Any] | None = None,
    constraints: dict[str, Any] | None = None,
) -> Scenario:
    """Build a scenario with an active grid, unless *components* says otherwise."""
    return Scenario.model_validate(
        {
            "project": {"name": "t", "discount_rate_nominal": 0.08},
            "location": {"latitude": 0.0, "longitude": 0.0, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "w.csv"},
            "load": {"source": "generic"},
            "components": {
                "inverter": {"capex_per_kw": 1.0},
                "grid": {"capacity_kw": 10.0},
                **(components or {}),
            },
            "tariff": {"buy": {"type": "flat", "rate_per_kwh": 0.2}, **tariff},
            "constraints": constraints or {},
        }
    )


def _tou(side: str, type_: str, *periods: dict[str, Any]) -> Any:
    tariff = {side: {"type": type_, "tou_schedule": list(periods)}}
    return getattr(_scenario(tariff).tariff, side)


@pytest.mark.parametrize(("cls", "type_"), [("buy", "tou"), ("buy", "ul_tou"), ("sell", "tou")])
class TestTouCoverage:
    def test_uncovered_hours_are_named(self, cls: str, type_: str) -> None:
        with pytest.raises(ValidationError) as exc:
            _tou(cls, type_, _period(list(range(8, 24))))
        assert (
            "tou_schedule has no rate for hours 0-7 on weekdays and weekends in months 1-12. "
            "Add periods that cover them, with rate_per_kwh: 0 if the rate really is zero"
        ) in str(exc.value)

    def test_uncovered_weekend_is_named(self, cls: str, type_: str) -> None:
        with pytest.raises(ValidationError, match="hours 0-23 on weekends in months 1-12"):
            _tou(cls, type_, _period(weekend=False))

    def test_uncovered_months_are_named(self, cls: str, type_: str) -> None:
        with pytest.raises(
            ValidationError,
            match="hours 0-23 on weekdays and weekends in months 1, 6-12; "
            "hours 3, 5-23 on weekdays in months 2-5",
        ):
            _tou(
                cls,
                type_,
                _period([0, 1, 2, 4], months=[2, 3, 4, 5]),
                _period(months=[2, 3, 4, 5], weekday=False),
            )

    def test_overlapping_periods_are_allowed(self, cls: str, type_: str) -> None:
        """A base rate with an override on top: the later period wins."""
        rate = _tou(cls, type_, _period(), _period([17, 18], rate_per_kwh=0.5))
        assert len(rate.tou_schedule) == 2


def test_seasonal_months_without_a_rate_are_named() -> None:
    summer = {"name": "summer", "months": [6, 7, 8], "rate_per_kwh": 0.2}
    with pytest.raises(ValidationError, match="seasonal_schedule has no rate for months 1-5, 9-12"):
        _scenario({"buy": {"type": "seasonal", "seasonal_schedule": [summer]}})


def test_seasonal_tiered_months_without_a_rate_are_named() -> None:
    tiers = [{"limit_kwh": None, "rate_per_kwh": 0.2}]
    summer = {"name": "summer", "months": [6, 7, 8], "tiers": tiers}
    winter = {"name": "winter", "months": [1, 2, 3, 4, 5, 9, 10, 11, 12], "tiers": []}
    for seasons in ([summer], [summer, winter]):
        with pytest.raises(
            ValidationError, match="seasonal_tiers has no rate for months 1-5, 9-12"
        ):
            _scenario({"buy": {"type": "seasonal_tiered", "seasonal_tiers": seasons}})


def test_monthly_tiered_month_without_tiers_is_named() -> None:
    tiers = [{"limit_kwh": None, "rate_per_kwh": 0.2}]
    with pytest.raises(ValidationError, match="monthly_tiers has no rate for months 3"):
        BuyRate.model_validate(
            {"type": "monthly_tiered", "monthly_tiers": [tiers, tiers, []] + [tiers] * 9}
        )


def _gas(months: list[int], **fields: Any) -> GasSupply:
    tariff = {"rate_type": "seasonal", "seasonal_schedule": [{"months": months, "rate": 0.05}]}
    return GasSupply.model_validate({"tariff": tariff, **fields})


def test_gas_seasonal_months_without_a_rate_are_named() -> None:
    winter = [10, 11, 12, 1, 2, 3]
    with pytest.raises(
        ValidationError, match="seasonal_schedule has no rate for months 4-9.*with rate: 0"
    ) as exc:
        _gas(winter)
    assert [e["loc"] for e in exc.value.errors()] == [("tariff",)]
    _gas(ALL_YEAR)
    _gas(winter, enabled=False)


_GAP = {"type": "tou", "tou_schedule": [_period([0])]}
_EV = {"capacity_kwh": 40.0, "max_charge_kw": 7.0, "max_discharge_kw": 7.0, "v2g_enabled": True}
_DIESEL = {"capacity_kw": 5.0, "capex_per_kw": 1.0, "fuel_price_per_l": 1.0}
_GRID_OFF: list[dict[str, Any]] = [
    {"components": {"grid": None, "diesel_generator": _DIESEL}},
    {"components": {"grid": {"capacity_kw": 10.0, "enabled": False}}},
    {"constraints": {"force_grid_disconnect": True}},
]


@pytest.mark.parametrize("side", ["buy", "sell"])
class TestOnlyUsedTariffsNeedFullCoverage:
    def test_gap_is_rejected_with_an_active_grid(self, side: str) -> None:
        with pytest.raises(ValidationError, match="tou_schedule has no rate") as exc:
            _scenario({side: _GAP})
        assert [e["loc"] for e in exc.value.errors()] == [("tariff", side)]

    @pytest.mark.parametrize("off", _GRID_OFF, ids=["absent", "disabled", "disconnected"])
    def test_gap_is_accepted_without_an_active_grid(self, side: str, off: dict[str, Any]) -> None:
        _scenario({side: _GAP}, **off)


@pytest.mark.parametrize("off", _GRID_OFF, ids=["absent", "disabled", "disconnected"])
def test_vehicle_to_grid_uses_the_sell_rate_without_a_grid(off: dict[str, Any]) -> None:
    components = {**off.get("components", {}), "ev": _EV}
    with pytest.raises(ValidationError, match="tou_schedule has no rate") as exc:
        _scenario({"sell": _GAP}, **{**off, "components": components})
    assert [e["loc"] for e in exc.value.errors()] == [("tariff", "sell")]
    components["ev"] = {**_EV, "enabled": False}
    _scenario({"sell": _GAP}, **{**off, "components": components})


def test_gaps_in_both_rates_are_reported_together() -> None:
    with pytest.raises(ValidationError) as exc:
        _scenario({"buy": _GAP, "sell": _GAP})
    assert [e["loc"] for e in exc.value.errors()] == [("tariff", "buy"), ("tariff", "sell")]


def test_tiered_rate_needs_an_unlimited_last_tier() -> None:
    tiers = [{"limit_kwh": 100.0, "rate_per_kwh": 0.1}, {"limit_kwh": 200.0, "rate_per_kwh": 0.2}]
    with pytest.raises(ValidationError, match="last entry of tiers must have no limit"):
        BuyRate.model_validate({"type": "tiered", "tiers": tiers})
    BuyRate.model_validate({"type": "tiered", "tiers": [*tiers, {"rate_per_kwh": 0.3}]})


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
@pytest.mark.parametrize(
    "tariff",
    [
        lambda x: {"buy": {"type": "flat", "rate_per_kwh": x}},
        lambda x: {"buy": {"type": "tou", "tou_schedule": [_period(rate_per_kwh=x)]}},
        lambda x: {"buy": {"type": "tiered", "tiers": [{"rate_per_kwh": x}]}},
        lambda x: {"buy": {"type": "monthly", "monthly_rates": [x] * 12}},
        lambda x: {
            "buy": {
                "type": "seasonal",
                "seasonal_schedule": [{"name": "s", "months": ALL_YEAR, "rate_per_kwh": x}],
            }
        },
        lambda x: {"sell": {"type": "flat", "rate_per_kwh": x}},
        lambda x: {"service_charge": {"type": "flat", "monthly_flat": x}},
        lambda x: {"demand_charge": {"rate_per_kw_month": x}},
    ],
    ids=["flat", "tou", "tiered", "monthly", "seasonal", "sell", "service", "demand"],
)
def test_rates_must_be_finite(tariff: Any, bad: float) -> None:
    with pytest.raises(ValidationError, match="finite number"):
        _scenario(tariff(bad))


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_gas_rates_must_be_finite(bad: float) -> None:
    for tariff in (
        {"flat_rate": bad},
        {"rate_type": "seasonal", "seasonal_schedule": [{"months": ALL_YEAR, "rate": bad}]},
    ):
        with pytest.raises(ValidationError, match="finite number"):
            GasSupply.model_validate({"tariff": tariff})


_INF = float("inf")


def _tiers(limit: float) -> list[dict[str, Any]]:
    return [{"limit_kwh": 100.0, "rate_per_kwh": 0.1}, {"limit_kwh": limit, "rate_per_kwh": 0.2}]


_LIMITS: dict[str, Any] = {
    "tiered": lambda x: {"buy": {"type": "tiered", "tiers": _tiers(x)}},
    "seasonal_tiered": lambda x: {
        "buy": {
            "type": "seasonal_tiered",
            "seasonal_tiers": [{"name": "s", "months": ALL_YEAR, "tiers": _tiers(x)}],
        }
    },
    "monthly_tiered": lambda x: {
        "buy": {"type": "monthly_tiered", "monthly_tiers": [_tiers(x)] * 12}
    },
    "service_charge": lambda x: {"service_charge": {"type": "tiered_kwh", "tiers": _tiers(x)}},
}


@pytest.mark.parametrize("tariff", _LIMITS.values(), ids=_LIMITS)
class TestTierLimits:
    def test_infinite_limit_means_no_limit(self, tariff: Any) -> None:
        scenario = _scenario(tariff(_INF))
        assert scenario == _scenario(tariff(None))
        assert Scenario.model_validate(json.loads(scenario.model_dump_json())) == scenario

    @pytest.mark.parametrize("bad", [float("nan"), -_INF])
    def test_other_limits_must_be_finite(self, tariff: Any, bad: float) -> None:
        with pytest.raises(ValidationError, match="limit_kwh\n.*must be a number, or .inf"):
            _scenario(tariff(bad))


def _tiered_gas(limit: float | None, rate: float = 0.04) -> GasSupply:
    tariff = {
        "rate_type": "tiered",
        "tiered_limits_kwh_th": [500.0, limit],
        "tiered_rates": [0.03, rate],
    }
    return GasSupply.model_validate({"tariff": tariff})


def test_gas_limit_may_be_infinite() -> None:
    """JSON has no infinity, so it is written as null: a saved scenario must load again."""
    gas = _tiered_gas(_INF)
    assert gas.tariff.tiered_limits_kwh_th == [500.0, _INF]
    dumped = json.loads(gas.model_dump_json())
    assert dumped["tariff"]["tiered_limits_kwh_th"] == [500.0, None]
    assert GasSupply.model_validate(dumped) == gas


def test_schema_allows_the_null_that_an_infinite_gas_limit_is_saved_as() -> None:
    """A client that checks a saved scenario against the schema must accept it."""
    field = Scenario.model_json_schema()["$defs"]["GasTariff"]["properties"]["tiered_limits_kwh_th"]
    items = next(option["items"] for option in field["anyOf"] if option["type"] == "array")
    assert items == {"anyOf": [{"type": "number"}, {"type": "null"}]}


@pytest.mark.parametrize("bad", [float("nan"), -_INF])
def test_other_gas_limits_must_be_finite(bad: float) -> None:
    with pytest.raises(ValidationError, match="tiered_limits_kwh_th\n.*must be numbers, or .inf"):
        _tiered_gas(bad)


@pytest.mark.parametrize("bad", [float("nan"), _INF])
def test_tiered_gas_rates_must_be_finite(bad: float) -> None:
    with pytest.raises(ValidationError, match="finite number"):
        _tiered_gas(1000.0, rate=bad)
