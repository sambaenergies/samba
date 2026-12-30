import { existsSync, readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

import { useJobsStore } from "@/stores/jobs";
import { useScenarioStore } from "@/stores/scenario";
import resolvedExamples from "../fixtures/examples.resolved.json";

const submitJobMock = vi.fn();

vi.mock("@/api/validate", () => ({
  validateScenario: vi.fn(async () => ({ valid: true, errors: [] })),
}));

vi.mock("@/api/jobs", () => ({
  submitJob: (...args: unknown[]) => submitJobMock(...args),
  listJobs: vi.fn(async () => []),
  deleteJob: vi.fn(),
}));

// Missing when ui/ is built on its own, with no repo around it (the ui-external CI job).
const examplesDir = resolve(__dirname, "../../../examples");
const exampleEntries = existsSync(examplesDir)
  ? readdirSync(examplesDir)
      .filter((name) => name.endsWith(".yaml"))
      .map((name) => [name, readFileSync(resolve(examplesDir, name), "utf-8")] as const)
  : [];

// What the backend itself resolves each example to. After changing an example
// or a schema default, regenerate from the repo root with:
//   uv run python -c "import json,pathlib; from samba.scenario.loader import load_scenario; print(json.dumps({p.name: load_scenario(p).model_dump(mode='json') for p in sorted(pathlib.Path('examples').glob('*.yaml'))}, indent=1))" > ui/tests/fixtures/examples.resolved.json
const backendResolved = resolvedExamples as Record<string, unknown>;

/** Import YAML, press Run, and return the JSON the backend would receive. */
async function submittedFrom(yaml: string) {
  await useScenarioStore().importYaml(yaml);
  await useJobsStore().submitCurrent();
  return JSON.parse(JSON.stringify(submitJobMock.mock.lastCall?.[0]));
}

describe("YAML import", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    submitJobMock.mockResolvedValue({ run_id: "r1" });
    setActivePinia(createPinia());
  });

  describe.skipIf(exampleEntries.length === 0)("shipped examples", () => {
    it("has a backend-resolved fixture for every example", () => {
      expect(exampleEntries.map(([name]) => name).sort()).toEqual(Object.keys(backendResolved).sort());
    });

    it.each(exampleEntries)("submits %s as the backend resolves it", async (name, text) => {
      expect(await submittedFrom(text)).toEqual(backendResolved[name]);
    });
  });

  it("drops load fields the source does not use, which no input would show", async () => {
    // The 6.0.0 UI kept csv_path and annual_kwh when the source changed, and exported them.
    const leftovers = {
      csv_path: "load.csv",
      annual_kwh: 4000,
      template_name: "residential",
      monthly_peak: Array(12).fill(1),
      daily_profile: Array(24).fill(1),
    };
    const { load } = await submittedFrom(JSON.stringify({ load: { source: "generic", scale_factor: 2, ...leftovers } }));
    expect(load).toMatchObject({ source: "generic", scale_factor: 2 });
    for (const field of Object.keys(leftovers)) {
      expect(load[field]).toBeNull();
    }

    const csv = await submittedFrom("load: {source: hourly_csv, csv_path: load.csv, peak_month: July}");
    expect(csv.load).toMatchObject({ csv_path: "load.csv", peak_month: "January" });
  });

  it("fills gaps in an imported section with the schema defaults", async () => {
    const sent = await submittedFrom(
      "components: {inverter: {capex_per_kw: 1}, grid: {capacity_kw: 5}, pv: {capex_per_kw: 2}}",
    );
    expect(sent.components.grid).toMatchObject({ enabled: true, capacity_kw: 5, emission_factor_kg_per_kwh: 0 });
    expect(sent.components.pv).toMatchObject({ enabled: true, tilt_deg: 20, opex_per_kw_yr: 0 });
    expect(sent.constraints.max_lpsp).toBe(0);
  });

  it("fills gaps inside list entries", async () => {
    const sent = await submittedFrom(
      "tariff: {buy: {type: tou, tou_schedule: [{name: all, hours: [0], rate_per_kwh: 0.1, weekend: false}]}}",
    );
    expect(sent.tariff.buy.tou_schedule[0]).toMatchObject({ weekday: true, weekend: false });
    expect(sent.tariff.buy.tou_schedule[0].months).toHaveLength(12);
  });

  it("keeps components the file leaves out absent", async () => {
    const sent = await submittedFrom("components: {inverter: {capex_per_kw: 1}, battery: null}");
    expect(sent.components).toMatchObject({ pv: null, battery: null, diesel_generator: null, grid: null });
  });

  it("does not invent values for required fields the file leaves out", async () => {
    const sent = await submittedFrom("project: {name: Partial}\nlocation:\ntariff: {}\n");
    expect(sent.project).not.toHaveProperty("discount_rate_nominal");
    expect(sent.location).toEqual({ altitude_m: 0 });
    expect(sent.weather).not.toHaveProperty("source");
    expect(sent.components.inverter).not.toHaveProperty("capex_per_kw");
    expect(sent.tariff.buy).not.toHaveProperty("type");
  });

  it("keeps keys it does not know, so the backend can report them", async () => {
    const sent = await submittedFrom("extra_top: 1\nproject: {name: X, typo_field: 2}\n");
    expect(sent.extra_top).toBe(1);
    expect(sent.project.typo_field).toBe(2);
  });

  it("reads YAML 1.1 booleans and merge keys as the backend does, and exports them back", async () => {
    const store = useScenarioStore();
    const sent = await submittedFrom(
      "project: {name: 'no'}\ncomponents:\n  inverter: &c {capex_per_kw: 1}\n  pv: {<<: *c, enabled: off}\n",
    );
    expect(sent.components.pv).toMatchObject({ capex_per_kw: 1, enabled: false });
    expect(store.exportYaml()).toMatch(/name: ['"]no['"]/);
  });

  it("keeps an infinite tier limit on export and sends it as null", async () => {
    const sent = await submittedFrom(
      "components: {gas_supply: {tariff: {rate_type: tiered, tiered_limits_kwh_th: [500, .inf]}}}\n",
    );
    expect(JSON.stringify(sent.components.gas_supply)).toContain('"tiered_limits_kwh_th":[500,null]');
    expect(useScenarioStore().exportYaml()).toContain("- .inf");
  });

  it("does not rewrite an unquoted date, and quotes it on export", async () => {
    const sent = await submittedFrom("project: {name: 2026-01-01}\n");
    expect(sent.project.name).toBe("2026-01-01");
    expect(useScenarioStore().exportYaml()).toMatch(/name: ['"]2026-01-01['"]/);
  });

  it("keeps an explicit null where the schema has a default", async () => {
    // The backend rejects these; replacing them would hide that.
    const sent = await submittedFrom("constraints: null\nproject: {year: null}\n");
    expect(sent.constraints).toBeNull();
    expect(sent.project.year).toBeNull();
  });
});
