"""Unit tests for samba.economics and samba.run_result.kpis.

All tests are pure-Python / NumPy — no solver required.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------

_IDX = pd.date_range("2030-01-01", periods=8760, freq="h")
_ZEROS = np.zeros(8760, dtype=float)


def _dispatch_df(**col_overrides: Any) -> pd.DataFrame:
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


def _tariff_arrays(buy: float = 0.15, sell: float = 0.05) -> Any:
    """Return a minimal TariffArrays-compatible object."""
    from dataclasses import dataclass

    import numpy as np

    @dataclass
    class FakeTariff:
        cbuy: np.ndarray
        csell: np.ndarray
        service_charge: np.ndarray

    return FakeTariff(
        cbuy=np.full(8760, buy),
        csell=np.full(8760, sell),
        service_charge=np.zeros(12),
    )


def _make_scenario(
    *,
    lifetime_years: int = 25,
    discount_rate_nominal: float = 0.08,
    inflation_rate: float = 0.025,
    re_incentive_rate: float = 0.0,
    pv_capex_per_kw: float = 1200.0,
    battery_capex_per_kwh: float = 400.0,
    inverter_capex_per_kw: float = 200.0,
    dg_capacity_kw: float = 0.0,
) -> Any:
    """Build a minimal Scenario using the real Pydantic models."""
    from samba.scenario.models import (
        PV,
        Battery,
        Components,
        Constraints,
        DieselGenerator,
        Inverter,
        Load,
        Location,
        Objective,
        Project,
        Scenario,
        Tariff,
        Weather,
    )

    pv = PV(
        capex_per_kw=pv_capex_per_kw,
        opex_per_kw_yr=15.0,
        lifetime_years=25,
    )
    battery = Battery(
        capex_per_kwh=battery_capex_per_kwh,
        opex_per_kwh_yr=5.0,
        lifetime_years=10,
    )
    inverter = Inverter(
        capex_per_kw=inverter_capex_per_kw,
        opex_per_kw_yr=5.0,
        lifetime_years=10,
    )
    dg = (
        DieselGenerator(
            capacity_kw=dg_capacity_kw,
            capex_per_kw=500.0,
            opex_per_kw_yr=50.0,
            fuel_price_per_l=0.90,
            lifetime_years=15,
        )
        if dg_capacity_kw > 0
        else None
    )

    # Minimal buy-rate tariff (flat 0.15 $/kWh)
    from samba.scenario.models import BuyRate

    buy_rate = BuyRate(type="flat", rate_per_kwh=0.15)
    tariff = Tariff(buy=buy_rate)

    return Scenario(
        project=Project(
            name="test_scenario",
            year=2030,
            lifetime_years=lifetime_years,
            discount_rate_nominal=discount_rate_nominal,
            inflation_rate=inflation_rate,
            re_incentive_rate=re_incentive_rate,
        ),
        location=Location(latitude=51.5, longitude=-0.1, timezone="Europe/London"),
        weather=Weather(source="csv", csv_path="dummy.csv"),
        load=Load(source="hourly_csv", csv_path="dummy.csv"),
        components=Components(
            pv=pv,
            battery=battery,
            inverter=inverter,
            diesel_generator=dg,
        ),
        tariff=tariff,
        constraints=Constraints(),
        objective=Objective(),
    )


def _dispatch_result(caps: dict[str, float], **col_overrides: Any) -> Any:
    from samba.solver.extract import DispatchResult

    return DispatchResult(dispatch=_dispatch_df(**col_overrides), capacities=caps)


# ===========================================================================
# samba.economics.npc
# ===========================================================================


class TestRealDiscountRate:
    def test_known_value(self) -> None:
        from samba.economics.npc import real_discount_rate

        result = real_discount_rate(0.08, 0.025)
        assert pytest.approx(result, rel=1e-4) == (0.08 - 0.025) / 1.025

    def test_zero_inflation(self) -> None:
        from samba.economics.npc import real_discount_rate

        assert pytest.approx(real_discount_rate(0.08, 0.0)) == 0.08


class TestPresentWorthFactor:
    def test_known_value(self) -> None:
        from samba.economics.npc import present_worth_factor

        # PWF(0.08, 25) = (1 - 1.08^-25) / 0.08
        expected = (1 - 1.08**-25) / 0.08
        assert pytest.approx(present_worth_factor(0.08, 25), rel=1e-5) == expected

    def test_zero_rate(self) -> None:
        from samba.economics.npc import present_worth_factor

        assert present_worth_factor(0.0, 10) == 10.0

    def test_zero_periods(self) -> None:
        from samba.economics.npc import present_worth_factor

        assert present_worth_factor(0.05, 0) == 0.0


class TestSinglePaymentPv:
    def test_year_zero(self) -> None:
        from samba.economics.npc import single_payment_pv

        assert single_payment_pv(0.08, 0) == 1.0

    def test_year_10(self) -> None:
        from samba.economics.npc import single_payment_pv

        assert pytest.approx(single_payment_pv(0.08, 10)) == 1.0 / 1.08**10

    def test_zero_rate(self) -> None:
        from samba.economics.npc import single_payment_pv

        assert single_payment_pv(0.0, 20) == 1.0


# ===========================================================================
# samba.economics.replacement
# ===========================================================================


class TestReplacementYears:
    def test_two_replacements(self) -> None:
        from samba.economics.replacement import replacement_years

        assert replacement_years(25, 10) == [10, 20]

    def test_no_replacements_when_lifetime_equals_project(self) -> None:
        from samba.economics.replacement import replacement_years

        assert replacement_years(25, 25) == []

    def test_one_replacement(self) -> None:
        from samba.economics.replacement import replacement_years

        assert replacement_years(20, 10) == [10]

    def test_zero_lifetime_raises(self) -> None:
        from samba.economics.replacement import replacement_years

        with pytest.raises(ValueError, match="component_lifetime must be > 0"):
            replacement_years(25, 0)


class TestReplacementNpv:
    def test_two_replacements_positive(self) -> None:
        from samba.economics.replacement import replacement_npv

        npv = replacement_npv(10_000, 25, 10, 0.06)
        # year 10: 10000 / 1.06^10;  year 20: 10000 / 1.06^20
        expected = 10_000 / 1.06**10 + 10_000 / 1.06**20
        assert pytest.approx(npv, rel=1e-5) == expected

    def test_no_replacement(self) -> None:
        from samba.economics.replacement import replacement_npv

        assert replacement_npv(10_000, 25, 25, 0.06) == 0.0


# ===========================================================================
# samba.economics.salvage
# ===========================================================================


class TestSalvageFraction:
    def test_partial_cycle(self) -> None:
        from samba.economics.salvage import salvage_fraction

        # project=25, lifetime=10 → years_used = 25%10 = 5 → (10-5)/10 = 0.5
        assert salvage_fraction(25, 10) == pytest.approx(0.5)

    def test_full_cycle_no_salvage(self) -> None:
        from samba.economics.salvage import salvage_fraction

        assert salvage_fraction(20, 10) == 0.0

    def test_equal_lifetime_no_salvage(self) -> None:
        from samba.economics.salvage import salvage_fraction

        assert salvage_fraction(25, 25) == 0.0

    def test_zero_lifetime_raises(self) -> None:
        from samba.economics.salvage import salvage_fraction

        with pytest.raises(ValueError, match="component_lifetime must be > 0"):
            salvage_fraction(25, 0)


class TestSalvageNpv:
    def test_partial_salvage(self) -> None:
        from samba.economics.npc import single_payment_pv
        from samba.economics.salvage import salvage_fraction, salvage_npv

        capex, n, lifetime, r = 10_000, 25, 10, 0.06
        frac = salvage_fraction(n, lifetime)
        expected = capex * frac * single_payment_pv(r, n)
        assert pytest.approx(salvage_npv(capex, n, lifetime, r), rel=1e-5) == expected

    def test_zero_salvage_at_full_cycle(self) -> None:
        from samba.economics.salvage import salvage_npv

        assert salvage_npv(10_000, 20, 10, 0.06) == 0.0


# ===========================================================================
# samba.economics.emissions
# ===========================================================================


class TestDgFuelLiters:
    def test_constant_generation(self) -> None:
        from samba.economics.emissions import dg_fuel_liters

        # 100 kW for 8760 h, slope=0.246, intercept=0.084, rated=100 kW
        gen = np.full(8760, 100.0)
        fuel = dg_fuel_liters(gen, 100.0, 0.246, 0.084)
        expected = 0.246 * (100.0 * 8760) + 0.084 * 100.0 * 8760
        assert pytest.approx(fuel, rel=1e-5) == expected

    def test_zero_generation(self) -> None:
        from samba.economics.emissions import dg_fuel_liters

        gen = np.zeros(8760)
        assert dg_fuel_liters(gen, 100.0, 0.246, 0.084) == 0.0


class TestEmissionsFactors:
    def test_dg_emissions_default_factor(self) -> None:
        from samba.economics.emissions import dg_emissions_kg

        assert pytest.approx(dg_emissions_kg(1000.0)) == 1000.0 * 2.63

    def test_grid_emissions_zero_default(self) -> None:
        from samba.economics.emissions import grid_emissions_kg

        assert grid_emissions_kg(5000.0) == 0.0

    def test_grid_emissions_nonzero_factor(self) -> None:
        from samba.economics.emissions import grid_emissions_kg

        assert pytest.approx(grid_emissions_kg(1000.0, 0.4)) == 400.0


# ===========================================================================
# samba.run_result.kpis — compute_kpis
# ===========================================================================

_KPI_KEYS = {
    "kpi_contract_version",
    "npc",
    "lcoe",
    "operating_cost",
    "initial_investment",
    "total_replacement_cost",
    "total_om_cost",
    "total_fuel_cost",
    "total_salvage",
    "total_grid_cost_net",
    "crf",
    "total_load_served",
    "total_unmet_load",
    "lpsp",
    "unmet_load_hours",
    "longest_unmet_load_hours",
    "renewable_fraction",
    "renewable_fraction_with_sales",
    "total_pv_generation",
    "total_wt_generation",
    "total_dg_generation",
    "total_grid_bought",
    "total_grid_sold",
    "annual_demand_charge_usd",
    "annual_energy_net_usd",
    "total_energy_dump",
    "total_battery_charge",
    "total_battery_discharge",
    "annual_throughput_cycles",
    "battery_eol_year",
    "dg_emissions_kg",
    "grid_emissions_kg",
    "total_emissions_kg",
    "lem",
    "dg_operating_hours",
    "dg_fuel_consumption_liters",
    "annual_ev_charge_kwh",
    "annual_ev_discharge_kwh",
    "ev_v2g_revenue",
    "monthly_grid_kwh",
    "monthly_grid_cost",
    "peak_demand_kw_by_month",
    # Phase 20: Heat pump KPIs
    "hp_model_name",
    "annual_hp_elec_kwh",
    "annual_heat_produced_kwh",
    "annual_cool_produced_kwh",
    "mean_cop_heating",
    "mean_cop_cooling",
    # Phase 21: Thermal storage KPIs
    "thermal_storage_heating_kwh_th",
    "thermal_storage_cooling_kwh_th",
    "annual_thermal_storage_cycles",
    "thermal_storage_capex",
    # Phase 22: Thermal load demand + LPSP KPIs
    "annual_heating_demand_kwh_th",
    "annual_cooling_demand_kwh_th",
    "thermal_lpsp_heating",
    "thermal_lpsp_cooling",
    # Phase 23: Gas supply KPIs
    "annual_gas_consumption_kwh_th",
    "annual_gas_cost_usd",
    "annual_gas_co2_kg",
    "gas_boiler_capex",
    "gas_boiler_npc",
}

_ECONOMICS_TOP_KEYS = {
    "discount_rate_real",
    "project_lifetime_years",
    "crf",
    "npc",
    "investment",
    "replacement_schedule",
    "om_annual_npv",
    "fuel",
    "salvage",
    "grid",
    "gas",
    "cashflow_annual",
}

_ALL_COMPONENTS = (
    "pv",
    "battery",
    "wind_turbine",
    "diesel_generator",
    "grid",
    "ev",
    "heat_pump",
    "gas_supply",
    "thermal_storage",
)

_SIZING_COLS = {"component", "capacity", "unit", "count", "capital_cost"}


class TestComputeKpis:
    """Tests for compute_kpis using a synthetic scenario and dispatch."""

    def _run(
        self,
        pv_kw: float = 50.0,
        battery_kwh: float = 100.0,
        inverter_kw: float = 40.0,
        eload_kw: float = 5.0,
        pv_gen_kw: float = 3.0,
    ) -> tuple[dict[str, Any], dict[str, Any], pd.DataFrame]:
        from samba.run_result.kpis import compute_kpis

        scenario = _make_scenario()
        caps = {"pv_kw": pv_kw, "battery_kwh": battery_kwh, "inverter_kw": inverter_kw}
        dr = _dispatch_result(caps, eload=np.full(8760, eload_kw), pv_gen=np.full(8760, pv_gen_kw))
        return compute_kpis(scenario, dr, _tariff_arrays())

    def test_kpi_keys_complete(self) -> None:
        kpis, _, _ = self._run()
        assert set(kpis.keys()) == _KPI_KEYS

    def test_economics_keys_complete(self) -> None:
        _, econ, _ = self._run()
        assert _ECONOMICS_TOP_KEYS.issubset(set(econ.keys()))

    def test_sizing_columns(self) -> None:
        _, _, sizing = self._run()
        assert _SIZING_COLS.issubset(set(sizing.columns))

    def test_npc_positive(self) -> None:
        kpis, _, _ = self._run()
        assert kpis["npc"] > 0

    def test_lpsp_zero_when_no_unmet(self) -> None:
        kpis, _, _ = self._run()
        assert kpis["lpsp"] == pytest.approx(0.0)

    def test_renewable_fraction_between_0_and_1(self) -> None:
        kpis, _, _ = self._run()
        assert 0.0 <= kpis["renewable_fraction"] <= 1.0

    def test_all_zeros_dispatch_no_crash(self) -> None:
        """Dispatch with all zeros should produce finite KPIs without crashing."""
        from samba.run_result.kpis import compute_kpis

        scenario = _make_scenario()
        caps = {"pv_kw": 50.0, "battery_kwh": 100.0, "inverter_kw": 40.0}
        dr = _dispatch_result(caps)
        kpis, econ, sizing = compute_kpis(scenario, dr, _tariff_arrays())
        assert isinstance(kpis, dict)
        assert isinstance(econ, dict)
        assert isinstance(sizing, pd.DataFrame)

    def test_lcoe_decreases_with_higher_load(self) -> None:
        """Same cost spread over 20 times the load gives a 20 times lower LCOE."""
        kpis_low, _, _ = self._run(eload_kw=1.0)
        kpis_high, _, _ = self._run(eload_kw=20.0)
        # eload is set without matching generation, so NPC is the same in both runs.
        assert kpis_high["npc"] == kpis_low["npc"]
        assert kpis_low["lcoe"] == pytest.approx(20 * kpis_high["lcoe"], rel=1e-4)

    def test_re_incentive_reduces_investment(self) -> None:
        from samba.run_result.kpis import compute_kpis

        scenario_no = _make_scenario(re_incentive_rate=0.0)
        scenario_yes = _make_scenario(re_incentive_rate=0.1)

        caps = {"pv_kw": 50.0, "battery_kwh": 100.0, "inverter_kw": 40.0}
        dr = _dispatch_result(caps)
        tariff = _tariff_arrays()

        _, econ_no, _ = compute_kpis(scenario_no, dr, tariff)
        _, econ_yes, _ = compute_kpis(scenario_yes, dr, tariff)

        assert econ_yes["investment"]["total"] < econ_no["investment"]["total"]

    def test_cashflow_annual_length(self) -> None:
        _, econ, _ = self._run()
        # One entry per year including year 0 and year n
        n = 25  # default lifetime
        assert len(econ["cashflow_annual"]) == n + 1

    def test_cashflow_year_0_has_investment(self) -> None:
        _, econ, _ = self._run()
        yr0 = econ["cashflow_annual"][0]
        assert yr0["year"] == 0
        assert yr0["investment"] > 0
        assert yr0["om"] == 0
        assert yr0["fuel"] == 0

    def test_salvage_in_last_year_only(self) -> None:
        _, econ, _ = self._run()
        # Only year n can have salvage != 0
        for row in econ["cashflow_annual"][:-1]:  # years 0 .. n-1
            assert row["salvage"] == 0.0
        # year 25 may or may not have salvage depending on lifetime alignment

    @pytest.mark.parametrize("rate", [-0.01, 0.0, 0.02, 0.04])
    def test_discounted_cashflow_equals_npc(self, rate: float) -> None:
        """With replacements, salvage, an incentive, diesel, grid and a demand charge."""
        from samba.economics.cashflow import build_economics
        from samba.scenario.models import DemandCharge, Grid

        base = _make_scenario(re_incentive_rate=0.3, dg_capacity_kw=5.0)
        scenario = base.model_copy(
            update={
                "project": base.project.model_copy(update={"grid_escalation_rate": rate}),
                "components": base.components.model_copy(
                    update={"grid": Grid(capacity_kw=20.0, capex=1000.0, opex_yr=50.0)}
                ),
                "tariff": base.tariff.model_copy(
                    update={"demand_charge": DemandCharge(rate_per_kw_month=10.0)}
                ),
            }
        )
        tariff = _tariff_arrays()
        tariff.service_charge = np.full(12, 20.0)
        econ = build_economics(
            scenario,
            _dispatch_result(
                {"pv_kw": 10.0, "battery_kwh": 20.0, "inverter_kw": 8.0},
                grid_buy=np.full(8760, 3.0),
                grid_sell=np.full(8760, 1.0),
                dg_gen=np.full(8760, 0.5),
            ),
            tariff,
        )
        rows = econ["cashflow_annual"]
        assert sum(row["replacement"] for row in rows) > 0
        assert rows[-1]["salvage"] > 0
        assert econ["investment"]["re_incentive_applied"] < 0

        # 3 kWh/h at 0.15 bought and 1 at 0.05 sold, 3 kW peak at 10 a month, service 240.
        grid_today = 8760 * (3 * 0.15 - 0.05) + 360
        assert rows[2]["grid_net"] == pytest.approx(grid_today * (1 + rate) ** 2 + 240)

        # The same sum as the UI's cumulative NPV chart; the stored rate has six decimals.
        r = econ["discount_rate_real"]
        discounted = sum(row["total"] / (1 + r) ** row["year"] for row in rows)
        assert discounted == pytest.approx(econ["npc"], rel=2e-5)


# ===========================================================================
# Energy totals behind LPSP, LCOE and LEM
# ===========================================================================


class TestEnergyTotals:
    """A grid-only site: 2 kW of base load, imports at 0.30/kWh and 0.4 kg/kWh."""

    @staticmethod
    def _run(
        imported_kw: float, gas_co2_per_kwh_th: float | None = None, **dispatch: float
    ) -> dict[str, Any]:
        from samba.run_result.kpis import compute_kpis
        from samba.scenario.models import Components, GasSupply, Grid, Inverter

        gas = GasSupply(co2_per_kwh_th=gas_co2_per_kwh_th) if gas_co2_per_kwh_th else None

        scenario = _make_scenario().model_copy(
            update={
                "components": Components(
                    inverter=Inverter(capex_per_kw=0.0),
                    grid=Grid(capacity_kw=100.0, emission_factor_kg_per_kwh=0.4),
                    gas_supply=gas,
                )
            }
        )
        columns = {name: np.full(8760, kw) for name, kw in dispatch.items()}
        result = _dispatch_result(
            {}, eload=np.full(8760, 2.0), grid_buy=np.full(8760, imported_kw), **columns
        )
        kpis, _, _ = compute_kpis(scenario, result, _tariff_arrays(buy=0.30, sell=0.0))
        return kpis

    @pytest.mark.parametrize(
        ("imported_kw", "dispatch", "served_kw"),
        [
            (2.0, {}, 2.0),
            (5.0, {"ev_charge_kw": 3.0}, 5.0),
            (
                4.0,
                {"hp_elec_heating_kw": 1.0, "hp_elec_cooling_kw": 0.5, "hp_standby_kw": 0.5},
                4.0,
            ),
            # The car returns 1 of its 3 kW to the site, so 4 kW of import covers all.
            (4.0, {"ev_charge_kw": 3.0, "ev_discharge_kw": 1.0}, 4.0),
        ],
        ids=["base_load", "ev", "heat_pump", "v2g"],
    )
    def test_flat_tariff_gives_flat_lcoe(
        self, imported_kw: float, dispatch: dict[str, float], served_kw: float
    ) -> None:
        kpis = self._run(imported_kw, **dispatch)

        assert kpis["total_load_served"] == pytest.approx(served_kw * 8760)
        assert kpis["lcoe"] == pytest.approx(0.30, abs=1e-6)
        assert kpis["lem"] == pytest.approx(0.4, abs=1e-6)

    @pytest.mark.parametrize(("unmet_kw", "lpsp"), [(0.0, 0.0), (1.0, 0.25), (4.0, 1.0)])
    def test_lpsp_is_the_unserved_share_of_all_demand(self, unmet_kw: float, lpsp: float) -> None:
        kpis = self._run(4.0 - unmet_kw, hp_elec_heating_kw=2.0, unmet_load=unmet_kw)

        assert kpis["lpsp"] == pytest.approx(lpsp)
        assert kpis["total_load_served"] == pytest.approx((4.0 - unmet_kw) * 8760)

    def test_gas_co2_counts_in_total_and_lem(self) -> None:
        # 2 kWh/h of import at 0.4 kg, 5 kWh/h of gas at 0.2 kg.
        kpis = self._run(2.0, gas_co2_per_kwh_th=0.2, gas_boiler_input_kw_th=5.0)

        assert kpis["total_emissions_kg"] == pytest.approx((2 * 0.4 + 5 * 0.2) * 8760)
        assert kpis["lem"] == pytest.approx((2 * 0.4 + 5 * 0.2) / 2, abs=1e-6)

    def test_hours_with_unmet_load_are_counted(self) -> None:
        unmet = np.zeros(8760)
        unmet[[0, 1, 2, 10, 8756, 8757, 8758, 8759]] = 1.0
        unmet[20] = 0.001  # below 1% of the load
        kpis = self._run(4.0, unmet_load=unmet)
        assert kpis["unmet_load_hours"] == 8
        assert kpis["longest_unmet_load_hours"] == 4

    def test_thermal_lpsp_is_unmet_over_demand(self) -> None:
        kpis = self._run(
            2.0, heat_load_kw=4.0, heat_unmet_kw=2.0, cool_load_kw=5.0, cool_unmet_kw=5.0
        )

        assert kpis["thermal_lpsp_heating"] == pytest.approx(0.5)
        assert kpis["thermal_lpsp_cooling"] == pytest.approx(1.0)


# ===========================================================================
# Switched-off components
# ===========================================================================


class TestDisabledComponents:
    """A component with ``enabled: false`` must be reported exactly as if absent."""

    @staticmethod
    def _blocks() -> dict[str, Any]:
        from samba.scenario.models import (
            EV,
            PV,
            Battery,
            DieselGenerator,
            GasSupply,
            Grid,
            HeatPump,
            ThermalStorage,
            WindTurbine,
        )

        return {
            "pv": PV(capacity_kw=10.0, capex_per_kw=1200.0, opex_per_kw_yr=15.0),
            "battery": Battery(
                capacity_kwh=20.0, power_kw=10.0, capex_per_kwh=400.0, opex_per_kwh_yr=5.0
            ),
            "wind_turbine": WindTurbine(
                turbine_model="generic_100kw",
                count=2,
                capex_per_unit=450_000.0,
                opex_per_unit_yr=10_000.0,
            ),
            "diesel_generator": DieselGenerator(
                capacity_kw=8.0, capex_per_kw=500.0, opex_per_kw_yr=50.0, fuel_price_per_l=0.9
            ),
            "grid": Grid(capacity_kw=100.0, capex=5_000.0, opex_yr=300.0),
            "ev": EV(capacity_kwh=60.0, max_charge_kw=7.0, capex=2_000.0),
            "heat_pump": HeatPump(capex=8_000.0, model_name="any"),
            "gas_supply": GasSupply(),
            "thermal_storage": ThermalStorage(),
        }

    @staticmethod
    def _run(components: dict[str, Any], **constraints: Any) -> tuple[Any, Any, pd.DataFrame]:
        from samba.run_result.kpis import compute_kpis
        from samba.scenario.models import Components, Constraints, DieselGenerator, Inverter

        # The diesel set keeps the scenario valid when the block under test is absent.
        base: dict[str, Any] = {
            "inverter": Inverter(capex_per_kw=200.0),
            "diesel_generator": DieselGenerator(
                capacity_kw=5.0, capex_per_kw=500.0, fuel_price_per_l=0.9
            ),
        }
        scenario = _make_scenario().model_copy(
            update={
                "components": Components(**(base | components)),
                "constraints": Constraints(**constraints),
            }
        )
        tariff = _tariff_arrays()
        tariff.service_charge = np.full(12, 25.0)
        return compute_kpis(scenario, _dispatch_result({}, eload=np.full(8760, 1.0)), tariff)

    @pytest.mark.parametrize(
        "name",
        [
            "pv",
            "battery",
            "wind_turbine",
            "grid",
            "ev",
            "heat_pump",
            "gas_supply",
            "thermal_storage",
        ],
    )
    def test_disabled_equals_absent(self, name: str) -> None:
        off = self._blocks()[name].model_copy(update={"enabled": False})

        kpis_off, econ_off, sizing_off = self._run({name: off})
        kpis_none, econ_none, sizing_none = self._run({})

        assert kpis_off == kpis_none
        assert econ_off == econ_none
        pd.testing.assert_frame_equal(sizing_off, sizing_none)

    def test_disabled_diesel_equals_absent(self) -> None:
        grid = self._blocks()["grid"]
        off = self._blocks()["diesel_generator"].model_copy(update={"enabled": False})

        result_off = self._run({"grid": grid, "diesel_generator": off})
        result_none = self._run({"grid": grid, "diesel_generator": None})

        assert result_off[:2] == result_none[:2]
        pd.testing.assert_frame_equal(result_off[2], result_none[2])

    def test_force_grid_disconnect_bills_no_grid_cost(self) -> None:
        _, econ, sizing = self._run({"grid": self._blocks()["grid"]}, force_grid_disconnect=True)
        _, econ_none, sizing_none = self._run({})

        assert econ == econ_none
        pd.testing.assert_frame_equal(sizing, sizing_none)

    def test_no_service_charge_without_a_grid_connection(self) -> None:
        _, econ, _ = self._run({})

        assert econ["grid"]["annual_service_charge"] == 0.0
        assert econ["grid"]["total_net_npv"] == 0.0

    def test_enabled_components_are_still_billed(self) -> None:
        blocks = self._blocks()
        _, econ, sizing = self._run({k: blocks[k] for k in ("pv", "wind_turbine", "grid")})

        assert econ["investment"]["pv"] == pytest.approx(12_000.0)
        assert econ["investment"]["wind_turbine"] == pytest.approx(900_000.0)
        assert econ["investment"]["total"] == pytest.approx(
            12_000.0 + 900_000.0 + 5_000.0 + 2_500.0
        )
        assert econ["grid"]["annual_service_charge"] == pytest.approx(300.0)
        assert {"pv", "wind_turbine", "grid"} <= set(sizing["component"])


# ===========================================================================
# Costs of heat pump, thermal storage and EV charger
# ===========================================================================


class TestThermalAndEvCosts:
    """25-year project; the costs reach every part of the report."""

    @staticmethod
    def _run(components: dict[str, Any], caps: dict[str, float] | None = None) -> tuple[Any, ...]:
        from samba.run_result.kpis import compute_kpis
        from samba.scenario.models import Components, DieselGenerator, Inverter

        base: dict[str, Any] = {
            "inverter": Inverter(capex_per_kw=0.0),
            "diesel_generator": DieselGenerator(
                capacity_kw=5.0, capex_per_kw=0.0, fuel_price_per_l=0.9
            ),
        }
        scenario = _make_scenario().model_copy(
            update={"components": Components(**(base | components))}
        )
        dispatch = _dispatch_result(
            caps or {}, eload=np.full(8760, 1.0), heat_load_kw=np.full(8760, 6.0)
        )
        return compute_kpis(scenario, dispatch, _tariff_arrays())

    @pytest.mark.parametrize("name", ["heat_pump", "ev"])
    def test_whole_system_costs(self, name: str) -> None:
        from samba.scenario.models import EV, HeatPump

        costs: dict[str, Any] = {"capex": 8_000.0, "opex_per_year": 100.0, "lifetime_years": 10}
        block = {
            "heat_pump": lambda: HeatPump(**costs),
            "ev": lambda: EV(capacity_kwh=60.0, max_charge_kw=7.0, **costs),
        }[name]()
        _, econ, _ = self._run({name: block})

        r = 0.055 / 1.025
        assert econ["investment"][name] == econ["investment"]["total"] == 8_000.0
        assert econ["om_annual_npv"][name] == pytest.approx(100 * (1 - (1 + r) ** -25) / r)
        assert econ["replacement_schedule"][name] == {
            "lifetime_years": 10,
            "replacements": 2,
            "npv": pytest.approx(8_000 / (1 + r) ** 10 + 8_000 / (1 + r) ** 20),
        }
        # The third unit has served 5 of its 10 years.
        assert econ["salvage"][name] == pytest.approx(4_000 / (1 + r) ** 25)

    def test_storage_is_billed_for_both_tanks(self) -> None:
        from samba.scenario.models import HeatPump, ThermalStorage

        tank = ThermalStorage(capex_per_kwh_th=20.0, opex_per_kwh_th_yr=0.6, lifetime_years=25)
        kpis, econ, sizing = self._run(
            {"heat_pump": HeatPump(), "thermal_storage": tank},
            {"thermal_storage_heating_kwh_th": 40.0, "thermal_storage_cooling_kwh_th": 10.0},
        )

        assert econ["investment"]["thermal_storage"] == kpis["thermal_storage_capex"] == 1_000.0
        assert econ["cashflow_annual"][1]["om"] == 50 * 0.6
        rows = sizing.set_index("component")["capital_cost"]
        assert rows["thermal_storage_heating"] == 800.0
        assert rows["thermal_storage_cooling"] == 200.0

    def test_storage_the_solver_left_out_costs_nothing(self) -> None:
        from samba.scenario.models import HeatPump, ThermalStorage

        tank = ThermalStorage(capacity_kwh_th=50.0, opex_per_kwh_th_yr=0.6)
        with_tank = self._run({"heat_pump": HeatPump(), "thermal_storage": tank})
        without = self._run({"heat_pump": HeatPump()})

        assert with_tank[:2] == without[:2]
        pd.testing.assert_frame_equal(with_tank[2], without[2])

    @pytest.mark.parametrize(
        ("options", "expected"),
        [
            # 6 kW peak needs the 24 000 BTU/h unit; 3412.142 BTU/h is 1 kW.
            ({}, {"heat_pump_heating": 7.0337, "heat_pump_cooling": 7.0337}),
            ({"mode": "heating_only"}, {"heat_pump_heating": 7.0337}),
            (
                {"sizing": "fixed", "heating_capacity_kw": 9.0, "cooling_capacity_kw": 8.0},
                {"heat_pump_heating": 9.0, "heat_pump_cooling": 8.0},
            ),
        ],
    )
    def test_heat_pump_and_charger_sizing(
        self, options: dict[str, Any], expected: dict[str, float]
    ) -> None:
        from samba.scenario.models import EV, HeatPump

        _, _, sizing = self._run(
            {
                "heat_pump": HeatPump(capex=5_000.0, **options),
                "ev": EV(capacity_kwh=60.0, max_charge_kw=7.0, capex=900.0),
            }
        )
        rows = sizing.set_index("component")
        heat_pump = rows[rows.index.str.startswith("heat_pump")]
        assert heat_pump["capacity"].to_dict() == pytest.approx(expected, abs=1e-3)
        assert heat_pump["capital_cost"].sum() == 5_000.0
        assert rows.loc["ev_charger", ["capacity", "unit", "capital_cost"]].tolist() == [
            7.0,
            "kW",
            900.0,
        ]


# ===========================================================================
# Cashflow table against NPC
# ===========================================================================


class TestCashflowTableEqualsNpc:
    """Discounting the cashflow table must give the reported NPC."""

    @staticmethod
    def _run(components: dict[str, Any], wt_kw: float = 20.0, **project: Any) -> tuple[Any, Any]:
        from samba.run_result.kpis import compute_kpis
        from samba.scenario.models import Components, DemandCharge, DieselGenerator, Inverter

        base: dict[str, Any] = {
            "inverter": Inverter(capacity_kw=5.0, capex_per_kw=200.0, opex_per_kw_yr=4.0),
            "diesel_generator": DieselGenerator(
                capacity_kw=5.0, capex_per_kw=500.0, opex_per_kw_yr=9.0, fuel_price_per_l=0.9
            ),
        }
        scenario = _make_scenario()
        scenario = scenario.model_copy(
            update={
                "components": Components(**(base | components)),
                "project": scenario.project.model_copy(update=project),
                "tariff": scenario.tariff.model_copy(
                    update={"demand_charge": DemandCharge(rate_per_kw_month=8.0)}
                ),
            }
        )
        dispatch = _dispatch_result(
            {"wt_kw": wt_kw, "thermal_storage_heating_kwh_th": 30.0},
            eload=np.full(8760, 5.0),
            dg_gen=np.full(8760, 1.0),
            grid_buy=np.full(8760, 3.0 if "grid" in components else 0.0),
            grid_sell=np.full(8760, 1.0 if "grid" in components else 0.0),
            gas_boiler_input_kw_th=np.full(8760, 2.0),
        )
        tariff = _tariff_arrays()
        tariff.service_charge = np.full(12, 25.0)
        kpis, econ, _ = compute_kpis(scenario, dispatch, tariff)
        return kpis, econ

    @staticmethod
    def _blocks() -> dict[str, Any]:
        """One block of every type, with lifetimes that give replacement and salvage."""
        from samba.scenario.models import GasSupply, GasTariff, ThermalStorage

        blocks = TestDisabledComponents._blocks()
        blocks["gas_supply"] = GasSupply(
            lifetime_years=10,
            tariff=GasTariff(rate_type="flat", flat_rate=0.05, monthly_service_charge=12.0),
        )
        blocks["thermal_storage"] = ThermalStorage(opex_per_kwh_th_yr=0.6)
        blocks["heat_pump"] = blocks["heat_pump"].model_copy(update={"opex_per_year": 150.0})
        blocks["ev"] = blocks["ev"].model_copy(update={"opex_per_year": 40.0})
        return blocks

    @staticmethod
    def _discounted(econ: dict[str, Any], column: str = "total") -> float:
        # The scenario's rate, not the rounded one in the report.
        r = (0.08 - 0.025) / 1.025
        return sum(row[column] / (1 + r) ** row["year"] for row in econ["cashflow_annual"])

    @pytest.mark.parametrize(
        "names",
        [
            ("diesel_generator",),
            ("pv",),
            ("battery",),
            ("wind_turbine",),
            ("grid",),
            ("ev",),
            ("heat_pump",),
            ("gas_supply",),
            ("gas_supply", "thermal_storage"),
            tuple(_ALL_COMPONENTS),
        ],
        ids=lambda names: "all" if len(names) > 2 else names[-1],
    )
    def test_every_component(self, names: tuple[str, ...]) -> None:
        blocks = self._blocks()
        _, econ = self._run({name: blocks[name] for name in names})

        assert self._discounted(econ) == pytest.approx(econ["npc"], abs=0.01)

    def test_fixed_purchases_are_those_in_the_report(self) -> None:
        from samba.compiler.constraints import fixed_purchases
        from samba.run_result.kpis import compute_kpis
        from samba.scenario.models import ThermalStorage

        blocks = self._blocks()
        blocks["thermal_storage"] = ThermalStorage(
            sizing="fixed",
            capacity_kwh_th=40.0,
            include_cooling_storage=True,
            cooling_capacity_kwh_th=10.0,
        )
        blocks["gas_supply"] = blocks["gas_supply"].model_copy(update={"capex": 2_500.0})
        blocks["heat_pump"] = blocks["heat_pump"].model_copy(update={"capex": 7_000.0})
        blocks["ev"] = blocks["ev"].model_copy(update={"capex": 900.0})
        blocks["grid"] = blocks["grid"].model_copy(update={"capex": 300.0})
        base = _make_scenario()
        inverter = base.components.inverter.model_copy(update={"capacity_kw": 5.0})
        components = base.components.model_copy(update=blocks | {"inverter": inverter})
        scenario = base.model_copy(update={"components": components})
        tanks = {"thermal_storage_heating_kwh_th": 40.0, "thermal_storage_cooling_kwh_th": 10.0}
        result = _dispatch_result(tanks, eload=np.full(8760, 5.0))
        _, economics, sizing = compute_kpis(scenario, result, _tariff_arrays())
        report = economics["investment"]

        costs = fixed_purchases(scenario)
        assert set(costs) == {"inverter", *_ALL_COMPONENTS}
        costs["gas_boiler"] = costs.pop("gas_supply")
        assert costs == {name: report[name] for name in costs}
        assert sizing["capital_cost"].sum() == pytest.approx(sum(costs.values()))

    def test_turbine_the_solver_left_out_is_not_replaced(self) -> None:
        wind = {"wind_turbine": self._blocks()["wind_turbine"]}
        _, built = self._run(wind)
        _, unbuilt = self._run(wind, wt_kw=0.0)

        # Two 450,000 turbines, renewed in year 20.
        r = (0.08 - 0.025) / 1.025
        assert built["npc"] - unbuilt["npc"] == pytest.approx(900_000 / (1 + r) ** 20, abs=0.01)
        assert "wind_turbine" not in unbuilt["replacement_schedule"]
        assert self._discounted(unbuilt) == pytest.approx(unbuilt["npc"], abs=0.01)

    def test_with_incentive(self) -> None:
        _, econ = self._run(self._blocks(), re_incentive_rate=0.3)

        assert self._discounted(econ) == pytest.approx(econ["npc"], abs=0.01)

    def test_with_grid_price_escalation(self) -> None:
        _, econ = self._run(self._blocks(), grid_escalation_rate=0.03)

        assert self._discounted(econ) == pytest.approx(econ["npc"], abs=0.01)

    def test_operating_cost_includes_gas(self) -> None:
        gas = self._blocks()["gas_supply"]
        with_gas, _ = self._run({"gas_supply": gas})
        without, _ = self._run({})

        # Boiler O&M, 2 kW of gas at 0.05 all year, and twelve service charges.
        assert with_gas["operating_cost"] - without["operating_cost"] == pytest.approx(
            100 + 8760 * 2 * 0.05 + 12 * 12, abs=0.001
        )


# ===========================================================================
# samba.run_result.reader — RunResult round-trip
# ===========================================================================


class TestRunResultRoundTrip:
    """Write result artifacts to a temp dir and load them back."""

    def test_load_result_round_trip(self, tmp_path: Path) -> None:
        from samba.run_result.kpis import compute_kpis
        from samba.run_result.reader import RunResult, load_result
        from samba.run_result.writer import (
            write_dispatch,
            write_economics,
            write_kpis,
            write_sizing,
        )

        scenario = _make_scenario()
        caps = {"pv_kw": 50.0, "battery_kwh": 100.0, "inverter_kw": 40.0}
        dr = _dispatch_result(caps, eload=np.full(8760, 5.0))
        kpis, econ, sizing = compute_kpis(scenario, dr, _tariff_arrays())

        # Write artifacts
        write_dispatch(tmp_path, dr.dispatch)
        write_kpis(tmp_path, kpis)
        write_economics(tmp_path, econ)
        write_sizing(tmp_path, sizing)

        # Load back
        result = load_result(tmp_path)
        assert isinstance(result, RunResult)
        assert result.kpis["npc"] == pytest.approx(kpis["npc"])
        assert result.npc == pytest.approx(kpis["npc"])
        assert result.lcoe == pytest.approx(kpis["lcoe"])
        assert len(result.dispatch) == 8760
        assert len(result.sizing) == len(sizing)

    def test_load_result_missing_files(self, tmp_path: Path) -> None:
        from samba.run_result.reader import RunResult, load_result

        result = load_result(tmp_path)
        assert isinstance(result, RunResult)
        assert result.kpis == {}
        assert result.metadata == {}
        assert result.dispatch.empty

    def test_load_result_not_found(self) -> None:
        from samba.run_result.reader import load_result

        with pytest.raises(FileNotFoundError):
            load_result("/no/such/dir_xyz_789")


# ---------------------------------------------------------------------------
# V2G revenue
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flows", "exported_by_ev"),
    [
        pytest.param({"grid_sell": 0.0}, 0.0, id="nothing exported"),
        pytest.param({"grid_sell": 4.0}, 4.0, id="EV is the only supply"),
        pytest.param({"grid_sell": 4.0, "inverter_dc_to_ac": 15.0}, 1.0, id="shared with PV"),
        pytest.param({"grid_sell": 4.0, "dg_gen": 5.0}, 2.0, id="shared with diesel"),
        pytest.param({"grid_sell": 4.0, "grid_buy": 5.0}, 2.0, id="shared with grid import"),
        pytest.param({"grid_sell": 4.0, "unmet_load": 5.0}, 2.0, id="shared with unmet load"),
        pytest.param(
            {"grid_sell": 4.0, "inverter_dc_to_ac": 15.0, "ev_discharge_kw": 0.0},
            0.0,
            id="PV only",
        ),
    ],
)
def test_v2g_revenue_is_the_ev_share_of_exports(
    flows: dict[str, float], exported_by_ev: float
) -> None:
    from samba.run_result.kpis import _ev_v2g_revenue

    hour = np.arange(8760) == 12
    dispatch = _dispatch_df(
        **{k: np.where(hour, v, 0.0) for k, v in ({"ev_discharge_kw": 5.0} | flows).items()}
    )
    csell = np.where(hour, 0.25, 9.0)
    assert _ev_v2g_revenue(dispatch, csell) == pytest.approx(exported_by_ev * 0.25)
