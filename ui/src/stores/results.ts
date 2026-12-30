import { defineStore } from "pinia";

import { fetchArtifact } from "@/api/artifacts";
import { ApiError } from "@/api/client";
import { getJob } from "@/api/jobs";
import type { CashflowRow, DispatchData, JobRecord, KpiSummary, MonthlyRow, SizingRow } from "@/api/types";
import { messageOf } from "@/utils/errors";
import { aggregateMonthlyFromDispatch, parseDispatchCsv } from "@/utils/parseCsv";
import { extractCashflows } from "@/utils/parseEconomics";
import { parseSizingCsv } from "@/utils/parseSizing";

const ARTIFACTS = [
  "scenario.yaml",
  "metadata.json",
  "kpis.json",
  "sizing.csv",
  "economics.json",
  "dispatch.csv",
  "dispatch.parquet",
  "tariff.parquet",
  "solver.log",
] as const;

// Like the jobs store, these actions never reject: a failed request becomes
// `error`, which the view renders. `loadId` changes whenever another run is
// opened or the page is left; a response that finds it changed is dropped.
export const useResultsStore = defineStore("results", {
  state: () => ({
    activeRunId: null as string | null,
    loadId: 0,
    job: null as JobRecord | null,
    error: null as string | null,
    pollingActive: false,
    kpis: null as KpiSummary | null,
    dispatch: null as DispatchData | null,
    cashflows: null as CashflowRow[] | null,
    monthlySummary: null as MonthlyRow[] | null,
    sizing: null as SizingRow[] | null,
    availableArtifacts: [] as string[],
    loadingArtifacts: false,
    pollingTimer: null as ReturnType<typeof setTimeout> | null,
  }),
  actions: {
    resetData() {
      this.kpis = null;
      this.dispatch = null;
      this.cashflows = null;
      this.monthlySummary = null;
      this.sizing = null;
      this.availableArtifacts = [];
    },
    async loadResult(runId: string) {
      this.stopPolling();
      this.activeRunId = runId;
      this.job = null;
      this.error = null;
      this.loadingArtifacts = false;
      this.resetData();
      await this.refreshJob(runId);
    },
    /** Fetch the run's status, then its artifacts once completed, or poll again while it is unfinished. */
    async refreshJob(runId: string) {
      const loadId = this.loadId;
      let job: JobRecord;
      try {
        job = await getJob(runId);
      } catch (error) {
        if (loadId !== this.loadId) {
          return;
        }
        if (error instanceof ApiError && error.status === 404) {
          this.stopPolling();
          this.job = null;
          this.error = `Run ${runId} was not found on the backend.`;
        } else if (this.pollingActive) {
          this.error = `Could not refresh run ${runId}, retrying: ${messageOf(error)}`;
          this.schedulePoll(runId);
        } else {
          this.error = `Could not load run ${runId}: ${messageOf(error)}`;
        }
        return;
      }
      if (loadId !== this.loadId) {
        return;
      }

      this.job = job;
      this.error = null;
      if (job.status === "pending" || job.status === "running") {
        this.schedulePoll(runId);
        return;
      }
      this.stopPolling();
      if (job.status === "completed") {
        await this.fetchArtifacts(runId);
      }
    },
    // One request at a time: the next poll is only scheduled once the last has answered.
    schedulePoll(runId: string) {
      this.pollingActive = true;
      this.pollingTimer = setTimeout(() => {
        void this.refreshJob(runId);
      }, 2_000);
    },
    /** Stop polling and drop any response still on its way. */
    stopPolling() {
      this.loadId += 1;
      this.pollingActive = false;
      if (this.pollingTimer) {
        clearTimeout(this.pollingTimer);
        this.pollingTimer = null;
      }
    },
    async fetchArtifacts(runId: string) {
      const loadId = this.loadId;
      this.availableArtifacts = ARTIFACTS.filter((name) => this.job?.artifacts?.includes(name) ?? false);
      this.loadingArtifacts = true;
      try {
        const kpis = await (await fetchArtifact(runId, "kpis.json")).text();
        if (loadId !== this.loadId) return;
        this.kpis = JSON.parse(kpis) as KpiSummary;

        const dispatch = await (await fetchArtifact(runId, "dispatch.csv")).text();
        if (loadId !== this.loadId) return;
        this.dispatch = parseDispatchCsv(dispatch);
        this.monthlySummary = aggregateMonthlyFromDispatch(this.dispatch);

        const economics = await (await fetchArtifact(runId, "economics.json")).text();
        if (loadId !== this.loadId) return;
        this.cashflows = extractCashflows(JSON.parse(economics) as object);

        const sizing = await (await fetchArtifact(runId, "sizing.csv")).text();
        if (loadId !== this.loadId) return;
        this.sizing = parseSizingCsv(sizing);
      } catch (error) {
        if (loadId === this.loadId) {
          this.error = `Could not load the results of run ${runId}: ${messageOf(error)}`;
        }
      } finally {
        if (loadId === this.loadId) {
          this.loadingArtifacts = false;
        }
      }
    },
  },
});
