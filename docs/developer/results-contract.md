# Developer: Results Contract

This document defines the exact output artifacts produced by a SAMBA run. All
consumers — CLI, Python API callers, UI, benchmarks, and post-processing scripts —
depend on this contract.

> **Canonical version:** This file is the authoritative results contract.

---

## Run Directory Structure

Every run produces a self-contained directory:

```
<output_dir>/
  <run_id>/
    scenario.yaml          # Frozen copy of resolved input (all defaults filled in)
    metadata.json          # Provenance and run information
    kpis.json              # Key performance indicators
    sizing.csv             # Optimal component sizes
    dispatch.parquet       # Hourly dispatch time series (8760 rows, Snappy compressed)
    dispatch.csv           # CSV mirror of dispatch.parquet
    economics.json         # Detailed economic breakdown
    tariff.parquet         # Resolved hourly buy/sell price arrays (8760 rows)
```

`<run_id>` is derived from `{scenario.project.name}_{YYYYMMDD_HHMMSS}` with unsafe
characters replaced by underscores.

---

## `metadata.json`

```json
{
  "run_id": "my-scenario_20260303_120000",
  "samba_version": "1.0.0",
  "timestamp_utc": "2026-03-03T12:00:00Z",
  "wall_time_seconds": 12.4,
  "solver": {
    "name": "appsi_highs",
    "time_limit_s": 600
  },
  "scenario_hash": "sha256:abcdef1234567890",
  "status": "optimal",
  "optimality_gap": 0.0143,
  "warning": null
}
```

`status` is `"optimal"` when the solver finished within its gap, or `"time_limit"`
when the result is the best design found before time ran out; `warning` then says so
in words. `optimality_gap` is the fraction by which the optimised cost could still
fall (`null` when the solver does not report it). It does not apply to NPC.

---

## `kpis.json`

```json
{
  "npc": 82451.23,
  "lcoe": 0.187,
  "renewable_fraction": 0.642,
  "renewable_fraction_with_sales": 0.731,
  "lpsp": 0.0,
  "unmet_load_hours": 0,
  "longest_unmet_load_hours": 0,
  "total_pv_generation": 11240.5,
  "dg_fuel_consumption_liters": 0.0,
  "grid_annual_bought_kwh": 3210.4,
  "grid_annual_sold_kwh": 1540.2
}
```

All monetary values are in the scenario's `project.currency`.

### Energy totals, LPSP, LCOE and LEM

Energy is in kWh per year on the AC bus, emissions in kg per year:

| Quantity | Definition |
|---|---|
| Electricity demand | base load + heat pump electricity (heating, cooling, standby) + EV charging − EV discharge |
| `total_unmet_load` | electricity demand that was not supplied |
| `total_load_served` | electricity demand − `total_unmet_load` |
| `lpsp` | `total_unmet_load` / electricity demand |
| `unmet_load_hours` | hours in which more than 1% of the base load was not supplied |
| `longest_unmet_load_hours` | the most such hours in a row |
| `lcoe` | `npc` × `crf` / `total_load_served` |
| `total_emissions_kg` | CO₂ from grid imports, diesel and gas |
| `lem` | `total_emissions_kg` / `total_load_served` |
| `thermal_lpsp_heating`, `thermal_lpsp_cooling` | unmet heat (or cooling) / heating (or cooling) demand, in kWh_th |

- EV charging counts with its losses. V2G discharge is subtracted because it either
  covers demand that is already counted or is exported.
- Curtailed energy and stationary battery losses are not load served. Neither is sold
  energy: its revenue already lowers `npc`, so dividing by it as well would credit it twice.
- `lem` gives no credit for sold energy: the emissions of electricity that is generated or
  bought and then exported stay in the total.
- `lcoe` and `lem` are 0 when no electricity is served, which means undefined, not free.
- On sites with heating or cooling, `npc` includes the thermal equipment and any gas,
  but the denominator is electricity only. Where gas supplies much of the heat, `lcoe`
  is then not a price of electricity: compare `npc` between designs instead.

### V2G revenue

Discharging an EV earns nothing by itself. It saves the purchase it replaces, or it
is exported. `ev_v2g_revenue` is the income from the exported part only, in currency
per year:

> sum over hours of `grid_sell` × sell rate × (`ev_discharge_kw` / AC supply)

AC supply is everything that feeds the AC bus in that hour: EV discharge, inverter
output (PV, wind and battery), diesel, grid imports and unmet load.

- When PV and the EV export in the same hour, each gets the part of the export that
  matches its part of the supply. This is an accounting rule: energy on a shared bus
  cannot be traced.
- The figure is already included in `npc` through the grid bill. Do not add it again.
- Avoided purchases are not in it, so 0 does not mean that V2G has no value.
- It uses the hourly sell rate. Under net metering the bill can pay less, because
  monthly credits are settled afterwards.

### Renewable fraction

Yearly energy on the AC bus:

| KPI | Definition |
|---|---|
| `renewable_fraction` | 1 − (grid imports + diesel generation) / electricity used |
| `renewable_fraction_with_sales` | 1 − (grid imports + diesel generation) / (electricity used + energy sold) |

Electricity used is the base load, heat pump electricity and the charging needed for
driving, less thermal storage losses and unmet load. It differs from `total_load_served`
on sites with an EV or thermal storage, where that total includes the losses.
`constraints.min_renewable_fraction` limits the first KPI, by the same definition.

- **Sold energy** does not raise `renewable_fraction`. It does raise the second KPI, which
  shows how renewable everything the site delivers is, whoever uses it.
- **Dumped energy** raises neither.
- **EV driving** counts with one charge and one discharge loss: energy driven /
  (`charge_efficiency` × `discharge_efficiency`). Other charging, for V2G or lost in the
  EV battery, does not count, as with a stationary battery.
- **Thermal storage losses** do not count either: the heat lost, divided by the heat
  pump's lowest COP of the year, is subtracted from its electricity.
- **Unmet load** is not served, so it counts neither for nor against renewables.
- **Stored energy** is not traced to its origin. All grid and diesel energy counts as not
  renewable, including what is lost in a battery or sold again, so the share is
  understated on sites that store it or sell it again. Both KPIs stop at 0.
- **Gas** burned for heat is not electricity and does not count, so heating with gas
  instead of a heat pump can raise the share. See `annual_gas_co2_kg` for its emissions.
- **Heat pump timing** can raise the share a little. With thermal storage, surplus PV can
  make heat in hours with a poorer COP, which takes more electricity for the same heat.
  This gave 0.3 to 1.0 percentage points in four test sites.
- **Thermal storage filled by gas** lowers the share, because its losses are subtracted as
  if the heat pump had made the heat. This was 1 point with a 100 kWh tank, and more with
  high losses.

Other tools define their renewable fraction in different ways, so check the formula before
comparing. Runs with a `kpi_contract_version` below 3.0 reported the renewable share of
supply, with sold and dumped energy included; the figures are not comparable.

---

## `sizing.csv`

```csv
component,capacity,unit,count,capital_cost
pv,6.3,kW,1,5670.0
battery_energy,12.4,kWh,1,2480.0
inverter,4.8,kW,1,960.0
```

A component has a row only if its capacity or capital cost is above zero. Components
that are absent, disabled, or sized to zero at no cost are left out.

A heat pump has one row per side it serves (`heat_pump_heating`, `heat_pump_cooling`,
rated kW_th), with the cost of the whole unit on the first. Thermal storage has one row
per tank (`thermal_storage_heating`, `thermal_storage_cooling`, kWh_th). `ev_charger` is
the charger's rated power and cost. `gas_boiler` is the boiler's `max_output_kw_th`, 0 if
it has no limit, and the cost of the gas supply. The capital costs add up to the total
investment before the incentive.

---

## `dispatch.parquet` / `dispatch.csv`

8760 rows (one per hour of the simulation year). Columns:

| Column | Unit | Description |
|---|---|---|
| `pv_dc` | kW | PV DC generation |
| `battery_charge` | kW | Battery charge power |
| `battery_discharge` | kW | Battery discharge power |
| `battery_soc` | kWh | Battery state of charge |
| `inverter_ac` | kW | Inverter AC output |
| `grid_buy` | kW | Power purchased from grid |
| `grid_sell` | kW | Power exported to grid |
| `dg_ac` | kW | Diesel generator output |
| `wt_ac` | kW | Wind turbine output |
| `load` | kW | Electrical demand |
| `unmet_load` | kW | Unmet demand (should be ≈ 0 for LPSP ≈ 0) |

Columns for absent components are omitted.

---

## `economics.json`

Top-level structure:

```json
{
  "total_investment": 18240.0,
  "capex": { "pv": 14918.4, "battery": 0.0, "inverter": 1508.0, ... },
  "total_replacement_npv": 2150.3,
  "total_om_npv": 5430.1,
  "om_annual": { "pv": 191.3, "battery": 0.0, ... },
  "fuel_annual_cost": 0.0,
  "fuel_total_npv": 0.0,
  "total_salvage_npv": 1230.5,
  "grid": {
    "annual_bought_cost_yr1": 741.2,
    "annual_sold_revenue_yr1": 64.7,
    "annual_service_charge": 180.0,
    "total_bought_npv": 12340.5,
    "total_sold_npv": 1078.2,
    "total_net_npv": 11442.3
  },
  "npc": 82451.23,
  "lcoe": 0.187,
  "crf": 0.0707,
  "cashflow_annual": [ ... ]
}
```

`cashflow_annual` has one row per year from 0 to the project lifetime, in real terms.
Discounting its `total` column at the real discount rate gives `npc`. The `fuel` column
holds diesel and gas, including the gas service charge; the separate `fuel` block covers
diesel only.

The `*_yr1` fields under `grid` are at today's prices, before any
`grid_escalation_rate`. The first year's bill is already one step higher:
`(1 + grid_escalation_rate)` times these values. The `total_*_npv` fields and
`cashflow_annual` include the escalation.

---

## `tariff.parquet`

8760 rows. Columns: `cbuy` ($/kWh), `csell` ($/kWh).

---

## Schema Version Policy

The results contract follows the scenario schema version. Breaking changes (new
required fields, renamed fields, changed units) require a schema version bump. The
`metadata.json` `samba_version` field allows consumers to detect version mismatches. The
`kpi_contract_version` field in `kpis.json` changes its major number when a KPI is removed or
redefined.
