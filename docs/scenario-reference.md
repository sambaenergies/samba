# Scenario Reference

A SAMBA scenario is a YAML file that completely describes an energy system
optimisation problem. SAMBA validates, solves, and post-processes the scenario to
produce result artifacts.

See [`examples/base_scenario.yaml`](https://github.com/sambaenergies/samba/blob/main/examples/base_scenario.yaml) for a fully
annotated example.

---

## Top-Level Structure

```yaml
schema_version: "1.0"   # required

project:    { ... }
location:   { ... }
weather:    { ... }
load:       { ... }
components: { ... }
tariff:     { ... }
constraints: { ... }
objective:  { ... }
```

---

## `schema_version`

Must be one of `"1.0"`, `"1.1"`, `"2.0"`, `"3.0"`, or `"4.0"`. Keep the quotes. SAMBA rejects
files and API requests with an unknown or missing version. A `Scenario` built in Python
may leave it out (it defaults to `"1.1"`), but cannot name an unknown one.

| Version | Features |
|---|---|
| `"1.0"` | v1 core: PV, Battery, Wind, DG, Grid, Inverter |
| `"1.1"` | Backwards-compatible alias for `"1.0"` |
| `"2.0"` | v2: multi-objective, DG economics, EV, KiBaM |
| `"3.0"` | v3: heat pump, thermal storage, gas supply, thermal loads |
| `"4.0"` | v4: demand charges, NEM, epsilon-constraint Pareto, battery degradation, bifacial PV, NSRDB fetch, load templates |

---

## `project`

Economic and simulation parameters.

```yaml
project:
  name: "My Microgrid"          # string; used for run directory naming
  year: 2025                    # int; calendar year for tariff day-of-week assignment
  lifetime_years: 25            # int in [1, 40]; economic horizon
  discount_rate_nominal: 0.045  # float in [0, 1]; nominal annual discount rate
  inflation_rate: 0.02          # float in [0, 1]; annual inflation rate
  re_incentive_rate: 0.0        # float in [0, 1); ITC applied to PV + battery capex
  grid_escalation_rate: 0.0     # float in (-1, 0.5); yearly rise in grid prices above inflation; 4% is 0.04
  budget: null                  # float > 0 or null; hard capital budget limit [$]
  currency: "USD"               # string; display label only
  capex_year: 0                 # int >= 0; year index when initial investment occurs
```

| Field | Default | Notes |
|---|---|---|
| `name` | — | Required. |
| `year` | — | Required. Affects TOU day-of-week resolution. |
| `lifetime_years` | 25 | — |
| `discount_rate_nominal` | 0.045 | Nominal (not real). Real rate ≈ nominal − inflation. |
| `inflation_rate` | 0.02 | — |
| `re_incentive_rate` | 0.0 | Applied to the first purchase of PV and battery, not to replacements. |
| `grid_escalation_rate` | 0.0 | Yearly rise in buying prices, selling prices and demand charges **above inflation**. 0 = prices keep pace with inflation. The service charge does not escalate. See [below](#grid-price-escalation). |
| `budget` | null | Limit on what all components cost to buy, sized and fixed, before `re_incentive_rate`. Replacements and O&M do not count. The run stops with an error if the fixed components alone cost more. Null = no limit. |
| `currency` | `"USD"` | Display only. |
| `capex_year` | 0 | — |

### Grid price escalation

`grid_escalation_rate` comes on top of `inflation_rate`. Published forecasts usually
include inflation, so convert them first:

```text
grid_escalation_rate = (1 + forecast) / (1 + inflation_rate) - 1
```

For example, a forecast of 4% a year with 2.5% inflation gives
`1.04 / 1.025 - 1 = 0.0146`. Entering `0.04` instead would model prices that rise
6.6% a year. A forecast below inflation gives a negative rate, which is allowed.

The rate affects both the component sizes and the NPC. Selling prices rise with buying
prices, so on sites that can export, a high rate can favour a large PV system built to sell.

---

## `location`

Geographic coordinates and timezone. Used by the weather processor to determine
solar geometry.

```yaml
location:
  latitude: 37.77          # float in [-90, 90]
  longitude: -122.42       # float in [-180, 180]; negative = west
  altitude_m: 0.0          # float; metres above sea level
  timezone: "America/Los_Angeles"   # IANA timezone string
```

---

## `weather`

Weather data source for irradiance and temperature.

```yaml
weather:
  source: "csv"
  csv_path: "data/weather.csv"   # path relative to the scenario YAML
```

`csv_path` must point to an **NSRDB-format file**: 3 header rows followed by 8760
data rows with at least the columns `GHI`, `DHI`, `DNI`, `Temperature`, `Wind Speed`.

`source: "nsrdb"` fetches from the NREL API and caches locally — see the v4
additions below.

---

## `load`

Electrical load specification.

Each `source` needs certain fields and rejects the ones it does not use. A leftover
`csv_path` is ignored with a warning:

| `source` | Needs | Load |
|---|---|---|
| `hourly_csv`, `annual_hourly_average` | `csv_path` | 8760 rows, one kW value per hour |
| `daily_csv`, `annual_daily_average` | `csv_path` | 24 rows, one kW value per hour, repeated every day |
| `monthly_hourly_average` | `csv_path` | 12 rows, one average kW value per month, or 288 rows: 24 hourly kW values for January, then February, and so on |
| `monthly_total` | `monthly_peak` | 12 monthly totals, spread evenly over each month |
| `generic_monthly` | `monthly_peak` | Generic shape, scaled to 12 monthly totals |
| `generic_annual_total` | `annual_kwh` | Generic shape, scaled to an annual total |
| `generic_annual`, `generic` | — | Generic shape averaging 1 kW (8760 kWh a year) |
| `template` | `template_name`, `annual_kwh` | [Built-in building shape](#loadsource-template) |

- `scale_factor` (default 1.0) multiplies the load from any source. It and `annual_kwh` must be
  above 0, and no month in `monthly_peak` below 0. At least one
  month must be above 0.
- `peak_month` applies to the generic sources: `"January"` (the default) peaks in
  winter and `"July"` in summer. Other months are rejected.
- `monthly_peak` holds 12 monthly totals in **kWh**, despite its name.

### `source: "hourly_csv"`

```yaml
load:
  source: "hourly_csv"
  csv_path: "data/load.csv"   # 8760 rows, single numeric column, kW
  scale_factor: 1.0            # optional multiplier applied after loading
```

Load files have one column and no header row. SAMBA rejects a file with more columns,
such as an hour number or a timestamp next to the load, or with a value that is missing
or not a number. An empty second column, from a comma at the end of every row, is ignored. Row
numbers in errors count data rows, without a header or blank lines.

### `source: "monthly_total"`

```yaml
load:
  source: "monthly_total"
  monthly_peak: [620, 560, 540, 480, 450, 470,
                 520, 530, 470, 480, 540, 610]   # 12 monthly totals [kWh]
```

### `source: "generic_annual_total"`

Generates a generic load shape and scales it to a specified annual total.

```yaml
load:
  source: "generic_annual_total"
  annual_kwh: 9500.0    # target annual energy [kWh]; required for this source
  peak_month: "July"    # "January" (winter peak) or "July" (summer peak)
```

### `source: "generic_annual"`

Generic shape averaging 1 kW, or 8760 kWh a year; `scale_factor` controls the total.
To set the total in kWh, use `generic_annual_total`.

```yaml
load:
  source: "generic_annual"
  peak_month: "July"
  scale_factor: 1.2    # multiplier on the normalised profile
```

---

## `components`

All sub-sections are optional. Omit a component to exclude it from the scenario. Costs,
prices and emission factors must be 0 or more, and lifetimes at least 1 year.

### `pv`

```yaml
components:
  pv:
    enabled: true
    capacity_kw: null        # null = design variable; float = fixed size [kW]
    capex_per_kw: 2368.0     # $/kW installed
    opex_per_kw_yr: 30.36    # $/kW/yr
    lifetime_years: 25
    derating_factor: 0.90    # combined soiling / shading / mismatch [0-1]
    tilt_deg: 33.0           # array tilt from horizontal [degrees]
    azimuth_deg: 180.0       # azimuth (180 = south-facing)
    module_type: "monofacial"
    noct_celsius: 45.0       # Nominal Operating Cell Temperature [°C]
    temp_coeff_pmax: -0.003  # power temperature coefficient [/°C]; negative
```

### `battery`

```yaml
components:
  battery:
    enabled: true
    capacity_kwh: null         # null = design variable; float = fixed size [kWh]
    chemistry: "li_ion"        # only option in v1
    capex_per_kwh: 1450.0
    opex_per_kwh_yr: 10.0
    lifetime_years: 10
    soc_min: 0.10              # minimum state of charge [0-1]
    soc_max: 1.00
    soc_initial: 0.50
    charge_efficiency: 0.9487  # one-way; sqrt(roundtrip) for symmetric
    discharge_efficiency: 0.9487
    c_rate_charge: 1.0         # max charge rate as fraction of capacity [1/hr]
    c_rate_discharge: 1.0
```

### `inverter`

```yaml
components:
  inverter:
    capacity_kw: null       # null = design variable; float = fixed [kW]
    capex_per_kw: 314.0
    opex_per_kw_yr: 0.0
    lifetime_years: 25
    efficiency: 0.96        # DC-to-AC conversion efficiency [0-1]
```

### `wind_turbine`

```yaml
components:
  wind_turbine:
    enabled: true
    count: 1                   # number of identical units, at least 1; for none, set enabled: false
    turbine_model: "generic_1kw"  # required; see the table below
    hub_height_m: 17.0         # wind speed is scaled from 10 m to this height
    capex_per_unit: 1200.0     # $ per turbine
    opex_per_unit_yr: 48.0
    lifetime_years: 20
```

`turbine_model` must be one of the bundled models. SAMBA rejects any other name when
the turbine is enabled.

| `turbine_model` | Rated power | Cut-in | Rated speed | Cut-out |
|---|---|---|---|---|
| `generic_1kw` | 1 kW | 2.5 m/s | 12 m/s | 25 m/s |
| `generic_10kw` | 10 kW | 2.5 m/s | 12 m/s | 25 m/s |
| `generic_100kw` | 100 kW | 3 m/s | 13 m/s | 25 m/s |
| `v80_2000` | 2000 kW | 4 m/s | 15 m/s | 25 m/s |

### `diesel_generator`

```yaml
components:
  diesel_generator:
    enabled: true
    capacity_kw: 5.5           # fixed capacity [kW]; investment not supported in v1
    slope_l_per_kwh: 0.4388    # L per kWh of output
    intercept_l_per_kw_hr: 0.1097  # L/hr per kW rated, whenever the generator runs
    fuel_price_per_l: 1.281    # $/L
    capex_per_kw: 818.0
    opex_per_kw_yr: 0.0        # $/kW/yr
    lifetime_years: 15
    co2_per_liter_kg: 2.29
```

### `grid`

```yaml
components:
  grid:
    enabled: true
    capacity_kw: 50.0          # max import power [kW]; required
    export_allowed: true       # must be true to allow grid_sell > 0
    export_capacity_kw: 50.0   # max export power [kW]
    capex: 0.0                 # connection cost [$]
    opex_yr: 0.0               # fixed connection fee [$/yr]
```

---

## `tariff`

### `buy` — Buy Rate

Supported types: `flat`, `seasonal`, `monthly`, `tiered`, `seasonal_tiered`,
`monthly_tiered`, `tou`, `ul_tou`.

Every hour of the year needs a rate. SAMBA rejects a schedule that leaves hours or
months uncovered, and names them. If a rate really is zero, say so with
`rate_per_kwh: 0`. The same applies to `sell` and to seasonal gas tariffs. A tariff that
is not used, because its grid connection or gas supply is off, may have gaps, except in
`ul_tou` and `monthly_tiered` rates.

Rates must be finite numbers. A tier without an upper limit has `limit_kwh: null` or
`.inf`, or leaves it out. The last tier of a `tiered` rate must have no limit.

#### Flat

```yaml
tariff:
  buy:
    type: "flat"
    rate_per_kwh: 0.20
```

#### TOU (Time-of-Use)

```yaml
tariff:
  buy:
    type: "tou"
    tou_schedule:
      - name: "summer_on_peak"
        months: [6, 7, 8, 9]
        weekday: true
        weekend: true
        hours: [16, 17, 18, 19, 20]
        rate_per_kwh: 0.61
      - name: "summer_off_peak"
        months: [6, 7, 8, 9]
        weekday: true
        weekend: true
        hours: [0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,21,22,23]
        rate_per_kwh: 0.40
      # ... additional periods covering all 8760 hours
```

Each period covers `months` × (`weekday`/`weekend`) × `hours`. Together the periods
must cover all 8760 hours of the year. Periods may overlap: the later one in the
list wins, so you can start with an all-day base rate and add the exceptions after it.

#### Tiered

```yaml
tariff:
  buy:
    type: "tiered"
    tiers:
      - limit_kwh: 300
        rate_per_kwh: 0.1018
      - limit_kwh: null    # no limit = top tier
        rate_per_kwh: 0.1175
```

Each month starts again in the first tier. Sizing and the bill both use the energy bought
from the grid that month, so a design can save money by staying out of an expensive tier.

If any month has a tier that is cheaper than the one before it, sizing uses fixed hourly
prices, with the tiers placed by the base load. The bill is still exact, but a cheaper
design may exist, and the run says so in its `warning`. Heat pumps and EVs add to the
error, because their use is not in the base load: in one case with a large EV, a design
about 5% cheaper existed.

The same holds for `seasonal_tiered` and `monthly_tiered`.

#### Monthly rates

```yaml
tariff:
  buy:
    type: "monthly"
    monthly_rates: [0.54, 0.53, 0.51, 0.49, 0.46, 0.44,
                    0.43, 0.44, 0.46, 0.49, 0.51, 0.54]   # 12 values
```

### `sell` — Sell / Export Rate

#### Flat

```yaml
tariff:
  sell:
    type: "flat"
    rate_per_kwh: 0.042
```

#### Monthly (12 values)

```yaml
tariff:
  sell:
    type: "monthly"
    monthly_rates: [0.058, 0.048, 0.046, 0.043, 0.040, 0.040,
                    0.040, 0.040, 0.038, 0.037, 0.036, 0.035]
```

#### TOU

```yaml
tariff:
  sell:
    type: "tou"
    tou_schedule:
      - name: "on_peak_sell"
        months: [1,2,3,4,5,6,7,8,9,10,11,12]
        weekday: true
        weekend: true
        hours: [16,17,18,19,20]
        rate_per_kwh: 0.08
      # ... additional periods covering all 8760 hours
```

### `service_charge`

```yaml
tariff:
  service_charge:
    type: "flat"
    monthly_flat: 15.0    # $/month
```

Tiered service charge:

```yaml
tariff:
  service_charge:
    type: "tiered_kwh"
    tiers:
      - limit_kwh: 800
        rate_per_kwh: 34.29   # $/month, not per kWh
      - limit_kwh: 1500
        rate_per_kwh: 46.54
      - limit_kwh: null
        rate_per_kwh: 66.29
```

The level follows the energy bought from the grid that month; a month that buys exactly the
limit is still within it. Sizing does not count it, so
it cannot choose a design that reaches a lower level.

---

## `constraints`

```yaml
constraints:
  max_lpsp: 0.0                 # Share of the base load that may go unserved; fraction [0-1]
  min_renewable_fraction: 0.50  # Minimum share of on-site use met by renewables; fraction [0-1]
  max_annual_diesel_l: null     # Max annual diesel [L]; null = unconstrained
  max_battery_cycles_yr: null   # Max battery cycles/yr; null = unconstrained
  force_grid_disconnect: false  # true = treat grid as absent even if grid component present
```

All of these are hard limits in the optimisation, together with `project.budget`. A run
that cannot meet them stops with an error that lists the limits that are set.

`max_lpsp` is an allowance. The optimiser leaves that share of the base load unserved
where this saves money, which can make an off-grid system much cheaper. Off grid, the
unserved hours come together in the worst weather: in one case, 0.05 meant 500 hours in the
year and up to 41 in a row. With a grid connection that exports, load can also go unserved
so that more PV is sold. Check `unmet_load_hours` and `longest_unmet_load_hours` in the
results. They count hours in which more than 1% of the load is unserved. At 0, the default,
all load is served.

`max_annual_diesel_l` counts the fuel a generator uses just by running.
`max_battery_cycles_yr` limits the energy discharged in a year, divided by the capacity. It
does not apply to an EV.

`min_renewable_fraction` limits the reported
[`renewable_fraction`](developer/results-contract.md#renewable-fraction): the share of the
electricity used on site that does not come from the grid or diesel. Selling or dumping
surplus PV does not help to meet it. PV alone covers only daytime use, so a target much
above that share needs storage; without it the solve stops with an error that lists
the limits that are set.

Leaving demand unserved does not help either, beyond `max_lpsp` and
[`thermal_lpsp_max`](#constraintsthermal_lpsp_max-v3).

---

## `objective`

```yaml
objective:
  type: "cost"                # "cost" (default) or "cost_and_emissions"
  emissions_weight: 0.0       # $/kg CO₂ — ignored when type="cost"
```

When `type: cost_and_emissions` the LP minimises:

```
NPC  +  emissions_weight × total_emissions_kg
```

where `total_emissions_kg` covers grid imports (`grid.emission_factor_kg_per_kwh`), diesel
(`diesel_generator.co2_per_liter_kg`) and gas (`gas_supply.co2_per_kwh_th`).

> **Pareto front caveat.** The `samba pareto` command sweeps `emissions_weight`
> to trace a cost-vs-emissions front. This is the **weighted-sum** method: it
> recovers only points on the *convex hull* of the true Pareto frontier and
> silently omits non-convex (concave) regions. Treat the output as an
> approximation. See [Known Limitations](known-limitations.md#optimisation).

---

## v2 Schema Additions

### `battery.chemistry`

```yaml
battery:
  chemistry: "lithium_ion"   # default — standard LP single-tank model
  # OR
  chemistry: "kibam"         # Kinetic Battery Model (lead-acid)
  c_rate_charge: 0.20        # available-charge fraction [0-1]; kibam only
  soc_min: 0.40              # minimum state of charge (depth-of-discharge); kibam only
```

The `kibam` chemistry partitions stored energy into an *available* tank (Q1) and a
*bound* tank (Q2). Charge/discharge rates are limited by `c_rate_charge`. The LP
relaxation may produce O(10) timestep Q1 violations near low SOC — a post-validation
warning is emitted, but LPSP does not include them.

### `diesel_generator` — v2 economics fields

```yaml
diesel_generator:
  capacity_kw: 10.0
  intercept_l_per_kw_hr: 0.084  # no-load fuel [L/h per kW rated] while running (MILP; set 0 for LP)
  min_load_fraction: 0.0     # minimum stable generation, 0-1 (MILP; set 0 for LP)
  co2_per_liter_kg: 2.29     # for multi-objective emissions accounting
  startup_cost: 0.0          # $ per startup event (MILP; set 0 for LP)
  min_up_hours: 0            # minimum on-period [h] (MILP; set 0 for LP)
  min_down_hours: 0          # minimum off-period [h] (MILP; set 0 for LP)
```

> **LP vs MILP**: a value above 0 in any field marked MILP needs an on/off variable
> for every hour. No-load fuel is above 0 by default, so a scenario with a diesel
> generator is a MILP and [takes minutes](api-reference.md#solve-time).

### `ev`

```yaml
components:
  ev:
    capacity_kwh: 60.0         # usable battery capacity
    max_charge_kw: 7.4         # maximum charge rate
    v2g_enabled: false         # true = the EV may supply the site or export
    max_discharge_kw: 0.0      # V2G power; above 0 with V2G, 0 without
    soc_initial: 0.50          # state of charge at the start of the year [0-1]
    soc_departure: 0.80        # with soc_arrival, sets the energy used per trip [0-1]
    soc_arrival: 0.30          # trip energy = (soc_departure - soc_arrival) x capacity_kwh
    arrival_hour: 18           # hour the EV returns (0-23)
    departure_hour: 8          # hour the EV leaves (0-23)
    workdays_per_week: 5       # weekdays the EV is away, counted from Monday (1-7)
```

The EV can leave with less than `soc_departure`, and so return below `soc_arrival`: only the
energy per trip is enforced ([#150](https://github.com/sambaenergies/samba/issues/150)).

EV KPIs added to `kpis.json`:

- `annual_ev_charge_kwh` — total energy delivered to EV
- `annual_ev_discharge_kwh` — total V2G discharge, used on site or exported (0 if V2G disabled)
- `ev_v2g_revenue` — yearly income from the exported part of the discharge, in scenario
  currency ([definition](developer/results-contract.md#v2g-revenue))

---

## v3 Schema Additions

### `load.thermal` — building thermal loads

Specifies hourly heating and cooling demand. Requires a `weather` file for the
degree-day model and for heat-pump COP curves (`cop_source: "catalog"` or `"dataset"`).
A run stops with an error if that weather cannot be read.

```yaml
load:
  thermal:
    source: "degree_day"            # "csv" | "degree_day"

    # --- degree_day source ---
    building_ua_kw_per_k: 0.5       # building UA value [kW/°C]; required for degree_day
    heating_setpoint_c: 20.0        # indoor heating setpoint [°C]
    cooling_setpoint_c: 26.0        # indoor cooling setpoint [°C]

    # --- csv source ---
    heating_csv_path: "heating.csv" # path to 1-column CSV (header + 8760 rows) [kW_th]
    cooling_csv_path: "cooling.csv" # optional; omit for heating-only scenarios
```

| Field | Default | Notes |
|---|---|---|
| `source` | `"csv"` | `"csv"` or `"degree_day"`. |
| `building_ua_kw_per_k` | — | Required for `degree_day`. Building fabric conductance. |
| `heating_setpoint_c` | `20.0` | Indoor heating setpoint [°C]. |
| `cooling_setpoint_c` | `24.0` | Indoor cooling setpoint [°C]. |
| `heating_csv_path` | `null` | The `csv` source needs this, `cooling_csv_path` or both. Relative to scenario YAML location. |
| `cooling_csv_path` | `null` | Omit for heating-only. |

---

### `components.heat_pump`

Air-source heat pump with catalog-based sizing and a temperature-dependent COP.

```yaml
components:
  heat_pump:
    enabled: true
    mode: "both"                    # "heating_only" | "cooling_only" | "both"
    sizing: "catalog_auto"          # "catalog_auto" (smallest model ≥ peak) | "fixed"
    # heating_capacity_kw: 5.0      # required when sizing: "fixed"
    # cooling_capacity_kw: 4.0      # required when sizing: "fixed"
    cop_source: "catalog"           # "catalog" | "fixed" | "dataset"
    # fixed_cop_heating: 3.5        # required when cop_source: "fixed" (+ heating)
    # fixed_cop_cooling: 4.0        # required when cop_source: "fixed" (+ cooling)
    # cop_dataset_path: "cop.csv"   # required when cop_source: "dataset"
    capex: 4000.0                   # $/installed unit (whole system)
    opex_per_year: 150.0
    lifetime_years: 15
```

| Field | Default | Notes |
|---|---|---|
| `mode` | `"both"` | Determines which thermal buses are connected. |
| `sizing` | `"catalog_auto"` | `catalog_auto` picks the smallest standard model ≥ peak demand; `fixed` uses the `*_capacity_kw` fields. |
| `cop_source` | `"catalog"` | How hourly COP is computed (see below). |
| `cop_dataset_path` | `null` | CSV of COP rating points; required when `cop_source: "dataset"`. |
| `capex` | `0.0` | Capital cost of the whole HP system. |
| `opex_per_year` | `0.0` | O&M per year for the whole system. |
| `lifetime_years` | `15` | Used for replacement scheduling and salvage. |

**COP sources (`cop_source`):**

- `catalog` (default): a physics-based **Carnot-fraction** COP model evaluated against
  the outdoor temperature, with a Stull (2011) indoor wet-bulb for cooling. Self-contained;
  no data file needed. See the [Thermal Components Guide](thermal-components.md).
- `fixed`: constant COP from `fixed_cop_heating` / `fixed_cop_cooling`.
- `dataset`: COP curves least-squares **fitted from a performance dataset** CSV at
  `cop_dataset_path`. The CSV has a header and the columns
  `outdoor_temp_c,cop_heating,cop_cooling` (a blank cell skips that mode for that row);
  at least two points are needed per mode. A representative example ships at
  `examples/content/cop_ashp_reference.csv`. To source real-population data
  reproducibly, run [`samba fetch-cop-data`](cli-reference.md#samba-fetch-cop-data)
  (e.g. against the NEEP cold-climate ASHP list) — **verify the source's
  redistribution license before committing the result**.

**Added KPIs:** `mean_cop_heating`, `mean_cop_cooling`, `annual_heat_produced_kwh`,
`annual_cool_produced_kwh`, `annual_hp_elec_kwh`.

See [Thermal Components Guide](thermal-components.md) for COP model details.

---

### `components.thermal_storage`

Hot-water buffer tank for thermal energy time-shifting.

```yaml
components:
  thermal_storage:
    sizing: "investment"            # "investment" (optimised) | "fixed"
    # capacity_kwh_th: 50.0         # [kWh_th], required when sizing: "fixed"
    capacity_max_kwh_th: 200.0      # largest tank the optimiser may choose [kWh_th]
    capex_per_kwh_th: 15.0          # $/kWh_th installed
    opex_per_kwh_th_yr: 0.0         # $/kWh_th/yr
    loss_rate_per_hour: 0.002       # fractional standby heat loss per hour
    lifetime_years: 20
```

| Field | Default | Notes |
|---|---|---|
| `sizing` | `"investment"` | `investment` optimises the size; `fixed` uses `capacity_kwh_th`. |
| `capacity_kwh_th` | `null` | Size with `sizing: fixed`, and required there. Ignored with `investment`. |
| `capex_per_kwh_th` | `15.0` | Capital cost per installed kWh_th. |
| `opex_per_kwh_th_yr` | `0.0` | O&M per year for each installed kWh_th, heating and cooling tanks alike. |
| `loss_rate_per_hour` | `0.002` | 0.2% → well-insulated tank. |
| `lifetime_years` | `20` | Used for replacement scheduling and salvage. |

**Added KPIs:** `thermal_storage_capex`, `annual_thermal_storage_cycles`.

---

### `components.gas_supply`

Natural gas boiler/furnace component.

```yaml
components:
  gas_supply:
    boiler_efficiency: 0.85         # LHV thermal efficiency [0–1]
    capex: 2000.0                   # $/unit installation cost
    opex_per_year: 50.0             # $/yr fixed O&M
    lifetime_years: 20
    co2_per_kwh_th: 0.205           # kg CO2 / kWh_th gas (LHV basis)
    tariff:
      rate_type: "flat"             # "flat" | "seasonal" | "tiered"
      unit: "per_kwh_th"            # "per_kwh_th" | "per_gj" | "per_mcf" | "per_therm"
      flat_rate: 0.04               # $/unit
```

**`tariff.rate_type` options:**

```yaml
# flat
tariff:
  rate_type: "flat"
  flat_rate: 0.04

# seasonal: every month needs a rate
tariff:
  rate_type: "seasonal"
  seasonal_schedule:
    - months: [5, 6, 7, 8, 9, 10]
      rate: 0.035
    - months: [11, 12, 1, 2, 3, 4]
      rate: 0.050

# tiered: monthly blocks; the solver prices all gas at the first rate
tariff:
  rate_type: "tiered"
  tiered_limits_kwh_th: [500, .inf]   # .inf: no upper limit
  tiered_rates: [0.03, 0.045]
```

**Added KPIs:** `annual_gas_consumption_kwh_th`, `annual_gas_cost_usd`,
`annual_gas_co2_kg`, `gas_boiler_npc`, `gas_boiler_capex`.

---

### `constraints.thermal_lpsp_max` — v3

Maximum allowable fraction of thermal demand that may go unmet.

```yaml
constraints:
  thermal_lpsp_max: 0.0      # 0.0 = all demand must be met; 0.05 = up to 5% shed
```

Unmet heating and cooling are each held to this fraction of their yearly demand. Like
[`max_lpsp`](#constraints) it is an allowance, which the optimiser uses where it saves money.

A heat pump with `mode: heating_only` serves no cooling, and `degree_day` loads have cooling
demand in every hour above `cooling_setpoint_c`. Use `mode: both`, or raise the setpoint if
the building is not cooled.

---

### v3 KPIs

The following KPI fields are added to `kpis.json` when thermal components are present:

| KPI | Units | Description |
|---|---|---|
| `annual_heat_produced_kwh` | kWh_th | Total HP heating output |
| `annual_cool_produced_kwh` | kWh_th | Total HP cooling output |
| `mean_cop_heating` | — | Energy-weighted mean COP over heating hours |
| `mean_cop_cooling` | — | Energy-weighted mean COP over cooling hours |
| `annual_heating_demand_kwh_th` | kWh_th | Total heating demand from load profile |
| `annual_cooling_demand_kwh_th` | kWh_th | Total cooling demand from load profile |
| `annual_hp_elec_kwh` | kWh_e | Total HP electricity consumed |
| `thermal_storage_capex` | $ | Capital cost of thermal storage installed |
| `annual_thermal_storage_cycles` | cycles | Equivalent full cycles per year |
| `annual_gas_consumption_kwh_th` | kWh_th | Total gas consumed (LHV) |
| `annual_gas_cost_usd` | $ | Annual gas utility bill |
| `annual_gas_co2_kg` | kg | Annual gas CO₂ emissions |
| `gas_boiler_npc` | $ | Net present cost of gas boiler component |
| `gas_boiler_capex` | $ | Capital cost of gas boiler installation |
| `thermal_lpsp_heating` | fraction | Fraction of heating demand that was not met |
| `thermal_lpsp_cooling` | fraction | Fraction of cooling demand that was not met |

---

## v4 Schema Additions

### `tariff.demand_charge`

Demand charge on the monthly peak grid import. Modelled inside the LP, so the
solver shaves peaks (e.g. with storage) rather than just being billed for them.

```yaml
tariff:
  demand_charge:
    rate_per_kw_month: 15.0    # $/kW of monthly peak grid import
    hours: [16, 17, 18, 19, 20]   # optional: restrict the peak window (0-23); omit = all hours
```

KPIs: `annual_demand_charge_usd`, `peak_demand_kw_by_month`.

### `tariff.nem`

Annual net-metering / net-billing reconciliation. Each month's net bill
(`bought$ − sold$`) is floored at $0, surplus export credit carries forward (if
`carryover`), and leftover year-end credit is settled by
`annual_excess_credit_fraction`. The export valuation is whatever you set in
`tariff.sell` (retail for net-metering, a lower rate for net-billing).

Sizing and dispatch use the same bills, so PV is not sized for credit that is
forfeited. Demand and service charges are billed separately: credit does not
reduce them.

```yaml
tariff:
  nem:
    mode: "net_metering"             # or "net_billing" (intent/labelling)
    carryover: true                  # roll monthly credit forward
    annual_excess_credit_fraction: 0.0   # 0 = forfeit leftover, 1 = full cash-out;
                                         # no effect without carryover
```

KPI: `annual_energy_net_usd`.

### `load.source: "template"`

Built-in load shapes for users without metered data, scaled to an annual total.

```yaml
load:
  source: "template"
  template_name: "commercial"   # residential | commercial | industrial
  annual_kwh: 50000.0
```

### `weather.source: "nsrdb"`

Fetch a year of NSRDB weather from the NREL API (cached locally so runs are
reproducible and offline-repeatable). Requires an API key + email (or
`NREL_API_KEY` / `NREL_API_EMAIL`). Pre-warm with `samba fetch-weather`.

```yaml
weather:
  source: "nsrdb"
  nsrdb_api_key: "..."     # or set $NREL_API_KEY
  nsrdb_email: "you@example.com"   # or set $NREL_API_EMAIL
```

The site is taken from `location.latitude/longitude` and the year from
`project.year`.

### `components.pv` — bifacial

```yaml
components:
  pv:
    module_type: "bifacial"   # default "monofacial"
    bifaciality: 0.7          # rear/front efficiency ratio (0-1)
```

When bifacial, an estimated rear-side ground-reflected gain is added to the POA,
so a higher ground albedo yields more rear gain.

### `components.battery.degradation`

Replaces the fixed `lifetime_years` nameplate with a throughput-based effective
lifetime (drives replacement cadence and economics).

```yaml
components:
  battery:
    degradation:
      calendar_fade_pct_yr: 1.0          # %/yr capacity loss (calendar ageing)
      cycle_fade_pct_per_efc: 0.01       # % loss per equivalent full cycle
      end_of_life_capacity_pct: 80.0     # replace when capacity drops below this
```

KPIs: `annual_throughput_cycles`, `battery_eol_year`.

### `constraints.max_total_emissions_kg`

Hard cap on annual CO₂ (the basis of the epsilon-constraint Pareto method). Caps
the emissions of grid imports, gas and diesel fuel, no-load fuel included. Sweep it with
`samba pareto --method epsilon`. With a diesel generator, a solve with a cap can use
the [whole time limit](api-reference.md#solve-time).

```yaml
constraints:
  max_total_emissions_kg: 5000.0
```
