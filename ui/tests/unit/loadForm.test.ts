import { beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";

import LoadForm from "@/components/scenario/LoadForm.vue";
import { useScenarioStore } from "@/stores/scenario";

describe("LoadForm", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("drops the fields the new source does not use", async () => {
    const { draft } = useScenarioStore();
    Object.assign(draft.load, { daily_profile: Array(24).fill(1) });
    const wrapper = mount(LoadForm);
    const source = wrapper.find("#load-source");

    await source.setValue("generic_annual_total");
    expect(draft.load).toMatchObject({ csv_path: null, daily_profile: null });
    expect(wrapper.find("#load-csv").exists()).toBe(false);

    await wrapper.find("#load-annual").setValue("5000");
    await wrapper.find("#load-peak-month").setValue("July");
    expect(draft.load).toMatchObject({ annual_kwh: 5000, peak_month: "July" });

    await source.setValue("template");
    expect(draft.load).toMatchObject({ annual_kwh: 5000, peak_month: "January" });
    await wrapper.find("#load-template").setValue("commercial");
    expect(draft.load.template_name).toBe("commercial");

    await source.setValue("monthly_hourly_average");
    expect(draft.load).toMatchObject({ annual_kwh: null, template_name: null });
    expect(wrapper.find("#load-csv").exists()).toBe(true);
  });

  it.each(["monthly_total", "generic_monthly"])("takes 12 monthly totals for %s", async (source) => {
    const { draft } = useScenarioStore();
    const wrapper = mount(LoadForm);
    await wrapper.find("#load-source").setValue(source);
    const months = wrapper.findAll("fieldset input");
    expect(months).toHaveLength(12);

    await months[1].setValue("200");
    expect(draft.load.monthly_peak).toEqual([null, 200, ...Array(10).fill(null)]);
    await months[1].setValue("");
    expect(draft.load.monthly_peak).toEqual(Array(12).fill(null));

    await wrapper.find("#load-source").setValue("generic");
    expect(draft.load.monthly_peak).toBeNull();
  });
});
