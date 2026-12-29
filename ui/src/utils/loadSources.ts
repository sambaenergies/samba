import type { ScenarioDraft } from "@/api/types";

type Load = ScenarioDraft["load"];
export type SourceField = "csv_path" | "monthly_peak" | "annual_kwh" | "template_name" | "peak_month";

// The fields each source uses. The backend rejects or ignores the others.
export const SOURCE_FIELDS: Record<Load["source"], readonly SourceField[]> = {
  hourly_csv: ["csv_path"],
  daily_csv: ["csv_path"],
  monthly_total: ["monthly_peak"],
  monthly_hourly_average: ["csv_path"],
  annual_hourly_average: ["csv_path"],
  annual_daily_average: ["csv_path"],
  generic_monthly: ["monthly_peak", "peak_month"],
  generic_annual: ["peak_month"],
  generic_annual_total: ["annual_kwh", "peak_month"],
  generic: ["peak_month"],
  template: ["template_name", "annual_kwh"],
};

/** Drop what the load's source does not use: the form has no input to show it. */
export function clearUnusedLoadFields(load: Load) {
  const fields = SOURCE_FIELDS[load.source];
  if (!fields) {
    return; // an unknown source, which the backend reports
  }
  load.daily_profile = null;
  if (!fields.includes("csv_path")) load.csv_path = null;
  if (!fields.includes("monthly_peak")) load.monthly_peak = null;
  if (!fields.includes("annual_kwh")) load.annual_kwh = null;
  if (!fields.includes("template_name")) load.template_name = null;
  if (!fields.includes("peak_month")) load.peak_month = "January";
}
