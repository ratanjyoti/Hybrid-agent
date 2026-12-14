import { describe, expect, it } from "vitest";

import { axisTicks } from "@/components/usage/usage-page";

const labels = (metric: Parameters<typeof axisTicks>[0], max: number) => {
  const y = axisTicks(metric, max);
  return y.ticks.map(y.label);
};

describe("Usage chart y-axis (ADR 0039)", () => {
  it("writes every spend tick with the same decimals (QA pages-config-13)", () => {
    // Was "$0.14 $0.10 $0.070 $0.035 $0", and 0.105 read "$0.10".
    expect(labels("usd", 0.137)).toEqual(["$0.00", "$0.05", "$0.10", "$0.15"]);
    expect(labels("usd", 0.012)).toEqual(["$0.00", "$0.01", "$0.02"]); // never below a cent
    expect(labels("usd", 3.2)).toEqual(["$0", "$1", "$2", "$3", "$4"]);
  });

  it("steps tokens by round numbers that read exactly", () => {
    // Was "850k 1.7M 2.5M 3.4M", where 2.5M was really 2.55M.
    expect(labels("tokens", 3_400_000)).toEqual(["0", "1M", "2M", "3M", "4M"]);
    expect(labels("tokens", 1_200_000)).toEqual(["0", "500k", "1M", "1.5M"]);
  });

  it("counts calls in whole numbers, and still draws an axis for an empty period", () => {
    expect(labels("calls", 3)).toEqual(["0", "1", "2", "3"]);
    expect(labels("calls", 0)).toEqual(["0", "1"]);
    expect(labels("usd", 0)).toEqual(["$0.00", "$0.01"]);
  });
});
