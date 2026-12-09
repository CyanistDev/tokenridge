// Line charts with the hover panel and legend, and values against the average.
import { useEffect, useState } from "react";
import { CartesianGrid, ErrorBar, Line, LineChart, Tooltip, XAxis, YAxis } from "recharts";
import { fmt } from "../format";
import { Info } from "./Info";

export const SERIES_COLORS = [1, 2, 3, 4, 5, 6, 7, 8].map((n) => `var(--series-${n})`);

export type Series = { key: string; label: string; dashed?: boolean };

const CHART_HEIGHT = 210;

/** The width of a chart's box, told by a ResizeObserver after the page's own layout. Recharts'
 *  ResponsiveContainer asks for it instead, which makes the browser lay out the page again for every
 *  chart (Compare, 25 charts: 219 ms at CPU 4×). Also follows the window size, like before. */
function useBoxWidth() {
  const [box, setBox] = useState<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    if (!box) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)));
    observer.observe(box);
    return () => observer.disconnect();
  }, [box]);
  return { ref: setBox, width };
}

/** One point of a chart: the x value and each series' value, with `_std`, `_min`, `_max` and `_n` when repeated. */
export type ChartRow = Record<string, number | null | undefined>;

/**
 * How far each value is from the average of all values that exist (in %), for comparisons.
 * null where a value is missing, or when fewer than two values can be compared.
 */
export function vsAverage(values: (number | null | undefined)[]): (number | null)[] {
  const present = values.filter((v): v is number => v !== null && v !== undefined);
  const average = present.reduce((sum, v) => sum + v, 0) / (present.length || 1);
  if (present.length < 2 || average === 0) return values.map(() => null);
  return values.map((v) => (v === null || v === undefined ? null : ((v - average) / Math.abs(average)) * 100));
}

export const HIGHER_IS_BETTER = "Higher is better.";
export const LOWER_IS_BETTER = "Lower is better.";

/** "+28%" / "−49%" against the average: green when better, red when worse (better = higher or lower). */
export function Delta({ percent, better }: { percent: number | null; better: "high" | "low" }) {
  if (percent === null) return null;
  const rounded = Math.round(percent);
  if (rounded === 0) return <span className="delta muted">±0%</span>;
  const good = rounded > 0 === (better === "high");
  return (
    <span className={"delta " + (good ? "good" : "bad")} title="Compared with the average of the runs at this point">
      {rounded > 0 ? "+" : "−"}
      {Math.abs(rounded)}%
    </span>
  );
}

/**
 * Values of the hovered x position, in a see-through panel that floats over the plot next to
 * the pointer. It lies on top of the chart, so the card never changes size however many series
 * there are. Each series: a dot in its line colour, name, value ± variation, the range of the
 * repeated runs and (on Compare) how far it is from the average. A series without a value at
 * this point has its name struck through.
 */
function HoverPanel({
  active,
  payload,
  series,
  colorOf,
  xLabel,
  unit,
  decimals,
  better,
}: {
  active?: boolean;
  payload?: { payload: ChartRow }[];
  series: Series[];
  colorOf: (s: Series) => string;
  xLabel: string;
  unit: string;
  decimals: number;
  better?: "high" | "low";
}) {
  const row = payload?.[0]?.payload;
  if (!active || !row) return null;
  const deltas = better ? vsAverage(series.map((s) => row[s.key])) : [];
  return (
    <div className="hover-panel">
      <div className="hover-panel-x">
        {xLabel} <b>{row.__x}</b>
      </div>
      {series.map((s, i) => {
        const value = row[s.key];
        const runs = row[s.key + "_n"] ?? 0;
        const missing = value === null || value === undefined;
        return (
          <div key={s.key} className="hover-panel-line">
            <span className="dot" style={{ background: colorOf(s) }} />
            {missing ? (
              <span className="hover-panel-name missing" title="No value at this point">
                {s.label}
              </span>
            ) : (
              <>
                <span className="hover-panel-name">{s.label}</span>
                <b>{fmt(value, decimals)}</b> {unit}
                {runs > 1 && (
                  <span className="muted">
                    {" "}
                    ± {fmt(row[s.key + "_std"], decimals)} · {runs} runs {fmt(row[s.key + "_min"], decimals)}–
                    {fmt(row[s.key + "_max"], decimals)}
                  </span>
                )}
                {better && deltas[i] !== null && (
                  <>
                    {" "}
                    <span className="muted">·</span> <Delta percent={deltas[i]} better={better} />
                  </>
                )}
              </>
            )}
          </div>
        );
      })}
    </div>
  );
}

/** Axis label with enough decimals for small values (0.004 stays 0.004, not 0.0). */
function tickText(v: number): string {
  const size = Math.abs(v);
  const decimals = size === 0 || size >= 10 || v % 1 === 0 ? 0 : size >= 1 ? 1 : size >= 0.1 ? 2 : 3;
  return fmt(v, decimals);
}

/**
 * Line chart with one shared y axis.
 * categorical=true spaces the x values evenly (used for concurrency levels 1, 2, 4, 8...).
 */
export function LineCard({
  title,
  subtitle,
  goal,
  info,
  data,
  series,
  xKey,
  xLabel,
  unit,
  decimals = 1,
  categorical = true,
  better,
}: {
  title: string;
  subtitle?: string;
  /** Which way is better, shown in bold after the subtitle (HIGHER_IS_BETTER, LOWER_IS_BETTER). */
  goal: string;
  info?: string;
  data: ChartRow[];
  series: Series[];
  xKey: string;
  xLabel: string;
  unit: string;
  decimals?: number;
  categorical?: boolean;
  /** Set on Compare: the hover panel then shows each value against the average (green = better). */
  better?: "high" | "low";
}) {
  // Each series keeps its colour by its place in the full list, also when others are hidden.
  const box = useBoxWidth();
  const colorOf = (s: Series) => SERIES_COLORS[series.indexOf(s) % SERIES_COLORS.length];
  const visible = series.filter((s) => data.some((row) => row[s.key] !== null && row[s.key] !== undefined));
  // The hover panel shows the x value as written on the axis.
  const rows = data.map((row) => ({
    ...row,
    __x: typeof row[xKey] === "number" && !Number.isInteger(row[xKey]) ? fmt(row[xKey], 1) : row[xKey],
  }));
  return (
    <div className="card">
      <div className="chart-title">
        {title}
        {info && <Info text={info} />}
      </div>
      <div className="chart-sub">
        {subtitle || `${unit} by ${xLabel.toLowerCase()}`}. <b>{goal}</b>
      </div>
      {visible.length === 0 ? (
        <div className="empty">No data</div>
      ) : (
        <>
          <div ref={box.ref} className="chart-box">
            {box.width > 0 && (
              <LineChart
                width={box.width}
                height={CHART_HEIGHT}
                data={rows}
                margin={{ top: 8, right: 16, bottom: 4, left: 0 }}
              >
                <CartesianGrid stroke="var(--grid)" vertical={false} />
                <XAxis
                  dataKey={xKey}
                  type={categorical ? "category" : "number"}
                  domain={categorical ? undefined : ["dataMin", "dataMax"]}
                  tick={{ fill: "var(--muted)", fontSize: "0.857rem" }}
                  stroke="var(--axis)"
                  tickLine={false}
                  tickFormatter={categorical ? undefined : (v) => fmt(v, 0)}
                />
                {/* allowDataOverflow keeps 0 at the bottom even when an error bar reaches below it. */}
                <YAxis
                  tick={{ fill: "var(--muted)", fontSize: "0.857rem" }}
                  stroke="var(--axis)"
                  tickLine={false}
                  axisLine={false}
                  width={56}
                  domain={[0, "auto"]}
                  allowDataOverflow
                  tickFormatter={tickText}
                />
                {/* Values of the hovered point: a see-through panel over the plot (see HoverPanel). */}
                <Tooltip
                  content={
                    <HoverPanel
                      series={visible}
                      colorOf={colorOf}
                      xLabel={xLabel}
                      unit={unit}
                      decimals={decimals}
                      better={better}
                    />
                  }
                  cursor={{ stroke: "var(--axis)" }}
                  isAnimationActive={false}
                  wrapperStyle={{ zIndex: 5, outline: "none" }}
                  // Always below the pointer: may hang out under the chart instead of jumping above it.
                  allowEscapeViewBox={{ x: false, y: true }}
                />
                {visible.map((s) => {
                  const color = SERIES_COLORS[series.indexOf(s) % SERIES_COLORS.length];
                  return (
                    <Line
                      key={s.key}
                      dataKey={s.key}
                      name={s.label}
                      stroke={color}
                      strokeWidth={2}
                      connectNulls
                      strokeDasharray={s.dashed ? "6 4" : undefined}
                      dot={categorical ? { r: 4, fill: color, stroke: "var(--surface)", strokeWidth: 2 } : false}
                      activeDot={{ r: 5 }}
                      isAnimationActive={false}
                    >
                      {/* Variation between repeated runs (± standard deviation), when the data has it. */}
                      {data.some((row) => (row[s.key + "_std"] ?? 0) > 0) && (
                        <ErrorBar dataKey={s.key + "_std"} stroke={color} strokeWidth={1.5} width={6} />
                      )}
                    </Line>
                  );
                })}
              </LineChart>
            )}
          </div>
          {/* Legend under the plot, not inside it: the plot keeps its height however many series
            there are (the card grows instead), and nothing in it changes on hover. */}
          {visible.length > 1 && (
            <div className="chart-legend">
              {visible.map((s) => (
                <span key={s.key} className="chart-legend-item">
                  <svg width="16" height="8" aria-hidden="true">
                    <line
                      x1="0"
                      y1="4"
                      x2="16"
                      y2="4"
                      strokeWidth="2"
                      stroke={SERIES_COLORS[series.indexOf(s) % SERIES_COLORS.length]}
                      strokeDasharray={s.dashed ? "4 3" : undefined}
                    />
                  </svg>
                  <span className="chart-legend-name">{s.label}</span>
                </span>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
