"""Unit tests for samba.scenario - schema, loader, and round-trip."""

from __future__ import annotations

import re
import textwrap
from pathlib import Path
from types import ModuleType
from typing import Any, get_args

import pytest
import yaml
from pydantic import BaseModel, ValidationError

from samba.scenario import ScenarioValidationError, dump_scenario, load_scenario
from samba.scenario.models import (
    PV,
    Battery,
    BuyRate,
    Components,
    Constraints,
    Inverter,
    Load,
    Location,
    Scenario,
    SellRate,
    ServiceCharge,
    TierLevel,
    TouPeriod,
    WindTurbine,
    _components,
    _scenario,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

EXAMPLES_DIR: Path = Path(__file__).parent.parent.parent / "examples"

#: The default scenario as the 6.0.0 UI exports it
UI_6_0_0_EXPORT = Path(__file__).parents[1] / "fixtures" / "ui_export_6_0_0.yaml"


def _minimal_scenario_dict() -> dict[str, Any]:
    """Return the smallest valid scenario dict."""
    return {
        "schema_version": "1.0",
        "project": {
            "name": "Test",
            "discount_rate_nominal": 0.06,
        },
        "location": {
            "latitude": 0.0,
            "longitude": 0.0,
            "timezone": "UTC",
        },
        "weather": {
            "source": "csv",
            "csv_path": "weather.csv",
        },
        "load": {
            "source": "hourly_csv",
            "csv_path": "load.csv",
        },
        "components": {
            "inverter": {
                "capex_per_kw": 200.0,
            },
            "pv": {
                "capex_per_kw": 900.0,
            },
        },
        "tariff": {
            "buy": {
                "type": "flat",
                "rate_per_kwh": 0.10,
            },
        },
    }


def _make_scenario(**overrides: Any) -> Scenario:
    d = _minimal_scenario_dict()
    d.update(overrides)
    return Scenario.model_validate(d)


# ---------------------------------------------------------------------------
# Happy-path tests
# ---------------------------------------------------------------------------


class TestHappyPath:
    def test_load_base_scenario_yaml(self) -> None:
        """examples/base_scenario.yaml loads without error."""
        path: Path = EXAMPLES_DIR / "base_scenario.yaml"
        scenario: Scenario = load_scenario(path)
        assert isinstance(scenario, Scenario)

    def test_base_scenario_pv_faces_south(self) -> None:
        """The base example is in the northern hemisphere, so its array faces south."""
        scenario: Scenario = load_scenario(EXAMPLES_DIR / "base_scenario.yaml")
        assert scenario.location.latitude > 0
        assert scenario.components.pv is not None
        assert scenario.components.pv.azimuth_deg == 180.0

    def test_round_trip(self, tmp_path: Path) -> None:
        """dump_scenario then load_scenario produces an identical model."""
        original: Scenario = load_scenario(EXAMPLES_DIR / "base_scenario.yaml")
        dest: Path = tmp_path / "roundtrip.yaml"
        dump_scenario(original, dest)
        reloaded: Scenario = load_scenario(dest)
        assert original == reloaded

    def test_minimal_scenario_parses(self) -> None:
        """A scenario with only the strictly required fields is valid."""
        s: Scenario = Scenario.model_validate(_minimal_scenario_dict())
        assert isinstance(s, Scenario)
        assert s.objective.type == "cost"
        assert s.constraints.max_lpsp == 0.0

    def test_pv_capacity_null_is_design_variable(self) -> None:
        """PV capacity_kw=null results in None (Investment mode)."""
        d = _minimal_scenario_dict()
        d["components"]["pv"]["capacity_kw"] = None
        s: Scenario = Scenario.model_validate(d)
        assert s.components.pv is not None
        assert s.components.pv.capacity_kw is None

    def test_pv_capacity_fixed(self) -> None:
        """PV capacity_kw=50.0 stores the value correctly."""
        d = _minimal_scenario_dict()
        d["components"]["pv"]["capacity_kw"] = 50.0
        s: Scenario = Scenario.model_validate(d)
        assert s.components.pv is not None
        assert s.components.pv.capacity_kw == pytest.approx(50.0)

    def test_schema_version_default(self) -> None:
        """schema_version defaults to '1.1' when the key is omitted at model level."""
        d = {k: v for k, v in _minimal_scenario_dict().items() if k != "schema_version"}
        s: Scenario = Scenario.model_validate(d)
        assert s.schema_version == "1.1"

    def test_objective_default_cost(self) -> None:
        """objective.type defaults to 'cost'."""
        s: Scenario = Scenario.model_validate(_minimal_scenario_dict())
        assert s.objective.type == "cost"

    def test_constraints_defaults(self) -> None:
        """All Constraints fields have sensible defaults."""
        c = Constraints()
        assert c.min_renewable_fraction == 0.0
        assert c.max_annual_diesel_l is None
        assert c.max_battery_cycles_yr is None
        assert c.max_lpsp == 0.0
        assert c.force_grid_disconnect is False

    def test_all_tariff_types_representable(self) -> None:
        """All 8 BuyRate types can be constructed without error."""
        # flat
        BuyRate(type="flat", rate_per_kwh=0.10)
        # tiered
        BuyRate(type="tiered", tiers=[TierLevel(rate_per_kwh=0.10)])
        # tou
        BuyRate(
            type="tou",
            tou_schedule=[TouPeriod(name="all_day", hours=list(range(24)), rate_per_kwh=0.20)],
        )
        # ul_tou
        BuyRate(
            type="ul_tou",
            tou_schedule=[TouPeriod(name="off", hours=list(range(24)), rate_per_kwh=0.05)],
        )
        # seasonal
        from samba.scenario.models import SeasonalRate

        BuyRate(
            type="seasonal",
            seasonal_schedule=[
                SeasonalRate(name="all_year", months=list(range(1, 13)), rate_per_kwh=0.15)
            ],
        )
        # seasonal_tiered
        from samba.scenario.models import SeasonalTiers

        BuyRate(
            type="seasonal_tiered",
            seasonal_tiers=[
                SeasonalTiers(
                    name="all_year",
                    months=list(range(1, 13)),
                    tiers=[TierLevel(limit_kwh=500.0, rate_per_kwh=0.09)],
                )
            ],
        )
        # monthly
        BuyRate(type="monthly", monthly_rates=[0.10] * 12)
        # monthly_tiered
        BuyRate(
            type="monthly_tiered",
            monthly_tiers=[[TierLevel(limit_kwh=300.0, rate_per_kwh=0.10)]] * 12,
        )

    def test_battery_with_all_fields(self) -> None:
        """A fully-specified Battery model validates correctly."""
        b = Battery(
            capacity_kwh=200.0,
            power_kw=100.0,
            chemistry="li_ion",
            capex_per_kwh=350.0,
            opex_per_kwh_yr=5.0,
            lifetime_years=10,
            soc_min=0.15,
            soc_max=0.95,
            soc_initial=0.50,
            charge_efficiency=0.97,
            discharge_efficiency=0.96,
            c_rate_charge=0.5,
            c_rate_discharge=0.5,
        )
        assert b.chemistry == "li_ion"

    def test_grid_with_export(self) -> None:
        """Grid + sell rate validates without error."""
        d = _minimal_scenario_dict()
        d["components"]["grid"] = {
            "capacity_kw": 50.0,
            "export_allowed": True,
            "export_capacity_kw": 10.0,
        }
        d["tariff"]["sell"] = {"type": "flat", "rate_per_kwh": 0.05}
        s: Scenario = Scenario.model_validate(d)
        assert s.components.grid is not None
        assert s.components.grid.export_allowed is True
        assert s.tariff.sell is not None


# ---------------------------------------------------------------------------
# Validation-error tests
# ---------------------------------------------------------------------------


class TestValidationErrors:
    def test_missing_inverter_raises(self) -> None:
        """Missing components.inverter raises ValidationError."""
        from pydantic import ValidationError

        d = _minimal_scenario_dict()
        del d["components"]["inverter"]
        with pytest.raises(ValidationError, match="inverter"):
            Scenario.model_validate(d)

    @pytest.mark.parametrize("rate", [4.0, 0.5, -1.0, -2.0])
    def test_implausible_grid_escalation_rate(self, rate: float) -> None:
        from pydantic import ValidationError

        d = _minimal_scenario_dict()
        d["project"]["grid_escalation_rate"] = rate
        with pytest.raises(ValidationError, match="write 4% as 0.04"):
            Scenario.model_validate(d)

    @pytest.mark.parametrize("rate", [-0.05, 0.0, 0.04, 0.49])
    def test_plausible_grid_escalation_rate(self, rate: float) -> None:
        d = _minimal_scenario_dict()
        d["project"]["grid_escalation_rate"] = rate
        assert Scenario.model_validate(d).project.grid_escalation_rate == rate

    def test_discount_rate_out_of_range(self) -> None:
        """discount_rate_nominal > 1 raises a validation error."""
        from pydantic import ValidationError

        d = _minimal_scenario_dict()
        d["project"]["discount_rate_nominal"] = 1.5
        with pytest.raises(ValidationError, match="discount_rate_nominal"):
            Scenario.model_validate(d)

    def test_battery_soc_ordering(self) -> None:
        """soc_min >= soc_max raises a validation error."""
        with pytest.raises(Exception, match="soc"):
            Battery(capex_per_kwh=300.0, soc_min=0.9, soc_max=0.5)

    def test_weather_csv_source_without_path(self) -> None:
        """weather.source='csv' with csv_path=null raises."""
        from pydantic import ValidationError

        d = _minimal_scenario_dict()
        d["weather"] = {"source": "csv", "csv_path": None}
        with pytest.raises(ValidationError, match="csv_path"):
            Scenario.model_validate(d)

    def test_weather_nsrdb_source_accepted(self) -> None:
        """weather.source='nsrdb' is accepted (v4 API fetch); no csv_path required."""
        d = _minimal_scenario_dict()
        d["weather"] = {"source": "nsrdb"}
        scenario = Scenario.model_validate(d)
        assert scenario.weather.source == "nsrdb"

    def test_grid_export_without_sell_rate(self) -> None:
        """grid.export_allowed=True with no tariff.sell raises at Scenario level."""
        from pydantic import ValidationError

        d = _minimal_scenario_dict()
        d["components"]["grid"] = {"capacity_kw": 50.0, "export_allowed": True}
        # No tariff.sell key
        with pytest.raises(ValidationError, match="sell"):
            Scenario.model_validate(d)

    @pytest.mark.parametrize(
        ("source", "missing"),
        [
            ("hourly_csv", "csv_path"),
            ("daily_csv", "csv_path"),
            ("monthly_hourly_average", "csv_path"),
            ("annual_hourly_average", "csv_path"),
            ("annual_daily_average", "csv_path"),
            ("monthly_total", "monthly_peak"),
            ("generic_monthly", "monthly_peak"),
            ("generic_annual_total", "annual_kwh"),
            ("template", "template_name"),
        ],
    )
    def test_load_source_requires_its_field(self, source: str, missing: str) -> None:
        with pytest.raises(ValueError, match=f"{missing} is required when load.source='{source}'"):
            Load.model_validate({"source": source})

    def test_template_load_requires_annual_kwh(self) -> None:
        with pytest.raises(ValueError, match="annual_kwh is required when load.source='template'"):
            Load(source="template", template_name="residential")

    @pytest.mark.parametrize(
        ("load", "message"),
        [
            (
                {"source": "generic_annual", "annual_kwh": 5000.0},
                "annual_kwh is not used when load.source='generic_annual'. "
                "Remove it, or use source 'generic_annual_total' or 'template'",
            ),
            (
                {"source": "generic", "monthly_peak": [1.0] * 12},
                "monthly_peak is not used when load.source='generic'. "
                "Remove it, or use source 'monthly_total' or 'generic_monthly'",
            ),
            (
                {"source": "generic", "daily_profile": [1.0] * 24},
                "daily_profile is not used when load.source='generic'. "
                "Remove it, or put the 24 values in a CSV file and use source 'daily_csv'",
            ),
            (
                {"source": "hourly_csv", "csv_path": "l.csv", "peak_month": "July"},
                "peak_month is not used when load.source='hourly_csv'. Remove it, or use source "
                "'generic_monthly' or 'generic_annual' or 'generic_annual_total' or 'generic'",
            ),
            (
                {"source": "hourly_csv", "csv_path": "l.csv", "template_name": "residential"},
                "template_name is not used when load.source='hourly_csv'. "
                "Remove it, or use source 'template'",
            ),
        ],
    )
    def test_load_field_the_source_ignores_is_rejected(
        self, load: dict[str, Any], message: str
    ) -> None:
        with pytest.raises(ValueError) as exc:
            Load.model_validate(load)
        assert message in str(exc.value)

    def test_every_unused_load_field_is_reported(self) -> None:
        with pytest.raises(ValueError, match="template_name is not used.*; annual_kwh is not used"):
            Load(source="generic", template_name="residential", annual_kwh=1.0)

    def test_unused_csv_path_is_accepted_with_a_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        Load(source="hourly_csv", csv_path="l.csv")
        assert caplog.messages == []
        Load(source="generic", csv_path="l.csv")
        assert caplog.messages == [
            "load.csv_path is not used when load.source='generic'; ignoring 'l.csv'."
        ]

    @pytest.mark.parametrize(
        ("source", "needs"),
        [
            ("hourly_csv", {}),
            ("daily_csv", {}),
            ("monthly_total", {"monthly_peak": [300.0] * 12}),
            ("monthly_hourly_average", {}),
            ("annual_hourly_average", {}),
            ("annual_daily_average", {}),
            ("generic_monthly", {"monthly_peak": [300.0] * 12}),
            ("generic_annual", {}),
            ("generic_annual_total", {"annual_kwh": 4000.0}),
            ("generic", {}),
            ("template", {"template_name": "residential", "annual_kwh": 4000.0}),
        ],
    )
    def test_ui_6_0_0_export_loads_with_every_source(
        self, tmp_path: Path, source: str, needs: dict[str, Any]
    ) -> None:
        """The 6.0.0 UI keeps the default csv_path whatever the source is."""
        data = yaml.safe_load(UI_6_0_0_EXPORT.read_text(encoding="utf-8"))
        data["load"].update(source=source, **needs)
        del data["components"]["thermal_storage"]["opex_per_year"]  # since renamed
        path = tmp_path / "scenario.yaml"
        path.write_text(yaml.dump(data), encoding="utf-8")
        load = load_scenario(path).load
        assert (load.source, load.csv_path) == (source, "content/load_residential_8760.csv")

    @pytest.mark.parametrize("month", ["January", "July", " july ", "JANUARY"])
    def test_peak_month_ignores_case(self, month: str) -> None:
        load = Load(source="generic", peak_month=month)
        assert load.peak_month == month.strip().capitalize()

    @pytest.mark.parametrize("month", ["August", "Jul", "7", ""])
    def test_unknown_peak_month_is_rejected(self, month: str) -> None:
        """Every value but July used to mean a winter peak."""
        with pytest.raises(ValueError, match="'January' for a winter peak or 'July' for a summer"):
            Load(source="generic", peak_month=month)

    def test_load_fields_written_out_with_their_defaults_are_accepted(self) -> None:
        """The UI and dump_scenario write every field, used or not."""
        load = Load(source="hourly_csv", csv_path="l.csv")
        assert Load.model_validate(load.model_dump()) == load

    @pytest.mark.parametrize("count", [0, -1])
    def test_turbine_count_below_one_is_rejected(self, count: int) -> None:
        wind = {"turbine_model": "generic_1kw", "capex_per_unit": 1.0, "count": count}
        with pytest.raises(ValueError, match=f"at least 1, got {count}. .* set enabled: false"):
            WindTurbine.model_validate(wind)
        assert WindTurbine.model_validate(wind | {"enabled": False}).count == count

    def test_unknown_turbine_model_lists_the_known_ones(self) -> None:
        from pydantic import ValidationError

        d = _minimal_scenario_dict()
        d["components"]["wind_turbine"] = {
            "turbine_model": "Enercon_E33_330kW",
            "capex_per_unit": 450000.0,
        }
        with pytest.raises(
            ValidationError,
            match="turbine_model: Unknown turbine model 'Enercon_E33_330kW'. "
            "Available models: generic_100kw, generic_10kw, generic_1kw, v80_2000",
        ):
            Scenario.model_validate(d)

        # A turbine that is off is never looked up
        d["components"]["wind_turbine"]["enabled"] = False
        Scenario.model_validate(d)

    def test_commented_wind_example_is_valid(self) -> None:
        """Uncommenting the wind turbine in the annotated example gives a valid scenario."""
        text = (EXAMPLES_DIR / "base_scenario.yaml").read_text(encoding="utf-8")
        block = re.search(r"^  # wind_turbine:\n(  #   .*\n)+", text, re.M)
        assert block is not None
        uncommented = re.sub(r"^  # ", "  ", block.group(), flags=re.M)
        scenario = Scenario.model_validate(yaml.safe_load(text.replace(block.group(), uncommented)))
        assert scenario.components.wind_turbine is not None

    def test_extra_field_on_pv_raises(self) -> None:
        """An unknown field on components.pv raises due to extra='forbid'."""
        from pydantic import ValidationError

        d = _minimal_scenario_dict()
        d["components"]["pv"]["unknown_field"] = 42
        with pytest.raises(ValidationError, match="unknown_field|extra"):
            Scenario.model_validate(d)

    def test_load_daily_profile_wrong_length(self) -> None:
        """load.daily_profile with 23 elements raises ValidationError."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="24"):
            Load(source="generic", daily_profile=[1.0] * 23)

    def test_load_monthly_peak_wrong_length(self) -> None:
        """load.monthly_peak with 11 elements raises ValidationError."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="12"):
            Load(source="generic", monthly_peak=[1.0] * 11)

    def test_load_csv_source_without_csv_path(self) -> None:
        """hourly_csv source without csv_path raises."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="csv_path"):
            Load(source="hourly_csv")

    def test_no_generation_source_raises(self) -> None:
        """Components with no generation source at all raises."""
        from pydantic import ValidationError

        with pytest.raises(
            ValidationError, match="generation source|pv|wind_turbine|diesel_generator|grid"
        ):
            Components(inverter=Inverter(capex_per_kw=200.0))

    def test_pv_derating_factor_zero(self) -> None:
        """pv.derating_factor=0 raises (must be in (0, 1])."""
        with pytest.raises(Exception, match="derating_factor"):
            PV(capex_per_kw=900.0, derating_factor=0.0)

    def test_pv_negative_capacity(self) -> None:
        """pv.capacity_kw=-10 raises."""
        with pytest.raises(Exception, match="capacity_kw"):
            PV(capex_per_kw=900.0, capacity_kw=-10.0)

    def test_battery_efficiency_zero(self) -> None:
        """battery.charge_efficiency=0 raises (must be in (0, 1])."""
        with pytest.raises(Exception, match="charge_efficiency"):
            Battery(capex_per_kwh=300.0, charge_efficiency=0.0)

    def test_location_bad_timezone(self) -> None:
        """An unknown timezone string raises ValueError."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="timezone|Unknown"):
            Location(latitude=0.0, longitude=0.0, timezone="Not/A/Timezone")

    def test_service_charge_flat_missing_monthly_flat(self) -> None:
        """ServiceCharge type='flat' without monthly_flat raises."""
        with pytest.raises(Exception, match="monthly_flat"):
            ServiceCharge(type="flat")

    def test_buy_rate_tiered_missing_tiers(self) -> None:
        """BuyRate type='tiered' without tiers raises."""
        with pytest.raises(Exception, match="tiers"):
            BuyRate(type="tiered")

    def test_sell_rate_tou_missing_schedule(self) -> None:
        """SellRate type='tou' without tou_schedule raises."""
        with pytest.raises(Exception, match="tou_schedule"):
            SellRate(type="tou")

    def test_project_budget_zero_raises(self) -> None:
        """project.budget=0 raises (must be > 0 when specified)."""
        from pydantic import ValidationError

        d = _minimal_scenario_dict()
        d["project"]["budget"] = 0.0
        with pytest.raises(ValidationError, match="budget"):
            Scenario.model_validate(d)

    def test_constraints_min_renewable_out_of_range(self) -> None:
        """constraints.min_renewable_fraction=1.5 raises."""
        with pytest.raises(Exception, match="min_renewable_fraction"):
            Constraints(min_renewable_fraction=1.5)

    def test_objective_type_locked_to_cost(self) -> None:
        """objective.type must be 'cost' in v1; anything else raises."""
        from pydantic import ValidationError

        d = _minimal_scenario_dict()
        d["objective"] = {"type": "lcoe"}
        with pytest.raises(ValidationError):
            Scenario.model_validate(d)


# ---------------------------------------------------------------------------
# Loader tests
# ---------------------------------------------------------------------------


class TestLoader:
    def test_file_not_found(self) -> None:
        """load_scenario on a nonexistent path raises FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            load_scenario("nonexistent_scenario_xyz.yaml")

    def test_malformed_yaml_raises_value_error(self, tmp_path: Path) -> None:
        """A YAML syntax error raises ValueError, not a silent failure."""
        bad: Path = tmp_path / "bad.yaml"
        bad.write_text("key: [\n  unclosed bracket\n", encoding="utf-8")
        with pytest.raises(ValueError, match="[Ii]nvalid YAML"):
            load_scenario(bad)

    def test_scenario_validation_error_format_errors(self) -> None:
        """ScenarioValidationError.format_errors() returns one line per error."""
        from pydantic import ValidationError

        # Force a multi-field error via a direct ValidationError capture
        d = _minimal_scenario_dict()
        d["project"]["discount_rate_nominal"] = -0.5  # invalid
        d["project"]["inflation_rate"] = 2.0  # invalid

        try:
            Scenario.model_validate(d)
            pytest.fail("Expected ValidationError was not raised")
        except ValidationError as exc:
            err = ScenarioValidationError(exc)
            text: str = err.format_errors()
            lines: list[str] = [ln for ln in text.splitlines() if ln.strip()]
            # At least one line should contain useful field location info
            assert any("discount_rate_nominal" in ln or "inflation_rate" in ln for ln in lines)
            assert all(":" in ln for ln in lines), "Each line should be 'field: message'"

    def test_load_scenario_from_temp_file(self, tmp_path: Path) -> None:
        """A scenario dict written to YAML can be loaded back correctly."""
        d = _minimal_scenario_dict()
        path: Path = tmp_path / "test_scenario.yaml"
        path.write_text(yaml.dump(d, default_flow_style=False), encoding="utf-8")
        s: Scenario = load_scenario(path)
        assert s.project.name == "Test"

    def test_dump_creates_file(self, tmp_path: Path) -> None:
        """dump_scenario creates the output file."""
        s: Scenario = Scenario.model_validate(_minimal_scenario_dict())
        out: Path = tmp_path / "out.yaml"
        dump_scenario(s, out)
        assert out.exists()

    def test_dump_file_is_valid_yaml(self, tmp_path: Path) -> None:
        """The file produced by dump_scenario is valid YAML."""
        s: Scenario = Scenario.model_validate(_minimal_scenario_dict())
        out: Path = tmp_path / "out.yaml"
        dump_scenario(s, out)
        data = yaml.safe_load(out.read_text())
        assert isinstance(data, dict)
        assert data["project"]["name"] == "Test"

    def test_round_trip_equality(self, tmp_path: Path) -> None:
        """dump -> load produces a model equal to the original."""
        s: Scenario = Scenario.model_validate(_minimal_scenario_dict())
        out: Path = tmp_path / "rt.yaml"
        dump_scenario(s, out)
        s2: Scenario = load_scenario(out)
        assert s == s2

    def test_scenario_validation_error_is_value_error(self, tmp_path: Path) -> None:
        """ScenarioValidationError is a subclass of ValueError."""
        invalid: Path = tmp_path / "invalid.yaml"
        invalid.write_text(
            textwrap.dedent("""\
                project:
                  name: Bad
                  discount_rate_nominal: 99.9
            """),
            encoding="utf-8",
        )
        with pytest.raises(ValueError):
            load_scenario(invalid)


# ---------------------------------------------------------------------------
# Impossible values
# ---------------------------------------------------------------------------

_MONEY = re.compile(
    r"^(capex|opex|lifetime_years$|fuel_price|replacement_cost|startup_cost|co2_|emission_factor|slope_|intercept_)"
)
_COSTS_AND_LIFETIMES = [
    (model, name)
    for part in Components.model_fields.values()
    for model in [next(t for t in (*get_args(part.annotation), part.annotation) if t)]
    for name in model.model_fields
    if _MONEY.match(name)
]


def test_every_component_has_checked_costs() -> None:
    assert len({model for model, _ in _COSTS_AND_LIFETIMES}) == len(Components.model_fields)


@pytest.mark.parametrize(("model", "name"), _COSTS_AND_LIFETIMES)
def test_impossible_costs_and_lifetimes_are_rejected(model: type[BaseModel], name: str) -> None:
    bad = [0, -1] if name == "lifetime_years" else [-0.01, float("nan"), float("inf")]
    for value in bad:
        with pytest.raises(ValidationError) as error:
            model.model_validate({name: value})
        assert (name,) in [e["loc"] for e in error.value.errors()], value


@pytest.mark.parametrize(
    "load",
    [
        {"source": "generic", "scale_factor": 0.0},
        {"source": "generic_annual_total", "annual_kwh": 0.0},
        {"source": "monthly_total", "monthly_peak": [-1.0] + [1.0] * 11},
        {"source": "monthly_total", "monthly_peak": [0.0] * 12},
    ],
    ids=["scale_factor", "annual_kwh", "one month", "every month"],
)
def test_impossible_load_is_rejected(load: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="greater than|above 0"):
        Load.model_validate(load)


def test_a_month_without_load_is_allowed() -> None:
    Load.model_validate({"source": "monthly_total", "monthly_peak": [0.0] + [1.0] * 11})


@pytest.mark.parametrize("module", [_components, _scenario], ids=["components", "scenario"])
def test_every_model_rejects_nan_and_infinity(module: ModuleType) -> None:
    models = [
        value
        for value in vars(module).values()
        if isinstance(value, type) and issubclass(value, BaseModel) and value is not BaseModel
    ]
    assert models
    assert not [m.__name__ for m in models if m.model_config.get("allow_inf_nan") is not False]


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
@pytest.mark.parametrize(
    ("section", "field"),
    [("project", "budget"), ("project", "grid_escalation_rate"), ("objective", "emissions_weight")],
)
def test_money_settings_must_be_finite(section: str, field: str, value: float) -> None:
    data = _minimal_scenario_dict()
    data.setdefault(section, {})[field] = value
    with pytest.raises(ValidationError, match="finite number"):
        Scenario.model_validate(data)


def test_error_names_the_field_in_the_file(tmp_path: Path) -> None:
    data = _minimal_scenario_dict()
    data["components"]["pv"]["capex_per_kw"] = -500.0
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ScenarioValidationError, match=r"(?s)pv.*capex_per_kw.*greater than"):
        load_scenario(path)
