import { describe, expect, it } from "vitest";
import { buildPoints } from "../components/DemandChart";
import { addDays, days, money, moneyShort, niceTicks, pct } from "../format";
import type { LineDetail } from "../types";

describe("niceTicks", () => {
  it("covers the maximum with round steps", () => {
    expect(niceTicks(87)).toEqual([0, 25, 50, 75, 100]);
    expect(niceTicks(9)).toEqual([0, 2.5, 5, 7.5, 10]);
    expect(niceTicks(1234)).toEqual([0, 500, 1000, 1500]);
  });

  it("handles empty and degenerate ranges", () => {
    expect(niceTicks(0)).toEqual([0, 1]);
    expect(niceTicks(Number.NaN)).toEqual([0, 1]);
  });

  it("always ends at or above the maximum", () => {
    for (const max of [0.3, 1, 7, 13, 99, 101, 4567, 98765]) {
      const ticks = niceTicks(max);
      expect(ticks[0]).toBe(0);
      expect(ticks[ticks.length - 1]).toBeGreaterThanOrEqual(max);
      expect(ticks.length).toBeLessThanOrEqual(7);
    }
  });
});

describe("formatters", () => {
  it("formats rupees in Indian grouping", () => {
    expect(money(394297)).toBe("₹3,94,297");
    expect(moneyShort(394297)).toBe("₹3.9 L");
    expect(moneyShort(23_500_000)).toBe("₹2.35 Cr");
    expect(money(null)).toBe("–");
  });

  it("formats percentages and cover", () => {
    expect(pct(0.4205)).toBe("42%");
    expect(pct(0.4256, 1)).toBe("42.6%");
    expect(days(3.25)).toBe("3.3 d");
    expect(days(45.2)).toBe("45 d");
    expect(days(5000)).toBe("999+ d");
  });

  it("adds days in UTC", () => {
    expect(addDays("2026-11-30", 7)).toBe("2026-12-07");
    expect(addDays("2026-12-28", 7)).toBe("2027-01-04");
  });
});

function detail(history: number[], forecast: number[], holdout: number[]): LineDetail["detail"] {
  return {
    history_start: "2026-01-05",
    history,
    forecast,
    forecast_start: addDays("2026-01-05", 7 * history.length),
    holdout_actual: history.slice(-holdout.length),
    holdout_pred: holdout,
    naive_pred: holdout,
    params: {},
    model_reason: "",
    sigma_weekly: 1,
    z: 1.64,
    lead_time_demand: 10,
    cover_weeks: 2,
    weeks_of_history: history.length,
    in_master: true,
  };
}

describe("buildPoints", () => {
  it("lays out history, backtest and forecast on one weekly axis", () => {
    const pts = buildPoints(detail([1, 2, 3, 4, 5, 6], [7, 8], [4.5, 5.5]));
    expect(pts).toHaveLength(8);
    expect(pts.map((p) => p.week)).toEqual([
      "2026-01-05",
      "2026-01-12",
      "2026-01-19",
      "2026-01-26",
      "2026-02-02",
      "2026-02-09",
      "2026-02-16",
      "2026-02-23",
    ]);
    expect(pts.map((p) => p.backtest)).toEqual([null, null, null, null, 4.5, 5.5, null, null]);
    // The forecast joins at the last actual point so the dashed line continues it.
    expect(pts[5]?.forecast).toBe(6);
    expect(pts[6]).toMatchObject({ actual: null, forecast: 7 });
  });

  it("shows only the most recent weeks and shifts the start date", () => {
    const history = Array.from({ length: 60 }, (_, i) => i);
    const pts = buildPoints(detail(history, [1], [58, 59]), 52);
    expect(pts).toHaveLength(53);
    expect(pts[0]?.week).toBe(addDays("2026-01-05", 7 * 8));
    expect(pts[0]?.actual).toBe(8);
  });
});

describe("monthTick", () => {
  it("adds the year only on the first tick and in January", async () => {
    const { monthTick } = await import("../components/DemandChart");
    expect(monthTick("2025-12-01", true)).toBe("Dec 2025");
    expect(monthTick("2026-01-05", false)).toBe("Jan 2026");
    expect(monthTick("2026-03-02", false)).toBe("Mar");
  });
});
