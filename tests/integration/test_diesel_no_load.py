# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""The optimiser pays for the fuel a diesel generator burns just by running.

A 10 kW generator burns 0.84 L in every running hour plus 0.246 L per kWh. At
$1/L and $0.40/kWh from the grid it is worth running above 5.45 kW:

    3 kW:  grid $1.20/h,  diesel 0.738 + 0.84 = $1.578/h  ->  grid
    8 kW:  grid $3.20/h,  diesel 1.968 + 0.84 = $2.808/h  ->  diesel

Without the no-load fuel, diesel looks cheaper at both loads.
"""

from __future__ import annotations

import importlib.util
from typing import Any

import numpy as np
import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(importlib.util.find_spec("highspy") is None, reason="highspy not installed"),
]

_N = 8760
_HOUR = np.arange(_N) % 24
_EVENING = (_HOUR >= 17) & (_HOUR < 22)
_LOAD = np.where(_EVENING, 8.0, 3.0)
_GRID = {"capacity_kw": 20.0, "emission_factor_kg_per_kwh": 0.0}
_KG_PER_EVENING_HOUR = (0.246 * 8.0 + 0.84) * 2.63


def _compile(
    components: dict[str, Any] | None = None,
    diesel: dict[str, Any] | None = None,
    constraints: dict[str, Any] | None = None,
) -> tuple[Any, Any, Any]:
    """Return ``(scenario, tariff, energy system)``."""
    from samba.compiler import CompilerInputs, compile_energy_system
    from samba.scenario.models import Scenario
    from samba.tariff import resolve_tariff
    from samba.weather import stub_weather

    generator = {"capacity_kw": 10.0, "capex_per_kw": 0.0, "fuel_price_per_l": 1.0}
    scenario = Scenario.model_validate(
        {
            "project": {"name": "no-load", "year": 2023, "discount_rate_nominal": 0.08},
            "location": {"latitude": 37.8, "longitude": -122.4, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": {"source": "hourly_csv", "csv_path": "unused.csv"},
            "components": {
                "inverter": {"capacity_kw": 50.0, "capex_per_kw": 0.0},
                "diesel_generator": generator | (diesel or {}),
            }
            | ({"grid": _GRID} if components is None else components),
            "tariff": {
                "buy": {"type": "flat", "rate_per_kwh": 0.40},
                "sell": {"type": "flat", "rate_per_kwh": 0.05},
            },
            "constraints": constraints or {},
        }
    )
    tariff = resolve_tariff(scenario.tariff, _LOAD, year=2023)
    system = compile_energy_system(
        CompilerInputs(
            scenario=scenario,
            load_kw=_LOAD,
            tariff_arrays=tariff,
            weather=stub_weather(),
            pv_per_kwp=np.zeros(_N),
        )
    )
    return scenario, tariff, system


def _solve(*args: Any, **kwargs: Any) -> tuple[Any, Any, dict[str, Any]]:
    """Return ``(solver results, dispatch, kpis)`` at a tight gap."""
    from samba.run_result.kpis import compute_kpis
    from samba.solver import SolverConfig, extract_dispatch, solve

    scenario, tariff, system = _compile(*args, **kwargs)
    results = solve(system, scenario, SolverConfig(mip_gap=1e-6))
    dispatch = extract_dispatch(system, results)
    kpis, _, _ = compute_kpis(scenario, dispatch, tariff)
    return results, dispatch.dispatch, kpis


def test_diesel_runs_only_when_it_covers_its_no_load_fuel() -> None:
    results, dispatch, _ = _solve()
    assert results.solver.objective == pytest.approx(365 * (19 * 1.20 + 5 * 2.808))
    np.testing.assert_allclose(dispatch["dg_gen"], np.where(_EVENING, 8.0, 0.0), atol=1e-6)


def test_emissions_cap_counts_no_load_fuel() -> None:
    """A cap worth 1000 evening hours allows exactly 1000 of the 1825."""
    cap = 1000 * _KG_PER_EVENING_HOUR
    _, _, kpis = _solve(constraints={"max_total_emissions_kg": cap})
    assert kpis["dg_operating_hours"] == 1000
    assert kpis["total_emissions_kg"] == pytest.approx(cap)


def test_emissions_cap_counts_no_load_fuel_when_output_burns_none() -> None:
    _, _, kpis = _solve(
        diesel={"slope_l_per_kwh": 0.0},
        constraints={"max_total_emissions_kg": 1000 * 0.84 * 2.63},
    )
    assert kpis["dg_operating_hours"] == 1000


def test_idle_running_hours_are_reported() -> None:
    """The grid falls 3 kW short for 5 h a day, and a start lasts at least 6 h.

    Output costs more than grid power here, so the generator idles in the sixth
    hour. It still burns its 0.84 L, in the objective and in the report.
    """
    _, _, kpis = _solve(
        {"grid": _GRID | {"capacity_kw": 5.0}}, {"slope_l_per_kwh": 0.5, "min_up_hours": 6}
    )
    assert kpis["dg_operating_hours"] == 365 * 6
    litres = 365 * (5 * 3.0 * 0.5 + 6 * 0.84)
    assert kpis["dg_fuel_consumption_liters"] == pytest.approx(litres, rel=1e-3)


_EXPORT_GRID = {"capacity_kw": 20.0, "export_allowed": True, "export_capacity_kw": 2.0}
_EV = {"capacity_kwh": 40.0, "max_charge_kw": 7.0, "arrival_hour": 18, "departure_hour": 8}
_HEAT_PUMP = {
    "capex": 0.0,
    "mode": "heating_only",
    "sizing": "fixed",
    "heating_capacity_kw": 6.0,
    "standby_power_kw": 0.5,
}


@pytest.mark.parametrize(
    ("components", "diesel", "night", "evening"),
    [
        pytest.param({}, {}, 3.0, 8.0, id="load"),
        pytest.param({}, {"min_load_fraction": 0.5}, 5.0, 8.0, id="minimum_load"),
        pytest.param({"grid": _EXPORT_GRID}, {}, 5.0, 10.0, id="load_and_export_up_to_rating"),
        pytest.param({"ev": _EV}, {}, 10.0, 8.0, id="load_and_plugged_in_ev"),
    ],
)
def test_diesel_output_is_limited_to_what_can_be_used(
    components: dict[str, Any], diesel: dict[str, Any], night: float, evening: float
) -> None:
    """On a Monday the car is home at 02:00 (load 3 kW) and away at 17:00 (load 8 kW)."""
    limit = _usable_output(components, diesel)
    assert limit[2] == pytest.approx(night)
    assert limit[17] == pytest.approx(evening)


def test_diesel_can_feed_the_heat_pump() -> None:
    """6 kW of heat takes 6 / COP kW of electricity, on top of standby and load."""
    from samba.compiler.compiler import build_cop_arrays
    from samba.weather import stub_weather

    scenario, _, _ = _compile({"heat_pump": _HEAT_PUMP})
    cop = build_cop_arrays(scenario.components.heat_pump, stub_weather().tamb_c, 0.0, 0.0).heating
    limit = _usable_output({"heat_pump": _HEAT_PUMP}, {})
    assert limit[2] == pytest.approx(3.0 + 0.5 + 6.0 / cop[26])


def _usable_output(components: dict[str, Any], diesel: dict[str, Any]) -> list[float]:
    """Return the most a running generator may deliver in each hour of Monday 2 January."""
    import oemof.solph as solph
    import pyomo.environ as pyo

    from samba.compiler.constraints import inject_hard_constraints

    scenario, _, system = _compile(components, diesel)
    model = solph.Model(system)
    inject_hard_constraints(model, scenario, system)
    model.flow[:, :, :].set_value(0.0, skip_validation=True)
    model.NonConvexFlowBlock.status[:, :, :].set_value(1.0)
    limits = [model.samba_diesel_usable_output[t] for t in range(24, 48)]
    return [pyo.value(c.upper) - pyo.value(c.body) for c in limits]


def test_limit_on_usable_output_costs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from samba.compiler import constraints

    with_limit, _, _ = _solve({}, {"min_load_fraction": 0.5})
    monkeypatch.setattr(constraints, "_limit_diesel_to_usable_output", lambda *_: None)
    without_limit, _, _ = _solve({}, {"min_load_fraction": 0.5})
    assert with_limit.solver.objective == pytest.approx(without_limit.solver.objective, rel=1e-6)


def test_generator_without_no_load_fuel_stays_a_linear_program() -> None:
    import oemof.solph as solph
    import pyomo.environ as pyo

    from samba.compiler.constraints import inject_hard_constraints

    scenario, _, system = _compile(diesel={"intercept_l_per_kw_hr": 0.0})
    model = solph.Model(system)
    inject_hard_constraints(model, scenario, system)
    assert not any(v.is_integer() for v in model.component_data_objects(pyo.Var))
    assert model.component("samba_diesel_usable_output") is None
