import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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

  afterEach(() => {
    vi.useRealTimers();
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

  it("shows the warning of a run that ran out of time, and none otherwise", async () => {
    getJobMock.mockImplementation(async (runId: string) => ({
      run_id: runId,
      status: "completed",
      warning: runId === "r1" ? "The solver reached its time limit." : null,
    }));
    const wrapper = mountView("r1");
    await flushPromises();
    expect(wrapper.find(".bg-amber-50").text()).toBe("The solver reached its time limit.");

    await wrapper.setProps({ runId: "r2" });
    await flushPromises();
    expect(wrapper.find(".bg-amber-50").exists()).toBe(false);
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

  it("stops polling when the page is left", async () => {
    vi.useFakeTimers();
    getJobMock.mockResolvedValue({ run_id: "r1", status: "running" });
    const wrapper = mountView("r1");
    await vi.advanceTimersByTimeAsync(2_000);
    expect(getJobMock).toHaveBeenCalledTimes(2);

    wrapper.unmount();
    await vi.advanceTimersByTimeAsync(10_000);

    expect(getJobMock).toHaveBeenCalledTimes(2);
  });

  it("offers a retry when the run cannot be loaded, and loads it on click", async () => {
    getJobMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const wrapper = mountView("r1");
    await flushPromises();

    getJobMock.mockResolvedValue({ run_id: "r1", status: "failed", error: "r1 broke" });
    await wrapper.find("button").trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("r1 broke");
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
    expect(wrapper.find("button").exists()).toBe(false);
    wrapper.unmount();
  });

  it("offers no retry while a failed poll is already being retried", async () => {
    vi.useFakeTimers();
    getJobMock.mockResolvedValueOnce({ run_id: "r1", status: "running" });
    getJobMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const wrapper = mountView("r1");
    await vi.advanceTimersByTimeAsync(2_000);

    expect(wrapper.find('[role="alert"]').text()).toContain("retrying");
    expect(wrapper.find("button").exists()).toBe(false);
    wrapper.unmount();
  });
});
