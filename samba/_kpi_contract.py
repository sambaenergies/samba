# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Single-source-of-truth for the KPI output contract version.

This constant is embedded as ''"kpi_contract_version"'' in every ''kpis.json''
artefact produced by :func:'samba.run_result.kpis.compute_kpis'.  Downstream
tooling (dashboards, CI golden comparisons) should read this field to guard
against schema drift.

Version history
---------------
''"2.0"''
    Initial versioned contract.  All 28 core KPI fields defined in
    ''docs/developer/results-contract.md'' plus ''monthly_grid_kwh'' and
    ''monthly_grid_cost'' breakdowns.
''"2.1"''
    Additive (v4 Phases 25/27): ''annual_demand_charge_usd'', ''annual_energy_net_usd'',
    ''peak_demand_kw_by_month'' (Phase 25); ''annual_throughput_cycles'',
    ''battery_eol_year'' (Phase 27 battery degradation).  Backwards-compatible —
    existing fields unchanged.
''"3.0"''
    New meanings, so values are not comparable with 2.x.
    ''total_load_served'' is all electricity served (base load, heat pump and net EV
    charging, minus unmet load), and ''lcoe'' and ''lem'' divide by it.  ''lpsp'',
    ''thermal_lpsp_heating'' and ''thermal_lpsp_cooling'' are unmet over demand.
    ''total_emissions_kg'' and ''lem'' include gas boiler CO2.  ''ev_v2g_revenue''
    counts exported EV discharge only.
    ''renewable_fraction'' is the share of the electricity used on site that is not
    from grid or diesel.  It was the renewable share of supply, with sold and dumped
    energy included.  ''renewable_fraction_with_sales'' is new.
''"3.1"''
    Additive: ''unmet_load_hours'' and ''longest_unmet_load_hours''.
"""

from __future__ import annotations

__all__ = ["KPI_CONTRACT_VERSION"]

#: Bumped whenever the ''kpis.json'' schema changes (minor = additive, major = a
#: field is removed or redefined).
KPI_CONTRACT_VERSION: str = "3.1"
