"""阶段五（P4/P5）后端测试：闸门证据边界 / 判分推导 / 遗忘衰减 / 多章累积 / 录音挂载 /
考点加权 / 转写解析 / 学情统计与急救清单 API。全部离线（conftest 禁网）。"""
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models.entities import (
    AppSettings,
    Course,
    KnowledgeNode,
    MasteryHistory,
    MasteryState,
    QuizMessage,
    QuizSession,
)
from app.pipeline import audio_track, exam_focus, gate
from app.pipeline.runner import SectionResult, _chapter_key, _rebuild_nodes
from app.pipeline.transcript import Segment, Transcript, format_ts, load_transcript_file, parse_ts
from app.schemas.pipeline import (
    AudioMount,
    AudioMountResult,
    ExamMatch,
    ExamMatchResult,
    MapNode,
    QuizJudge,
    SectionMap,
    SourceRef,
)

SEC_PAGES = {4, 5, 6}
TB_RANGE = (214, 216)
TOTAL = 220
TB_MAP = {
    214: "--- [PAGE 214] ---\nTCP 是面向连接的、可靠的、基于字节流的传输层通信协议，提供全双工通信。",
    215: "--- [PAGE 215] ---\n三次握手需要 SYN、SYN+ACK、ACK 三个报文。若采用两次握手，已失效的连接请求报文突然到达服务端会浪费资源。",
    216: "--- [PAGE 216] ---\n连接释放需要 FIN 与 ACK 交互四次，主动方等待 2MSL。",
}


# ---------- 闸门 ----------

class TestGateEvidence:
    def test_evidence_range_is_hard(self):
        n = MapNode(title="x", kind="point", sources=[
            SourceRef(type="ppt", ppt_page=2),                            # 不在本节 slide 页
            SourceRef(type="textbook", chapter="第3章", start_page=200),  # 不在本节教材区间
        ])
        errs = gate.node_errors(n, SEC_PAGES, TOTAL, "", TB_MAP, TB_RANGE)
        assert any("PPT 页码不在本节范围" in e for e in errs)
        assert any("不在本节证据区间" in e for e in errs)
        assert gate.node_errors(n, {2, 4, 5, 6}, TOTAL) == []  # 不给区间约束时只校验存在性

    def test_quote_checked_against_own_cited_pages(self):
        title = "定义「三次握手需要 SYN、SYN+ACK、ACK 三个报文」"
        good = MapNode(title=title, kind="definition",
                       sources=[SourceRef(type="textbook", chapter="第3章", start_page=215)])
        bad = MapNode(title=title, kind="definition",
                      sources=[SourceRef(type="textbook", chapter="第3章", start_page=214)])
        assert gate.check_citations(good, "", "x", TB_MAP) == ([], False)
        errs, _ = gate.check_citations(bad, "", "x", TB_MAP)
        assert any("引文不属实" in e for e in errs)  # 同一句引文，引错页即判不属实

    def test_paraphrase_coverage_is_length_independent(self):
        ev = "TCP是面向连接的可靠的基于字节流的传输层通信协议" * 30  # 长证据
        assert gate.paraphrase_coverage("TCP是面向连接的、可靠的、基于字节流的传输层通信协议", ev) > 0.8
        assert gate.paraphrase_coverage("量子纠缠的薛定谔方程描述了波函数的统计诠释", ev) < 0.2

    def test_low_relevance_paraphrase_flagged_for_audit(self):
        n = MapNode(title="核心定义：量子纠缠的薛定谔方程描述了波函数的统计诠释", kind="definition",
                    sources=[SourceRef(type="textbook", chapter="第3章", start_page=214)])
        needs: list[str] = []
        errs = gate.validate_section_map([n], SEC_PAGES, TOTAL, "", needs, TB_MAP, TB_RANGE)
        assert errs == [] and needs  # 不阻塞，但交语义审计定向复核

    def test_normalize_chapter_labels(self):
        n = MapNode(title="x", kind="point", sources=[
            SourceRef(type="ppt", ppt_page=5),
            SourceRef(type="textbook", chapter="第7章", start_page=215),
        ], children=[MapNode(title="c", kind="definition",
                             sources=[SourceRef(type="textbook", start_page=216)])])
        gate.normalize_chapter_labels([n], "第3章")
        assert n.sources[1].chapter == "第3章" and n.children[0].sources[0].chapter == "第3章"

    def test_node_errors_are_per_node(self):
        good = MapNode(title="a", kind="point", sources=[SourceRef(type="ppt", ppt_page=5)])
        bad = MapNode(title="b", kind="point", sources=[SourceRef(type="ppt", ppt_page=99)])
        bad.children = [MapNode(title="c", kind="definition", sources=[SourceRef(type="ppt", ppt_page=5)])]
        by = gate.collect_node_errors([good, bad], SEC_PAGES, TOTAL)
        assert set(by) == {id(bad)}  # 出错节点的合法子节点不连坐（按节点归属，不按标题）


# ---------- 判分推导 ----------

@pytest.mark.parametrize("scores,key,expected", [
    ((2, 2, 2), False, "pass"), ((2, 2, 1), False, "pass"),
    ((2, 1, 1), False, "partial"), ((1, 1, 1), False, "partial"),
    ((0, 1, 0), False, "fail"), ((2, 2, 2), True, "fail"),
])
def test_verdict_derived_from_scores(scores, key, expected):
    j = QuizJudge(points=scores[0], terms=scores[1], logic=scores[2], key_error=key, verdict="pass")
    assert j.verdict == expected  # 模型自报 pass 也不算数


# ---------- 遗忘衰减 ----------

def _course_with_point(db, state="mastered", last_quiz=None):
    course = Course(id="c1", name="计算机网络", data_dir="data/c1")
    chapter = KnowledgeNode(course_id="c1", title="第3章", kind="chapter")
    db.add_all([course, chapter])
    db.flush()
    sec = KnowledgeNode(course_id="c1", parent_id=chapter.id, title="3.2 TCP", kind="section")
    db.add(sec)
    db.flush()
    node = KnowledgeNode(course_id="c1", parent_id=sec.id, title="TCP三次握手", kind="point",
                         priority=1, sources=[{"type": "ppt", "ppt_page": 5},
                                              {"type": "textbook", "chapter": "第3章",
                                               "start_page": 215, "end_page": 216}])
    db.add(node)
    db.flush()
    db.add(MasteryState(node_id=node.id, state=state, streak=2, last_quiz_at=last_quiz))
    db.commit()
    return course, node


class TestDecay:
    def test_naive_datetime_from_sqlite_is_handled(self, db):
        from app.services.mastery import apply_decay_for_course

        _course_with_point(db, "mastered", datetime(2026, 11, 1, 12, 0, 0))  # naive（SQLite 口径）
        now = datetime(2026, 11, 24, tzinfo=timezone.utc)
        assert apply_decay_for_course(db, "c1", now=now) == 1
        m = db.execute(select(MasteryState)).scalar_one()
        assert m.state == "reviewing" and m.streak == 0

    def test_recent_mastery_not_decayed(self, db):
        from app.services.mastery import apply_decay_for_course

        _course_with_point(db, "mastered", datetime.now(timezone.utc) - timedelta(days=2))
        assert apply_decay_for_course(db, "c1") == 0

    def test_explicit_off_overrides_env(self, db):
        from app.services.mastery import apply_decay_for_course, get_decay_days, set_decay_days

        db.add(AppSettings(id=1))
        db.commit()
        assert get_decay_days(db) == 7          # 未设置 → env 默认
        set_decay_days(db, 0)
        assert get_decay_days(db) == 0          # 显式关闭
        _course_with_point(db, "mastered", datetime(2026, 11, 1, 12, 0, 0))
        assert apply_decay_for_course(db, "c1") == 0
        set_decay_days(db, 30)
        assert get_decay_days(db) == 30


# ---------- 多章累积 ----------

def _res(sec_title, point_title):
    return [SectionResult(sec_title, SectionMap(section_title=sec_title, nodes=[
        MapNode(title=point_title, kind="point", sources=[SourceRef(type="ppt", ppt_page=2)])]))]


class TestMultiChapter:
    def test_same_chapter_replaced_others_kept(self, db):
        course, old = _course_with_point(db)  # 第3章：TCP三次握手（已 mastery）
        _rebuild_nodes(db, course, "第4章 网络层", _res("4.1 IP", "IP 地址分类"))
        roots = db.execute(select(KnowledgeNode).where(KnowledgeNode.parent_id.is_(None))).scalars().all()
        assert {r.title for r in roots} == {"第3章", "第4章 网络层"}

        _rebuild_nodes(db, course, "第三章 传输层", _res("3.2 TCP", "TCP 连接管理"))  # 同章不同写法
        roots = db.execute(select(KnowledgeNode).where(KnowledgeNode.parent_id.is_(None))).scalars().all()
        assert len(roots) == 2
        titles = {n.title for n in db.execute(select(KnowledgeNode)).scalars()}
        assert "TCP 连接管理" in titles and "TCP三次握手" not in titles
        assert "IP 地址分类" in titles                       # 其他章不受影响
        assert db.get(MasteryState, old.id) is None          # 被替换子树的学情一并清理，无孤儿

    def test_chapter_key_normalizes_numerals(self):
        assert _chapter_key("第3章 传输层") == _chapter_key("第三章传输层") == "3章"
        assert _chapter_key("第12讲 脉管") == "12讲"
        assert _chapter_key("Chapter 5") == "Chapter5"


# ---------- 录音挂载 ----------

def _lecture():
    return Transcript(segments=[
        Segment(0, 8, "这一块主要出选择题。"),
        Segment(8, 30, "那为什么不能两次握手？这个必考，画个星号。"),
        Segment(30, 40, "下课。"),
    ], duration=40, backend="test")


class TestAudioTrack:
    def test_split_interesting_marks_emphasis(self):
        rows = audio_track.split_interesting(_lecture())
        assert [r[0] for r in rows] == ["00:00", "00:08"]  # 「下课。」过短被过滤
        assert rows[0][2] and rows[1][2]                   # 选择题 / 必考 命中考点关键词

    def test_validate_mounts_uses_transcript_as_truth(self):
        mounts = AudioMountResult(mounts=[
            AudioMount(section_title="s", node_title="n", time=t, text=x, is_emphasis=False)
            for t, x in [
                ("00:08", "模型改写过的一句话，和转写对不上"),   # 时间对 → 采用转写原句
                ("41:20", "这一块主要出选择题"),                  # 时间错、原句在 → 修正时间
                ("41:20", "转写里根本没有这句话"),                # 无据 → 丢弃
                ("00:08", "重复挂同一段"),                       # 重复 → 丢弃
            ]
        ])
        ok = audio_track.validate_mounts(mounts, _lecture()).mounts
        assert [(m.time, m.text) for m in ok] == [
            ("00:08", "那为什么不能两次握手？这个必考，画个星号。"),  # 模型改写过的原句被转写原文替换
            ("00:00", "这一块主要出选择题。"),                          # 时间戳被修正为真实分段起点
        ]
        assert ok[0].is_emphasis and ok[1].is_emphasis


# ---------- 考点加权 ----------

class TestExamFocus:
    def test_read_focus_text_txt_and_docx(self, tmp_path):
        (tmp_path / "重点.txt").write_text("1. 三次握手 必考", encoding="utf-8")
        assert "三次握手" in exam_focus.read_focus_text(str(tmp_path / "重点.txt"))
        with zipfile.ZipFile(tmp_path / "真题.docx", "w") as zf:
            zf.writestr("word/document.xml", "<w:document><w:body><w:p><w:r><w:t>TCP 拥塞控制</w:t></w:r></w:p></w:body></w:document>")
        assert "拥塞控制" in exam_focus.read_focus_text(str(tmp_path / "真题.docx"))

    def test_apply_matches_validates_nodes(self, db):
        _course_with_point(db)
        result = ExamMatchResult(matches=[
            ExamMatch(node_title="TCP三次握手", point_topics=["三次握手"], hints=["必考：会画图说明", "真题出现：2024 简答"]),
            ExamMatch(node_title="不存在的节点", point_topics=["x"], hints=[]),
            ExamMatch(node_title="", point_topics=["滑动窗口"], is_new=True, suggested_title="滑动窗口与流量控制"),
        ])
        stat = exam_focus.apply_exam_matches(db, "c1", result)
        assert stat["applied"] == 1 and len(stat["unmatched"]) == 2
        node = db.execute(select(KnowledgeNode).where(KnowledgeNode.title == "TCP三次握手")).scalar_one()
        assert node.priority == 1 and {"高频考点", "真题出现"} <= set(node.labels)
        assert node.exam_hints[:1] == ["必考：会画图说明"]


# ---------- 转写 ----------

class TestTranscript:
    def test_formats_round_trip(self):
        for sec, ts in ((0, "00:00"), (1254, "20:54"), (5430, "1:30:30")):
            assert format_ts(sec) == ts and parse_ts(ts) == sec

    def test_parse_ts_milliseconds(self):
        """WebVTT/SRT 的毫秒不能被当成秒段（曾经 01:05.500 被算成 4400 秒）。"""
        assert parse_ts("01:05.500") == 65.5
        assert parse_ts("00:01:05.500") == 65.5
        assert parse_ts("00:00:01,000") == 1.0
        assert parse_ts("bogus") is None and parse_ts("1:2") is None

    def test_import_txt_srt_vtt_json(self, tmp_path):
        (tmp_path / "a.txt").write_text("[00:12] 第一句\n没有时间戳的续行\n00:40-00:55 第二句\n", encoding="utf-8")
        segs = load_transcript_file(tmp_path / "a.txt").segments
        assert [(format_ts(s.start), s.text) for s in segs] == [("00:12", "第一句 没有时间戳的续行"), ("00:40", "第二句")]

        (tmp_path / "b.srt").write_text("1\n00:00:01,000 --> 00:00:03,500\n你好\n\n2\n00:00:04,000 --> 00:00:06,000\n世界\n", encoding="utf-8")
        assert [s.text for s in load_transcript_file(tmp_path / "b.srt").segments] == ["你好", "世界"]

        (tmp_path / "c.vtt").write_text("WEBVTT\n\n00:01.000 --> 00:03.000\n维特比\n", encoding="utf-8")
        assert load_transcript_file(tmp_path / "c.vtt").segments[0].text == "维特比"

        (tmp_path / "d.json").write_text(json.dumps({"segments": [{"start": 1, "end": 2, "text": "j"}]}), encoding="utf-8")
        assert load_transcript_file(tmp_path / "d.json").backend == "transcript"


# ---------- 学情统计 / 急救清单 / 教材原文 / 标重点 ----------

@pytest.fixture
def seeded(isolated_app):
    client, S = isolated_app
    db = S()
    cid = client.post("/api/courses", json={"name": "计算机网络", "chapter": "第3章 传输层"}).json()["id"]
    chapter = KnowledgeNode(course_id=cid, title="第3章 传输层", kind="chapter")
    db.add(chapter)
    db.flush()
    sec = KnowledgeNode(course_id=cid, parent_id=chapter.id, title="3.2 TCP三次握手", kind="section")
    db.add(sec)
    db.flush()
    now = datetime.now(timezone.utc)
    p1 = KnowledgeNode(course_id=cid, parent_id=sec.id, title="TCP三次握手", kind="point", priority=1,
                       labels=["高频考点"], sources=[{"type": "ppt", "ppt_page": 5},
                                                     {"type": "textbook", "chapter": "第3章",
                                                      "start_page": 215, "end_page": 216}])
    p2 = KnowledgeNode(course_id=cid, parent_id=sec.id, title="UDP 校验", kind="point",
                       sources=[{"type": "textbook", "chapter": "第3章", "start_page": 201}])
    p3 = KnowledgeNode(course_id=cid, parent_id=sec.id, title="UDP 特点", kind="point")
    db.add_all([p1, p2, p3])
    db.flush()
    db.add_all([
        MasteryState(node_id=p1.id, state="weak", streak=0, last_quiz_at=now, updated_at=now),
        MasteryState(node_id=p2.id, state="reviewing", streak=1, last_quiz_at=now - timedelta(days=9), updated_at=now),
        MasteryHistory(course_id=cid, node_id=p1.id, verdict="partial", score=4, created_at=now - timedelta(days=1)),
        MasteryHistory(course_id=cid, node_id=p1.id, verdict="fail", score=2, created_at=now),  # 末次 fail → 红
        MasteryHistory(course_id=cid, node_id=p2.id, verdict="pass", score=6, created_at=now - timedelta(days=9)),
    ])
    s = QuizSession(node_id=p1.id)
    db.add(s)
    db.flush()
    db.add_all([
        QuizMessage(session_id=s.id, role="assistant", content="为什么不能两次握手？"),
        QuizMessage(session_id=s.id, role="judge", content="fail",
                    result={"misses": ["资源浪费的后果"], "key_error_detail": "混淆 SYN 与 ACK"}),
    ])
    db.commit()
    yield client, db, cid, (p1.id, p2.id, p3.id)
    db.close()


class TestInsightsAndCram:
    def test_insights(self, seeded):
        client, db, cid, (p1, p2, p3) = seeded
        ins = client.get(f"/api/courses/{cid}/insights").json()
        assert ins["total_points"] == 3
        assert ins["counts"] == {"mastered": 0, "reviewing": 1, "weak": 1, "unseen": 1}
        assert ins["week_quizzes"] == 2 and ins["total_quizzes"] == 3 and ins["streak_days"] == 2  # 今天+昨天
        assert ins["sections"][0]["title"] == "3.2 TCP三次握手" and ins["sections"][0]["total"] == 3
        assert ins["weak_top"][0]["title"] == "TCP三次握手" and ins["weak_top"][0]["state"] == "weak"
        curve = ins["curve"]
        assert curve[-1]["date"] == datetime.now(timezone.utc).date().isoformat()
        assert curve[-1]["percent"] == round((0 + 0.5 * 1) / 3 * 100)  # 当日末：黄1 红1 灰1
        assert curve[-1]["quizzes"] == 1 and curve[0]["quizzes"] == 1  # 首日 1 次（9 天前那次）、今日 1 次

    def test_cram_lists_non_green_with_context(self, seeded):
        client, db, cid, _ = seeded
        cram = client.get(f"/api/courses/{cid}/cram").json()
        assert (cram["total"], cram["weak"], cram["reviewing"]) == (2, 1, 1)
        first = cram["items"][0]  # 考点优先 → 红先于黄
        assert first["title"] == "TCP三次握手" and first["state"] == "weak"
        assert first["last_question"] == "为什么不能两次握手？"
        assert first["last_misses"] == ["资源浪费的后果"] and first["key_error_detail"] == "混淆 SYN 与 ACK"
        assert first["sources_rendered"] == "来源：PPT P5 | 教材第3章 P215-216"
        assert [i["state"] for i in client.get(f"/api/courses/{cid}/cram?state=reviewing").json()["items"]] == ["reviewing"]

    def test_exports(self, seeded):
        client, db, cid, _ = seeded
        r = client.get(f"/api/courses/{cid}/cram/export/xmind")
        assert r.status_code == 200 and r.content[:2] == b"PK"
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            content = json.loads(zf.read("content.json"))
        titles = [t["title"] for t in content[0]["rootTopic"]["children"]["attached"]]
        assert "UDP 校验" in titles and "UDP 特点" not in titles  # 只含非绿
        r = client.get(f"/api/courses/{cid}/cram/export/pdf")
        assert r.status_code == 200 and r.content[:5] == b"%PDF-"

    def test_priority_toggle_and_textbook_pages(self, seeded):
        client, db, cid, ids = seeded
        p1, _, p3 = ids
        assert client.post(f"/api/nodes/{p1}/priority", json={"priority": 0}).json() == {"ok": True, "priority": 0}
        assert "高频考点" not in client.get(f"/api/nodes/{p1}").json()["labels"]  # 取消重点 → 去标签
        assert client.post(f"/api/nodes/{p3}/priority", json={"priority": 1}).json()["priority"] == 1
        assert client.get(f"/api/nodes/{p3}").json()["labels"] == ["高频考点"]
        pages = client.get(f"/api/courses/{cid}/textbook/pages?pages=215,216").json()["pages"]
        assert [p["page"] for p in pages] == [215, 216]  # 未建库的课程页缓存为空，但页码解析正确

    def test_settings_decay_roundtrip(self, isolated_app):
        client = isolated_app[0]
        assert client.get("/api/settings").json()["decay_days"] == 7
        client.put("/api/settings", json={"decay_days": 0})
        assert client.get("/api/settings").json()["decay_days"] == 0
        client.put("/api/settings", json={"decay_days": 21})
        assert client.get("/api/settings").json()["decay_days"] == 21


# ---------- 首轮真实联调暴露的问题（逐条固化为回归） ----------

class TestHardeningAfterRealRun:
    def test_quote_from_cited_slide_is_valid(self):
        """引文可以出自课件页；但必须是节点自己引用的那一页。"""
        ppt = {2: "3.1 UDP\n无连接\n尽最大努力交付\n面向报文", 3: "UDP 校验\n伪首部\n校验范围"}
        n = MapNode(title="「尽最大努力交付」：不保证可靠", kind="definition",
                    sources=[SourceRef(type="ppt", ppt_page=2)])
        assert gate.check_citations(n, "", "x", None, ppt) == ([], False)
        wrong = MapNode(title="「尽最大努力交付」", kind="definition",
                        sources=[SourceRef(type="ppt", ppt_page=3)])
        errs, _ = gate.check_citations(wrong, "", "x", None, ppt)
        assert any("引文不属实" in e for e in errs)

    def test_nested_point_is_kept(self):
        """层次导图：知识点可以在任意深度（概念下面挂属性、属性下面再分），嵌套的 point 不再降级；
        模型不听话写出的 definition / steps（定义和过程也是知识点）归一为 point。"""
        n = MapNode(title="p", kind="point", sources=[SourceRef(type="ppt", ppt_page=5)],
                    children=[MapNode(title="c", kind="point", sources=[SourceRef(type="ppt", ppt_page=5)]),
                              MapNode(title="d", kind="definition", sources=[SourceRef(type="ppt", ppt_page=5)])])
        assert gate.normalize_kinds([n]) == 1
        assert [c.kind for c in n.children] == ["point", "point"]

    def test_audio_source_range_format(self):
        from pydantic import ValidationError

        from app.schemas.pipeline import SOURCE_PATTERN

        assert SOURCE_PATTERN.match("来源：PPT P5 | 录音 01:33-02:39 | 录音 03:10")
        assert SOURCE_PATTERN.match("来源：录音 1:30:30")
        with pytest.raises(ValidationError):
            SourceRef(type="audio", time="约 1 分 33 秒")  # 自由文本时间不接受

    def test_merge_time_ranges(self):
        assert audio_track._merge_time_ranges([93, 98, 104, 154, 190, 400]) == [(93, 190), (400, 400)]
        assert audio_track._merge_time_ranges([93, 98, 104, 154, 190, 400], max_ranges=1) == [(93, 400)]
        assert audio_track._range_label(93, 93) == "01:33"
        assert audio_track._range_label(93, 159) == "01:33-02:39"

    def test_validate_mounts_prefers_cleaned_point(self):
        """节点里展示纠错后的课堂要点；定位不到真实分段的挂载丢弃。"""
        mounts = AudioMountResult(mounts=[
            AudioMount(section_title="s", node_title="n", time="00:08", point="这个必考，画个星号"),
        ])
        ok = audio_track.validate_mounts(mounts, _lecture()).mounts
        assert (ok[0].text, ok[0].time, ok[0].is_emphasis) == ("这个必考，画个星号", "00:08", True)
        ghost = AudioMountResult(mounts=[
            AudioMount(section_title="s", node_title="n", time="07:00", point="转写里根本没有的结论"),
        ])
        assert audio_track.validate_mounts(ghost, _lecture()).mounts == []

    def test_audit_delete_removes_node(self):
        """无依据/无价值的节点由审计员删除（而不是被硬改成元信息节点）。"""
        from app.agents.audit import apply_findings
        from app.schemas.pipeline import AlignedSection, AuditFinding

        sec = AlignedSection(title="3.2 TCP", slide_pages=[4, 5, 6], textbook_start=214, textbook_end=216)
        sm = SectionMap(section_title="s", nodes=[MapNode(
            title="TCP 三次握手", kind="point", sources=[SourceRef(type="ppt", ppt_page=5)],
            children=[MapNode(title="PPT 页面标题：3.2 TCP", kind="extension",
                              sources=[SourceRef(type="ppt", ppt_page=5)])],
        )])
        sm2, logs, pending = apply_findings(
            sm, [AuditFinding(node_title="PPT 页面标题：3.2 TCP", action="delete", issue="页面元信息，无学习价值")],
            "第3章", sec, {4, 5, 6}, TOTAL, "",
        )
        assert sm2.nodes[0].children == [] and pending == []
        assert logs[0]["action"] == "delete" and logs[0]["before_title"].startswith("PPT 页面标题")

    def test_cram_export_survives_nested_unseen_point(self, seeded):
        """曾在线上崩溃：急救清单子树里混有未学的嵌套知识点（KeyError: 'unseen'）。"""
        client, db, cid, (p1, _, _) = seeded
        import io
        import zipfile

        nested = KnowledgeNode(course_id=cid, parent_id=p1, title="三次握手中的 SYN 报文", kind="point")
        db.add(nested)
        db.flush()
        db.add(MasteryState(node_id=nested.id, state="unseen", streak=0))
        db.commit()
        r = client.get(f"/api/courses/{cid}/cram/export/xmind")
        assert r.status_code == 200, r.text
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            root = json.loads(zf.read("content.json"))[0]["rootTopic"]
        child = root["children"]["attached"][0]["children"]["attached"][0]
        assert child["title"] == "三次握手中的 SYN 报文" and "markers" not in child


# ---------- 第二轮真实联调暴露的问题 ----------

class TestHardeningRound2:
    def test_trim_blank_edges(self, tmp_path):
        """对齐区间两端的空白页由代码裁掉；整段无文字层（扫描版未 OCR）则原样返回。"""
        from app.pipeline import textbook as tb

        d = tmp_path / "textbook" / "pages"
        d.mkdir(parents=True)
        for page, text in ((200, "UDP 内容"), (201, "校验和"), (202, ""), (203, "")):
            (d / f"page_{page:04d}.txt").write_text(f"--- [PAGE {page}] ---{chr(10)}{text}", encoding="utf-8")
        assert tb.trim_blank_edges(str(tmp_path), 200, 203) == (200, 201)
        assert tb.trim_blank_edges(str(tmp_path), 202, 203) == (202, 203)
        assert tb.trim_blank_edges(str(tmp_path), 500, 502) == (500, 502)

    def test_judge_items_cleaned(self):
        from app.services.tutor import _clean_items

        assert _clean_items(["× 未说明后果", "• ", "", "✗ 逻辑缺失", "  ✓ 要点命中", None]) == [
            "未说明后果", "逻辑缺失", "要点命中",
        ]

    def test_golden_title_coverage(self):
        """标注是短标签、生成标题更具体时也要能对上；过短的候选不能冒充。"""
        from app.quality.golden import match_title

        nodes = [("UDP 的三大特点：无连接、尽最大努力交付、面向报文", [200, 201]), ("TCP 三次握手", [215])]
        assert match_title("UDP特点", nodes)[1] == [200, 201]
        assert match_title("TCP三次握手", nodes)[0] == "TCP 三次握手"
        assert match_title("拥塞控制", nodes) is None

    async def test_audit_uses_slide_images_then_falls_back(self, monkeypatch, tmp_path):
        """审计带原始 slide 图（PLAN §4.3）；强模型支持看图则用强模型；带图失败退回文本审计不漏审。"""
        from app.agents import audit as audit_mod
        from app.schemas.pipeline import AlignedSection, AuditResult
        from app.services.llm import LLMError

        calls: dict = {}

        async def fake_vision(db, role, system, prompt, images, schema, **kw):
            calls["tier"] = kw.get("tier")
            calls["images"] = len(images)
            raise LLMError("该模型不支持图片输入")

        async def fake_json(db, role, system, user, schema, **kw):
            calls["json"] = True
            return schema.model_validate({"findings": []})

        monkeypatch.setattr(audit_mod, "chat_vision", fake_vision)
        monkeypatch.setattr(audit_mod, "chat_json", fake_json)
        monkeypatch.setattr("app.core.config.settings.strong_supports_vision", True)
        sec = AlignedSection(title="3.2 TCP", slide_pages=[5], textbook_start=215, textbook_end=216)
        sm = SectionMap(section_title="3.2 TCP", nodes=[MapNode(
            title="TCP 三次握手", kind="point", sources=[SourceRef(type="ppt", ppt_page=5)])])
        out = await audit_mod.audit_section(None, "第3章", sec, sm, [], "", None, None,
                                            slide_images=[tmp_path / "slide_05.png"])
        assert isinstance(out, AuditResult)
        assert calls == {"tier": "strong", "images": 1, "json": True}

    async def test_chat_vision_tier_selects_model(self, monkeypatch, tmp_path):
        from app.schemas.pipeline import ExamFocus
        from app.services import llm

        seen: list[str] = []

        async def fake_post(url, headers, payload):
            seen.append(payload["model"])
            return 200, "", {"choices": [{"message": {"content": '{"points": []}'}}]}

        monkeypatch.setattr(llm, "_post", fake_post)
        monkeypatch.setattr(llm, "load_llm_config", lambda db: {
            "base_url": "http://x", "api_key": "k", "strong": "STRONG", "flash": "F", "vision": "VISION"})
        img = tmp_path / "a.png"
        img.write_bytes(b"not-really-a-png")
        await llm.chat_vision(None, "audit", "s", "p", [img], ExamFocus, tier="strong")
        await llm.chat_vision(None, "slide_extract", "s", "p", [img], ExamFocus)
        assert seen == ["STRONG", "VISION"]

    async def test_chat_vision_says_so_when_thinking_eats_the_budget(self, monkeypatch, tmp_path):
        """思考型模型的思考 token 计入 max_tokens：预算不够时正文是空的。真机实测 deepseek-flash 给 600 的预算，
        有的图思考就用掉 600、正文长度 0，一次真实建库里 14 张裁图有 5 张因此「没核验上」——
        原先报的是一句误导人的「输出解析失败：Expecting value」，现在要说清是预算被思考用光。"""
        from app.schemas.pipeline import ExamFocus
        from app.services import llm

        posts = []

        async def fake_post(url, headers, payload):
            posts.append(payload.get("max_tokens"))
            return 200, "", {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}

        monkeypatch.setattr(llm, "_post", fake_post)
        monkeypatch.setattr(llm, "load_llm_config", lambda db: {
            "base_url": "http://x", "api_key": "k", "strong": "S", "flash": "F", "vision": "V"})
        img = tmp_path / "a.png"
        img.write_bytes(b"not-really-a-png")
        with pytest.raises(llm.LLMError, match="被思考 token 用光"):
            await llm.chat_vision(None, "figure_check", "s", "p", [img], ExamFocus, max_tokens=600)
        assert posts == [600]                                   # 空正文不值得带着错误信息再试一轮


class TestHardeningRound3:
    def test_top_level_point_requires_textbook_source(self):
        """「PPT 骨架 + 教材血肉」：本节有对齐教材时，顶层知识点必须带教材来源（闸门硬保证）。"""
        n = MapNode(title="UDP 的基本特点", kind="point", sources=[SourceRef(type="ppt", ppt_page=4)])
        errs = gate.validate_section_map([n], SEC_PAGES, TOTAL, "", None, TB_MAP, TB_RANGE, None, True)
        assert any("缺少教材来源" in e for e in errs)
        assert gate.validate_section_map([n], SEC_PAGES, TOTAL) == []  # 不要求 / 无对齐区间时不强制
        with_tb = MapNode(title="UDP 的基本特点", kind="point", sources=[
            SourceRef(type="ppt", ppt_page=4), SourceRef(type="textbook", chapter="第3章", start_page=214)])
        assert gate.validate_section_map([with_tb], SEC_PAGES, TOTAL, "", None, TB_MAP, TB_RANGE, None, True) == []
        by = gate.collect_node_errors([n], SEC_PAGES, TOTAL, "", TB_MAP, TB_RANGE, None, True)
        assert any("缺少教材来源" in e for e in by[id(n)])

    def test_audit_prompt_includes_speaker_notes(self):
        """审计员要能看到演讲者备注（老师把「必考」写在备注里）。"""
        import inspect

        from app.agents import audit as audit_mod

        src = inspect.getsource(audit_mod.audit_section)
        assert "c.notes" in src
