"use client";

/** 建库进度 SSE hook：EventSource 订阅，断线自动重连续传。 */
import { useEffect, useRef, useState } from "react";
import { API_BASE, type Stage, type AlignmentEvent } from "./api";

interface SseState {
  stages: Stage[];
  alignments: AlignmentEvent[];
  logs: string[];
  done: boolean;
  status: "running" | "done" | "error" | "cancelled";
  error: string;
}

export function useIngestStream(jobId: string | null, initialStages: Stage[] = []) {
  const [state, setState] = useState<SseState>({
    stages: initialStages,
    alignments: [],
    logs: [],
    done: false,
    status: "running",
    error: "",
  });
  const esRef = useRef<EventSource | null>(null);

  useEffect(() => {
    if (!jobId) return;
    let stopped = false;
    let retry = 0;
    let lastId = 0;

    const connect = () => {
      if (stopped) return;
      const es = new EventSource(
        `${API_BASE}/api/ingest/${jobId}/events?last_id=${lastId}`
      );
      esRef.current = es;

      es.addEventListener("stage", (e) => {
        const d = JSON.parse((e as MessageEvent).data);
        lastId = Number((e as MessageEvent).lastEventId) || lastId;
        setState((s) => ({
          ...s,
          stages: s.stages.some((x) => x.key === d.key)
            ? s.stages.map((x) => (x.key === d.key ? { ...x, ...d } : x))
            : [...s.stages, d],
        }));
      });
      es.addEventListener("alignment", (e) => {
        const d: AlignmentEvent = JSON.parse((e as MessageEvent).data);
        setState((s) => ({ ...s, alignments: [...s.alignments, d].slice(-80) }));
      });
      es.addEventListener("log", (e) => {
        const d = JSON.parse((e as MessageEvent).data);
        setState((s) => ({ ...s, logs: [...s.logs, d.message ?? ""].slice(-30) }));
      });
      es.addEventListener("done", () => {
        setState((s) => ({ ...s, done: true, status: "done" }));
        es.close();
      });
      es.addEventListener("error", (e) => {
        // SSE error 事件：任务已结束（end 事件已带状态）或网络断开
        const me = e as MessageEvent;
        if (me.data) {
          setState((s) => ({ ...s, done: true, status: "error", error: String(me.data) }));
          es.close();
          return;
        }
        retry += 1;
        es.close();
        if (retry <= 5 && !stopped) setTimeout(connect, 1500);
      });
      es.addEventListener("end", (e) => {
        const d = JSON.parse((e as MessageEvent).data);
        setState((s) => ({
          ...s,
          done: true,
          status: (d.status as SseState["status"]) ?? "done",
        }));
        es.close();
      });
    };
    connect();
    return () => {
      stopped = true;
      esRef.current?.close();
    };
  }, [jobId]);

  return state;
}
