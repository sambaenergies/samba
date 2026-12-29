import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import type { KpiSummary } from "@/api/types";
import KpiGrid from "@/components/results/KpiGrid.vue";

function shown(kpis: Partial<KpiSummary>): string[] {
  const wrapper = mount(KpiGrid, { props: { kpis: kpis as KpiSummary } });
  return wrapper
    .findAll("p.text-2xl")
    .map((p) => p.text())
    .slice(2, 4);
}

describe("KpiGrid renewable shares", () => {
  it("shows the share of use and the share including sales", () => {
    const kpis = { renewable_fraction: 0.34, renewable_fraction_with_sales: 0.52 };
    expect(shown(kpis)).toEqual(["34%", "52%"]);
  });
});
