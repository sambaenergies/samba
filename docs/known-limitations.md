# Known Limitations

This document describes what SAMBA does and does **not** model as of the current
release (v6.1.0). It reflects features that have actually shipped — earlier
releases deferred many items (EV, thermal, demand charges, bifacial PV, NSRDB
fetch, …) that are now implemented; see the [CHANGELOG](https://github.com/sambaenergies/samba/blob/main/CHANGELOG.md) for the
per-version history.

---

## Modelling resolution

| Limitation | Detail |
|---|---|
| Single representative year | Dispatch is optimised over one 8760-hour year. Long-run capacity fade is approximated via battery degradation + replacement scheduling, not a multi-year rolling simulation. |
| Hourly resolution | All flows are hourly. Sub-hourly ramp rates, frequency response, and reserve products are not modelled. |
| Single load bus | Electrical loads are aggregated onto one AC node; thermal loads onto heating/cooling buses. Individual interruptible/shiftable load blocks are not separated. |

---

## Optimisation

| Capability | Status / caveat |
|---|---|
| Objective | Minimise NPC (default), or NPC + weighted emissions (`objective.type: cost_and_emissions`). |
| Multi-objective Pareto | `samba pareto` supports two methods. `--method weighted_sum` (default) is fast but only recovers points on the **convex hull** of the true frontier. `--method epsilon` (epsilon-constraint) captures non-convex regions at the cost of extra solves. |
| Diesel unit commitment | No-load fuel (`intercept_l_per_kw_hr`), `min_load_fraction`, `min_up_hours`, `min_down_hours` and `startup_cost` depend on whether the generator is on, so the model has an on/off variable for each of the 8760 hours. Such a MILP takes **minutes instead of seconds** (see [solve time](api-reference.md#solve-time)) and stops within `mip_gap` of the best cost, 2% by default: sizes and running hours can differ between solver versions or machines at nearly the same cost. Set `intercept_l_per_kw_hr: 0` for a quick LP estimate, which then leaves no-load fuel out of the report too. A running generator delivers at least 0.02 kW. |
| Fuel curve shape | Linear (affine) only; quadratic / piecewise fuel curves are not supported. |

---

## Weather and irradiance

| Limitation | Detail |
|---|---|
| Isotropic transposition only | Plane-of-array irradiance uses [pvlib](https://pvlib-python.readthedocs.io) (NREL SPA solar position + an **isotropic** sky-diffuse transposition). Anisotropic models (Hay-Davies, Perez) are not currently exposed. |
| NSRDB-format input | `weather.source: csv` expects an NSRDB-format file (header rows + 8760 data rows with GHI/DNI/DHI/temperature/wind). `weather.source: nsrdb` fetches from the NREL NSRDB API (`samba fetch-weather`); other formats need manual preprocessing. |
| No soiling-loss field | PV losses are a single `derating_factor` multiplier; soiling, shading, and mismatch must be pre-combined into it. |

---

## Battery

| Limitation | Detail |
|---|---|
| KiBaM solved as an LP relaxation | The two-tank kinetic (lead-acid) model is solved as an **LP relaxation** of the non-linear kinetics. A post-solve check (`validate_kibam_dispatch`) re-simulates the schedule and may flag a small, bounded number of timesteps (typically ≤ 10) where the LP allowed slightly more discharge than the kinetic model sustains near low SOC. These are logged as a warning and do not affect LPSP. Set `SolverConfig(strict_kibam=True)` to turn them into a hard `ConstraintViolationError`. |
| Degradation granularity | Capacity fade (throughput + calendar) derives an effective lifetime that drives replacement economics; it is not modelled as continuous hourly capacity loss within a year. |
| Single pack per scenario | One battery pack/chemistry per scenario; comparing chemistries requires separate scenarios. |

---

## Thermal (heat pump / storage / gas)

| Limitation | Detail |
|---|---|
| Physics-based, size-independent COP | Heat-pump COP is a physics-based **Carnot-fraction** model (Carnot limit × a practical second-law efficiency) with a Stull (2011) wet-bulb. It is intentionally simplified and **not** fitted to manufacturer catalog curves, so it is less catalog-accurate than a vendor regression and does not vary with unit size. See [`thermal-components.md`](thermal-components.md). |
| Merit-order thermal dispatch | HP vs gas boiler is chosen by LP merit order on hourly prices; no thermal network losses or pipe dynamics are modelled. |
| No hydrogen / district energy | Hydrogen systems and district heating/cooling networks are out of scope. |

---

## Tariffs and grid accounting

| Capability | Status / caveat |
|---|---|
| One grid meter | A site buys or sells in an hour, never both. A feed-in tariff with a separate meter for PV cannot be modelled: PV always covers the site's own use first. Where selling pays more than buying, the solver fixes the direction of those hours after a first solve, so the design can cost slightly more than the best one: $0 to $1,300 more over 25 years in nine test cases. |
| NEM reconciliation | `tariff.nem` models monthly `$0`-floored bills with export-credit carryover and year-end settlement, in sizing and in the report. Credit is settled on December 31; a tariff that settles on another date forfeits a different amount. Without `nem`, grid cost is the full bilateral present-value cashflow (`bought × cbuy − sold × csell + service`, all × PWF), which shows a higher NPC for net-exporting systems than a NEM-floored utility would bill. |
| Demand charges | `tariff.demand_charge` models `$/kW-month` on the monthly peak grid import inside the LP (the solver shaves peaks). |
| Tiered rates | Sizing and the bill both price the energy bought each month by tier. If a tier is cheaper than the one before it, sizing uses fixed hourly prices placed by the base load instead: the bill stays exact, but a cheaper design may exist, above all with a heat pump or an EV. The run then carries a warning. |
| Tiered service charge | `service_charge.type: tiered_kwh` is billed by the energy bought each month, but sizing does not count it. |
| Grid tax / surcharges | No separate system tax or per-kWh surcharge field; fold these into an effective `buy` rate if needed. |

---

## Economics

| Limitation | Detail |
|---|---|
| Single-point replacement | Components are replaced at integer multiples of their lifetime; partial within-period degradation is not separately costed. |
| EV battery replacement | The charger's `capex`, `opex_per_year` and `lifetime_years` are costed. `ev.replacement_cost` and `ev.lifetime_kwh` are accepted but not used yet, so battery wear is not costed. |
| Battery degradation in sizing | With `battery.degradation`, the report replaces the battery when it has faded. The optimiser sizes it with `lifetime_years`, because the fade depends on the solved use. |
| LCOE on heated sites | LCOE divides the whole NPC, thermal equipment and gas included, by the electricity served. With a gas boiler it is not a price of electricity; compare NPC. |
| Real cashflows | Cashflows use the real discount rate. `grid_escalation_rate` is the rise in grid prices above inflation, not a nominal rate; [convert market forecasts first](scenario-reference.md#grid-price-escalation). |
| Grid price escalation | One rate covers buying prices, selling prices and demand charges. The optimiser uses their average level over the project life, so it does not plan for different dispatch in early and late years. Diesel and gas prices do not escalate. |

---

## Emissions

| Limitation | Detail |
|---|---|
| User-supplied factors | Emission factors (`dg_emissions_kg_per_l`, `grid_emissions_kg_per_kwh`, gas LHV CO₂) are user inputs; SAMBA does not fetch real-time marginal grid emission rates. |
| Optional in objective | Emissions are always reported as KPIs; they enter the objective only under `objective.type: cost_and_emissions` or the Pareto sweep. |

---

## Interfaces

| Limitation | Detail |
|---|---|
| REST job store | `samba_service` exposes async job endpoints. The job store is in-process by default (records lost on restart); set `SAMBA_PERSIST_JOBS` for a SQLite-backed store that survives restarts. See [`deployment.md`](deployment.md). |
| UI packaging | The `ui/` directory is a working Vue 3 + Tauri front-end (web + desktop dev modes), driven by types generated from the backend schema. Native installers bundling the backend ship as `ui-vX.Y.Z` releases (`.deb` / `.rpm` / `.exe` / `.msi` / `.dmg`); they are **unsigned**, and no Linux AppImage is published. See [`desktop-app.md`](desktop-app.md). |
