# Changelog

All notable changes to SAMBA are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Releases from 5.3.1 (the first published to PyPI) are tagged in this repository and
linked at the foot of this file; earlier versions predate its reinitialization and
are listed for history without comparison links.

## [Unreleased]

### Fixed

- Sizing now bills `tariff.nem` by the month, as the report already did: no bill goes
  below $0, and credit left at year end is worth only
  `annual_excess_credit_fraction`. It used to count every export as income, so PV and
  batteries came out far too large. The PV in `examples/commercial_demand_nem.yaml` falls
  from 50 to 41 kW and its NPC from about 138,000 to 121,000; with equal buying and
  selling prices the difference is much larger. Results change for scenarios that set
  `tariff.nem` and let SAMBA size a component. With fixed sizes, the hourly use of a
  battery, an EV that feeds back or a diesel generator can change. Energy bought and
  sold, and with them emissions, can change even without those, because buying and
  selling in the same hour is now avoided.
- Tiered buying prices now follow the energy bought from the grid each month, in sizing
  and in the report. Both placed the tiers by the base load, before PV, batteries, heat
  pumps and EVs, so the bill was wrong and designs missed savings. Results change for most
  scenarios with `tiered`, `seasonal_tiered` or `monthly_tiered` prices. An hour that
  crosses a limit now pays each rate for its part. Where a tier is cheaper than the one
  before it, sizing still uses the old prices and the run carries a warning; its bill is
  right.
- A `tiered_kwh` service charge is now billed by the energy bought each month, not by the
  base load. Sizing does not count it.
- `max_lpsp`, `thermal_lpsp_max`, `max_annual_diesel_l` and `max_battery_cycles_yr` are now
  hard limits. They were ignored, except the first two together with
  `min_renewable_fraction`. A run that cannot meet them stops with an error. This includes
  heating or cooling demand that no component can serve, such as the cooling demand of
  `degree_day` loads with a `heating_only` heat pump. Negative diesel and battery limits
  are rejected.
- The solver no longer buys grid power and sells it in the same hour, which one meter cannot
  do. It did so where the selling price was above the buying price, up to the grid limits, so
  NPC was too low and energy bought, sold and emissions too high. Results change for
  scenarios with such hours. They can be solved twice and take longer.
- Component costs, fuel prices and emission factors below 0, lifetimes below 1 year and
  values in `monthly_peak` below 0 are now errors. So are a `scale_factor` or
  `annual_kwh` of 0 or less, a `monthly_peak` of only zeros, and `.nan` or `.inf` in any
  field except tier limits. They gave wrong results, such as a negative NPC, or an
  internal error.

### Changed

- `max_lpsp` and `thermal_lpsp_max` are allowances: the optimiser leaves demand unserved, up
  to the limit, where this saves money. It used to avoid that at almost any cost, so a limit
  above 0 did not make a design cheaper. Off-grid designs with `max_lpsp` above 0 get
  smaller, mostly their batteries.
- `base_scenario.yaml` and new scenarios in the UI start with `max_lpsp` at 0 instead of
  0.05, so that leaving load unserved is a choice.

### Added

- KPIs `unmet_load_hours` and `longest_unmet_load_hours` (KPI contract 3.1). They are
  empty for jobs the service stored before.

### Removed

- `tariff.buy.endogenous_tiering`. The solver now does what it switched on whenever it
  can. Delete the line from scenario files; saved runs and 6.1.0 UI exports contain it.
  `CONTRACT_VERSION` is now 4.0, for this and the new KPIs. 3.0 was never released.

## [6.1.0] - 2026-12-30

### Changed

- The default time limit is documented as 1,200 s, the value already in use.
  `SolverConfig.milp_time_limit_s` and `milp_mip_gap` default to `None`, which means
  "use the general value". They now apply only to models with integer or binary
  variables: to limit any other model from Python, set `time_limit_s`.
- The KPI contract version is now 3.0. LPSP, LCOE, LEM, `total_load_served`, total
  emissions, `ev_v2g_revenue` and `renewable_fraction` are not comparable with older runs.
- `renewable_fraction` is now the share of the electricity used on site that does not come
  from the grid or diesel. It was a share of supply that also counted sold and dumped
  energy, so it falls on most sites.
- `min_renewable_fraction` now limits that same share. It could be met by selling or
  dumping surplus PV. Scenarios that set it can need more PV and storage and cost more, or
  have no solution. With it, unmet load is held to `max_lpsp`, and unmet heating and
  cooling to `thermal_lpsp_max`.
- When no design fits, the error lists the limits that are set and what can help.
- Sizing now counts the yearly O&M of PV, batteries and inverters, as the report
  already did. Designs that set these costs can get smaller, and their results change.
- Sizing now charges PV, batteries, inverters and storage tanks what the report charges
  for them over the project: the purchase less `re_incentive_rate`, every replacement at
  full price, less the value left at the end. The incentive also lowered replacements,
  and components that outlive the project, or are not at the end of their life when it
  ends, looked cheaper than they are. Sizes change in most scenarios, usually by a few
  percent. A component that costs less than nothing, because of the incentive or of
  inflation above the discount rate, is an error.
- `thermal_storage.opex_per_year` is replaced by `opex_per_kwh_th_yr`, a yearly cost per
  installed kWh_th, and sizing now counts it. The yearly amount was only in the report.
  Remove the old field from scenario files, 6.0 UI exports included.
- Sizing now pays for the fuel a diesel generator uses just by running
  (`intercept_l_per_kw_hr`), and counts its CO2 in the carbon price and in
  `max_total_emissions_kg`. It was only added to the report, so designs had too little PV
  and storage and ran the generator too much: the NPC of `base_scenario.yaml` falls from
  about 166,000 to 61,000. Results change for every scenario with a generator, and solving
  one can take minutes instead of seconds. Set the field to 0 for a fast model without
  no-load fuel.
- When a scenario with a diesel generator runs out of time, HiGHS's best design so far is
  returned with a warning instead of an error. It must be within 20% of the best possible
  cost and meet `max_lpsp` and `thermal_lpsp_max`; otherwise the run still fails.
- `metadata.json` gains `optimality_gap` and `warning`, and its `status` and
  `solver_termination` now report what the solver did. The service adds `warning` and
  `optimality_gap` to a job (API 1.1.0).
- Sizing now accounts for `grid_escalation_rate`, as the report already did. Designs
  change, usually towards more PV and storage, in scenarios that set it. Nothing changes
  where it is 0, the default.
- `grid_escalation_rate` is documented as what it always was: the rise in grid prices
  above inflation. The docs called it nominal. If you entered a market forecast, convert
  it: `(1 + forecast) / (1 + inflation_rate) - 1`.
- `grid_escalation_rate` must now be above -1 and below 0.5. `4`, meant as 4%, was
  accepted; write `0.04`.

Some scenarios that used to run are now rejected, because their results were wrong or
part of their input was ignored. Each error names the field and says what to change.

- Tariffs that leave hours or months without a rate are rejected, and the error names
  the gaps. Gaps in time-of-use, seasonal and seasonal tiered rates, time-of-use export
  rates and seasonal gas rates were priced at 0. Gaps in `ul_tou` and `monthly_tiered`
  rates already failed, but only during the run. Use `rate_per_kwh: 0` (`rate: 0` for gas)
  where a rate really is zero. A tariff whose grid connection or gas supply is off may
  have gaps, except in `ul_tou` and `monthly_tiered` rates.
- Rates must be finite numbers. Tier limits must be numbers too, or `.inf` or `null` for
  no limit. The last tier of a `tiered` rate must have no limit.
- Load fields that the chosen `load.source` does not use are rejected, and the ones it
  needs are required. For example, `generic_annual` ignored `annual_kwh`. A leftover
  `csv_path`, which the 6.0.0 UI exports with every source, is ignored with a warning.
- `load.peak_month` must be `January` or `July`. Any other month gave a winter peak.
- Load and thermal load CSV files with more than one column are rejected. The first
  column was read, so an hour number could become the load. An empty second column, from a
  comma at the end of every row, is ignored.
- Load and thermal load CSV files with a missing or non-finite value are rejected, and
  the error gives the row. It counts data rows, without a header or blank lines.
- Scenario files and API requests must state a known `schema_version`. The API accepted
  others, and the job then failed.
- An enabled wind turbine must name a bundled model. The error lists them.
- An enabled wind turbine must have a `count` of at least 1. For none, set
  `enabled: false`.
- A heat pump or degree-day load whose weather cannot be read is rejected, and the error
  names the file or setting. It ran on a constant 20 °C. Python callers without a weather
  file can pass `weather=` to `samba.run()`, `run_pareto_sweep()` and
  `run_pareto_sweep_epsilon()`.
- For a finished run whose scenario is now rejected, `load_result(...).scenario` raises a
  validation error. `scenario_raw` and the results still load.
- `CONTRACT_VERSION` is now 2.0: `renewable_fraction` has a new meaning, the KPI summary
  always has `renewable_fraction_with_sales`, a job has `warning` and `optimality_gap`,
  the scenario schema lists the allowed `schema_version` and `template_name` values and
  the bundled turbines, and `thermal_storage.opex_per_year` is replaced by
  `opex_per_kwh_th_yr`.

### Added

- `sizing.csv` has a `gas_boiler` row, so its capital costs add up to the investment.
- New KPI `renewable_fraction_with_sales`: the renewable share of all electricity
  delivered, sales included.
- `samba pareto` marks the points whose solve ran out of time, in its table and with
  `time_limit_reached` and `optimality_gap` in `pareto_front.csv` and `.json`. The
  summary says how many points failed or were not run.
- `samba validate` reports data files that a run needs and that do not exist.
- The UI has inputs for every load source, and drops load fields that the source does not
  use when it imports a file.
- `samba.scenario.parse_scenario()` validates a scenario dictionary as `load_scenario()`
  validates a file.

### Fixed

- `project.budget` now covers every component. It counted only PV, batteries and
  inverters that are sized, so wind turbines, a storage tank or a fixed-size component
  could be bought on top. If the fixed components alone cost more than the budget, the
  error lists them. A budget with nothing to size no longer crashes.
- The solver uses the full wind turbine count billed in the report. Wind can
  also supply the inverter when neither PV nor a battery is enabled.
  Results can change for scenarios with wind.
- The declared minimum versions are now ones that work: pydantic 2.0.2, pyarrow 16,
  typer 0.15.4, fastapi 0.117, numpy 2.0, pandas 2.2.2 and pyomo 6.8.
- Overlapping solve jobs in the service now complete. They could fail or stay
  "running" forever. Each job runs in its own process, which adds a few seconds.
- Deleting an unfinished job, or stopping the service, now stops its solve. If
  several servers share a job store, delete the job through the one running it.
- With the SQLite job store, jobs interrupted by a restart are marked failed with a
  message to resubmit. They stayed active forever.
- `samba serve` reads `SAMBA_HOST`, `SAMBA_PORT`, `SAMBA_RUN_DIR`, `SAMBA_SOLVER`,
  `SAMBA_TIME_LIMIT` and `SAMBA_MAX_CONCURRENT`. Command-line options still win. A
  concurrency limit below 1 is rejected with a clear message.
- Importing YAML in the UI no longer changes the scenario. Fields the file leaves
  out get the schema defaults, not the demo scenario's values. Values such as `on`,
  `no` and `010` are read as the backend reads them.
- The UI's results page shows an error, with a retry, when a run is lost or a
  request fails, and never shows one run's data under another.
- The UI offers the bundled wind turbines as a list; its old default did not exist.
  A thermal storage capacity entered in the UI is now used.
- The service no longer reads files outside `SAMBA_DATA_DIR` or writes results outside
  `SAMBA_RUN_DIR` when a request asks for it. `SAMBA_ALLOW_ANY_PATH` turns the first
  check off; the desktop app sets it so users can open files from any folder.
- A relative `ev.presence_csv_path` starts from the scenario file's directory, or from
  `SAMBA_DATA_DIR` in the service, like every other data file. It started from the
  working directory.
- `--time-limit`, `SAMBA_TIME_LIMIT` and the `time_limit_s` and `mip_gap` options now
  take effect. They were ignored, and every solve used 1,200 s and a 2% gap by default.
- NPC, LCOE, `economics.json` and `sizing.csv` now include the capital, O&M,
  replacement and salvage of heat pumps, thermal storage and EV chargers. They were
  accepted but never counted, so heat pumps looked cheaper than they are. Results
  change for scenarios with any of these components, including through default costs.
- The cashflow table and `operating_cost` now include gas, and the table follows grid
  price escalation, so the discounted table adds up to NPC.
- The Pareto CSV has size columns for heat pumps, thermal storage and EV chargers.
- LPSP, electrical and thermal, is now unmet demand divided by total demand. LCOE and
  LEM now divide by all electricity served, including heat pumps and EVs, so they
  change on sites with either, or with unmet load. This does not affect NPC
  or component sizes.
- Gas boiler CO2 now counts in total emissions, LEM and `max_total_emissions_kg`. A
  scenario with gas and an emissions cap can give a different design.
- `samba pareto` ranks points on cost and total emissions, not emissions per kWh, and
  no longer marks identical points as dominated.
- A thermal load CSV with one header name but two values in its rows used the second
  value as the load. It is now rejected. The exception is an hour index that counts up
  evenly before the load: some pandas versions take it for row labels, and the load is
  read correctly. With a comma at the end of every row and no second value, the load was
  empty. The first value is now used.
- `load_result(...).scenario` works for a run whose gas tariff has an infinite limit.
  `scenario.json` holds `null` for it, which was refused.
- Heat pumps and degree-day loads used a constant 20 °C with `weather.source: nsrdb`, and
  with a `Scenario` object passed without `scenario_dir`. They now use the scenario's
  weather. Heating, cooling and heat pump results change for these runs.
- EV discharge (V2G) no longer earns the sell rate by itself. The solver was paid for
  every kWh discharged, on top of any export, even with exports disabled, and could
  send energy from the charger straight back without using the battery. V2G is now
  worth the purchases it avoids and the energy it exports. Results change for
  scenarios with `v2g_enabled: true` and a sell rate above zero.
- `ev_v2g_revenue` counts only the exported part of the EV's discharge. It counted all
  of it. When several sources supply the site in an hour, the export is shared among
  them in proportion to their supply.

## [6.0.1] - 2026-12-29

### Fixed

- Fresh installs could not solve any scenario with the default HiGHS solver:
  `oemof-solph` 0.6.6 made `Model.solver_results` read-only, and the previous
  `<0.7` bound let it in. SAMBA now solves through `oemof-solph`'s own HiGHS
  support and requires 0.6.7.
- A solve that runs out of time before finding any solution now raises
  `SolverTimeLimitError`. It was reported as infeasible.
- An unbounded problem raises `InfeasibleError` with CBC and GLPK too, as it
  already did with HiGHS. They raised a generic `SolverError`.
- `validate_energy_balance` no longer reports a violation when surplus PV is
  dumped on the DC side of the inverter, which HiGHS 1.16 does where earlier
  versions dumped on the AC side.
- Components with `enabled: false` are no longer billed. Their capital, O&M,
  replacement and salvage were included in NPC, LCOE, `economics.json` and
  `sizing.csv` although they were never part of the solved system. The same
  applies to the grid under `constraints.force_grid_disconnect`.
- The monthly grid service charge is billed only when the site has an active grid
  connection.
- The Docker image builds again: the `Dockerfile` did not copy `LICENSE`, which the
  package metadata requires. CI now builds the image and checks `/health`.
- New scenarios in the UI and `examples/base_scenario.yaml` had a north-facing PV
  array (`azimuth_deg: 0`) at a northern-hemisphere site. Both now face south, and
  the UI field states the convention. Results for the example change.
  Importing a YAML file that leaves out `azimuth_deg` in the UI now also gives
  south, as the backend does.

## [6.0.0] - 2026-08-24

Contract release. The HTTP surface, its error envelope, and the published
OpenAPI + JSON Schema bundle become a versioned, drift-gated contract that
consumers can generate types from — and SAMBA ships as a cross-platform
desktop app for the first time.

### Breaking

Scoped to the **HTTP service** — but the service is part of what
`samba-core` publishes (`samba serve`, the committed `openapi.json`, and the
`api_version` that `/health` advertises for clients to branch on), so an
incompatible change to it is a major version under
[SemVer](https://semver.org/spec/v2.0.0.html) §8. A consumer pinning
`samba-core>=5.3,<6` must not receive these changes inside their declared-safe
range.

The Python API is unchanged: no module, signature, or `__all__` change in
`samba` or `samba_cli`, and `requires-python` is untouched. Library-only users
can upgrade without code changes.

- **`422` response bodies changed shape on every route.** FastAPI's default
  `{"detail": [{...}, ...]}` is normalised into the shared envelope
  `{"detail": "<message>", "errors": ["<line>", ...] | null}`. The `detail`
  property changed from an **array of objects to a string**; the per-error
  detail moved to `errors[]`. A client that iterated `detail` must read
  `errors` instead. The `HTTPValidationError` and `ValidationError` schemas are
  gone from `components/schemas`.
- **Every `operation_id` was renamed** from FastAPI's generated form to an
  explicit stable name — `list_jobs_api_v1_jobs_get` → `listJobs`,
  `submit_api_v1_jobs_post` → `submitJob`, `get_job_api_v1_jobs__run_id__get` →
  `getJob`, `delete_job_api_v1_jobs__run_id__delete` → `deleteJob`,
  `get_artifact_api_v1_jobs__run_id__artifacts__filename__get` → `getArtifact`,
  `validate_api_v1_validate_post` → `validateScenario`, `health_health_get` →
  `getHealth`. Generated clients will see every method renamed and must be
  regenerated.

Route paths, methods, and success-response shapes are unchanged.

**Why `API_VERSION` is `1.0.0` and not `2.0.0`.** The package major moves
because the surface shipped in 5.3.1 changed incompatibly. `API_VERSION` is a
*new* axis, introduced in this release and never previously published — 5.3.1
carried a hardcoded, unrelated `info.version` and declared no API version at
all. `1.0.0` is therefore its initial declaration, chosen so its major matches
the `/api/v1` routing namespace, and the `/api/vN` namespace does **not** move.
Incompatible HTTP changes from here on will bump `API_VERSION`, and a major
there will move the namespace with it.

### Added

- **Versioned service contract** (`samba_service/_contract.py`) — a single
  source of truth for three independent version axes: the `samba-core` package
  version, `API_VERSION` (SemVer of the HTTP surface, and the FastAPI
  `info.version`), and `CONTRACT_VERSION` (the published OpenAPI + schema
  bundle). The `/api/vN` namespace-versus-`info.version` rule is documented
  there rather than re-decided per change.
- **`/health` now advertises compatibility** — `api_version`,
  `contract_version`, and `capabilities` join the response. Clients should key
  compatibility off `api_version`, never off the display-only `version`.
- **Typed error envelope on every route.** `ErrorResponse` is documented for
  every error status the service can return, so `openapi.json` describes error
  bodies instead of leaving them untyped.
- **Committed, deterministic `openapi.json`** at the repo root, exported by
  `just openapi` with alphabetically sorted keys for byte-stable output, and
  gated against drift in CI.
- **`error.schema.json` and `job_submit.schema.json`** join the published
  `schemas/` set, completing the request/response envelope coverage.
- **Vendored contract for the UI** (`ui/contract/`) — the UI generates its
  TypeScript from a self-contained copy rather than reaching up to the repo
  root, proving the web layer can be built as an external consumer.
- **Cross-platform desktop app** — a self-contained SAMBA you download and run,
  no Python required. A [Tauri](https://tauri.app) shell bundles the backend
  (PyInstaller-frozen, in-process HiGHS solver) and manages its lifecycle,
  including cleanup if the app crashes. Released independently as `ui-vX.Y.Z`
  tags; the build matrix produces installers for Linux (`.deb` / `.rpm`),
  Windows (`.exe` / `.msi`), and macOS — both Apple Silicon and Intel (`.dmg`),
  each with the backend embedded. First release: `ui-v0.1.0`. See
  [docs/desktop-app.md](docs/desktop-app.md).

### Changed

- **Job results are typed.** `JobStatusResponse.kpis` is now
  `KpiSummary | None` and `.sizing` is `list[SizingRow] | None` (both were
  `dict[str, Any]`), so the published job schema is meaningful and the UI gets
  typed results. Stored rows that no longer validate — a legacy row written
  before a contract change — degrade to `null` with a warning rather than
  failing the whole listing.
- **`OpenAPI info.version` realigned from `2.0.0` to `1.0.0`.** The old value
  was a hardcoded literal inconsistent with the `/api/v1` routing namespace.
  `API_VERSION` now drives it and its major matches the namespace by rule. The
  published number therefore *decreases* at this release; it is a one-time
  correction, not a rollback of functionality.
- **UI uses a route-aware typed client**, replacing the hand-cast job response.
- **CI** gained a contract breaking-change check (oasdiff), a baseline-UI
  compatibility gate, an external-consumer build with a reach-through guard,
  `samba_service` in the mypy gate, and docs-only path filtering behind a
  single always-reporting `CI gate` aggregator.
- **Dependencies** swept across every ecosystem — Python, npm, Cargo, and
  GitHub Actions — clearing all 15 then-open Dependabot advisories that had a
  reachable fix.

### Fixed

- `ev_presence` return types stay concrete under numpy 2.5.
- Intel macOS desktop builds use the correct runner.

### Notes

- Desktop builds are **unsigned** (no code-signing certificates yet); macOS and
  Windows show a one-time first-launch warning.
- **No Linux AppImage** was shipped. Tauri's `linuxdeploy` bundling step fails
  with only `failed to run linuxdeploy` — the underlying error was **not
  diagnosed** (Tauri hides linuxdeploy's stderr); `APPIMAGE_EXTRACT_AND_RUN` and
  `libfuse2t64` did not help. `.deb` + `.rpm` cover the major distros. If it is
  ever needed, first capture linuxdeploy's real error, then consider
  `appimagetool` directly.
- One Dependabot advisory remains open: `glib < 0.20` in the desktop crate's
  `Cargo.lock`, pinned by the gtk-rs 0.18 stack under Tauri 2.11.x and not
  remediable in isolation. See
  [docs/deferred-extraction.md](docs/deferred-extraction.md).

## [5.3.1] - 2026-06-28

Maintenance release: first publication to PyPI, dependency updates, and CI
hardening. No functional or API changes.

### Added

- **Published to PyPI** — `pip install samba-core` (via OIDC Trusted Publishing).

### Changed

- **UI dependencies** updated to current majors: Vite 8 (rolldown bundler),
  `@vitejs/plugin-vue` 6, vue-tsc 3, TypeScript 6, vue-router 5, js-yaml 5,
  jsdom 29 — plus a non-major batch and lock-file maintenance that clears all
  npm audit findings.
- **CI** unified on the `just` recipes (`just check` / `just ui-check` / `just test`)
  so the pipeline matches local exactly, restoring the schema-export drift gate
  that the inlined workflow had omitted. GitHub Actions updated to current majors.

### Removed

- Unused `lucide-vue-next` dependency.
- `@types/js-yaml` — js-yaml 5 ships its own type declarations.

## 5.3.0 - 2026-06-14

Schema-first cutover: the backend Pydantic models become the single source of
truth for every shape that crosses to the UI, the UI's TypeScript types are
generated from them, and drift gates on both sides make divergence a build
failure. This eliminates the class of bug where the web UI's hand-written type
copies silently disagreed with the backend (empty KPI cards, zeroed economics,
and a scenario editor whose every fresh scenario was invalid). Backwards-compatible
for the Python API and scenario schema.

### Added

- **JSON Schema export pipeline** (`scripts/export_schemas.py` + `just schemas`):
  emits `schemas/*.schema.json` for the scenario, run-result artifacts, and
  service envelope from the Pydantic models. A drift test
  (`tests/unit/test_schema_export.py`) and `just check` fail if the committed
  schemas are stale.
- **Artifact contracts** (`samba/run_result/contracts.py`): Pydantic models
  (`KpiSummary`, `EconomicsReport`/`CashflowYear`, `SizingRow`, `DispatchContract`)
  formalizing the previously dict-only run-result outputs, validated against real
  solver output (`tests/integration/test_artifact_contracts.py`).
- **`solve_time_s`** on the job status API (`GET /api/v1/jobs/{run_id}`),
  populated from the run's wall-clock solve time.
- **UI type generation** (`ui: npm run gen:types`, `just ui-check`): TypeScript in
  `ui/src/api/generated/` is generated from `schemas/` via
  `json-schema-to-typescript`, with its own drift gate.

### Changed

- The scenario JSON Schema is now generated (`schemas/scenario.schema.json`,
  replacing the hand-committed `scenario-v2.0.json`).
- **Web UI rebuilt on the generated schema**: the results dashboard binds to the
  real KPI / economics / sizing contracts; the scenario editor is built on the
  generated `Scenario` type with a schema-valid default (a fresh scenario now
  validates with zero errors and is runnable). UI envelope types
  (`JobRecord`/`ValidationResponse`) are generated; no hand-written contract
  copies remain.

## 5.2.0 - 2026-06-14

Polishes the data-driven heat-pump COP as an explicit **opt-in**, keeping the
license-clean first-principles physics model as the shipped default (resolving the
post-v5 "NEEP COP dataset promotion" question by deciding _not_ to promote).
Backwards-compatible; no behaviour change to existing scenarios.

### Added

- `examples/grid_pv_heat_pump_dataset.yaml` — a runnable demo of the opt-in
  `cop_source: "dataset"` COP path, fitting the committed representative reference
  CSV with a degree-day thermal load so the heat pump actually dispatches. Locked
  by `tests/integration/test_cop_dataset_example.py`.

### Changed

- Documented all three heat-pump `cop_source` modes (physics default, dataset
  opt-in, NEEP local-only workflow) in `docs/thermal-components.md`, and clarified
  that `catalog` selects the physics model — not a vendor catalog.
- Strengthened `samba fetch-cop-data` messaging (CLI, module docstring, curated-CSV
  provenance header): fetched third-party performance data is **local-only** and
  must not be committed or redistributed without confirmed rights.
- Tightened the provenance-guard `_reference` marker to the vendored
  reference-tree path (`_reference/`) so legitimate filenames (e.g.
  `cop_ashp_reference.csv`) no longer trip it.

## 5.1.0 - 2026-06-14

Post-independence follow-ups: a data-driven heat-pump COP option, a CLI/service
thermal-resolution fix, and a documentation accuracy pass. Backwards-compatible.

### Added

- **Data-driven heat-pump COP** (`heat_pump.cop_source: "dataset"` +
  `cop_dataset_path`): fits COP(T) curves from a performance-dataset CSV
  (`outdoor_temp_c,cop_heating,cop_cooling`), as an alternative to the built-in
  physics model. `samba fetch-cop-data` sources and normalises such a dataset
  (NEEP cold-climate ASHP default mapping, EER→COP, per-temperature median,
  provenance header; output git-ignored pending a license check). A
  representative, license-clean `examples/content/cop_ashp_reference.csv` ships
  in-tree for tests/examples.
- `.markdownlint.json` + `.markdownlintignore` for consistent docs linting.

### Fixed

- **Degree-day thermal demand read as zero on the `samba run` CLI** (and the REST
  service and pareto sweeps): `scenario_dir` was not threaded to `samba.run`, so
  weather fell back to a stub. Weather and thermal/HP CSV paths now resolve
  relative to the scenario; regression test added.

### Changed

- Documentation accuracy pass: rewrote `known-limitations.md` to the shipped v5
  reality; repositioned `about.md` / `index.md` from a pre-build proposal to the
  shipped product; corrected the heat-pump schema and examples in
  `scenario-reference.md` / `thermal-components.md`.
- CHANGELOG reworked to a complete Keep a Changelog (Unreleased section, version
  comparison links, retroactive v1.0.0 / v2.0.0 tags).
- Added a publication-readiness audit + post-v5 roadmap (internal planning);
  MPL-2.0 headers on all scripts (106/106).

## 5.0.0 - 2026-06-13

**Independent.** SAMBA is now a fully independent MPL-2.0 codebase with its own
models, data, and constants ([Acknowledgements](docs/acknowledgements.md)). This is
primarily a provenance/licensing milestone rather than a feature release — there are
**no breaking public API changes** — but several physical models were re-sourced from
primary authorities, which shifts golden KPI baselines, so it is a major version bump.

### Added

- **Provenance guard** (`tests/unit/test_provenance_guard.py`): fails CI if
  upstream-provenance markers reappear in production code, scripts, or shipped
  config, or if the `_reference/` tree is re-tracked. Locks the decoupling in
  permanently.
- **`.env` support for NSRDB credentials:** committed `.env.example`; the CLI now
  auto-loads a local `.env` (dependency-free; never overrides existing shell variables)
  so `NREL_API_KEY` / `NREL_API_EMAIL` need not be exported manually.
- **Sample-data generator** (`scripts/generate_sample_data.py`): regenerates the bundled
  synthetic residential load profile deterministically.

### Changed

- **Solar position + plane-of-array re-sourced to [pvlib](https://pvlib-python.readthedocs.io)**
  (BSD-3): NREL SPA solar position + isotropic (Liu & Jordan) transposition replace the
  previous in-house implementation. Adds a `pvlib` runtime dependency. The NOCT
  cell-temperature, per-kWp power, and bifacial models are unchanged.
- **KiBaM battery re-derived** from the primary source — Manwell & McGowan (1993),
  _Solar Energy_ 50(5) — using the published notation, with an inline citation.
- **Heat-pump COP re-sourced** to a physics-based Carnot-fraction model (Carnot limit ×
  a practical second-law efficiency, per ASHRAE _Fundamentals_) with a Stull (2011)
  wet-bulb approximation, replacing the prior manufacturer-regression coefficient tables
  and psychrometric constants. Catalog model labels are now generic (e.g. `ASHP-3ton`).
  COP is modelled as size-independent; catalog fidelity drops relative to the prior
  catalog-regression baseline. The `COPArrays` / `build_cop_arrays` /
  `select_catalog_model` public interface is preserved (compiler and HP builder unchanged).
- **NSRDB weather fetch endpoint corrected and upgraded:** host is `developer.nlr.gov`
  (NLR Developer Network) and the request now targets the PSM4 GOES v4 aggregated
  endpoint (the older PSM3 endpoint is deprecated; coverage 2018+).
- **Input data re-homed:** clean NSRDB weather (`examples/content/weather_sf_2019.csv`,
  US-government public domain) and a synthetic load profile
  (`examples/content/load_residential_8760.csv`) replace the previous bundled data; the
  `generic_*` load sources now use an algorithmic shape generator instead of a data file.
- **Tariff, load, and EV internals re-expressed independently** as part of the
  decoupling: tariff rate-array builders, the load expander/generic shape, and the EV
  presence-schedule builder were restructured and all upstream-provenance markers removed.
- **All 22 golden references re-baselined** as pure-SAMBA regression baselines against the
  re-sourced models (`reference.json` KPI values updated; tolerances and structure kept).
- **Documentation repositioned:** README / `docs/about.md` / `docs/index.md` frame SAMBA
  as an independent project ([Acknowledgements](docs/acknowledgements.md)). Removed
  "successor" / "port" / "clean-room reimplementation" wording and the feature-by-feature
  comparison framing.

### Removed

- The git-tracked vendored reference tree (`_reference/`, ~300 MB / 105 files) is
  untracked and git-ignored (a local copy may be kept outside version control).
- `docs/developer/legacy-parity.md` (a feature-by-feature legacy mapping).
- Stale parity-diagnostic scripts that read the now-removed `_reference/` tree
  (`scripts/diag_kpi_delta.*`, `scripts/diag_model_deep.*`).

## 4.0.0 - 2026-06-13

**Real-World Readiness.** Closes real-world modelling and deployment gaps.
Backwards-compatible: existing v1–v3 scenarios
run unchanged; all new behaviour is opt-in. `schema_version: "4.0"` accepted.

### Added

- **Demand charges** (`tariff.demand_charge`): `$/kW-month` on the monthly peak
  grid import, modelled in the LP so the solver shaves peaks. KPIs
  `annual_demand_charge_usd`, `peak_demand_kw_by_month`.
- **NEM reconciliation** (`tariff.nem`): monthly `$0`-floored bills with export
  credit carryover and year-end settlement. KPI `annual_energy_net_usd`.
- **Epsilon-constraint Pareto** (`constraints.max_total_emissions_kg`,
  `samba pareto --method epsilon`): traces non-convex frontier regions the
  weighted-sum method misses.
- **Battery degradation** (`battery.degradation`): throughput + calendar capacity
  fade derives an effective lifetime driving replacement economics. KPIs
  `annual_throughput_cycles`, `battery_eol_year`.
- **Bifacial PV** (`pv.module_type: bifacial`, `pv.bifaciality`): rear-side
  ground-reflected gain.
- **NSRDB weather fetch** (`weather.source: nsrdb`, `samba fetch-weather`):
  NREL API fetch with on-disk caching; offline-repeatable.
- **Load templates** (`load.source: template`): built-in residential / commercial
  / industrial shapes scaled to an annual total.
- **Persistent job store** (`SAMBA_PERSIST_JOBS`): SQLite-backed REST job store so
  jobs survive a restart. **Docker image** + `docs/deployment.md`.
- **Golden scenarios** g20 (demand charge), g21 (NEM net-billing), g22 (bifacial),
  plus a runnable `examples/commercial_demand_nem.yaml`.

### Changed

- KPI contract → `2.1` (additive; new fields above).
- Version is now single-sourced from `samba/_version.py` (hatchling dynamic).

## 3.0.1 - 2026-06-13

Maintenance release: tooling, test coverage, documentation, and example fixes.
Resolves all outstanding items from the v2.0.0 pre-v3 audit. No breaking changes.

### Added

- `SolverConfig.strict_kibam` (default `False`): when `True`, KiBaM post-solve
  dispatch violations raise `ConstraintViolationError` instead of logging a warning.
- `RunResult.scenario`: lazy, cached, typed `Scenario` accessor over `scenario_raw`.
- Full-year (8760-h) MILP unit-commitment regression tests (`TestMILPFullYear`),
  closing audit C1 — the 8760-h DG MILP solves correctly under oemof-solph 0.6.4.
- Two-tier golden KPI contract: scalar `kpis` (tolerance-checked) vs list-valued
  `series_kpis`, enforced by `test_reference_json_valid`.

### Changed

- **Tooling cut over to [uv](https://docs.astral.sh/uv/):** PEP 735 `dev`
  dependency group, committed `uv.lock`, `justfile`, uv-based CI workflows;
  `requirements-dev.lock` removed.
- Reworked the README/about attribution; added a license/provenance audit
  (internal planning).
- Documented current-release caveats (KiBaM LP relaxation, DG fuel-curve intercept,
  weighted-sum Pareto, in-memory REST job store) in `docs/known-limitations.md`.
- Completed PyPI classifiers (audience, OS, development status).

### Fixed

- **Example scenarios now run out of the box.** All three `examples/*.yaml`
  referenced non-existent data files and used stale pre-v2/v3 schema fields; they
  now point at the bundled `examples/content/` data and the current schema.
- Replaced the last production `assert` guard with an explicit `ValueError`; ruff
  rule `S101` now bans `assert` in production code (audit C2).
- Added MPL-2.0 license headers to the `samba_service` modules that lacked them.

## 3.0.0 - 2026-03-04

**Thermal Domain + Building Analysis.** `schema_version: "3.0"` for thermal scenarios;
all v1/v2 scenarios remain valid.

### Added

- **Thermal domain:** heating bus and cooling bus with full oemof-solph topology.
- **Heat pump component** (air-source, `components.heat_pump`): catalog-based automatic
  sizing; temperature-dependent COP model with outdoor dry-bulb temperature for
  heating and indoor wet-bulb temperature for cooling.
  Modes: `heating_only`, `cooling_only`, `both`.
  Regression-tested in golden g19. (COP model re-sourced to a physics-based
  formulation in 5.0.0.)
- **Thermal storage** (hot-water buffer, `components.thermal_storage`): investment
  optimisation for tank capacity; configurable charge/discharge efficiency and standby
  loss rate.
- **Building thermal loads** (`load.thermal`): hourly CSV or degree-day model
  (UA × ΔT from weather file); configurable heating/cooling setpoints.
- **Natural gas supply** (`components.gas_supply`): boiler/furnace with flat, seasonal,
  and tiered gas rate structures; LHV-basis CO₂ accounting.
- **HP vs gas boiler merit-order dispatch:** LP selects hour-by-hour lowest-cost
  thermal source given electricity and gas prices.
- **Thermal LPSP** (`thermal_lpsp_heating`, `thermal_lpsp_cooling`): loss-of-load
  probability for thermal demand; `constraints.thermal_lpsp_max` constraint.
- **Seven v3 golden scenarios** (g13–g19) covering all new thermal features with locked
  KPI references and semantic invariant tests (`tests/goldens/test_v3_goldens.py`).
- `docs/thermal-components.md` — thermal domain guide (COP equations, degree-day
  model, gas unit conversions, HP vs gas economics).
- New thermal KPIs: `mean_cop_heating`, `mean_cop_cooling`, `annual_heat_produced_kwh`,
  `annual_cool_produced_kwh`, `annual_hp_elec_kwh`, `annual_heating_demand_kwh_th`,
  `annual_cooling_demand_kwh_th`, `thermal_storage_capex`, `annual_thermal_storage_cycles`,
  `annual_gas_consumption_kwh_th`, `annual_gas_cost_usd`, `annual_gas_co2_kg`,
  `gas_boiler_npc`, `gas_boiler_capex`.

### Changed

- `schema_version: "2.0"` accepted by validator (all v1/v2 scenarios remain valid).
  Added `"3.0"` to `_KNOWN_SCHEMA_VERSIONS` for new thermal scenarios.
- `scenario_dir` argument added to `samba.run()` for CSV thermal load path resolution;
  auto-detected from scenario file path when loading from disk.
- `docs/scenario-reference.md` updated with v3 schema additions.
- `README.md` updated with v3 feature table and thermal-components documentation link.

### Fixed

- Thermal CSV load paths now correctly resolved relative to the scenario YAML file
  location (no longer required to run from the scenario directory).
- Weather auto-loaded for heat-pump scenarios that do not include PV (previously
  weather was only resolved when PV/wind was enabled).

## 2.0.0 - 2026-03-03

**Extended Electrical.** `schema_version: "1.1"` (backwards-compatible with `"1.0"`).

### Added

- **Multi-objective optimisation** (`objective.type: cost_and_emissions`): `emissions_weight`
  ($/kg CO₂) added to NPC in the LP objective function; `co2_per_liter_kg` on DG component.
- **Diesel Generator economics** (Phase 14): `startup_cost`, `min_up_hours`, `min_down_hours`
  fields on `diesel_generator`; LP relaxation used for annual runs (MILP at 168-h horizon
  via `test_dg_milp.py`); `dg_operating_hours` KPI added.
- **EV smart charging** (Phase 15): `electric_vehicle` component with `capacity_kwh`,
  `max_charge_kw`, `arrival_hour`, `departure_hour`, `workdays_per_week`, `v2g_enabled`,
  `max_discharge_kw`; `annual_ev_charge_kwh`, `annual_ev_discharge_kwh`, `ev_v2g_revenue` KPIs.
- **KiBaM battery chemistry** (Phase 16): `battery.chemistry: kibam` enables kinetic battery
  model (c-rate, Q1/Q2 charge partitioning, `soc_min` depth-of-discharge enforcement).
- **Endogenous tiered tariff** (Phase 17): `tariff.buy.endogenous_tiering: true` on tiered
  buy rates enforces monthly consumption against tier limits inside the LP.
- **Six v2 golden scenarios** (g07–g12) covering all new features with locked KPI references
  and semantic invariant tests (`tests/goldens/test_v2_goldens.py`).
- `total_emissions_kg`, `monthly_grid_kwh`, `total_grid_cost_net` KPIs in solver output.

### Changed

- `schema_version: "1.1"` accepted by validator (backwards-compatible with `"1.0"`).
- Golden scenario glob updated to `g[0-9]*` to cover two-digit indices g10–g12.

### Notes

- MILP unit-commitment (`min_up_hours > 0`) is only tested at 168-h horizon due to
  oemof-solph/Pyomo NonConvexFlowBlock interaction at 8760-h scale (see `test_dg_milp.py`).
  _(Superseded 2026-06-13: the 8760-h MILP solves correctly under oemof-solph 0.6.4;
  full-year unit-commitment regression added as `TestMILPFullYear`. See audit item C1.)_
- KiBaM LP relaxation may produce up to ~10 timestep Q1 SOC violations; a post-validation
  warning is emitted; LPSP remains 0.

## 1.0.0 - 2026-03-03

**Electrical Core.** First release: end-to-end LP microgrid optimisation.

### Added

- End-to-end microgrid optimisation via LP (oemof-solph + HiGHS).
- Scenario validation: Pydantic v2 schema, all 8 tariff buy-rate structures, 3 sell-rate types.
- POA irradiance model (HDKR transposition) from NSRDB-format CSV weather files.
- Load profile expansion: hourly CSV, daily profile, monthly peak, generic annual/monthly total.
- Component builders: PV (HDKR + cell temp model), Battery (Li-ion), Wind Turbine (power curve),
  Diesel Generator (fuel curve), Inverter (DC/AC), Grid (buy + export).
- Investment optimisation (null capacity → design variable solved by LP).
- Economics post-processing: NPC, LCOE, CRF, O&M, replacement scheduling, salvage, grid escalation.
- Grid price escalation (`grid_escalation_rate`) with escalated present-worth factor.
- Monthly sell rate type (`sell.type: monthly`) with 12-value array.
- `annual_kwh` field on Load for `generic_annual_total` source.
- CLI: `samba run`, `samba validate`, `samba info` (Typer + Rich).
- Artifact outputs: `dispatch.parquet`, `dispatch.csv`, `kpis.json`, `sizing.csv`,
  `economics.json`, `metadata.json`, `tariff.parquet`, `scenario.yaml`.
- 6 golden benchmark scenarios (g01–g06).
- 293 unit, integration, and golden benchmark tests.
- Full documentation: Getting Started, Scenario Reference, CLI Reference, API Reference,
  Known Limitations, Developer Architecture, Developer Results Contract.

### Notes

- Single-objective NPC minimisation only (v1 scope); emissions reported but not optimised.
- NEM annual-reconciliation (bill flooring) deferred to v2.
- Electrical loads only; thermal and EV deferred to v2/v3.
- DG binary on/off constraints require MILP (v2); v1 uses LP relaxation.

[Unreleased]: https://github.com/sambaenergies/samba/compare/v6.1.0...HEAD
[6.1.0]: https://github.com/sambaenergies/samba/compare/v6.0.1...v6.1.0
[6.0.1]: https://github.com/sambaenergies/samba/compare/v6.0.0...v6.0.1
[6.0.0]: https://github.com/sambaenergies/samba/compare/v5.3.1...v6.0.0
[5.3.1]: https://github.com/sambaenergies/samba/releases/tag/v5.3.1
