# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Which prices the optimiser levels for escalation, and by how much. No solver needed."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from samba.compiler import CompilerInputs, compile_energy_system
from samba.economics.npc import grid_price_factor
from samba.scenario.models import Project, Scenario
from samba.tariff import resolve_tariff
from samba.weather import stub_weather

_LOAD = np.full(8760, 1.0)


def _project(
    escalation: float, *, nominal: float = 0.0, inflation: float = 0.0, years: int = 2
) -> Project:
    return Project(
        name="p",
        lifetime_years=years,
        discount_rate_nominal=nominal,
        inflation_rate=inflation,
        grid_escalation_rate=escalation,
    )


def _grid_prices(escalation: float, objective: dict[str, Any]) -> tuple[float, float]:
    """Return the optimiser's (buying cost, selling cost) per kWh."""
    scenario = Scenario.model_validate(
        {
            "project": _project(escalation).model_dump(),
            "location": {"latitude": 0.0, "longitude": 0.0, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": {"source": "hourly_csv", "csv_path": "unused.csv"},
            "components": {
                "inverter": {"capacity_kw": 5.0, "capex_per_kw": 0.0},
                "grid": {
                    "capacity_kw": 10.0,
                    "export_allowed": True,
                    "export_capacity_kw": 10.0,
                    "emission_factor_kg_per_kwh": 0.5,
                },
            },
            "tariff": {
                "buy": {"type": "flat", "rate_per_kwh": 0.20},
                "sell": {"type": "flat", "rate_per_kwh": 0.05},
            },
            "objective": objective,
        }
    )
    system = compile_energy_system(
        CompilerInputs(
            scenario=scenario,
            load_kw=_LOAD,
            tariff_arrays=resolve_tariff(scenario.tariff, _LOAD, year=2023),
            weather=stub_weather(),
        )
    )
    nodes = system.groups
    buy = nodes["grid_import"].outputs[nodes["ac_bus"]].variable_costs
    sell = nodes["grid_export"].inputs[nodes["ac_bus"]].variable_costs
    return float(buy[0]), float(sell[0])


def test_factor_by_hand() -> None:
    # Two years at 10% with no discounting: (1.1 + 1.1^2) / 2.
    assert grid_price_factor(_project(0.10)) == pytest.approx(1.155)
    # Discounting at 5%: (1.1/1.05 + 1.21/1.1025) / (1/1.05 + 1/1.1025).
    assert grid_price_factor(_project(0.10, nominal=0.05)) == pytest.approx(2.365 / 2.05)


def test_factor_uses_the_real_discount_rate() -> None:
    # 7.1% nominal with 2% inflation is 5% real: (0.071 - 0.02) / 1.02.
    factor = grid_price_factor(_project(0.10, nominal=0.071, inflation=0.02))
    assert factor == pytest.approx(2.365 / 2.05)


def test_factor_is_exactly_one_without_escalation() -> None:
    assert grid_price_factor(_project(0.0, nominal=0.07, years=25)) == 1.0


def test_buying_and_selling_prices_are_levelled() -> None:
    assert _grid_prices(0.10, {"type": "cost"}) == pytest.approx((0.20 * 1.155, -0.05 * 1.155))


def test_no_escalation_leaves_prices_untouched() -> None:
    assert _grid_prices(0.0, {"type": "cost"}) == (0.20, -0.05)


def test_carbon_price_is_not_levelled() -> None:
    objective = {"type": "cost_and_emissions", "emissions_weight": 0.1}
    buy, _ = _grid_prices(0.10, objective)
    assert buy == pytest.approx(0.20 * 1.155 + 0.1 * 0.5)
