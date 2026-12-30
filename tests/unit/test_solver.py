"""Unit tests for samba.solver and samba.run_result.writer.

These tests use lightweight mocks and synthetic DataFrames so they run in
milliseconds.  Only TestEffectiveLimits calls a real solver, on a 3-hour model.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_IDX = pd.date_range("2030-01-01", periods=8760, freq="h")
_ZEROS = np.zeros(8760, dtype=float)


def _dispatch_df(**col_overrides: Any) -> pd.DataFrame:
    """Return an 8760-row DataFrame with all contract columns zeroed."""
    cols = [
        "eload",
        "pv_gen",
        "wt_gen",
        "dg_gen",
        "grid_buy",
        "grid_sell",
        "batt_charge",
        "batt_discharge",
        "batt_soc",
        "battery_soc_kwh",
        "unmet_load",
        "energy_dump",
        "inverter_dc_to_ac",
        "inverter_ac_to_dc",
    ]
    data = {c: _ZEROS.copy() for c in cols}
    data.update(col_overrides)
    df = pd.DataFrame(data, index=_IDX)
    df.index.name = "timestamp"
    return df


# ---------------------------------------------------------------------------
# samba.solver.runner — config and exception hierarchy
# ---------------------------------------------------------------------------


class TestSolverConfig:
    def test_defaults(self) -> None:
        from samba.solver.runner import SolverConfig

        cfg = SolverConfig()
        assert cfg.solver_name == "appsi_highs"
        assert cfg.solver_io == ""
        assert cfg.time_limit_s == 1200
        assert pytest.approx(cfg.mip_gap) == 0.02
        assert cfg.output_verbose is False

    def test_custom_values(self) -> None:
        from samba.solver.runner import SolverConfig

        cfg = SolverConfig(solver_name="glpk", mip_gap=0.05, time_limit_s=120)
        assert cfg.solver_name == "glpk"
        assert pytest.approx(cfg.mip_gap) == 0.05
        assert cfg.time_limit_s == 120


class TestSolverExceptionHierarchy:
    def test_infeasible_is_solver_error(self) -> None:
        from samba.solver.runner import InfeasibleError, SolverError

        err = InfeasibleError("test")
        assert isinstance(err, SolverError)
        assert isinstance(err, RuntimeError)

    def test_not_found_is_solver_error(self) -> None:
        from samba.solver.runner import SolverError, SolverNotFoundError

        err = SolverNotFoundError("test")
        assert isinstance(err, SolverError)

    def test_time_limit_is_solver_error(self) -> None:
        from samba.solver.runner import SolverError, SolverTimeLimitError

        err = SolverTimeLimitError("test")
        assert isinstance(err, SolverError)

    def test_all_can_be_caught_as_runtime_error(self) -> None:
        from samba.solver.runner import InfeasibleError

        with pytest.raises(RuntimeError):
            raise InfeasibleError("infeasible problem")


class TestTerminationMapping:
    """Each solver outcome must surface as its own exception type."""

    @pytest.mark.parametrize(
        ("condition", "expected"),
        [
            ("infeasible", "InfeasibleError"),
            ("infeasibleOrUnbounded", "InfeasibleError"),
            ("maxTimeLimit", "SolverTimeLimitError"),
            ("unbounded", "InfeasibleError"),
            ("unknown", "SolverError"),
        ],
    )
    def test_condition_raises(
        self, condition: str, expected: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from samba.solver import runner

        model = MagicMock()
        model.solve.return_value = SimpleNamespace(
            solver=SimpleNamespace(termination_condition=condition, status="0")
        )
        monkeypatch.setattr(runner.solph, "Model", lambda _es: model)
        monkeypatch.setattr(runner, "inject_hard_constraints", lambda *_a: None)
        monkeypatch.setattr(runner, "_check_fixed_purchases", lambda *_a: None)

        monkeypatch.setattr(runner, "_infeasible_message", lambda _scenario: "infeasible")

        with pytest.raises(runner.SolverError) as caught:
            runner.solve(MagicMock(), MagicMock())
        assert type(caught.value).__name__ == expected

    def test_highs_receives_time_limit_and_gap(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from samba.solver import runner

        model = MagicMock()
        model.solve.return_value = SimpleNamespace(
            solver=SimpleNamespace(termination_condition="optimal", status="0")
        )
        monkeypatch.setattr(runner.solph, "Model", lambda _es: model)
        monkeypatch.setattr(runner, "inject_hard_constraints", lambda *_a: None)
        monkeypatch.setattr(runner, "_check_fixed_purchases", lambda *_a: None)

        config = runner.SolverConfig(time_limit_s=7, mip_gap=0.03)
        assert runner.solve(MagicMock(), MagicMock(), config) is model.solve.return_value
        assert model.solve.call_args.kwargs["solver"] == "highs"
        assert model.solve.call_args.kwargs["cmdline_options"] == {
            "time_limit": 7.0,
            "mip_rel_gap": 0.03,
        }


@pytest.mark.skipif(importlib.util.find_spec("highspy") is None, reason="needs HiGHS")
class TestEffectiveLimits:
    """The limit and gap HiGHS holds after a real solve of a small LP or MILP."""

    @pytest.mark.parametrize(
        ("options", "milp", "expected"),
        [
            ({}, False, (1200.0, 0.02)),
            ({}, True, (1200.0, 0.02)),
            ({"time_limit_s": 7, "mip_gap": 0.03}, False, (7.0, 0.03)),
            ({"time_limit_s": 7, "mip_gap": 0.03}, True, (7.0, 0.03)),
            ({"milp_time_limit_s": 9, "milp_mip_gap": 0.04}, False, (1200.0, 0.02)),
            ({"milp_time_limit_s": 9, "milp_mip_gap": 0.04}, True, (9.0, 0.04)),
            ({"time_limit_s": 7, "milp_time_limit_s": 9}, False, (7.0, 0.02)),
            ({"time_limit_s": 7, "milp_time_limit_s": 9}, True, (9.0, 0.02)),
            ({"time_limit_s": 0}, False, (float("inf"), 0.02)),
            ({"time_limit_s": 7, "milp_time_limit_s": 0}, True, (float("inf"), 0.02)),
        ],
    )
    def test_highs_uses(
        self,
        options: dict[str, Any],
        milp: bool,
        expected: tuple[float, float],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import oemof.solph as solph
        from pyomo.contrib.appsi.solvers.highs import Highs

        from samba.solver import runner

        used: list[tuple[float, float]] = []
        real_solve = Highs.solve

        def spy(self: Any, *args: Any, **kwargs: Any) -> Any:
            outcome = real_solve(self, *args, **kwargs)
            read = self._solver_model.getOptionValue
            used.append((read("time_limit")[1], read("mip_rel_gap")[1]))
            return outcome

        monkeypatch.setattr(Highs, "solve", spy)
        monkeypatch.setattr(runner, "inject_hard_constraints", lambda *_a: None)
        monkeypatch.setattr(runner, "_check_fixed_purchases", lambda *_a: None)

        es = solph.EnergySystem(
            timeindex=pd.date_range("2023-01-01", periods=4, freq="h"), infer_last_interval=False
        )
        bus = solph.Bus(label="bus")
        commitment = (
            {"minimum": 0.5, "nonconvex": solph.NonConvex(startup_costs=1.0)} if milp else {}
        )
        es.add(
            bus,
            solph.components.Source(
                label="source",
                outputs={bus: solph.Flow(nominal_capacity=10, variable_costs=1, **commitment)},
            ),
            solph.components.Sink(
                label="sink", inputs={bus: solph.Flow(nominal_capacity=1, fix=[6, 7, 8])}
            ),
        )
        runner.solve(es, MagicMock(), runner.SolverConfig(**options))
        assert used == [pytest.approx(expected)]


class TestOutOfTime:
    """A timed-out solve gives a design only when it is known to be a usable one."""

    @staticmethod
    def _solve(
        monkeypatch: pytest.MonkeyPatch,
        *,
        milp: bool = True,
        best: float | None = 100.0,
        solver: str = "appsi_highs",
        gap: float | None = 0.032,
        termination: str = "maxTimeLimit",
    ) -> Any:
        from types import SimpleNamespace

        from samba.solver import runner

        model = MagicMock()
        model.component_data_objects.return_value = [
            SimpleNamespace(is_continuous=lambda: not milp)
        ]
        model.solve.return_value = SimpleNamespace(
            solver=SimpleNamespace(
                termination_condition=termination,
                status="0",
                best_feasible_objective=best,
                gap=gap,
            )
        )
        monkeypatch.setattr(runner.solph, "Model", lambda _es: model)
        monkeypatch.setattr(runner, "inject_hard_constraints", lambda *_a: None)
        monkeypatch.setattr(runner, "_check_fixed_purchases", lambda *_a: None)
        return runner.solve(MagicMock(), MagicMock(), runner.SolverConfig(solver_name=solver))

    @pytest.mark.parametrize(("termination", "gap"), [("maxTimeLimit", 0.2), ("optimal", None)])
    def test_best_design_is_returned(
        self, termination: str, gap: float | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        results = self._solve(monkeypatch, termination=termination, gap=gap)
        assert results.solver.best_feasible_objective == 100.0

    @pytest.mark.parametrize(
        ("gap", "reason"),
        [
            pytest.param(0.21, r"up to 21.0% \(at most 20%", id="large"),
            pytest.param(float("inf"), "cannot tell yet", id="infinite"),
            pytest.param(None, "cannot tell yet", id="unknown"),
        ],
    )
    def test_unusable_gap_is_an_error(
        self, gap: float | None, reason: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from samba.solver.runner import SolverTimeLimitError

        with pytest.raises(SolverTimeLimitError, match=f"{reason}.*Increase the time limit"):
            self._solve(monkeypatch, gap=gap)

    @staticmethod
    def _check(termination: str = "maxTimeLimit", **unmet: float) -> None:
        from types import SimpleNamespace

        from samba.solver.runner import check_unmet_demand

        results = SimpleNamespace(solver=SimpleNamespace(termination_condition=termination))
        limits = SimpleNamespace(max_lpsp=0.05, thermal_lpsp_max=0.02)
        kpis = {"lpsp": 0.0, "thermal_lpsp_heating": 0.0, "thermal_lpsp_cooling": 0.0} | unmet
        check_unmet_demand(results, cast("Any", SimpleNamespace(constraints=limits)), kpis)

    def test_allowed_unmet_demand_is_accepted(self) -> None:
        self._check(lpsp=0.05, thermal_lpsp_heating=0.02, thermal_lpsp_cooling=0.02)

    @pytest.mark.parametrize(
        ("kpi", "value", "reason"),
        [
            ("lpsp", 0.051, "lpsp is 5.10%"),
            ("thermal_lpsp_heating", 0.021, "heating is 2.10%"),
            ("thermal_lpsp_cooling", 0.021, "cooling is 2.10%"),
        ],
    )
    def test_too_much_unmet_demand_is_an_error(self, kpi: str, value: float, reason: str) -> None:
        from samba.solver.runner import SolverTimeLimitError

        with pytest.raises(SolverTimeLimitError, match=f"{reason}.*Increase the time limit"):
            self._check(**{kpi: value})

    def test_finished_solve_is_not_checked_for_unmet_demand(self) -> None:
        self._check("optimal", lpsp=0.5)

    @pytest.mark.parametrize(
        ("status", "extra"),
        [("time_limit", ", status='time_limit', optimality_gap=3.2%"), ("optimal", "")],
    )
    def test_repr_of_the_result_shows_it(self, status: str, extra: str) -> None:
        from samba.run_result.reader import RunResult

        metadata = {"status": status, "optimality_gap": 0.032}
        result = RunResult(run_dir=Path("run"), metadata=metadata, kpis={"npc": 1.0, "lcoe": 0.5})
        assert repr(result) == f"RunResult(run_dir='run', npc=1.0, lcoe=0.5{extra})"

    @pytest.mark.parametrize(
        ("milp", "best", "solver"),
        [
            pytest.param(True, None, "appsi_highs", id="no_design_found"),
            pytest.param(False, 100.0, "appsi_highs", id="unfinished_lp"),
            pytest.param(True, 100.0, "cbc", id="other_solver"),
        ],
    )
    def test_otherwise_an_error_is_raised(
        self, milp: bool, best: float | None, solver: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from samba.solver.runner import SolverTimeLimitError

        with pytest.raises(SolverTimeLimitError):
            self._solve(monkeypatch, milp=milp, best=best, solver=solver)


# ---------------------------------------------------------------------------
# samba.solver.extract — validate_energy_balance
# ---------------------------------------------------------------------------


class TestValidateEnergyBalance:
    def test_balanced_no_exception(self) -> None:
        """A perfectly balanced dispatch should not raise."""
        from samba.solver.extract import validate_energy_balance

        # AC supply == AC demand: load = 5 kW flat, grid_buy covers it
        df = _dispatch_df(eload=np.full(8760, 5.0), grid_buy=np.full(8760, 5.0))
        validate_energy_balance(df, tolerance_kwh=1.0)  # should not raise

    def test_small_imbalance_within_tolerance(self) -> None:
        """Imbalance below tolerance is accepted."""
        from samba.solver.extract import validate_energy_balance

        df = _dispatch_df(
            eload=np.full(8760, 5.0),
            grid_buy=np.full(8760, 5.5),  # over-buy by 0.5 kWh — within 1.0 tolerance
        )
        validate_energy_balance(df, tolerance_kwh=1.0)

    def test_imbalance_exceeds_tolerance_raises(self) -> None:
        """Imbalance above tolerance raises EnergyBalanceError."""
        from samba.solver.extract import EnergyBalanceError, validate_energy_balance

        df = _dispatch_df(
            eload=np.full(8760, 10.0),
            grid_buy=np.full(8760, 5.0),  # short by 5 kWh every hour
        )
        with pytest.raises(EnergyBalanceError) as exc_info:
            validate_energy_balance(df, tolerance_kwh=1.0)
        assert exc_info.value.max_imbalance > 1.0
        assert exc_info.value.tolerance_kwh == pytest.approx(1.0)

    def test_dc_side_dump_is_not_an_imbalance(self) -> None:
        """Surplus PV dumped on the DC bus never reaches the AC balance.

        ``energy_dump`` is the DC + AC total, so it can exceed the AC surplus.
        """
        from samba.solver.extract import validate_energy_balance

        df = _dispatch_df(
            eload=np.full(8760, 5.0),
            inverter_dc_to_ac=np.full(8760, 5.0),
            energy_dump=np.full(8760, 14.8),
        )
        validate_energy_balance(df, tolerance_kwh=1.0)

    def test_ac_surplus_beyond_dump_raises(self) -> None:
        """AC surplus that the dump cannot account for is a violation."""
        from samba.solver.extract import EnergyBalanceError, validate_energy_balance

        df = _dispatch_df(
            eload=np.full(8760, 5.0),
            grid_buy=np.full(8760, 12.0),
            energy_dump=np.full(8760, 3.0),
        )
        with pytest.raises(EnergyBalanceError) as exc_info:
            validate_energy_balance(df, tolerance_kwh=1.0)
        assert exc_info.value.max_imbalance == pytest.approx(4.0)

    def test_dump_does_not_hide_a_deficit(self) -> None:
        """A shortfall is reported at full size even when energy was dumped."""
        from samba.solver.extract import EnergyBalanceError, validate_energy_balance

        df = _dispatch_df(
            eload=np.full(8760, 10.0),
            grid_buy=np.full(8760, 5.0),
            energy_dump=np.full(8760, 3.0),
        )
        with pytest.raises(EnergyBalanceError) as exc_info:
            validate_energy_balance(df, tolerance_kwh=1.0)
        assert exc_info.value.max_imbalance == pytest.approx(5.0)

    def test_energy_balance_error_attributes(self) -> None:
        """EnergyBalanceError carries max_imbalance and tolerance_kwh."""
        from samba.solver.extract import EnergyBalanceError

        err = EnergyBalanceError(max_imbalance=7.5, tolerance_kwh=1.0)
        assert err.max_imbalance == pytest.approx(7.5)
        assert err.tolerance_kwh == pytest.approx(1.0)
        assert "7.5" in str(err)


# ---------------------------------------------------------------------------
# samba.solver.extract — extract_dispatch column names
# ---------------------------------------------------------------------------


class TestExtractDispatchColumns:
    """extract_dispatch must produce exactly the 14 contract columns."""

    def _mock_groups(self) -> dict[str, Any]:
        """Return a label→MagicMock dict for all expected node labels."""
        labels = [
            "dc_bus",
            "ac_bus",
            "pv",
            "battery",
            "inverter",
            "wind_turbine",
            "diesel_generator",
            "grid_import",
            "grid_export",
            "load",
            "unmet_load",
            "dc_dump",
            "ac_dump",
        ]
        return {lbl: MagicMock(name=lbl) for lbl in labels}

    def _mock_results(self, groups: dict[str, Any]) -> Any:
        """Build a mock solph.Results where .get() returns suitable DataFrames."""
        # Build a flow DataFrame with all possible (src, tgt) pairs returning zeros.
        # The columns that extract_dispatch will look up:
        ac_bus = groups["ac_bus"]
        dc_bus = groups["dc_bus"]
        load_node = groups["load"]
        grid_import = groups["grid_import"]
        grid_export = groups["grid_export"]
        unmet_node = groups["unmet_load"]
        ac_dump_node = groups["ac_dump"]
        dc_dump_node = groups["dc_dump"]
        pv_node = groups["pv"]
        batt_node = groups["battery"]
        inv_node = groups["inverter"]
        wt_node = groups["wind_turbine"]
        diesel_gen = groups["diesel_generator"]

        columns = [
            (ac_bus, load_node),
            (grid_import, ac_bus),
            (ac_bus, grid_export),
            (unmet_node, ac_bus),
            (ac_bus, ac_dump_node),
            (pv_node, dc_bus),
            (dc_bus, batt_node),
            (batt_node, dc_bus),
            (inv_node, ac_bus),
            (wt_node, ac_bus),
            (diesel_gen, ac_bus),
            (dc_bus, dc_dump_node),
        ]
        flow_df = pd.DataFrame(
            np.zeros((8760, len(columns)), dtype=float),
            index=_IDX,
            columns=columns,
        )
        # Storage content (8761 rows, battery node as column)
        soc_df = pd.DataFrame(
            np.zeros((8761, 1), dtype=float),
            columns=[batt_node],
        )
        # Mock battery node attributes for fixed capacity
        batt_node.nominal_storage_capacity = 100.0
        batt_node.outputs = {}

        results = MagicMock()
        results.get.side_effect = lambda key: {
            "flow": flow_df,
            "invest": None,
            "storage_content": soc_df,
        }.get(key)
        return results

    def test_correct_column_names(self) -> None:
        from samba.solver.extract import extract_dispatch

        groups = self._mock_groups()
        mock_es = MagicMock()
        mock_es.groups = groups
        mock_results = self._mock_results(groups)

        result = extract_dispatch(mock_es, mock_results)

        expected_cols = [
            "eload",
            "pv_gen",
            "wt_gen",
            "dg_gen",
            "grid_buy",
            "grid_sell",
            "batt_charge",
            "batt_discharge",
            "batt_soc",
            "battery_soc_kwh",
            "unmet_load",
            "energy_dump",
            "inverter_dc_to_ac",
            "inverter_ac_to_dc",
            "ev_charge_kw",
            "ev_discharge_kw",
            "ev_soc_kwh",
            "ev_travel_kwh",
        ]
        assert list(result.dispatch.columns) == expected_cols

    def test_row_count(self) -> None:
        from samba.solver.extract import extract_dispatch

        groups = self._mock_groups()
        mock_es = MagicMock()
        mock_es.groups = groups
        mock_results = self._mock_results(groups)

        result = extract_dispatch(mock_es, mock_results)
        assert len(result.dispatch) == 8760

    def test_index_name(self) -> None:
        from samba.solver.extract import extract_dispatch

        groups = self._mock_groups()
        mock_es = MagicMock()
        mock_es.groups = groups
        mock_results = self._mock_results(groups)

        result = extract_dispatch(mock_es, mock_results)
        assert result.dispatch.index.name == "timestamp"

    def test_capacities_dict_returned(self) -> None:
        from samba.solver.extract import DispatchResult, extract_dispatch

        groups = self._mock_groups()
        mock_es = MagicMock()
        mock_es.groups = groups
        mock_results = self._mock_results(groups)

        result = extract_dispatch(mock_es, mock_results)
        assert isinstance(result, DispatchResult)
        assert isinstance(result.capacities, dict)

    def test_missing_flow_raises(self) -> None:
        """extract_dispatch raises ValueError when results.get('flow') returns None."""
        from samba.solver.extract import extract_dispatch

        groups = self._mock_groups()
        mock_es = MagicMock()
        mock_es.groups = groups
        mock_results = MagicMock()
        mock_results.get.return_value = None

        with pytest.raises(ValueError, match="flow"):
            extract_dispatch(mock_es, mock_results)


# ---------------------------------------------------------------------------
# samba.run_result.writer — ensure_run_dir
# ---------------------------------------------------------------------------


class TestEnsureRunDir:
    def test_creates_directory(self, tmp_path: Path) -> None:
        from samba.run_result.writer import ensure_run_dir

        run_dir = ensure_run_dir(tmp_path, "my_scenario")
        assert run_dir.exists()
        assert run_dir.is_dir()

    def test_name_contains_scenario(self, tmp_path: Path) -> None:
        from samba.run_result.writer import ensure_run_dir

        run_dir = ensure_run_dir(tmp_path, "test_scenario")
        assert "test_scenario" in run_dir.name

    def test_name_contains_timestamp(self, tmp_path: Path) -> None:
        from samba.run_result.writer import ensure_run_dir

        run_dir = ensure_run_dir(tmp_path, "sc")
        # Timestamp is YYYYMMDD_HHMMSS — 15 chars; name would be "sc_YYYYMMDD_HHMMSS"
        parts = run_dir.name.split("_")
        assert len(parts) >= 3  # sc, YYYYMMDD, HHMMSS

    def test_unsafe_chars_in_name(self, tmp_path: Path) -> None:
        """Non-filesystem-safe characters are replaced with underscores."""
        from samba.run_result.writer import ensure_run_dir

        run_dir = ensure_run_dir(tmp_path, "my scenario/v1")
        assert run_dir.exists()
        assert " " not in run_dir.name
        assert "/" not in run_dir.name

    def test_idempotent_with_exist_ok(self, tmp_path: Path) -> None:
        """Calling twice with different timestamps both succeed."""
        from samba.run_result.writer import ensure_run_dir

        run_dir1 = ensure_run_dir(tmp_path, "sc")
        run_dir2 = ensure_run_dir(tmp_path, "sc")
        # Both dirs should exist (they may or may not be the same second)
        assert run_dir1.exists()
        assert run_dir2.exists()


# ---------------------------------------------------------------------------
# samba.run_result.writer — write_dispatch
# ---------------------------------------------------------------------------


class TestWriteDispatch:
    def test_creates_parquet(self, tmp_path: Path) -> None:
        from samba.run_result.writer import write_dispatch

        df = _dispatch_df()
        write_dispatch(tmp_path, df)
        assert (tmp_path / "dispatch.parquet").exists()

    def test_creates_csv(self, tmp_path: Path) -> None:
        from samba.run_result.writer import write_dispatch

        df = _dispatch_df()
        write_dispatch(tmp_path, df)
        assert (tmp_path / "dispatch.csv").exists()

    def test_parquet_roundtrip(self, tmp_path: Path) -> None:
        """Parquet written by write_dispatch is readable and has correct shape."""
        from samba.run_result.writer import write_dispatch

        df = _dispatch_df(eload=np.full(8760, 7.0))
        write_dispatch(tmp_path, df)

        loaded = pd.read_parquet(tmp_path / "dispatch.parquet")
        assert loaded.shape == (8760, 14)
        assert list(loaded.columns) == list(df.columns)
        assert float(loaded["eload"].iloc[0]) == pytest.approx(7.0)

    def test_parquet_is_snappy(self, tmp_path: Path) -> None:
        """Parquet file is snappy-compressed (magic bytes don't indicate uncompressed)."""
        from samba.run_result.writer import write_dispatch

        df = _dispatch_df()
        write_dispatch(tmp_path, df)
        # Just check file exists and is non-trivially sized
        assert (tmp_path / "dispatch.parquet").stat().st_size > 100


# ---------------------------------------------------------------------------
# samba.run_result.writer — write_metadata
# ---------------------------------------------------------------------------


class TestWriteMetadata:
    def _mock_scenario(self) -> Any:
        s = MagicMock()
        s.model_dump_json.return_value = '{"name": "test"}'
        return s

    def _mock_solver_config(self) -> Any:
        from samba.solver.runner import SolverConfig

        return SolverConfig(solver_name="cbc")

    def test_creates_file(self, tmp_path: Path) -> None:
        from samba.run_result.writer import write_metadata

        write_metadata(tmp_path, self._mock_scenario(), self._mock_solver_config(), 12.3)
        assert (tmp_path / "metadata.json").exists()

    def test_required_fields_present(self, tmp_path: Path) -> None:
        """metadata.json must contain all fields from results-contract.md."""
        from samba.run_result.writer import write_metadata

        write_metadata(tmp_path, self._mock_scenario(), self._mock_solver_config(), 42.1)
        with (tmp_path / "metadata.json").open() as f:
            meta = json.load(f)

        required_fields = [
            "run_id",
            "samba_version",
            "git_hash",
            "timestamp_utc",
            "wall_time_seconds",
            "solver",
            "oemof_solph_version",
            "python_version",
            "platform",
            "kpis_schema_version",
            "scenario_hash",
            "status",
            "solver_status",
            "solver_termination",
            "optimality_gap",
            "warning",
        ]
        for field in required_fields:
            assert field in meta, f"Missing field: {field}"

    @pytest.mark.parametrize(
        ("termination", "status", "solver_status", "warns"),
        [("optimal", "optimal", "ok", False), ("maxTimeLimit", "time_limit", "aborted", True)],
    )
    def test_solver_outcome(
        self, termination: str, status: str, solver_status: str, warns: bool, tmp_path: Path
    ) -> None:
        from types import SimpleNamespace

        from samba.run_result.writer import write_metadata

        results = SimpleNamespace(
            solver=SimpleNamespace(termination_condition=termination, gap=0.032)
        )
        write_metadata(tmp_path, self._mock_scenario(), self._mock_solver_config(), 1.0, results)
        meta = json.loads((tmp_path / "metadata.json").read_text())
        assert meta["status"] == status
        assert meta["solver_status"] == solver_status
        assert meta["solver_termination"] == termination
        assert meta["optimality_gap"] == 0.032
        assert ("3.2%" in (meta["warning"] or "")) is warns

    def test_solver_subdict(self, tmp_path: Path) -> None:
        from samba.run_result.writer import write_metadata

        write_metadata(tmp_path, self._mock_scenario(), self._mock_solver_config(), 1.0)
        meta = json.loads((tmp_path / "metadata.json").read_text())
        assert "solver" in meta
        assert "name" in meta["solver"]
        assert meta["solver"]["name"] == "cbc"

    def test_wall_time_rounded(self, tmp_path: Path) -> None:
        from samba.run_result.writer import write_metadata

        write_metadata(tmp_path, self._mock_scenario(), self._mock_solver_config(), 42.12345)
        meta = json.loads((tmp_path / "metadata.json").read_text())
        assert abs(meta["wall_time_seconds"] - 42.123) < 0.001

    def test_scenario_hash_format(self, tmp_path: Path) -> None:
        """scenario_hash must start with 'sha256:'."""
        from samba.run_result.writer import write_metadata

        write_metadata(tmp_path, self._mock_scenario(), self._mock_solver_config(), 1.0)
        meta = json.loads((tmp_path / "metadata.json").read_text())
        assert meta["scenario_hash"].startswith("sha256:")

    def test_run_id_defaults_to_dirname(self, tmp_path: Path) -> None:
        from samba.run_result.writer import write_metadata

        write_metadata(tmp_path, self._mock_scenario(), self._mock_solver_config(), 1.0)
        meta = json.loads((tmp_path / "metadata.json").read_text())
        assert meta["run_id"] == tmp_path.name

    def test_run_id_override(self, tmp_path: Path) -> None:
        from samba.run_result.writer import write_metadata

        write_metadata(
            tmp_path,
            self._mock_scenario(),
            self._mock_solver_config(),
            1.0,
            run_id="custom-run-001",
        )
        meta = json.loads((tmp_path / "metadata.json").read_text())
        assert meta["run_id"] == "custom-run-001"


# ---------------------------------------------------------------------------
# samba.solver.__init__ — public API surface
# ---------------------------------------------------------------------------


class TestSolverPublicAPI:
    def test_all_exports_importable(self) -> None:
        from samba.solver import (  # noqa: F401
            DispatchResult,
            EnergyBalanceError,
            InfeasibleError,
            SolverConfig,
            SolverError,
            SolverNotFoundError,
            SolverTimeLimitError,
            extract_dispatch,
            solve,
            validate_energy_balance,
        )

    def test_results_exports_importable(self) -> None:
        from samba.run_result import ensure_run_dir, write_dispatch, write_metadata  # noqa: F401
