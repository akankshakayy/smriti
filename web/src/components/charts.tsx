import { useId, useState, type MouseEvent } from "react";

/** Small SVG charts for the performance dashboard: one y axis, thin marks, recessive
 *  grid, a hover tooltip, a legend for 2+ series, and a table view. Colours are theme
 *  tokens (--chart-1..3, validated for colour-blind separation in both themes). */

export interface Series {
  name: string;
  values: (number | null)[];
}

const W = 420;
const H = 190;
const PAD = { top: 12, right: 10, bottom: 24, left: 50 };
const COLORS = ["var(--chart-1)", "var(--chart-2)", "var(--chart-3)"];

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  const n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}

function shortDay(label: string): string {
  const m = /^\d{4}-(\d{2})-(\d{2})/.exec(label);
  return m ? `${Number(m[2])}/${Number(m[1])}` : label;
}

interface ChartProps {
  title: string;
  labels: string[];
  series: Series[];
  format: (v: number) => string;
  kind?: "bar" | "line";
  empty?: string;
}

export function Chart({ title, labels, series, format, kind = "line", empty = "No data in this range" }: ChartProps) {
  const id = useId();
  const [hover, setHover] = useState<number | null>(null);
  const shown = series.slice(0, COLORS.length);
  const all = shown.flatMap((s) => s.values).filter((v): v is number => v != null);
  const hasData = all.some((v) => v !== 0) || (kind === "line" && all.length > 0);
  const max = niceMax(Math.max(0, ...all));
  const n = labels.length;
  const innerW = W - PAD.left - PAD.right;
  const innerH = H - PAD.top - PAD.bottom;
  const x = (i: number) => PAD.left + (n <= 1 ? innerW / 2 : (i * innerW) / (n - 1));
  const y = (v: number) => PAD.top + innerH - (v / max) * innerH;
  const slot = innerW / Math.max(1, n);
  const barW = Math.max(2, Math.min(28, slot - 2));
  // Halfway only when it reads differently (no "0, 1, 1" on small counts).
  const ticks = [0, max / 2, max].filter((t, i, a) => a.findIndex((u) => format(u) === format(t)) === i);

  function onMove(e: MouseEvent<SVGRectElement>) {
    const box = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - box.left) / box.width) * innerW;
    const i = kind === "bar" ? Math.floor(px / slot) : Math.round((px / innerW) * (n - 1));
    setHover(Math.max(0, Math.min(n - 1, i)));
  }

  return (
    <figure className="chart" aria-labelledby={`${id}-t`}>
      <figcaption id={`${id}-t`} className="chart-title">
        {title}
      </figcaption>
      {shown.length > 1 && (
        <ul className="chart-legend">
          {shown.map((s, i) => (
            <li key={s.name}>
              <span className="chart-key" style={{ background: COLORS[i] }} aria-hidden /> {s.name}
            </li>
          ))}
        </ul>
      )}
      {!hasData || n === 0 ? (
        <p className="muted chart-empty">{empty}</p>
      ) : (
        <div className="chart-plot">
          <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title}>
            {ticks.map((t) => (
              <g key={t}>
                <line className="chart-grid" x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} />
                <text className="chart-axis" x={PAD.left - 6} y={y(t) + 4} textAnchor="end">
                  {format(t)}
                </text>
              </g>
            ))}
            {[0, Math.floor((n - 1) / 2), n - 1]
              .filter((v, i, a) => a.indexOf(v) === i)
              .map((i) => (
                <text
                  key={i}
                  className="chart-axis"
                  x={kind === "bar" ? PAD.left + slot * (i + 0.5) : x(i)}
                  y={H - 8}
                  textAnchor="middle"
                >
                  {shortDay(labels[i])}
                </text>
              ))}
            {kind === "bar"
              ? shown[0]?.values.map((v, i) => {
                  if (!v) return null;
                  const cx = PAD.left + slot * (i + 0.5);
                  const top = y(v);
                  const h = PAD.top + innerH - top;
                  const r = Math.min(4, barW / 2, h);
                  return (
                    <path
                      key={i}
                      className={hover === i ? "chart-bar is-hover" : "chart-bar"}
                      fill={COLORS[0]}
                      d={`M${cx - barW / 2},${PAD.top + innerH} V${top + r} Q${cx - barW / 2},${top} ${cx - barW / 2 + r},${top} H${cx + barW / 2 - r} Q${cx + barW / 2},${top} ${cx + barW / 2},${top + r} V${PAD.top + innerH} Z`}
                    />
                  );
                })
              : shown.map((s, si) => {
                  const pts = s.values.map((v, i) => (v == null ? null : ([x(i), y(v)] as const)));
                  const d = pts
                    .map((p, i) => (p ? `${i === 0 || !pts[i - 1] ? "M" : "L"}${p[0]},${p[1]}` : ""))
                    .join(" ");
                  return (
                    <g key={s.name}>
                      <path d={d} fill="none" stroke={COLORS[si]} strokeWidth={2} strokeLinejoin="round" />
                      {pts.map((p, i) =>
                        p && (n <= 31 || hover === i) ? (
                          <circle key={i} cx={p[0]} cy={p[1]} r={4} fill={COLORS[si]} className="chart-dot" />
                        ) : null,
                      )}
                    </g>
                  );
                })}
            {hover != null && kind === "line" && (
              <line className="chart-cross" x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={PAD.top + innerH} />
            )}
            <rect
              x={PAD.left}
              y={PAD.top}
              width={innerW}
              height={innerH}
              fill="transparent"
              onMouseMove={onMove}
              onMouseLeave={() => setHover(null)}
            />
          </svg>
          {hover != null && (
            <div className="chart-tip" role="status">
              <strong>{labels[hover]}</strong>
              {shown.map((s, i) => (
                <span key={s.name}>
                  {shown.length > 1 && <span className="chart-key" style={{ background: COLORS[i] }} aria-hidden />}{" "}
                  {shown.length > 1 ? `${s.name}: ` : ""}
                  {s.values[hover] == null ? "–" : format(s.values[hover] as number)}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
      {n > 0 && (
        <details className="chart-table">
          <summary>Table</summary>
          <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">When</th>
                {shown.map((s) => (
                  <th key={s.name} scope="col">
                    {s.name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {labels.map((l, i) => (
                <tr key={l}>
                  <td>{l}</td>
                  {shown.map((s) => (
                    <td key={s.name}>{s.values[i] == null ? "–" : format(s.values[i] as number)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        </details>
      )}
    </figure>
  );
}

/** A headline number. */
export function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="kpi">
      <span className="kpi-label">{label}</span>
      <strong className="kpi-value">{value}</strong>
      {note && <span className="kpi-note">{note}</span>}
    </div>
  );
}
