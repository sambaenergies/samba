# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Tariff resolver: dispatch a :class:'~samba.scenario.models.Tariff' to the
appropriate calculator and return the three time-series arrays needed by the
compiler.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from samba.scenario.models import BuyRate, SellRate, Tariff
from samba.tariff.endogenous import TIERED_TYPES, build_tier_specs
from samba.tariff.flat import calc_flat_rate
from samba.tariff.monthly import calc_monthly_rate
from samba.tariff.seasonal import calc_seasonal_rate
from samba.tariff.service_charge import calc_service_charge
from samba.tariff.tiered import calc_tier_prices
from samba.tariff.tou import calc_tou_rate
from samba.tariff.ultra_low_tou import calc_ultra_low_tou_rate


@dataclass
class TariffArrays:
    """Time-series arrays produced by the tariff resolver.

    Attributes
    ----------
    cbuy:
        Hourly electricity purchase price [$/kWh], shape (8760,).
    csell:
        Hourly electricity export / sell price [$/kWh], shape (8760,).
        All zeros when no sell rate is defined.
    service_charge:
        Monthly fixed service / standing charge [$/month], shape (12,).
        All zeros when no service charge is defined.
    """

    cbuy: np.ndarray  # (8760,) $/kWh
    csell: np.ndarray  # (8760,) $/kWh
    service_charge: np.ndarray  # (12,)  $/month


def _resolve_buy(rate: BuyRate, load_kw: np.ndarray, year: int) -> np.ndarray:
    t = rate.type
    if t == "flat":
        if rate.rate_per_kwh is None:
            raise ValueError("BuyRate.type='flat' requires rate_per_kwh to be set.")
        return calc_flat_rate(rate.rate_per_kwh)
    if t == "tou":
        if rate.tou_schedule is None:
            raise ValueError("BuyRate.type='tou' requires tou_schedule to be set.")
        return calc_tou_rate(rate.tou_schedule, year=year)
    if t == "ul_tou":
        if rate.tou_schedule is None:
            raise ValueError("BuyRate.type='ul_tou' requires tou_schedule to be set.")
        return calc_ultra_low_tou_rate(rate.tou_schedule, year=year)
    if t in TIERED_TYPES:
        return calc_tier_prices(build_tier_specs(rate), load_kw)
    if t == "seasonal":
        if rate.seasonal_schedule is None:
            raise ValueError("BuyRate.type='seasonal' requires seasonal_schedule to be set.")
        return calc_seasonal_rate(rate.seasonal_schedule)
    if t == "monthly":
        if rate.monthly_rates is None:
            raise ValueError("BuyRate.type='monthly' requires monthly_rates to be set.")
        return calc_monthly_rate(rate.monthly_rates)
    raise ValueError(f"Unknown buy rate type: {t!r}")  # pragma: no cover


def _resolve_sell(rate: SellRate | None, load_kw: np.ndarray, year: int) -> np.ndarray:
    if rate is None:
        return np.zeros(8760, dtype=np.float64)
    t = rate.type
    if t == "flat":
        if rate.rate_per_kwh is None:
            raise ValueError("SellRate.type='flat' requires rate_per_kwh to be set.")
        return calc_flat_rate(rate.rate_per_kwh)
    if t == "tou":
        if rate.tou_schedule is None:
            raise ValueError("SellRate.type='tou' requires tou_schedule to be set.")
        return calc_tou_rate(rate.tou_schedule, year=year)
    if t == "monthly":
        if rate.monthly_rates is None:
            raise ValueError("SellRate.type='monthly' requires monthly_rates to be set.")
        return calc_monthly_rate(rate.monthly_rates)
    raise ValueError(f"Unknown sell rate type: {t!r}")  # pragma: no cover


def resolve_tariff(
    tariff: Tariff,
    load_kw: np.ndarray,
    year: int = 2025,
) -> TariffArrays:
    """Resolve a :class:'~samba.scenario.models.Tariff' into three numpy arrays.

    Parameters
    ----------
    tariff:
        Validated tariff model from the scenario.
    load_kw:
        Hourly load profile [kW], shape (8760,).  Places tiered prices before the
        solve; :func:'billed_tariff' replaces them with those of the energy bought.
    year:
        Calendar year for weekday/weekend determination in TOU rates.

    Returns
    -------
    TariffArrays
        ''cbuy'' (8760,), ''csell'' (8760,), ''service_charge'' (12,) arrays.
    """
    cbuy = _resolve_buy(tariff.buy, load_kw, year)
    csell = _resolve_sell(tariff.sell, load_kw, year)

    if tariff.service_charge is not None:
        sc = calc_service_charge(tariff.service_charge, load_kw)
    else:
        sc = np.zeros(12, dtype=np.float64)

    return TariffArrays(cbuy=cbuy, csell=csell, service_charge=sc)


def billed_tariff(tariff: Tariff, arrays: TariffArrays, grid_buy: np.ndarray) -> TariffArrays:
    """Return *arrays* with every price that depends on use taken from *grid_buy*.

    Tiered prices and a service charge of type ''tiered_kwh'' depend on the energy bought
    each month, which is only known after the solve.  *grid_buy* is the hourly import [kW].
    """
    charge = tariff.service_charge
    if tariff.buy.type in TIERED_TYPES:
        arrays = replace(arrays, cbuy=calc_tier_prices(build_tier_specs(tariff.buy), grid_buy))
    if charge is not None and charge.type == "tiered_kwh":
        arrays = replace(arrays, service_charge=calc_service_charge(charge, grid_buy))
    return arrays
