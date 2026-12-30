import { load } from "js-yaml";
import { describe, expect, it } from "vitest";

import { PYYAML_SCHEMA } from "@/utils/pyyamlSchema";

// What the backend's PyYAML gives for each unquoted value, from the repo root:
//   uv run python -c "import json,sys,yaml; print(json.dumps(yaml.safe_load(sys.argv[1])))" "VALUE"
const PYYAML_VALUES: Array<[string, unknown]> = [
  ["yes", true],
  ["No", false],
  ["ON", true],
  ["off", false],
  ["True", true],
  ["y", "y"],
  ["Y", "Y"],
  ["n", "n"],
  ["N", "N"],
  ["yEs", "yEs"],
  ["~", null],
  ["NULL", null],
  ["8:00", 480],
  ["-1:30", -90],
  ["08:00", "08:00"],
  ["0:20", "0:20"],
  ["1:60", "1:60"],
  ["12:30:45", 45045],
  ["0:20.5", 20.5],
  ["010", 8],
  ["08", "08"],
  ["0o17", "0o17"],
  ["0x1F", 31],
  ["0b11", 3],
  ["1_000", 1000],
  ["1.", 1.0],
  [".5", 0.5],
  ["-.5", "-.5"],
  ["1.5e+3", 1500.0],
  ["1.5e3", "1.5e3"],
  ["1e3", "1e3"],
  ["1e-3", "1e-3"],
];

describe("PYYAML_SCHEMA", () => {
  it.each(PYYAML_VALUES)("reads %s as PyYAML does", (text, expected) => {
    expect(load(`value: ${text}`, { schema: PYYAML_SCHEMA })).toEqual({ value: expected });
  });

  // PyYAML gives a date object (or an error for month 13), which the backend rejects.
  it.each(["2026-01-01", "2026-01-01T10:00:00Z", "2026-13-45", "!!timestamp 2026-01-01"])(
    "keeps the text of the date %s",
    (text) => {
      expect(load(`value: ${text}`, { schema: PYYAML_SCHEMA })).toEqual({ value: text.replace("!!timestamp ", "") });
    },
  );
});
