<script setup lang="ts">
import { computed } from "vue";

import type { ScenarioDraft } from "@/api/types";
import { useScenarioStore } from "@/stores/scenario";
import { toNumberOrNull } from "@/utils/forms";

const scenario = useScenarioStore();

type Load = ScenarioDraft["load"];
type SourceField = "csv_path" | "monthly_peak" | "annual_kwh" | "template_name" | "peak_month";

// The fields each source uses. The backend rejects the others.
const SOURCE_FIELDS: Record<Load["source"], readonly SourceField[]> = {
  hourly_csv: ["csv_path"],
  daily_csv: ["csv_path"],
  monthly_total: ["monthly_peak"],
  monthly_hourly_average: ["csv_path"],
  annual_hourly_average: ["csv_path"],
  annual_daily_average: ["csv_path"],
  generic_monthly: ["monthly_peak", "peak_month"],
  generic_annual: ["peak_month"],
  generic_annual_total: ["annual_kwh", "peak_month"],
  generic: ["peak_month"],
  template: ["template_name", "annual_kwh"],
};
const TEMPLATES: readonly NonNullable<Load["template_name"]>[] = ["residential", "commercial", "industrial"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const uses = (field: SourceField) => SOURCE_FIELDS[scenario.draft.load.source]?.includes(field) ?? false;

/** Drop what the new source does not use, or the backend rejects the scenario. */
function clearUnusedFields() {
  const load = scenario.draft.load;
  load.daily_profile = null;
  if (!uses("csv_path")) load.csv_path = null;
  if (!uses("monthly_peak")) load.monthly_peak = null;
  if (!uses("annual_kwh")) load.annual_kwh = null;
  if (!uses("template_name")) load.template_name = null;
  if (!uses("peak_month")) load.peak_month = "January";
}

function setMonth(index: number, event: Event) {
  // A month left blank stays null, which the backend reports as missing.
  const months: (number | null)[] = scenario.draft.load.monthly_peak ?? MONTHS.map(() => null);
  scenario.draft.load.monthly_peak = months.map((kwh, i) => (i === index ? toNumberOrNull(event) : kwh)) as number[];
}

const thermalEnabled = computed({
  get: () => scenario.draft.load.thermal?.enabled ?? false,
  set: (v: boolean) => {
    if (!scenario.draft.load.thermal) {
      scenario.draft.load.thermal = {
        enabled: v,
        source: "degree_day",
        building_ua_kw_per_k: 0.5,
        heating_setpoint_c: 20.0,
        cooling_setpoint_c: 26.0,
        distribution_efficiency: 0.95,
      };
    } else {
      scenario.draft.load.thermal.enabled = v;
    }
  },
});
</script>

<template>
  <section id="load" class="card space-y-4">
    <h2 class="text-lg font-semibold">Load</h2>

    <div class="grid grid-cols-2 gap-3">
      <div>
        <label class="mb-1 block text-sm font-medium" for="load-source">Source</label>
        <select
          id="load-source"
          v-model="scenario.draft.load.source"
          class="w-full rounded-md border border-slate-300 px-3 py-2"
          @change="clearUnusedFields"
        >
          <option v-for="(_, src) in SOURCE_FIELDS" :key="src" :value="src">{{ src }}</option>
        </select>
      </div>
      <div>
        <label class="mb-1 block text-sm font-medium" for="load-scale">Scale factor</label>
        <input
          id="load-scale"
          v-model.number="scenario.draft.load.scale_factor"
          type="number"
          min="0"
          step="0.1"
          class="w-full rounded-md border border-slate-300 px-3 py-2"
        />
      </div>
      <div v-if="uses('csv_path')" class="col-span-2">
        <label class="mb-1 block text-sm font-medium" for="load-csv">CSV path</label>
        <input
          id="load-csv"
          v-model="scenario.draft.load.csv_path"
          class="w-full rounded-md border border-slate-300 px-3 py-2"
          placeholder="content/load_residential_8760.csv"
        />
      </div>
      <div v-if="uses('annual_kwh')">
        <label class="mb-1 block text-sm font-medium" for="load-annual">Annual energy (kWh)</label>
        <input
          id="load-annual"
          :value="scenario.draft.load.annual_kwh"
          type="number"
          min="0"
          class="w-full rounded-md border border-slate-300 px-3 py-2"
          @input="scenario.draft.load.annual_kwh = toNumberOrNull($event)"
        />
      </div>
      <div v-if="uses('template_name')">
        <label class="mb-1 block text-sm font-medium" for="load-template">Template</label>
        <select
          id="load-template"
          v-model="scenario.draft.load.template_name"
          class="w-full rounded-md border border-slate-300 px-3 py-2"
        >
          <option v-for="name in TEMPLATES" :key="name" :value="name">{{ name }}</option>
        </select>
      </div>
      <div v-if="uses('peak_month')">
        <label class="mb-1 block text-sm font-medium" for="load-peak-month">Seasonal peak</label>
        <select
          id="load-peak-month"
          v-model="scenario.draft.load.peak_month"
          class="w-full rounded-md border border-slate-300 px-3 py-2"
        >
          <option value="January">January (winter)</option>
          <option value="July">July (summer)</option>
        </select>
      </div>
      <fieldset v-if="uses('monthly_peak')" class="col-span-2">
        <legend class="mb-1 text-sm font-medium">Monthly energy (kWh)</legend>
        <div class="grid grid-cols-6 gap-2">
          <label v-for="(month, index) in MONTHS" :key="month" class="text-xs">
            {{ month }}
            <input
              :value="scenario.draft.load.monthly_peak?.[index]"
              type="number"
              min="0"
              class="w-full rounded border border-slate-300 px-2 py-1"
              @input="setMonth(index, $event)"
            />
          </label>
        </div>
      </fieldset>
    </div>

    <div class="rounded-md border border-slate-200 p-3">
      <label class="inline-flex items-center gap-2 text-sm font-medium">
        <input v-model="thermalEnabled" type="checkbox" />
        <span>Thermal load (heating / cooling)</span>
      </label>

      <div v-if="thermalEnabled && scenario.draft.load.thermal" class="mt-3 grid grid-cols-2 gap-3">
        <div>
          <label class="mb-1 block text-xs font-medium">Source</label>
          <select
            v-model="scenario.draft.load.thermal.source"
            class="w-full rounded border border-slate-300 px-2 py-1"
          >
            <option value="degree_day">degree_day</option>
            <option value="csv">csv</option>
          </select>
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">Building UA (kW/K)</label>
          <input
            v-model.number="scenario.draft.load.thermal.building_ua_kw_per_k"
            type="number"
            min="0"
            step="0.1"
            class="w-full rounded border border-slate-300 px-2 py-1"
          />
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">Heating setpoint (°C)</label>
          <input
            v-model.number="scenario.draft.load.thermal.heating_setpoint_c"
            type="number"
            class="w-full rounded border border-slate-300 px-2 py-1"
          />
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">Cooling setpoint (°C)</label>
          <input
            v-model.number="scenario.draft.load.thermal.cooling_setpoint_c"
            type="number"
            class="w-full rounded border border-slate-300 px-2 py-1"
          />
        </div>
      </div>
    </div>
  </section>
</template>
