import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";

import { validateScenario } from "@/api/validate";
import { useScenarioStore } from "@/stores/scenario";
import EditorView from "@/views/EditorView.vue";

vi.mock("@/api/validate", () => ({ validateScenario: vi.fn() }));
vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }) }));

const HOURS = "Value error, tou_schedule has no rate for hours 1-23 on weekdays and weekends";
const MONTHS = "Value error, seasonal_schedule has no rate for months 2-12";

describe("editor validation errors", () => {
  let wrapper: VueWrapper;
  const scrolledTo: string[] = [];

  beforeEach(() => {
    setActivePinia(createPinia());
    scrolledTo.length = 0;
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolledTo.push(this.id);
    };
  });

  afterEach(() => wrapper.unmount());

  // The strings are what the backend sends for a tariff that has gaps.
  it.each([
    ["Tariff", "tariff", `tariff.buy: ${HOURS}`],
    ["Tariff", "tariff", `tariff.sell: ${HOURS}`],
    ["Components", "components", `components.gas_supply.tariff: ${MONTHS}`],
  ])("marks %s and jumps to #%s for %s", async (label, id, error) => {
    vi.mocked(validateScenario).mockResolvedValue({ valid: false, errors: [error] });
    wrapper = mount(EditorView, { attachTo: document.body });
    await useScenarioStore().validateNow();
    await flushPromises();

    const marked = wrapper.findAll("aside li button").filter((b) => /\d$/.test(b.text()));
    expect(marked.map((b) => b.text())).toEqual([`${label}1`]);

    const summary = wrapper.find('section[aria-live="polite"]');
    await summary.find("button").trigger("click");
    await summary.findAll("button")[1].trigger("click");
    expect(scrolledTo).toEqual([id]);
  });
});
