"""Unit tests for samba.load_profiles — expand_load, generic load builders."""

from __future__ import annotations

import pathlib
import re

import numpy as np
import pytest

EXAMPLES_CONTENT = pathlib.Path(__file__).parent.parent.parent / "examples" / "content"
ELOAD_CSV = EXAMPLES_CONTENT / "load_residential_8760.csv"


# ---------------------------------------------------------------------------
# Helpers — tiny 24-row CSV for daily-tile tests
# ---------------------------------------------------------------------------


@pytest.fixture()
def daily_csv(tmp_path: pathlib.Path) -> pathlib.Path:
    """Create a 24-row CSV (one value per hour, normalised to 1.0 total)."""
    values = np.ones(24)
    p = tmp_path / "daily.csv"
    p.write_text("\n".join(str(v) for v in values))
    return p


@pytest.fixture()
def hourly_csv(tmp_path: pathlib.Path) -> pathlib.Path:
    """Create an 8760-row CSV (all ones)."""
    values = np.ones(8760)
    p = tmp_path / "hourly.csv"
    p.write_text("\n".join(str(v) for v in values))
    return p


# ---------------------------------------------------------------------------
# expand_load — hourly CSV
# ---------------------------------------------------------------------------


class TestExpandHourlyCsv:
    def test_shape(self) -> None:
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        load = Load(source="hourly_csv", csv_path=str(ELOAD_CSV))
        result = expand_load(load, base_dir=EXAMPLES_CONTENT)
        assert result.shape == (8760,)

    def test_non_negative(self) -> None:
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        load = Load(source="hourly_csv", csv_path=str(ELOAD_CSV))
        result = expand_load(load, base_dir=EXAMPLES_CONTENT)
        assert np.all(result >= 0.0)

    def test_scale_factor_doubles_values(self) -> None:
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        load1 = Load(source="hourly_csv", csv_path=str(ELOAD_CSV), scale_factor=1.0)
        load2 = Load(source="hourly_csv", csv_path=str(ELOAD_CSV), scale_factor=2.0)
        r1 = expand_load(load1, base_dir=EXAMPLES_CONTENT)
        r2 = expand_load(load2, base_dir=EXAMPLES_CONTENT)
        np.testing.assert_array_almost_equal(r2, r1 * 2.0)


# ---------------------------------------------------------------------------
# expand_load — daily CSV
# ---------------------------------------------------------------------------


class TestExpandDailyCsv:
    def test_shape_from_eload_daily(self) -> None:
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        load = Load(source="hourly_csv", csv_path=str(ELOAD_CSV))
        result = expand_load(load, base_dir=EXAMPLES_CONTENT)
        assert result.shape == (8760,)

    def test_shape_from_tmp_daily(self, daily_csv: pathlib.Path) -> None:
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        load = Load(source="daily_csv", csv_path=str(daily_csv))
        result = expand_load(load, base_dir=daily_csv.parent)
        assert result.shape == (8760,)

    def test_tiling_pattern_repeats(self, daily_csv: pathlib.Path) -> None:
        """Values from a uniform daily CSV should be identical across all days."""
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        load = Load(source="daily_csv", csv_path=str(daily_csv))
        result = expand_load(load, base_dir=daily_csv.parent)
        assert result[0] == pytest.approx(result[24])
        assert result[0] == pytest.approx(result[48])


# ---------------------------------------------------------------------------
# expand_load — wrong row count raises ValueError
# ---------------------------------------------------------------------------


class TestExpandRowCountValidation:
    def test_hourly_csv_wrong_rows_raises(self, tmp_path: pathlib.Path) -> None:
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        bad = tmp_path / "short.csv"
        bad.write_text("\n".join(["1.0"] * 100))
        load = Load(source="hourly_csv", csv_path=str(bad))
        with pytest.raises(ValueError):
            expand_load(load, base_dir=tmp_path)

    def test_daily_csv_wrong_rows_raises(self, tmp_path: pathlib.Path) -> None:
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        bad = tmp_path / "bad_daily.csv"
        bad.write_text("\n".join(["1.0"] * 12))  # 12 not 24
        load = Load(source="daily_csv", csv_path=str(bad))
        with pytest.raises(ValueError):
            expand_load(load, base_dir=tmp_path)


# ---------------------------------------------------------------------------
# Load CSVs must have a single column
# ---------------------------------------------------------------------------


class TestSingleColumn:
    @pytest.mark.parametrize(
        "text",
        [
            "\n".join(f"{h},0.6" for h in range(8760)),
            "\n".join(f"3,{h % 24}" for h in range(8760)),
            "timestamp,kw\n" + "\n".join(f"2025-01-01 {h % 24}:00,0.6" for h in range(8760)),
        ],
        ids=["hour index", "hour after a whole number", "timestamp with header"],
    )
    def test_two_column_load_is_rejected(self, tmp_path: pathlib.Path, text: str) -> None:
        """The first column, an hour index, used to be read as the load."""
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        (tmp_path / "load.csv").write_text(text)
        load = Load(source="hourly_csv", csv_path="load.csv")
        with pytest.raises(ValueError, match=r"load.csv_path: .*load.csv' has 2 columns") as exc:
            expand_load(load, base_dir=tmp_path)
        assert "Remove the others, such as hour numbers or timestamps" in str(exc.value)

    def test_twelve_by_24_matrix_is_rejected(self, tmp_path: pathlib.Path) -> None:
        """Its first column used to be read as 12 monthly averages."""
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        (tmp_path / "m.csv").write_text("\n".join([",".join(["1.0"] * 24)] * 12))
        with pytest.raises(ValueError, match="has 24 columns"):
            expand_load(Load(source="monthly_hourly_average", csv_path="m.csv"), base_dir=tmp_path)

    def test_trailing_comma_is_not_a_second_column(self, tmp_path: pathlib.Path) -> None:
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        (tmp_path / "d.csv").write_text("0.6,\n" * 24)
        arr = expand_load(Load(source="daily_csv", csv_path="d.csv"), base_dir=tmp_path)
        assert np.all(arr == 0.6)

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("load_kw\n" + "0.6\n" * 24, r"has 'load_kw' in data row 1 .* with no header row"),
            ('"0,6"\n' * 24, "has '0,6' in data row 1 .* with a decimal point"),
            ("1,5\n" * 24, r"2 columns .* If these are decimal commas \(1,5\), write"),
            ("load_kw\n" + "1,5\n" * 24, "cannot read"),
            ("", "cannot read"),
        ],
        ids=["header", "quoted decimal comma", "decimal comma", "header and two values", "empty"],
    )
    def test_bad_load_csv_message(self, tmp_path: pathlib.Path, text: str, message: str) -> None:
        from samba.load_profiles import expand_load
        from samba.scenario.models import Load

        (tmp_path / "d.csv").write_text(text)
        with pytest.raises(ValueError, match=r"^load.csv_path: ") as exc:
            expand_load(Load(source="daily_csv", csv_path="d.csv"), base_dir=tmp_path)
        assert "d.csv'" in str(exc.value)
        assert re.search(message, str(exc.value))
        assert "Remove" not in str(exc.value)

    @pytest.mark.parametrize(
        ("value", "message"),
        [("nan", "no value"), ("NA", "no value"), ('""', "no value"), ("inf", "'inf'")],
    )
    @pytest.mark.parametrize("thermal", [False, True], ids=["load", "thermal"])
    def test_value_that_is_not_a_finite_number_is_rejected(
        self, tmp_path: pathlib.Path, value: str, message: str, thermal: bool
    ) -> None:
        from samba.load_profiles import expand_load
        from samba.load_profiles.thermal import load_thermal_loads
        from samba.scenario.models import Load, ThermalLoad

        rows = ["1.5"] * 8760
        rows[4] = value
        rows.insert(2, "")  # blank lines are skipped, and not counted
        (tmp_path / "x.csv").write_text("\n".join(["heat", *rows] if thermal else rows))
        with pytest.raises(ValueError, match=rf"csv_path: .*x.csv' has {message} in data row 5 "):
            if thermal:
                source = ThermalLoad(source="csv", heating_csv_path="x.csv")
                load_thermal_loads(source, base_dir=tmp_path)
            else:
                expand_load(Load(source="hourly_csv", csv_path="x.csv"), base_dir=tmp_path)

    @pytest.mark.parametrize(
        ("rows", "message"),
        [
            ([], "has no values"),
            (["1.5"] * 24, "must have 8760 rows; got 24"),
            (["-1.5"] * 8760, "contains negative values"),
        ],
        ids=["header only", "short", "negative"],
    )
    @pytest.mark.parametrize("field", ["heating_csv_path", "cooling_csv_path"])
    def test_bad_thermal_csv_names_the_field(
        self, tmp_path: pathlib.Path, field: str, rows: list[str], message: str
    ) -> None:
        from samba.load_profiles.thermal import load_thermal_loads
        from samba.scenario.models import ThermalLoad

        (tmp_path / "t.csv").write_text("\n".join(["heat", *rows]))
        thermal = ThermalLoad.model_validate({"source": "csv", field: "t.csv"})
        with pytest.raises(ValueError, match=rf"^load\.thermal\.{field}: .*t.csv' {message}"):
            load_thermal_loads(thermal, base_dir=tmp_path)

    @pytest.mark.parametrize(
        ("header", "end"), [("heat", ""), ("heat", ","), ("heat,", ","), ("heat,", "")]
    )
    def test_one_column_thermal_load(self, tmp_path: pathlib.Path, header: str, end: str) -> None:
        from samba.load_profiles.thermal import load_thermal_loads
        from samba.scenario.models import ThermalLoad

        rows = [f"{h % 7}.5{end}" for h in range(8760)]
        (tmp_path / "t.csv").write_text("\n".join([header, *rows]))
        thermal = ThermalLoad(source="csv", heating_csv_path="t.csv")
        heating = load_thermal_loads(thermal, base_dir=tmp_path).heating
        np.testing.assert_array_equal(heating, np.arange(8760) % 7 + 0.5)

    @pytest.mark.parametrize("header", ["heat", "heat,hour"])
    def test_thermal_load_followed_by_the_hour_is_rejected(
        self, tmp_path: pathlib.Path, header: str
    ) -> None:
        """With one header name, pandas takes the first column as the index."""
        from samba.load_profiles.thermal import load_thermal_loads
        from samba.scenario.models import ThermalLoad

        (tmp_path / "t.csv").write_text("\n".join([header, *(f"1.5,{h}" for h in range(8760))]))
        thermal = ThermalLoad(source="csv", heating_csv_path="t.csv")
        with pytest.raises(ValueError, match="has 2 columns.*Remove the others"):
            load_thermal_loads(thermal, base_dir=tmp_path)

    @pytest.mark.parametrize("field", ["heating_csv_path", "cooling_csv_path"])
    def test_two_column_thermal_load_is_rejected(self, tmp_path: pathlib.Path, field: str) -> None:
        from samba.load_profiles.thermal import load_thermal_loads
        from samba.scenario.models import ThermalLoad

        (tmp_path / "t.csv").write_text("hour,kw_th\n" + "\n".join(f"{h},5" for h in range(8760)))
        with pytest.raises(ValueError, match=f"load.thermal.{field}: .*has 2 columns"):
            load_thermal_loads(ThermalLoad(source="csv", **{field: "t.csv"}), base_dir=tmp_path)


# ---------------------------------------------------------------------------
# expand_load — monthly_total source
# ---------------------------------------------------------------------------


class TestExpandMonthlyTotal:
    def test_shape(self) -> None:
        from samba.load_profiles import DAYS_IN_MONTH, expand_load
        from samba.scenario.models import Load

        monthly_kwh = [days * 24 * 1.0 for days in DAYS_IN_MONTH]  # 1 kW flat
        load = Load(source="monthly_total", monthly_peak=monthly_kwh)
        result = expand_load(load)
        assert result.shape == (8760,)

    def test_values_positive(self) -> None:
        from samba.load_profiles import DAYS_IN_MONTH, expand_load
        from samba.scenario.models import Load

        monthly_kwh = [days * 24 * 2.0 for days in DAYS_IN_MONTH]
        load = Load(source="monthly_total", monthly_peak=monthly_kwh)
        result = expand_load(load)
        assert np.all(result > 0)


# ---------------------------------------------------------------------------
# Generic load builders
# ---------------------------------------------------------------------------


class TestBuildGenericLoad:
    def test_from_monthly_shape(self) -> None:
        from samba.load_profiles import DAYS_IN_MONTH, build_generic_load_from_monthly

        monthly_kwh = [days * 24 * 1.0 for days in DAYS_IN_MONTH]
        result = build_generic_load_from_monthly(peak_month="July", monthly_totals_kwh=monthly_kwh)
        assert result.shape == (8760,)

    def test_from_monthly_non_negative(self) -> None:
        from samba.load_profiles import DAYS_IN_MONTH, build_generic_load_from_monthly

        monthly_kwh = [days * 24 * 1.0 for days in DAYS_IN_MONTH]
        result = build_generic_load_from_monthly(peak_month="July", monthly_totals_kwh=monthly_kwh)
        assert np.all(result >= 0)

    def test_from_annual_total_shape(self) -> None:
        from samba.load_profiles import build_generic_load_from_annual_total

        result = build_generic_load_from_annual_total(
            peak_month="January", annual_total_kwh=10000.0
        )
        assert result.shape == (8760,)

    def test_from_annual_total_sum(self) -> None:
        from samba.load_profiles import build_generic_load_from_annual_total

        annual = 10000.0
        result = build_generic_load_from_annual_total(peak_month="January", annual_total_kwh=annual)
        assert result.sum() == pytest.approx(annual, rel=1e-4)

    def test_normalized_shape(self) -> None:
        from samba.load_profiles import build_generic_load_normalized

        result = build_generic_load_normalized(peak_month="July")
        assert result.shape == (8760,)

    def test_normalized_non_negative(self) -> None:
        from samba.load_profiles import build_generic_load_normalized

        result = build_generic_load_normalized(peak_month="January")
        assert np.all(result >= 0)
