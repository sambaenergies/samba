# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""What counts towards the renewable fraction, one hand calculation per rule.

Every hour of the year is the same. The base case on the AC side, in kWh per hour:

    supply  PV 6, grid 3, diesel 1   use  load 10

so ``renewable_fraction`` = 1 - (3 + 1) / 10 = 0.6. No solver is needed.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from samba.run_result.kpis import compute_kpis
from samba.scenario.models import Scenario
from samba.solver.extract import DispatchResult
from samba.tariff.resolver import TariffArrays


def _shares(**hourly: float) -> tuple[float, float]:
    """Return (renewable_fraction, renewable_fraction_with_sales) for constant flows."""
    flows = {
        "eload": 10.0,
        "pv_gen": 6.0,
        "wt_gen": 0.0,
        "dg_gen": 1.0,
        "grid_buy": 3.0,
        "grid_sell": 0.0,
        "batt_charge": 0.0,
        "batt_discharge": 0.0,
        "unmet_load": 0.0,
        "energy_dump": 0.0,
        "inverter_dc_to_ac": 6.0,
    } | hourly
    components: dict[str, Any] = {
        "inverter": {"capex_per_kw": 0.0, "capacity_kw": 20.0, "efficiency": 1.0},
        "diesel_generator": {"capacity_kw": 5.0, "capex_per_kw": 0.0, "fuel_price_per_l": 1.0},
        "grid": {"capacity_kw": 50.0},
        # Of 1 kWh charged, 0.8 x 0.5 = 0.4 reaches the road: driving 2 takes 5.
        "ev": {
            "capacity_kwh": 50.0,
            "max_charge_kw": 20.0,
            "charge_efficiency": 0.8,
            "discharge_efficiency": 0.5,
        },
    }
    scenario = Scenario.model_validate(
        {
            "project": {"name": "shares", "discount_rate_nominal": 0.05},
            "location": {"latitude": 0.0, "longitude": 0.0, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": {"source": "hourly_csv", "csv_path": "unused.csv"},
            "components": components,
            "tariff": {"buy": {"type": "flat", "rate_per_kwh": 0.1}},
        }
    )
    dispatch = pd.DataFrame({name: np.full(8760, value) for name, value in flows.items()})
    tariff = TariffArrays(
        cbuy=np.full(8760, 0.1), csell=np.zeros(8760), service_charge=np.zeros(12)
    )
    result = DispatchResult(dispatch=dispatch, lowest_cops={"heating": 2.0})
    kpis, _, _ = compute_kpis(scenario, result, tariff)
    return kpis["renewable_fraction"], kpis["renewable_fraction_with_sales"]


@pytest.mark.parametrize(
    ("flows", "own_use", "with_sales"),
    [
        pytest.param({}, 1 - 4 / 10, 1 - 4 / 10, id="base case"),
        # 5 more PV, all sold: the site still buys 4 of the 10 it uses.
        pytest.param({"pv_gen": 11.0, "grid_sell": 5.0}, 1 - 4 / 10, 1 - 4 / 15, id="sold energy"),
        # 5 more PV, all dumped: it reached nobody, so neither share may move.
        pytest.param(
            {"pv_gen": 11.0, "energy_dump": 5.0}, 1 - 4 / 10, 1 - 4 / 10, id="dumped energy"
        ),
        # Heating 2, cooling 1 and standby 1 are use like any other: 14 in total.
        pytest.param(
            {
                "pv_gen": 10.0,
                "hp_elec_heating_kw": 2.0,
                "hp_elec_cooling_kw": 1.0,
                "hp_standby_kw": 1.0,
            },
            1 - 4 / 14,
            1 - 4 / 14,
            id="heat pump",
        ),
        # Heating takes 4, of which 1 replaces 2 kWh of heat lost in the tank (COP 2).
        pytest.param(
            {
                "pv_gen": 10.0,
                "hp_elec_heating_kw": 4.0,
                "thermal_storage_heating_charge_kw": 5.0,
                "thermal_storage_heating_discharge_kw": 3.0,
            },
            1 - 4 / 13,
            1 - 4 / 13,
            id="heat lost in storage",
        ),
        # The EV takes 5 from the grid to drive 2: 15 used, 9 of it not renewable.
        pytest.param(
            {"grid_buy": 8.0, "ev_charge_kw": 5.0, "ev_travel_kwh": 2.0},
            1 - 9 / 15,
            1 - 9 / 15,
            id="ev driving",
        ),
        # It also takes 5 to give 2 back, which replace 2 of the import. The loss is
        # bought energy, as in a stationary battery: still 15 used, 12 not renewable.
        pytest.param(
            {
                "grid_buy": 11.0,
                "ev_charge_kw": 10.0,
                "ev_discharge_kw": 2.0,
                "ev_travel_kwh": 2.0,
            },
            1 - 12 / 15,
            1 - 12 / 15,
            id="v2g",
        ),
        # 5 more PV lost in the EV battery served nobody: as without it.
        pytest.param(
            {"pv_gen": 11.0, "grid_buy": 8.0, "ev_charge_kw": 10.0, "ev_travel_kwh": 2.0},
            1 - 9 / 15,
            1 - 9 / 15,
            id="pv lost in the ev",
        ),
        # 2 kWh of demand is not supplied, by PV either: 8 used, 4 not renewable.
        pytest.param({"pv_gen": 4.0, "unmet_load": 2.0}, 1 - 4 / 8, 1 - 4 / 8, id="unmet load"),
        # Grid charges the battery with 4 and gets 3 back: the loss is bought energy.
        pytest.param(
            {"pv_gen": 6.0, "grid_buy": 4.0, "batt_charge": 4.0, "batt_discharge": 3.0},
            1 - 5 / 10,
            1 - 5 / 10,
            id="battery losses on grid power",
        ),
        # 20 bought to sell again: 24 not renewable for 10 used. Own use stops at 0.
        pytest.param(
            {"grid_buy": 23.0, "grid_sell": 20.0}, 0.0, 1 - 24 / 30, id="resold grid power"
        ),
        # Nothing used and nothing bought is no renewable share, not a full one.
        pytest.param(
            {"eload": 0.0, "pv_gen": 0.0, "dg_gen": 0.0, "grid_buy": 0.0}, 0.0, 0.0, id="no use"
        ),
    ],
)
def test_share_by_hand(flows: dict[str, float], own_use: float, with_sales: float) -> None:
    assert _shares(**flows) == pytest.approx((own_use, with_sales), abs=1e-6)
