# API Reference

This page documents the public Python API. All symbols listed here are part of the
**stable public interface** (current release v6.1.0). Internal functions and classes
(those not listed here) may change without notice.

---

## `samba.run()`

```python
samba.run(
    scenario_or_path: Scenario | Path | str,
    *,
    load_kw: np.ndarray,
    output_dir: Path | str | None = None,
    config: SolverConfig | None = None,
    pv_per_kwp: np.ndarray | None = None,
    tariff_arrays: TariffArrays | None = None,
    wind_power_kw: np.ndarray | None = None,
    weather: WeatherData | None = None,
    scenario_dir: Path | str | None = None,
) -> RunResult
```

Run the full SAMBA pipeline and return a `RunResult`.

**Executes:**

1. Load / validate the scenario (if a path is supplied)
2. Resolve tariff arrays from the scenario (unless pre-supplied)
3. Compile the `oemof.solph.EnergySystem`
4. Solve the LP with the configured solver
5. Extract dispatch and optimal capacities
6. Compute KPIs, economics, sizing
7. Write all result artifacts to `output_dir` (if supplied)
8. Return a `RunResult` with all data in memory

**Parameters:**

| Parameter | Type | Description |
|---|---|---|
| `scenario_or_path` | `Scenario \| Path \| str` | A validated `Scenario` or a path to a YAML file. |
| `load_kw` | `np.ndarray` shape `(8760,)` | Hourly electrical demand [kW]. **Required.** |
| `output_dir` | `Path \| str \| None` | Write artifact directory here. `None` = in-memory only. |
| `config` | `SolverConfig \| None` | Solver options. Defaults to `SolverConfig()`. |
| `pv_per_kwp` | `np.ndarray \| None` shape `(8760,)` | Normalised PV output [0–1 per kWp]. Required if scenario has PV. |
| `tariff_arrays` | `TariffArrays \| None` | Pre-resolved tariff arrays. Derived from `scenario.tariff` when `None`. The bill always takes tiered buying prices and a `tiered_kwh` service charge from `scenario.tariff`, because they depend on the energy bought. |
| `wind_power_kw` | `np.ndarray \| None` shape `(8760,)` | Per-turbine hourly wind power [kW]. Required if scenario has a wind turbine. |
| `weather` | `WeatherData \| None` | Outdoor temperatures for a heat pump without a fixed COP or a degree-day thermal load. Read from `scenario.weather` when `None` and one of them needs it. |
| `scenario_dir` | `Path \| str \| None` | Directory that relative paths in the scenario start from. Defaults to the directory of the YAML file, or to the working directory for a `Scenario` object. |

`weather` is a `samba.weather.WeatherData`, for example from
`samba.weather.read_nsrdb_csv(path)`. It does not replace `pv_per_kwp` or `wind_power_kw`.

**Returns:** `RunResult`

**Raises:**

| Exception | Condition |
|---|---|
| `FileNotFoundError` | `scenario_or_path` does not exist, or a data file that the run reads does not |
| `ScenarioValidationError` | YAML fails schema validation |
| `ValueError` | The weather file, or another data file that the run reads, is malformed |
| `samba.weather.fetch.WeatherFetchError` | `weather.source` is `nsrdb` and the download fails, for example without an API key |
| `SolverNotFoundError` | Configured solver is not installed |
| `InfeasibleError` | Problem is infeasible or unbounded |
| `SolverTimeLimitError` | Solver hit the time limit with no design to return (see [Time limit](#time-limit)) |

---

## `samba.scenario.load_scenario()`

```python
from samba.scenario import load_scenario

scenario = load_scenario(path: Path | str) -> Scenario
```

Load and validate a YAML scenario file.

- Resolves the YAML to a `Scenario` Pydantic model.
- Applies all field defaults.
- Validates cross-field constraints (e.g., TOU periods cover full 24h, battery SOC ordering).
- Raises `ScenarioValidationError` (a subclass of `ValueError`) on any error.

---

## `samba.scenario.parse_scenario()`

```python
from samba.scenario import parse_scenario

scenario = parse_scenario(data: dict) -> Scenario
```

Validate a scenario that is already a dictionary, with the same checks and errors as
`load_scenario()`. The REST API uses it for requests. It requires `schema_version`, which
is optional when you build a `Scenario` directly.

---

## `samba.scenario.ScenarioValidationError`

```python
from samba.scenario import ScenarioValidationError
```

Raised when a scenario fails validation. Inherits from `ValueError`.

Attributes:

- `messages: list[str]` — one error string per failing field, including the JSON path
  (e.g., `"components.pv.derating_factor: value must be in [0, 1]"`)

---

## `samba.solver.runner.SolverConfig`

```python
from samba.solver.runner import SolverConfig

config = SolverConfig(
    solver_name: str = "appsi_highs",
    time_limit_s: int = 1200,
    mip_gap: float = 0.02,
    milp_time_limit_s: int | None = None,
    milp_mip_gap: float | None = None,
    output_verbose: bool = False,
)
```

Solver configuration. Pass to `samba.run(config=...)`.

| Field | Default | Description |
|---|---|---|
| `solver_name` | `"appsi_highs"` | Solver name passed to oemof. Use `"cbc"` for CBC. |
| `time_limit_s` | `1200` | Maximum solver time in seconds, for LP and MILP models alike. `0` means no limit. |
| `mip_gap` | `0.02` | Relative optimality gap at which a MILP solve stops. No effect on an LP. |
| `milp_time_limit_s` | `None` | Time limit for MILP models only. `None` means use `time_limit_s`. |
| `milp_mip_gap` | `None` | Gap for MILP models only. `None` means use `mip_gap`. |
| `output_verbose` | `False` | Stream solver log to terminal. |

A model is a MILP when it has integer or binary variables, which today means a
diesel generator with `intercept_l_per_kw_hr` (no-load fuel, above zero by
default), `min_load_fraction`, `startup_cost`, `min_up_hours` or `min_down_hours`
above zero. Every other scenario is an LP. The time limit that applies is:

| You set | LP | MILP |
|---|---|---|
| nothing | 1200 s | 1200 s |
| `time_limit_s` (or `--time-limit`) | `time_limit_s` | `time_limit_s` |
| `milp_time_limit_s` | 1200 s | `milp_time_limit_s` |
| both | `time_limit_s` | `milp_time_limit_s` |

### Time limit

The limit is passed to the solver, which stops at the next point where it can. On a
busy machine or in a long last step that can take several times the limit: in one test
a limit of 40 s took 174 s.

When a MILP runs out of time, HiGHS returns the best design found so far.
`RunResult.metadata` (`metadata.json`) then has `status: "time_limit"`, a `warning`
text and the remaining `optimality_gap`: 0.03 means
that the optimised cost could still fall by up to 3%. That cost is a yearly one and
includes any carbon price, so NPC can change by more or less.

`SolverTimeLimitError` is raised when the gap is above 20% or unknown. It is also raised
when no design was found, for an LP, and with CBC or GLPK.

### Solve time

An LP takes seconds. A scenario with a diesel generator typically takes 1 to 10
minutes at the default 2% gap on one core. With `max_total_emissions_kg`, or with
wind, PV, a battery and a generator together, it can use the whole 20-minute limit and
stop at a gap of 2 to 4%. A Pareto sweep solves one model per point, so allow hours for
`--method epsilon` with a generator.

Where power sells for more than it costs in some hours, the model can be solved twice. The
time limit applies to each solve, and `optimality_gap` is that of the second.

---

## `RunResult`

```python
from samba.run_result.reader import RunResult
```

Returned by `samba.run()`. All result data available in memory.

| Attribute | Type | Description |
|---|---|---|
| `kpis` | `dict[str, float]` | Key performance indicators. See KPI keys below. |
| `sizing` | `pd.DataFrame` | Component sizing table. Columns: `component`, `capacity`, `unit`. |
| `dispatch` | `pd.DataFrame` | 8760-row hourly dispatch. One column per flow. |
| `economics` | `dict[str, Any]` | Full economic breakdown. See [results contract](developer/results-contract.md). |
| `run_dir` | `Path` | Path to the written artifact directory (`Path(".")` when no `output_dir`). |

### KPI Keys

| Key | Unit | Description |
|---|---|---|
| `npc` | `$` | Net Present Cost |
| `lcoe` | `$/kWh` | Levelised Cost of Energy, per kWh of all electricity served. See [definitions](developer/results-contract.md#energy-totals-lpsp-lcoe-and-lem). |
| `renewable_fraction` | `[0–1]` | Share of the electricity used on site that is not from grid or diesel. Sold and dumped energy does not count. See [definitions](developer/results-contract.md#renewable-fraction) |
| `renewable_fraction_with_sales` | `[0–1]` | The same share of all electricity delivered, sales included |
| `lpsp` | `[0–1]` | Loss of Power Supply Probability: unmet / demanded electricity |
| `total_pv_generation` | `kWh` | Annual PV generation |
| `dg_fuel_consumption_liters` | `L` | Annual diesel fuel consumption |
| `grid_annual_bought_kwh` | `kWh` | Annual energy purchased from grid |
| `grid_annual_sold_kwh` | `kWh` | Annual energy exported to grid |

---

## `samba.input_resolver.resolve_arrays()`

```python
from samba.input_resolver import resolve_arrays

load_kw, pv_per_kwp, wind_power_kw = resolve_arrays(
    scenario: Scenario,
    base_dir: Path,
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray | None]
```

Resolve all pre-processing arrays from a validated `Scenario`.

- `load_kw` — 8760-element load profile [kW] from the load source specified in the scenario.
- `pv_per_kwp` — 8760-element normalised PV output [0–1 per kWp], or `None` if no PV.
- `wind_power_kw` — 8760-element per-turbine wind power [kW], or `None` if no wind turbine.

`base_dir` is the directory against which relative CSV paths in the scenario are resolved
(typically `scenario_yaml_path.parent`).

---

## Exception Hierarchy

```
RuntimeError
└── SolverError                          # samba.solver.runner
    ├── SolverNotFoundError              # Solver binary/package not installed
    ├── InfeasibleError                  # Problem is infeasible or unbounded
    └── SolverTimeLimitError             # Solver hit time limit

ValueError
└── ScenarioValidationError              # samba.scenario
```

---

## Version

```python
import samba

print(samba.__version__)  # "1.0.0"
```
