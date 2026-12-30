import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

import { ApiError } from "@/api/client";
import type { JobRecord } from "@/api/types";
import { useResultsStore } from "@/stores/results";

const getJobMock = vi.fn();
const fetchArtifactMock = vi.fn();

vi.mock("@/api/jobs", () => ({
  getJob: (...args: unknown[]) => getJobMock(...args),
}));

vi.mock("@/api/artifacts", () => ({
  fetchArtifact: (...args: unknown[]) => fetchArtifactMock(...args),
}));

function job(runId: string, status: JobRecord["status"]): JobRecord {
  return { run_id: runId, status, submitted_at: "2026-01-01T00:00:00Z", artifacts: ["kpis.json"] };
}

/** A promise the test settles by hand, to choose the order responses arrive in. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** Artifact contents in which `mark` identifies the run they belong to. */
function artifact(filename: string, mark: number): Blob {
  if (filename === "kpis.json") return new Blob([JSON.stringify({ npc: mark })]);
  if (filename === "dispatch.csv") return new Blob([`timestamp,pv_gen,eload\n2026-01-01 00:00,${mark},2\n`]);
  if (filename === "sizing.csv") return new Blob([`component,capacity,unit,count,capital_cost\npv,${mark},kW,1,1\n`]);
  return new Blob([JSON.stringify({ cashflow_annual: [{ year: 0, total: mark }] })]);
}

describe("results store", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setActivePinia(createPinia());
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("loads completed run and fetches artifacts", async () => {
    getJobMock.mockResolvedValue({
      run_id: "r1",
      status: "completed",
      submitted_at: "2026-01-01T00:00:00Z",
      started_at: null,
      completed_at: null,
      progress_pct: 100,
      error: null,
      artifacts: ["kpis.json", "dispatch.csv", "economics.json"],
    });

    fetchArtifactMock.mockImplementation(async (_runId: string, filename: string) => {
      if (filename === "kpis.json") {
        return new Blob([
          JSON.stringify({
            kpi_contract_version: "2.1",
            npc: 1000,
            lcoe: 0.1,
            lpsp: 0,
            renewable_fraction: 0.6,
            total_emissions_kg: 10,
          }),
        ]);
      }
      if (filename === "dispatch.csv") {
        return new Blob(["timestamp,pv_gen,eload\n2026-01-01 00:00,1,2\n"]);
      }
      return new Blob([JSON.stringify({ cashflow_annual: [] })]);
    });

    const store = useResultsStore();
    await store.loadResult("r1");

    expect(store.kpis?.npc).toBe(1000);
    expect(store.dispatch?.timestamps.length).toBe(1);
    expect(store.cashflows).toEqual([]);
  });

  it("stops polling on failed status", async () => {
    getJobMock.mockResolvedValue({
      run_id: "r2",
      status: "failed",
      submitted_at: "2026-01-01T00:00:00Z",
      started_at: null,
      completed_at: null,
      progress_pct: 20,
      error: "failed",
      artifacts: [],
    });

    const store = useResultsStore();
    await store.loadResult("r2");
    expect(store.pollingActive).toBe(false);
  });

  it("drops a job response that arrives after another run was opened", async () => {
    const first = deferred<JobRecord>();
    getJobMock.mockImplementation((runId: string) =>
      runId === "r1" ? first.promise : Promise.resolve(job("r2", "failed")),
    );
    const store = useResultsStore();

    const loadingFirst = store.loadResult("r1");
    await store.loadResult("r2");
    first.resolve(job("r1", "completed"));
    await loadingFirst;

    expect(store.job?.run_id).toBe("r2");
    expect(fetchArtifactMock).not.toHaveBeenCalled();
  });

  it.each(["kpis.json", "dispatch.csv", "economics.json", "sizing.csv"])(
    "drops a %s that arrives after another run was opened",
    async (late) => {
      const first = deferred<Blob>();
      getJobMock.mockImplementation(async (runId: string) => job(runId, "completed"));
      fetchArtifactMock.mockImplementation((runId: string, filename: string) =>
        runId === "r1" && filename === late
          ? first.promise
          : Promise.resolve(artifact(filename, runId === "r1" ? 111 : 222)),
      );
      const store = useResultsStore();
      const shown = () =>
        JSON.stringify([store.kpis, store.dispatch, store.monthlySummary, store.cashflows, store.sizing]);

      const loadingFirst = store.loadResult("r1");
      await vi.waitFor(() => expect(fetchArtifactMock).toHaveBeenCalledWith("r1", late));
      await store.loadResult("r2");
      const second = shown();
      expect(second).toContain("222");
      first.resolve(artifact(late, 111));
      await loadingFirst;

      expect(shown()).toBe(second);
    },
  );

  it("cancels the previous run's next poll when another run is opened", async () => {
    vi.useFakeTimers();
    getJobMock.mockImplementation(async (runId: string) => job(runId, runId === "r1" ? "running" : "failed"));
    const store = useResultsStore();
    await store.loadResult("r1");

    await store.loadResult("r2");
    await vi.advanceTimersByTimeAsync(10_000);

    expect(getJobMock.mock.calls).toEqual([["r1"], ["r2"]]);
    expect(store.job?.run_id).toBe("r2");
  });

  it("drops an error that arrives after another run was opened", async () => {
    const first = deferred<JobRecord>();
    getJobMock.mockImplementation((runId: string) =>
      runId === "r1" ? first.promise : Promise.resolve(job("r2", "failed")),
    );
    const store = useResultsStore();

    const loadingFirst = store.loadResult("r1");
    await store.loadResult("r2");
    first.reject(new TypeError("Failed to fetch"));
    await loadingFirst;

    expect(store.error).toBeNull();
    expect(store.job?.run_id).toBe("r2");
  });

  it("does not show the previous run while the next one loads or after it fails to", async () => {
    getJobMock.mockResolvedValueOnce(job("r1", "failed"));
    const store = useResultsStore();
    await store.loadResult("r1");

    const second = deferred<JobRecord>();
    getJobMock.mockReturnValueOnce(second.promise);
    const loadingSecond = store.loadResult("r2");
    expect(store.job).toBeNull();

    second.reject(new TypeError("Failed to fetch"));
    await expect(loadingSecond).resolves.toBeUndefined();
    expect(store.job).toBeNull();
    expect(store.error).toBe("Could not load run r2: Failed to fetch");
  });

  it("does not start polling when the page was left while the run was loading", async () => {
    vi.useFakeTimers();
    const first = deferred<JobRecord>();
    getJobMock.mockReturnValue(first.promise);
    const store = useResultsStore();

    const loading = store.loadResult("r1");
    store.stopPolling();
    first.resolve(job("r1", "running"));
    await loading;
    await vi.advanceTimersByTimeAsync(10_000);

    expect(store.pollingActive).toBe(false);
    expect(getJobMock).toHaveBeenCalledTimes(1);
  });

  it("stops polling and says so when the backend no longer has the run", async () => {
    vi.useFakeTimers();
    getJobMock.mockResolvedValueOnce(job("r1", "running"));
    const store = useResultsStore();
    await store.loadResult("r1");
    expect(store.pollingActive).toBe(true);

    getJobMock.mockRejectedValue(new ApiError(404, null));
    await vi.advanceTimersByTimeAsync(10_000);

    expect(getJobMock).toHaveBeenCalledTimes(2);
    expect(store.pollingActive).toBe(false);
    expect(store.job).toBeNull();
    expect(store.error).toBe("Run r1 was not found on the backend.");
  });

  it("reports a failed poll, keeps polling, and clears the error once it recovers", async () => {
    vi.useFakeTimers();
    getJobMock.mockResolvedValueOnce(job("r1", "running"));
    const store = useResultsStore();
    await store.loadResult("r1");

    getJobMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await vi.advanceTimersByTimeAsync(2_000);
    expect(store.error).toBe("Could not refresh run r1, retrying: Failed to fetch");
    expect(store.pollingActive).toBe(true);

    getJobMock.mockResolvedValueOnce(job("r1", "failed"));
    await vi.advanceTimersByTimeAsync(2_000);
    expect(store.error).toBeNull();
    expect(store.job?.status).toBe("failed");
    expect(store.pollingActive).toBe(false);
  });

  it("waits for a slow poll before sending the next, so an old status cannot overwrite a newer one", async () => {
    vi.useFakeTimers();
    getJobMock.mockResolvedValueOnce(job("r1", "running"));
    const store = useResultsStore();
    await store.loadResult("r1");

    const slow = deferred<JobRecord>();
    getJobMock.mockReturnValueOnce(slow.promise).mockResolvedValue(job("r1", "failed"));
    await vi.advanceTimersByTimeAsync(6_000);
    expect(getJobMock).toHaveBeenCalledTimes(2);

    slow.resolve(job("r1", "running"));
    await vi.advanceTimersByTimeAsync(2_000);
    expect(store.job?.status).toBe("failed");
  });

  it("reports an artifact that cannot be fetched instead of rejecting", async () => {
    getJobMock.mockResolvedValue(job("r1", "completed"));
    fetchArtifactMock.mockRejectedValue(new ApiError(500, null));
    const store = useResultsStore();

    await expect(store.loadResult("r1")).resolves.toBeUndefined();

    expect(store.error).toBe("Could not load the results of run r1: API request failed with status 500");
    expect(store.loadingArtifacts).toBe(false);
    expect(store.availableArtifacts).toEqual(["kpis.json"]);
  });
});
