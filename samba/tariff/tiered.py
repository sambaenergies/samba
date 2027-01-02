# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Hourly prices of a tiered electricity tariff.

The price of an hour is the rate of the tier that the month's running total has
reached.  An hour that crosses a limit gets the average of the rates it uses, so
that the sum of price x energy over a month is exactly its tiered bill.
"""

from __future__ import annotations

import numpy as np

from samba.tariff.endogenous import TierSpec, month_hour_indices

__all__ = ["calc_tier_prices"]


def calc_tier_prices(specs: list[TierSpec], energy_kwh: np.ndarray) -> np.ndarray:
    """Return the price of each hour [$/kWh] when *energy_kwh* is bought.

    Parameters
    ----------
    specs:
        The tiers of each month, from :func:'~samba.tariff.endogenous.build_tier_specs'.
    energy_kwh:
        Energy bought in each hour, shape (8760,).
    """
    prices = np.zeros(8760, dtype=np.float64)
    for spec in specs:
        hours = month_hour_indices(spec.month)
        limits, rates = np.asarray(spec.boundaries), np.asarray(spec.rates)
        after = np.cumsum(np.maximum(energy_kwh[hours], 0.0))
        before = np.concatenate([[0.0], after[:-1]])
        first = np.searchsorted(limits, before, side="right")
        last = np.searchsorted(limits, after, side="left")
        month = rates[first]
        for i in np.flatnonzero(last > first):
            edges = [before[i], *limits[first[i] : last[i]], after[i]]
            month[i] = np.average(rates[first[i] : last[i] + 1], weights=np.diff(edges))
        prices[hours] = month
    return prices
