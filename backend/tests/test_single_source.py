"""单源模式（只有课件 / 只有教材）的单测。

覆盖：
- 只有课件：不做教材入库/目录对齐，按 PPT 节划分合成，溯源只用 PPT；
- 只有教材：按教材目录分节（章有子节用子节），溯源只用教材页；
- 闸门在两路证据缺失时明确拒绝另一路的来源；
- 合成提示词确实不再要求不存在的证据（示例 JSON 里也不会出现）。
"""
import re

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.models.entities  # noqa: F401
from app.core.database import Base
from app.models.entities import Course, IngestJob, KnowledgeNode
from app.pipeline import gate
from app.pipeline.aligner import sections_from_plans, sections_from_toc
from app.pipeline.pptx_track import SectionPlan
from app.schemas.pipeline import (
    AlignedSection,
    AuditResult,
    MapNode,
    SectionMap,
    SlideCard,
    SourceRef,
    TocEntry,
)


# ---------- 分节：教材目录 ----------

def _toc():
    return [
        TocEntry(title="第3章 传输层", page=3, level=1, children=[
            TocEntry(title="3.1 传输层概述", page=3, level=2),
            TocEntry(title="3.2 UDP", page=5, level=2),
            TocEntry(title="本章小结", page=23, level=2),
        ]),
        TocEntry(title="第4章 网络层", page=99, level=1),   # 指向书外，应被丢掉
    ]


def test_sections_from_toc_uses_children_and_closes_ranges():
    secs = sections_from_toc(_toc(), 24, "第3章 传输层")
    assert [s.title for s in secs] == ["3.1 传输层概述", "3.2 UDP", "本章小结"]
    assert [(s.textbook_start, s.textbook_end) for s in secs] == [(3, 4), (5, 22), (23, 24)]
    assert all(s.slide_pages == [] and s.has_textbook for s in secs)


def test_sections_from_toc_falls_back_to_chapter_and_whole_book():
    toc = [TocEntry(title="第2章 物理层", page=10, level=1),
           TocEntry(title="第3章 传输层", page=30, level=1)]
    secs = sections_from_toc(toc, 60, "第3章 传输层")
    assert [(s.title, s.textbook_start, s.textbook_end) for s in secs] == [
        ("第2章 物理层", 10, 29), ("第3章 传输层", 30, 60),
    ]
    empty = sections_from_toc([], 20, "第3章 传输层")
    assert len(empty) == 1 and (empty[0].textbook_start, empty[0].textbook_end) == (1, 20)


# ---------- 分节：只有课件 ----------

def test_sections_from_plans_covers_every_slide_without_textbook():
    cards = [SlideCard(page=i) for i in range(1, 7)]
    plans = [SectionPlan(title="3.1 UDP", pages=[2, 3]), SectionPlan(title="3.2 TCP", pages=[5, 6])]
    secs = sections_from_plans(plans, cards, "第3章 传输层")
    assert [s.title for s in secs] == ["3.1 UDP", "3.2 TCP"]
    assert sorted(p for s in secs for p in s.slide_pages) == [1, 2, 3, 4, 5, 6]  # 漏页归入最近的节
    assert all(s.textbook_start == 0 and not s.has_textbook for s in secs)


# ---------- 闸门：单源边界 ----------

def _node(**kw) -> MapNode:
    base = {"title": "UDP 无连接", "kind": "point", "sources": [SourceRef(type="ppt", ppt_page=2)]}
    base.update(kw)
    return MapNode(**base)


def test_gate_rejects_textbook_source_when_no_textbook():
    node = _node(sources=[SourceRef(type="textbook", start_page=1)])
    errs = gate.validate_section_map(
        [node], {2}, 0, "", None, {}, None, {2: "UDP 无连接"}, require_textbook_source=False,
    )
    assert any("没有教材证据" in e for e in errs)


def test_gate_rejects_ppt_source_when_no_slides():
    node = _node(sources=[SourceRef(type="textbook", start_page=3)])
    errs = gate.validate_section_map([node], set(), 10, "教材原文", None, {3: "教材原文"}, (3, 3), {}, True)
    assert errs == []   # 只有教材：教材来源合法

    bad = _node(sources=[SourceRef(type="ppt", ppt_page=3)])
    errs = gate.validate_section_map([bad], set(), 10, "教材原文", None, {3: "教材原文"}, (3, 3), {}, True)
    assert any("没有课件页" in e for e in errs)


def test_gate_accepts_ppt_only_evidence():
    node = _node(sources=[SourceRef(type="ppt", ppt_page=2)])
    errs = gate.validate_section_map(
        [node], {2}, 0, "", None, {}, None, {2: "UDP 无连接，尽最大努力交付"}, require_textbook_source=False,
    )
    assert errs == []


# ---------- 合成提示词：不要求不存在的证据 ----------

@pytest.fixture
def synth_capture(monkeypatch):
    from app.pipeline import synthesizer

    box: dict[str, str] = {}

    async def fake_chat(db, role, system, user, schema, **kw):
        box["user"] = user
        return SectionMap(section_title="s", nodes=[])

    monkeypatch.setattr(synthesizer, "chat_json", fake_chat)
    return synthesizer, box


@pytest.mark.asyncio
async def test_synth_prompt_for_ppt_only(synth_capture, tmp_path):
    synth, box = synth_capture
    sec = AlignedSection(title="3.1 UDP", slide_pages=[2, 3], textbook_start=0, textbook_end=0)
    await synth.synthesize_section(None, "第3章", sec,
                                   [SlideCard(page=2, title="3.1 UDP", bullets=["无连接"])], str(tmp_path))
    user = box["user"]
    assert "本节只有课件" in user and "本节教材原文" not in user and "end_page" not in user
    assert '"type": "textbook"' not in user          # 示例里也不给不存在的来源


@pytest.mark.asyncio
async def test_synth_prompt_for_textbook_only(synth_capture, tmp_path):
    synth, box = synth_capture
    sec = AlignedSection(title="3.1 UDP", slide_pages=[], textbook_start=5, textbook_end=6)
    await synth.synthesize_section(None, "第3章", sec, [], str(tmp_path))
    user = box["user"]
    assert "本节只有教材" in user and "本节 PPT 页面" not in user
    assert '"type": "ppt"' not in user
    assert "教材 start_page/end_page 只能在 5~6 之间" in user


# ---------- 端到端（mock 模型）：两种模式都能建出树 ----------

def _fake_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'e2e.db').as_posix()}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr("app.pipeline.runner.SessionLocal", S)
    monkeypatch.setattr("app.pipeline.runner.renderer.render_slides", lambda *a, **k: None)
    return S


def _make_fake_chat(kind: str):
    """按提示词里允许的页码取第一个，返回一条合法的小树（PPT / 教材各一种）。"""
    async def fake_chat(db, role, system, user, schema, **kw):
        if role == "section_synth":
            if kind == "ppt":
                m = re.search(r"ppt_page 只能是 \[([0-9, ]+)\]", user)
                page = int(m.group(1).split(",")[0])
                src = SourceRef(type="ppt", ppt_page=page)
            else:
                m = re.search(r"教材 start_page/end_page 只能在 (\d+)~(\d+)", user)
                page = int(m.group(1))
                src = SourceRef(type="textbook", start_page=page)
            return SectionMap(section_title="s", nodes=[
                MapNode(title=f"{kind} 知识点", kind="point", sources=[src], children=[
                    MapNode(title="一条事实", kind="extension", sources=[src]),
                ]),
            ])
        if role == "audit":
            return AuditResult(findings=[])
        raise AssertionError(f"未预期的角色 {role}（单源模式不该调用）")

    return fake_chat


@pytest.mark.asyncio
async def test_pipeline_runs_with_courseware_only(tmp_path, monkeypatch):
    from scripts.make_samples import make_pptx

    from app.pipeline.runner import _run

    make_pptx(str(tmp_path / "ch3.pptx"))
    S = _fake_db(tmp_path, monkeypatch)
    fake = _make_fake_chat("ppt")
    for mod in ("app.pipeline.synthesizer", "app.agents.audit"):
        monkeypatch.setattr(f"{mod}.chat_json", fake)
    db = S()
    course = Course(id="deck", name="课件课", chapter="", data_dir=str(tmp_path / "data"))
    db.add(course)
    db.flush()
    job = IngestJob(course_id="deck", chapter_name="第3章 传输层",
                    pptx_path=str(tmp_path / "ch3.pptx"), pdf_path="")
    db.add(job)
    db.commit()
    await _run(job.id)
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done", job.error
    nodes = db.execute(select(KnowledgeNode)).scalars().all()
    points = [n for n in nodes if n.kind == "point"]
    assert points and all(s["type"] == "ppt" for n in nodes for s in n.sources)
    assert not (tmp_path / "data" / "textbook" / "pages").exists()   # 没有教材就不该有教材缓存
    db.close()


@pytest.mark.asyncio
async def test_pipeline_runs_with_textbook_only(tmp_path, monkeypatch):
    from scripts.make_samples import make_pdf

    from app.pipeline.runner import _run

    make_pdf(str(tmp_path / "tb.pdf"))
    S = _fake_db(tmp_path, monkeypatch)
    fake = _make_fake_chat("textbook")
    for mod in ("app.pipeline.synthesizer", "app.agents.audit"):
        monkeypatch.setattr(f"{mod}.chat_json", fake)
    db = S()
    course = Course(id="book", name="教材课", chapter="", data_dir=str(tmp_path / "data"))
    db.add(course)
    db.flush()
    job = IngestJob(course_id="book", chapter_name="第3章 传输层",
                    pptx_path="", pdf_path=str(tmp_path / "tb.pdf"))
    db.add(job)
    db.commit()
    await _run(job.id)
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done", job.error
    nodes = db.execute(select(KnowledgeNode)).scalars().all()
    points = [n for n in nodes if n.kind == "point"]
    assert points and all(s["type"] == "textbook" for n in nodes for s in n.sources)
    assert job.total_pages == 220
    db.close()
