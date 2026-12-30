# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Annualized capital cost helpers.

These helpers convert what a component costs over the project into an equal amount
per year, using the Capital Recovery Factor (CRF).

The annualized cost is then passed to oemof-solph as ''ep_costs'' on
''solph.Investment'' objects, so that the objective charges a sized component what
the report charges for it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from samba.scenario.models import Project

__all__ = ["annual_unit_cost", "crf", "real_discount_rate"]


def real_discount_rate(nominal: float, inflation: float) -> float:
    """Convert a nominal discount rate to a real (inflation-adjusted) rate.

    Uses the exact Fisher equation (standard economics):

    .. math::

       r_{real} = \\frac{r_{nom} - r_{inf}}{1 + r_{inf}}

    Parameters
    ----------
    nominal:
        Nominal annual discount rate as a decimal fraction (e.g. ''0.045'').
    inflation:
        Annual inflation rate as a decimal fraction (e.g. ''0.02'').

    Returns
    -------
    float
        Real discount rate.

    Examples
    --------
    >>> round(real_discount_rate(0.045, 0.02), 6)
    0.02451
    """
    return (nominal - inflation) / (1.0 + inflation)


def crf(rate: float, lifetime_years: int) -> float:
    """Capital Recovery Factor.

    Converts a present-value cost into an equal annual payment series over
    *lifetime_years* at discount *rate*.

    .. math::

       CRF = \\frac{r(1+r)^n}{(1+r)^n - 1}

    Parameters
    ----------
    rate:
        Annual discount rate as a decimal fraction (e.g. ''0.08'' = 8 %).
    lifetime_years:
        Component economic lifetime in years (positive integer).

    Returns
    -------
    float
        CRF in units of year-1.

    Notes
    -----
    When ''rate == 0'' the formula is indeterminate; the correct limit is
    ''1 / lifetime_years'' (uniform straight-line recovery).

    Examples
    --------
    >>> round(crf(0.08, 25), 4)
    0.0937
    >>> crf(0.0, 10)
    0.1
    """
    if rate == 0.0:
        return 1.0 / lifetime_years
    r = rate
    n = float(lifetime_years)
    factor = float((1.0 + r) ** n)
    return (r * factor) / (factor - 1.0)


def annual_unit_cost(
    capex: float,
    opex_per_year: float,
    lifetime_years: int,
    project: Project,
    *,
    incentive: bool = False,
) -> float:
    """Yearly cost of one unit (kW or kWh) of a sized component, O&M included.

    This is what the report charges for the unit over the project, spread evenly over
    the project years: the purchase, less the incentive for PV and batteries, plus
    every replacement, less the value left at the end.

    Raises
    ------
    ScenarioValidationError
        If the incentive and the value left at the end are worth more than the unit
        costs, so that the solver would build without limit.
    """
    # Imported here because samba.economics imports crf from this module.
    from samba.economics.replacement import replacement_npv
    from samba.economics.salvage import salvage_npv

    years = project.lifetime_years
    rate = real_discount_rate(project.discount_rate_nominal, project.inflation_rate)
    npv = (
        capex * (1.0 - (project.re_incentive_rate if incentive else 0.0))
        + replacement_npv(capex, years, lifetime_years, rate)
        - salvage_npv(capex, years, lifetime_years, rate)
    )
    cost = npv * crf(rate, years) + opex_per_year
    if cost < 0.0:
        from samba.scenario import ScenarioValidationError

        raise ScenarioValidationError(
            f"project.re_incentive_rate = {project.re_incentive_rate:g}, plus the value left at "
            f"the end, pays more than PV or battery with a lifetime of {lifetime_years} years "
            f"costs over a project of {years} years, so its size has no limit. Lower the "
            "incentive, raise project.lifetime_years, or set the component's capacity."
        )
    return cost
