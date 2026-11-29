"use client";

import type { CurvePoint } from "@/lib/api";

/** 掌握度曲线（GUI §七）：内联 SVG 折线，percent 随日期变化；逐点悬浮显示当日抽查数。 */

const W = 640;
const H = 220;
const PAD = { l: 36, r: 14, t: 12, b: 26 };
const TICKS = [0, 25, 50, 75, 100];

function fmtDate(date: string): string {
  const m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(date);
  return m ? `${m[2]}/${m[3]}` : date;
}

export function MasteryCurve({ curve }: { curve: CurvePoint[] }) {
  // 只取带有效 percent 的点（后端补全曲线字段前的过渡数据不致画错）
  const pts = curve.filter((p) => Number.isFinite(p.percent));
  const n = pts.length;
  if (n === 0) {
    return <p className="py-8 text-center text-sm text-muted">暂无按日掌握度数据</p>;
  }

  const x = (i: number) =>
    PAD.l + (n === 1 ? (W - PAD.l - PAD.r) / 2 : (i / (n - 1)) * (W - PAD.l - PAD.r));
  const y = (p: number) =>
    PAD.t + (1 - Math.min(Math.max(p, 0), 100) / 100) * (H - PAD.t - PAD.b);

  const line = pts
    .map((p, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(p.percent).toFixed(1)}`)
    .join(" ");
  const base = (H - PAD.b).toFixed(1);
  const area = `${line} L${x(n - 1).toFixed(1)},${base} L${x(0).toFixed(1)},${base} Z`;

  // 日期标签：点少全显示，点多每隔若干点显示一个（首尾必有）；
  // 末点若离上一个标签太近，则去掉上一个标签，避免文字重叠
  const every = n <= 8 ? 1 : Math.ceil(n / 6);
  const labelIdx: number[] = [];
  for (let i = 0; i < n; i += every) labelIdx.push(i);
  if (labelIdx[labelIdx.length - 1] !== n - 1) {
    if (labelIdx.length > 1 && n - 1 - labelIdx[labelIdx.length - 1] < Math.ceil(every / 2)) {
      labelIdx.pop();
    }
    labelIdx.push(n - 1);
  }
  const isLabel = new Set(labelIdx);
  const first = pts[0];
  const last = pts[n - 1];

  return (
    <div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-auto w-full"
        role="img"
        aria-label={`掌握度曲线：${first.date} 为 ${first.percent}%，${last.date} 为 ${last.percent}%`}
      >
        {TICKS.map((t) => (
          <g key={t}>
            <line
              x1={PAD.l}
              x2={W - PAD.r}
              y1={y(t)}
              y2={y(t)}
              className="stroke-line"
              strokeWidth={1}
              strokeDasharray={t === 0 ? undefined : "3 4"}
            />
            <text x={PAD.l - 6} y={y(t) + 4} textAnchor="end" className="fill-muted" fontSize={11}>
              {t}
            </text>
          </g>
        ))}
        <path d={area} className="fill-brand/10" />
        <path
          d={line}
          fill="none"
          className="stroke-brand"
          strokeWidth={2}
          strokeLinejoin="round"
          strokeLinecap="round"
          vectorEffect="non-scaling-stroke"
        />
        {pts.map((p, i) => (
          <circle
            key={`${p.date}-${i}`}
            cx={x(i)}
            cy={y(p.percent)}
            r={3.5}
            className="fill-surface stroke-brand"
            strokeWidth={2}
            vectorEffect="non-scaling-stroke"
          >
            <title>{`${p.date} · 掌握度 ${p.percent}% · 抽查 ${p.quizzes ?? 0} 次`}</title>
          </circle>
        ))}
        {pts.map((p, i) =>
          isLabel.has(i) ? (
            <text
              key={p.date}
              x={x(i)}
              y={H - 8}
              textAnchor={i === 0 ? "start" : i === n - 1 ? "end" : "middle"}
              className="fill-muted"
              fontSize={11}
            >
              {fmtDate(p.date)}
            </text>
          ) : null
        )}
      </svg>

      {/* 数据表：读屏可读，也可供需要精确数值的同学查看 */}
      <details className="mt-2 text-xs text-muted">
        <summary className="cursor-pointer">查看逐日数据</summary>
        <table className="mt-1 w-full border-collapse">
          <caption className="sr-only">逐日掌握度</caption>
          <thead>
            <tr>
              <th className="border-b border-line py-1 text-left font-medium">日期</th>
              <th className="border-b border-line py-1 text-right font-medium">掌握度</th>
              <th className="border-b border-line py-1 text-right font-medium">抽查次数</th>
            </tr>
          </thead>
          <tbody>
            {pts.map((p) => (
              <tr key={p.date}>
                <td className="py-0.5">{p.date}</td>
                <td className="py-0.5 text-right tabular-nums">{p.percent}%</td>
                <td className="py-0.5 text-right tabular-nums">{p.quizzes ?? 0}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}
