"use client";

import type { JudgeCard } from "@/lib/api";

/** 判分卡（GUI §6.1）：三维 rubric 得分 + ✓命中/✗缺失，杜绝凭感觉打分。 */

const VERDICT_STYLE: Record<JudgeCard["verdict"], { label: string; cls: string }> = {
  pass: { label: "🟢 准确完整", cls: "text-m-green" },
  partial: { label: "🟡 部分命中", cls: "text-m-amber" },
  fail: { label: "🔴 未通过", cls: "text-m-red" },
};

function Score({ label, value }: { label: string; value: number }) {
  return (
    <div className="flex items-center gap-1.5 text-xs">
      <span className="text-muted">{label}</span>
      <span className="tracking-tight">
        {[0, 1, 2].map((i) => (
          <span key={i} className={i < value ? "" : "text-m-gray/40"}>
            ●
          </span>
        ))}
      </span>
      <span className="text-muted">{value}/2</span>
    </div>
  );
}

export function ScoreCard({ judge, total }: { judge: JudgeCard; total: number }) {
  const v = VERDICT_STYLE[judge.verdict];
  return (
    <div className="rounded-lg border border-line bg-surface p-3 text-sm">
      <div className={`mb-2 font-semibold ${v.cls}`}>
        判分: {v.label}（{total}/6）
      </div>
      <div className="mb-2 flex flex-col gap-1">
        <Score label="要点命中" value={judge.points} />
        <Score label="术语准确" value={judge.terms} />
        <Score label="逻辑完整" value={judge.logic} />
      </div>
      {judge.key_error ? (
        <p className="mb-1 text-xs text-m-red">✗ 关键错误：{judge.key_error_detail}</p>
      ) : null}
      {judge.hits.length > 0 ? (
        <ul className="mb-1 space-y-0.5 text-xs">
          {judge.hits.map((h, i) => (
            <li key={i} className="text-m-green">✓ {h}</li>
          ))}
        </ul>
      ) : null}
      {judge.misses.length > 0 ? (
        <ul className="mb-1 space-y-0.5 text-xs">
          {judge.misses.map((m, i) => (
            <li key={i} className="text-m-red">✗ {m}</li>
          ))}
        </ul>
      ) : null}
      {judge.reteach_example ? (
        <p className="mt-2 rounded bg-bg p-2 text-xs">
          📖 教材原例题：{judge.reteach_example}
        </p>
      ) : null}
      {judge.reteach_analogy ? (
        <p className="mt-1 rounded bg-bg p-2 text-xs">💡 类比：{judge.reteach_analogy}</p>
      ) : null}
    </div>
  );
}
