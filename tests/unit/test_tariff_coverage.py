# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""A tariff schedule must give a rate for every hour of the year: gaps were priced at 0."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from samba.scenario.models import BuyRate, GasTariff, SellRate

ALL_DAY = list(range(24))
ALL_YEAR = list(range(1, 13))


def _period(hours: list[int] = ALL_DAY, **fields: Any) -> dict[str, Any]:
    return {"name": "p", "hours": hours, "rate_per_kwh": 0.2, **fields}


def _tou(cls: type[BuyRate] | type[SellRate], type_: str, *periods: dict[str, Any]) -> Any:
    return cls.model_validate({"type": type_, "tou_schedule": list(periods)})


@pytest.mark.parametrize(
    ("cls", "type_"), [(BuyRate, "tou"), (BuyRate, "ul_tou"), (SellRate, "tou")]
)
class TestTouCoverage:
    def test_uncovered_hours_are_named(self, cls: Any, type_: str) -> None:
        with pytest.raises(ValidationError) as exc:
            _tou(cls, type_, _period(list(range(8, 24))))
        assert (
            "tou_schedule has no rate for hours 0-7 on weekdays and weekends in months 1-12. "
            "Add periods that cover them, with rate_per_kwh: 0 if the rate really is zero"
        ) in str(exc.value)

    def test_uncovered_weekend_is_named(self, cls: Any, type_: str) -> None:
        with pytest.raises(ValidationError, match="hours 0-23 on weekends in months 1-12"):
            _tou(cls, type_, _period(weekend=False))

    def test_uncovered_months_are_named(self, cls: Any, type_: str) -> None:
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

    def test_overlapping_periods_are_allowed(self, cls: Any, type_: str) -> None:
        """A base rate with an override on top: the later period wins."""
        rate = _tou(cls, type_, _period(), _period([17, 18], rate_per_kwh=0.5))
        assert len(rate.tou_schedule) == 2


def test_seasonal_months_without_a_rate_are_named() -> None:
    summer = {"name": "summer", "months": [6, 7, 8], "rate_per_kwh": 0.2}
    with pytest.raises(ValidationError, match="seasonal_schedule has no rate for months 1-5, 9-12"):
        BuyRate.model_validate({"type": "seasonal", "seasonal_schedule": [summer]})


def test_seasonal_tiered_months_without_a_rate_are_named() -> None:
    tiers = [{"limit_kwh": None, "rate_per_kwh": 0.2}]
    summer = {"name": "summer", "months": [6, 7, 8], "tiers": tiers}
    winter = {"name": "winter", "months": [1, 2, 3, 4, 5, 9, 10, 11, 12], "tiers": []}
    for seasons in ([summer], [summer, winter]):
        with pytest.raises(
            ValidationError, match="seasonal_tiers has no rate for months 1-5, 9-12"
        ):
            BuyRate.model_validate({"type": "seasonal_tiered", "seasonal_tiers": seasons})


def test_monthly_tiered_month_without_tiers_is_named() -> None:
    tiers = [{"limit_kwh": None, "rate_per_kwh": 0.2}]
    with pytest.raises(ValidationError, match="monthly_tiers has no rate for months 3"):
        BuyRate.model_validate(
            {"type": "monthly_tiered", "monthly_tiers": [tiers, tiers, []] + [tiers] * 9}
        )


def test_gas_seasonal_months_without_a_rate_are_named() -> None:
    winter = {"months": [10, 11, 12, 1, 2, 3], "rate": 0.05}
    with pytest.raises(
        ValidationError, match="seasonal_schedule has no rate for months 4-9.*with rate: 0"
    ):
        GasTariff.model_validate({"rate_type": "seasonal", "seasonal_schedule": [winter]})
    GasTariff.model_validate(
        {"rate_type": "seasonal", "seasonal_schedule": [{"months": ALL_YEAR, "rate": 0.05}]}
    )
