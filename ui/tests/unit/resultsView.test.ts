import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises, mount } from "@vue/test-utils";

import ResultsView from "@/views/ResultsView.vue";

const getJobMock = vi.fn();

vi.mock("@/api/jobs", () => ({
  getJob: (...args: unknown[]) => getJobMock(...args),
}));

describe("ResultsView", () => {
  let pinia: ReturnType<typeof createPinia>;

  beforeEach(() => {
    vi.clearAllMocks();
    pinia = createPinia();
    setActivePinia(pinia);
  });

  function mountView(runId: string) {
    return mount(ResultsView, { props: { runId }, global: { plugins: [pinia], stubs: { RouterLink: true } } });
  }

  it("shows the error, not a running solver, when the run cannot be loaded", async () => {
    getJobMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const wrapper = mountView("r1");
    await flushPromises();

    expect(wrapper.find('[role="alert"]').text()).toBe("Could not load run r1: Failed to fetch");
    expect(wrapper.text()).not.toContain("Solver running");
    expect(wrapper.text()).not.toContain("loading");
    wrapper.unmount();
  });

  it("loads the new run when the route changes to another run id", async () => {
    getJobMock.mockImplementation(async (runId: string) => ({ run_id: runId, status: "failed", error: `${runId} broke` }));
    const wrapper = mountView("r1");
    await flushPromises();
    expect(wrapper.text()).toContain("r1 broke");

    await wrapper.setProps({ runId: "r2" });
    await flushPromises();

    expect(wrapper.text()).toContain("r2 broke");
    expect(wrapper.text()).not.toContain("r1 broke");
    wrapper.unmount();
  });
});
