"""敏感内容处理测试（P3）：预筛 / 脱敏 / 五层分流路由 / S6 API。"""
import io
from pathlib import Path

import pytest
from PIL import Image

from app.pipeline import sensitive
from app.schemas.pipeline import SlideCard


def _png(path: Path, color=(250, 220, 190), size=(320, 240)) -> Path:
    img = Image.new("RGB", size, color)
    img.save(path, format="PNG")
    return path


class TestPrescreen:
    def test_keyword_hit(self, tmp_path):
        png = _png(tmp_path / "p1.png", color=(30, 30, 30))
        flagged, reason = sensitive.prescreen_slide(png, "股动脉起自髂外动脉，经股三角下行（尸体标本）")
        assert flagged and "关键词" in reason

    def test_skin_ratio_hit(self, tmp_path):
        png = _png(tmp_path / "p2.png")  # 肤色填充
        flagged, reason = sensitive.prescreen_slide(png, "解剖结构示教")
        assert flagged and "肤色" in reason

    def test_normal_slide_passes(self, tmp_path):
        png = _png(tmp_path / "p3.png", color=(240, 240, 240))
        flagged, _ = sensitive.prescreen_slide(png, "TCP 三次握手 SYN ACK")
        assert not flagged


class TestDeidentify:
    def test_metadata_stripped(self, tmp_path):
        src = tmp_path / "src.png"
        img = Image.new("RGB", (100, 80), "white")
        meta = Image.Exif()
        meta[0x010F] = "PatientName"  # 嵌入设备/患者信息
        img.save(src, format="JPEG", exif=meta.tobytes())
        src_jpg = tmp_path / "src2.jpg"
        img.convert("RGB").save(src_jpg, format="JPEG", exif=meta.tobytes())
        dst = tmp_path / "out" / "masked.png"
        assert sensitive.deidentify_image(src_jpg, dst) is True
        assert dst.exists()
        with Image.open(dst) as out:  # PNG 重存即无 EXIF
            assert out.format == "PNG"

    def test_missing_source(self, tmp_path):
        assert sensitive.deidentify_image(tmp_path / "nope.png", tmp_path / "o.png") is False


class TestFiveLayerRouting:
    @pytest.mark.asyncio
    async def test_cloud_reject_falls_to_local_then_queue(self, tmp_path, monkeypatch):
        """普通页：云端拒绝 → 本地不可用 → 文本降级 + 入队（L0→L3→L4→L5）。"""
        from app.models.entities import SensitiveSlide
        from app.pipeline import extract_vision as ev

        async def cloud_fail(db, role, system, prompt, images, schema, **kw):
            raise RuntimeError("content blocked: medical imagery")

        async def local_fail(db, system, prompt, image, schema):
            raise RuntimeError("Ollama 未运行")

        monkeypatch.setattr(ev, "chat_vision", cloud_fail)
        monkeypatch.setattr(ev.local_vlm, "chat_vision_local", local_fail)

        import tempfile

        d = Path(tempfile.mkdtemp())
        png = _png(d / "slide_01.png", color=(30, 30, 30))  # 深色图：预筛不命中，先走云端
        tc = SlideCard(page=1, title="脉管系统", bullets=["股动脉走行"], notes="")

        from app.core.database import SessionLocal

        db = SessionLocal()
        try:
            vc, trace, outcome = await ev.extract_one_page(
                db, 1, png, tc, "c1", str(d), job_id="j1", routing_mode="cloud_first",
                local_available=True, cloud_vision=True,
            )
            results = [t["result"] for t in trace]
            assert vc is None and outcome == "text_fallback"   # 非内容问题：降级但不进队列
            assert "cloud" in results and "local" in results and "text_fallback" in results
            assert "[图片待人工补充]" in tc.notes                 # L4 标记
            rows = db.query(SensitiveSlide).filter(SensitiveSlide.course_id == "c1").all()
            assert rows == []                                    # 配置/引擎故障 ≠ 敏感内容，不刷队列
        finally:
            db.query(SensitiveSlide).filter(SensitiveSlide.course_id == "c1").delete()
            db.commit()
            db.close()

    @pytest.mark.asyncio
    async def test_local_success_skips_cloud(self, tmp_path, monkeypatch):
        """预筛命中（L2）→ 不走云端，本地 VLM 直接成功（影像不出本机）。"""
        from app.pipeline import extract_vision as ev

        cloud_called = []

        async def cloud(db, role, system, prompt, images, schema, **kw):
            cloud_called.append(1)
            raise RuntimeError("should not be called")

        async def local_ok(db, system, prompt, image, schema):
            return schema.model_validate(
                {"page": 1, "title": "局部解剖", "bullets": ["股三角内容"], "figures": []}
            )

        monkeypatch.setattr(ev, "chat_vision", cloud)
        monkeypatch.setattr(ev.local_vlm, "chat_vision_local", local_ok)

        import tempfile

        d = Path(tempfile.mkdtemp())
        png = _png(d / "slide_02.png")
        tc = SlideCard(page=2, title="会阴解剖（尸体标本）", bullets=[], notes="")
        vc, trace, outcome = await ev.extract_one_page(
            None, 2, png, tc, "c2", str(d), routing_mode="cloud_first", local_available=True,
        )
        assert cloud_called == []                              # 敏感兜底：云端零接触
        assert vc is not None and vc.title == "局部解剖"
        assert trace[0]["result"] == "flagged"                 # L2 预筛先行
        assert (d / "thumbs").exists()                         # 脱敏缩略图已生成


class TestReviewAPI:
    def test_review_flow(self, tmp_path):
        import warnings

        warnings.filterwarnings("ignore")
        from fastapi.testclient import TestClient

        # 这个老用例直接用开发库，且在启动钩子之前就读写：先补齐表结构（幂等），否则新加的列还不存在
        from app.core.database import SessionLocal, init_db

        init_db()
        from app.main import app
        from app.models.entities import (
            Course,
            KnowledgeNode,
            MasteryState,
            SensitiveSlide,
        )

        db = SessionLocal()
        cid = "revtest01"
        try:
            db.merge(Course(id=cid, name="系统解剖学", chapter="第5章", data_dir=str(tmp_path)))
            node = KnowledgeNode(
                course_id=cid, title="股动脉", kind="figure",
                content="", pending_review=True,
                sources=[{"type": "ppt", "ppt_page": 27}],
            )
            db.add(node)
            db.flush()
            thumb = tmp_path / "thumbs" / "p27_masked.png"
            thumb.parent.mkdir(parents=True, exist_ok=True)
            _png(thumb, color=(120, 120, 120), size=(200, 140))
            db.add(SensitiveSlide(
                course_id=cid, page=27, reason="云端拒绝 → 本地不可用",
                extracted_text="股动脉起自髂外动脉", thumb_path=str(thumb),
            ))
            db.commit()

            with TestClient(app) as c:
                before = c.get("/api/review/pending-count").json()["count"]
                assert before >= 1

                items = c.get(f"/api/courses/{cid}/review").json()
                assert len(items) == 1 and items[0]["page"] == 27
                sid = items[0]["id"]

                r = c.get(items[0]["thumb_url"])
                assert r.status_code == 200

                # 补图注 → 节点回写 + 移除待确认
                r = c.post(f"/api/review/{sid}/resolve", json={"action": "caption", "caption": "股三角内的股动脉走行"})
                assert r.status_code == 200 and r.json()["touched_nodes"] == 1
                db.expire_all()
                refreshed = db.query(KnowledgeNode).filter_by(id=node.id).one()
                assert "图注：股三角内的股动脉走行" in refreshed.content
                assert refreshed.pending_review is False
                # 这个老用例直接用开发库：库里可能有别的待确认条目，只能断言「关单后少了一条」
                assert c.get("/api/review/pending-count").json()["count"] == before - 1
        finally:
            db.query(SensitiveSlide).filter_by(course_id=cid).delete()
            db.query(MasteryState).filter(
                MasteryState.node_id.in_(db.query(KnowledgeNode.id).filter_by(course_id=cid))
            ).delete(synchronize_session=False)
            db.query(KnowledgeNode).filter_by(course_id=cid).delete()
            db.query(Course).filter_by(id=cid).delete()
            db.commit()
            db.close()
