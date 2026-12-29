import { beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";

import ComponentCard from "@/components/scenario/ComponentCard.vue";
import { useScenarioStore } from "@/stores/scenario";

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
});
