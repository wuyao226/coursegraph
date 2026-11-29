import { MASTERY_LABEL, type Mastery } from "@/lib/api";

/** 四色掌握度徽标/色点（GUI §十二：全局唯一语义色）。 */
/**
 * decorative=true：色点旁已有同样的文字（如徽标、图例、计数），读屏时跳过色点，
 * 避免念成「薄弱 薄弱」。色点单独出现（如大纲行）时保持默认，用 aria-label 补足文字。
 */
export function MasteryDot({
  state,
  size = 8,
  decorative = false,
}: {
  state: Mastery;
  size?: number;
  decorative?: boolean;
}) {
  const color =
    state === "mastered"
      ? "bg-m-green"
      : state === "reviewing"
        ? "bg-m-amber"
        : state === "weak"
          ? "bg-m-red"
          : "bg-m-gray";
  return (
    <span
      role={decorative ? undefined : "img"}
      aria-label={decorative ? undefined : MASTERY_LABEL[state]}
      aria-hidden={decorative ? true : undefined}
      className={`inline-block rounded-full ${color} shrink-0`}
      style={{ width: size, height: size }}
    />
  );
}

export function MasteryBadge({ state }: { state: Mastery }) {
  const cls =
    state === "mastered"
      ? "bg-m-green/10 text-m-green border-m-green/30"
      : state === "reviewing"
        ? "bg-m-amber/10 text-m-amber border-m-amber/30"
        : state === "weak"
          ? "bg-m-red/10 text-m-red border-m-red/30"
          : "bg-m-gray/10 text-m-gray border-m-gray/30";
  return (
    <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs ${cls}`}>
      <MasteryDot state={state} size={7} decorative />
      {MASTERY_LABEL[state]}
    </span>
  );
}
