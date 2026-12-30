import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

import { beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";

import ComponentCard from "@/components/scenario/ComponentCard.vue";
import { TURBINE_MODELS } from "@/components/scenario/componentFields";
import { useScenarioStore } from "@/stores/scenario";

// Missing when ui/ is built on its own, with no repo around it (the ui-external CI job).
const windBuilder = resolve(__dirname, "../../../samba/compiler/builders/wind.py");

describe("ComponentCard", () => {
  let pinia: ReturnType<typeof createPinia>;

  beforeEach(() => {
    pinia = createPinia();
    setActivePinia(pinia);
  });

  it("toggles enabled state", async () => {
    const store = useScenarioStore();
    store.draft.components.pv!.enabled = true;

    const wrapper = mount(ComponentCard, {
      props: { name: "pv" },
      global: {
        plugins: [pinia],
      },
    });

    const toggle = wrapper.find('input[type="checkbox"]');
    await toggle.setValue(false);
    expect(store.draft.components.pv!.enabled).toBe(false);
  });

  it("renders schema fields for the component", () => {
    const store = useScenarioStore();
    store.draft.components.pv!.enabled = true;

    const wrapper = mount(ComponentCard, {
      props: { name: "pv" },
      global: { plugins: [pinia] },
    });

    // PV exposes a module_type select with the real enum options.
    const options = wrapper.findAll("option").map((o) => o.text());
    expect(options).toContain("monofacial");
    expect(options).toContain("bifacial");
  });

  it("offers a component the scenario leaves out as off, and adds it when switched on", async () => {
    const store = useScenarioStore();
    store.draft.components.grid = null;

    const wrapper = mount(ComponentCard, {
      props: { name: "grid" },
      global: { plugins: [pinia] },
    });

    const toggle = wrapper.find('input[type="checkbox"]');
    expect((toggle.element as HTMLInputElement).checked).toBe(false);
    expect(store.draft.components.grid).toBeNull();

    await toggle.setValue(true);
    expect(store.draft.components.grid).toMatchObject({ enabled: true, capacity_kw: 100 });
    expect(wrapper.findAll('input[type="number"]').length).toBeGreaterThan(0);
  });

  it("offers the bundled turbine models as a list and starts from one of them", async () => {
    const store = useScenarioStore();
    const wrapper = mount(ComponentCard, {
      props: { name: "wind_turbine" },
      global: { plugins: [pinia] },
    });
    await wrapper.find('input[type="checkbox"]').setValue(true);

    const select = wrapper.find("select");
    expect(wrapper.find(`label[for="${select.attributes("id")}"]`).text()).toBe("Turbine model");
    expect(select.findAll("option").map((o) => o.text())).toEqual([...TURBINE_MODELS]);
    expect(TURBINE_MODELS).toContain(store.draft.components.wind_turbine?.turbine_model);
  });

  it("shows an imported model that is not in the list without changing it", () => {
    const store = useScenarioStore();
    Object.assign(store.draft.components.wind_turbine!, { enabled: true, turbine_model: "my_turbine" });
    const wrapper = mount(ComponentCard, {
      props: { name: "wind_turbine" },
      global: { plugins: [pinia] },
    });

    const shown = wrapper.find("select").element as HTMLSelectElement;
    expect(shown.selectedOptions[0]?.text).toBe("my_turbine (not available)");
    expect(store.draft.components.wind_turbine?.turbine_model).toBe("my_turbine");
  });

  it.skipIf(!existsSync(windBuilder))("lists exactly the turbine models the backend knows", () => {
    const specs = /^_TURBINE_SPECS[^{]*\{\n([\s\S]*?)^\}/m.exec(readFileSync(windBuilder, "utf-8"))?.[1] ?? "";
    const known = [...specs.matchAll(/^ {4}"([^"]+)": \{/gm)].map((match) => match[1]);

    expect([...TURBINE_MODELS].sort()).toEqual(known.sort());
  });

  it("fixes the thermal storage size when a capacity is entered and frees it when cleared", async () => {
    const store = useScenarioStore();
    const wrapper = mount(ComponentCard, {
      props: { name: "thermal_storage" },
      global: { plugins: [pinia] },
    });
    await wrapper.find('input[type="checkbox"]').setValue(true);
    const capacity = wrapper.find("#thermal_storage-capacity_kwh_th");

    await capacity.setValue("40");
    expect(store.draft.components.thermal_storage).toMatchObject({ capacity_kwh_th: 40, sizing: "fixed" });
    // The backend also needs the cold tank's size when the sizing is fixed.
    expect(wrapper.find("#thermal_storage-cooling_capacity_kwh_th").exists()).toBe(true);

    await capacity.setValue("");
    expect(store.draft.components.thermal_storage).toMatchObject({ capacity_kwh_th: null, sizing: "investment" });
  });
});
