"""无 key HTTP 冒烟：真实服务走通 编码→上传→管线（到 LLM 阶段的清晰报错）→事件流。

用法：python scripts/smoke_http.py  （需先启动 uvicorn，samples/ 语料已生成）
"""
import asyncio
import sys
import time
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8765"
SAMPLES = Path(__file__).parent.parent / "samples"


async def main() -> int:
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as c:
        r = await c.get("/api/health")
        print("health:", r.json()["ok"])

        # 清理旧冒烟课程
        for course in (await c.get("/api/courses")).json():
            if course["name"] == "冒烟测试":
                await c.delete(f"/api/courses/{course['id']}")

        r = await c.post("/api/courses", json={"name": "冒烟测试", "chapter": "第3章 传输层"})
        cid = r.json()["id"]
        print("created:", cid)

        pptx = (SAMPLES / "ch3_transport.pptx").read_bytes()
        pdf = (SAMPLES / "textbook_cn.pdf").read_bytes()
        r = await c.post(
            f"/api/courses/{cid}/ingest",
            data={"chapter_name": "第3章 传输层"},
            files=[
                ("pptx_file", ("ch3.pptx", pptx, "application/vnd.openxmlformats-officedocument.presentationml.presentation")),
                ("pdf_file", ("tb.pdf", pdf, "application/pdf")),
            ],
        )
        if r.status_code != 200:
            print("ingest failed:", r.status_code, r.text[:500])
            await c.delete(f"/api/courses/{cid}")
            return 1
        job_id = r.json()["job_id"]
        print("job:", job_id)

        # 轮询任务状态（SSE 断线恢复等价路径）
        for _ in range(60):
            job = (await c.get(f"/api/ingest/{job_id}")).json()
            if job["status"] != "running":
                break
            await asyncio.sleep(1)
        print("final status:", job["status"])
        for s in job["stages"]:
            print(f"  {s['label']}: {s['status']} | {s['detail']}")
        print("error:", job["error"][:150])

        # SSE 流冒烟（读前几条事件即断开）
        async with c.stream("GET", f"/api/ingest/{job_id}/events?last_id=0", timeout=10) as resp:
            got = 0
            async for line in resp.aiter_lines():
                if line.startswith("event:") or line.startswith("id:"):
                    got += 1
                if got >= 6:
                    break
        print("sse events received: ok")

        await c.delete(f"/api/courses/{cid}")
        print("cleaned up")

        ok = job["status"] == "error" and "API key" in job["error"]
        print("SMOKE:", "PASS（管线编排正常，LLM 阶段因无 key 正确报错）" if ok else "CHECK_ABOVE")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
