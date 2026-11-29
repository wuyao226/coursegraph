"""P0 端到端集成测试（mock 模型）：验证建库编排全链路不依赖真实 API key。

覆盖：上传入库 → 文本轨提取 → 目录树 → 粗对齐 → 按节合成（含回炉与待人工）
→ 确定性闸门 → 知识树入库 → .xmind 导出 → 费曼抽查（出题/判分/状态机）。
"""
import asyncio

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.models.entities  # noqa: F401
from app.core.database import Base
from app.models.entities import Course, IngestJob, KnowledgeNode, MasteryState
from app.schemas.pipeline import (
    AlignmentResult,
    AlignedSection,
    MapNode,
    QuizJudge,
    QuizQuestion,
    SectionMap,
    SourceRef,
)

SAMPLES = __import__("pathlib").Path(__file__).parent.parent / "samples"


# ---------- mock 模型：按角色返回预置结果 ----------

async def fake_chat_json(db, role, system, user, schema, **kw):
    if role == "coarse_align":
        return AlignmentResult(
            sections=[
                AlignedSection(title="3.1 UDP", slide_pages=[2, 3], textbook_start=200, textbook_end=201),
                AlignedSection(title="3.2 TCP三次握手", slide_pages=[4, 5, 6], textbook_start=214, textbook_end=216),
            ]
        )
    if role == "audit":
        from app.schemas.pipeline import AuditFinding, AuditResult

        if "3.1" in user:  # 第一节：审计收紧一处表述，并把一条漏掉的要点按层次补到分类标签下
            return AuditResult(
                findings=[
                    AuditFinding(
                        node_title="尽最大努力交付：不保证可靠交付", action="rewrite", issue="表述不够精确",
                        rewritten_title="尽最大努力交付：不保证可靠交付",
                        rewritten_content="不保证可靠交付，也不保证按序到达",
                        reason="依据教材P200收紧表述", evidence_page=200,
                    ),
                    AuditFinding(
                        action="add", issue="slide 关键点未入树", parent_title="UDP特点",
                        rewritten_title="无连接：发送数据前不需要建立连接",
                        reason="slide P2 的要点遗漏", evidence_page=200,
                    ),
                ]
            )
        return AuditResult(findings=[])
    if role == "section_synth":
        if "3.1" in user:  # 第一节：层次导图的形状（分类标签 → 知识点 → 细节），直接合法
            return SectionMap(
                section_title="3.1 UDP",
                nodes=[
                    MapNode(
                        title="UDP特点",
                        kind="group",
                        sources=[SourceRef(type="ppt", ppt_page=2),
                                 SourceRef(type="textbook", chapter="第3章", start_page=200, end_page=201)],
                        children=[
                            MapNode(
                                title="尽最大努力交付：不保证可靠交付",
                                kind="point",
                                sources=[SourceRef(type="ppt", ppt_page=2),
                                         SourceRef(type="textbook", chapter="第3章", start_page=200)],
                                children=[
                                    MapNode(
                                        title="没有拥塞控制",
                                        kind="extension",
                                        sources=[SourceRef(type="ppt", ppt_page=2)],
                                    ),
                                ],
                            ),
                            MapNode(
                                title="面向报文：保留应用层给的报文边界",
                                kind="point",
                                sources=[SourceRef(type="ppt", ppt_page=2),
                                         SourceRef(type="textbook", chapter="第3章", start_page=200)],
                            ),
                        ],
                    ),
                    MapNode(  # 只有一个子节点的分类标签：入库前由代码收拢，子节点顶上来
                        title="首部",
                        kind="group",
                        sources=[SourceRef(type="ppt", ppt_page=3)],
                        children=[
                            MapNode(
                                title="UDP 首部格式：固定 8 字节",
                                kind="point",
                                sources=[SourceRef(type="ppt", ppt_page=3),
                                         SourceRef(type="textbook", chapter="第3章", start_page=201)],
                            ),
                        ],
                    ),
                ],
            )
        if "校验未过" in user:  # 回炉调用：仍非法（页码越界）→ 待人工确认；figure 子节点合法可嵌图
            return SectionMap(
                section_title="3.2 TCP三次握手",
                nodes=[
                    MapNode(
                        title="TCP三次握手",
                        kind="point",
                        sources=[SourceRef(type="ppt", ppt_page=5),
                                 SourceRef(type="textbook", chapter="第3章", start_page=99999)],
                        children=[
                            MapNode(
                                title="握手状态机流程图", kind="figure",
                                content="分步拆解见子节点", image_ref="FIG1",
                                sources=[SourceRef(type="ppt", ppt_page=5)],
                            ),
                        ],
                    ),
                ],
            )
        # 第二节首答：含一处非法 textbook 页码（99999 越界）→ 触发回炉
        return SectionMap(
            section_title="3.2 TCP三次握手",
            nodes=[
                MapNode(
                    title="TCP三次握手",
                    kind="point",
                    priority=1,
                    sources=[SourceRef(type="ppt", ppt_page=5),
                             SourceRef(type="textbook", chapter="第3章", start_page=215, end_page=216)],
                    children=[
                        MapNode(
                            title="为什么不能两次握手：防止已失效的连接请求导致资源浪费",
                            kind="extension",
                            sources=[SourceRef(type="textbook", chapter="第3章", start_page=99999)],
                        ),
                    ],
                ),
            ],
        )
    if role == "feynman_tutor":
        return QuizQuestion(question="为什么 TCP 建立连接不能采用两次握手？")
    if role == "quiz_judge":
        return QuizJudge(
            points=2, terms=1, logic=1, key_error=False,
            hits=["失效连接请求"], misses=["未说明资源浪费后果"],
            verdict="partial",
            reteach_example="教材P215：若两次握手，失效请求到达服务端会建立无效连接",
            reteach_analogy="就像已作废的订单又被打进来",
            followup_question="资源浪费的具体后果是什么？",
        )
    if role == "toc_extract":
        from app.pipeline.textbook import _TocList

        return _TocList(root=[])
    raise AssertionError(f"未预期的角色 {role}")


@pytest.fixture
def e2e(tmp_path, monkeypatch):
    """独立 SQLite + mock LLM + 示例语料。"""
    from scripts.make_samples import make_pdf, make_pptx

    make_pptx(str(tmp_path / "ch3.pptx"))
    make_pdf(str(tmp_path / "tb.pdf"))

    engine = create_engine(f"sqlite:///{(tmp_path / 'e2e.db').as_posix()}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    monkeypatch.setattr("app.pipeline.runner.SessionLocal", S)
    # 渲染轨需要 Office 且会触发真实 VLM：mock 掉，本用例只验证文本轨 + 嵌入图直提
    monkeypatch.setattr("app.pipeline.runner.renderer.render_slides", lambda *a, **k: None)
    for mod in ("app.pipeline.aligner", "app.pipeline.synthesizer",
                "app.pipeline.textbook", "app.services.tutor", "app.agents.audit"):
        monkeypatch.setattr(f"{mod}.chat_json", fake_chat_json)

    db = S()
    course = Course(id="e2e", name="计算机网络", chapter="", data_dir=str(tmp_path / "data"))
    db.add(course)
    db.flush()
    job = IngestJob(course_id="e2e", chapter_name="第3章 传输层",
                    pptx_path=str(tmp_path / "ch3.pptx"), pdf_path=str(tmp_path / "tb.pdf"))
    db.add(job)
    db.commit()
    yield db, course, job
    db.close()


@pytest.mark.asyncio
async def test_full_pipeline_e2e(e2e):
    from app.pipeline.runner import _run

    await _run(e2e[2].id)

    db, course, job = e2e
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done", job.error
    assert [s["status"] for s in job.stages] == ["done"] * 6

    nodes = db.execute(select(KnowledgeNode)).scalars().all()
    chapters = [n for n in nodes if n.kind == "chapter"]
    sections = [n for n in nodes if n.kind == "section"]
    points = [n for n in nodes if n.kind == "point"]
    groups = [n for n in nodes if n.kind == "group"]
    by_id = {n.id: n for n in nodes}
    assert len(chapters) == 1 and chapters[0].title == "第3章 传输层"
    assert {s.title for s in sections} == {"3.1 UDP", "3.2 TCP三次握手"}
    assert len(points) == 5 and len(groups) == 1

    # 层次导图的形状入库后不变：分类标签 → 知识点 → 细节；知识点可以在任意深度
    group = groups[0]
    assert group.title == "UDP特点" and group.parent_id in {s.id for s in sections if s.title == "3.1 UDP"}
    under_group = sorted((n for n in points if n.parent_id == group.id), key=lambda n: n.order_idx)
    assert [n.title for n in under_group] == [
        "尽最大努力交付：不保证可靠交付", "面向报文：保留应用层给的报文边界", "无连接：发送数据前不需要建立连接",
    ]
    udp = under_group[0]
    assert [n.title for n in nodes if n.parent_id == udp.id] == ["没有拥塞控制"]
    assert "首部" not in {n.title for n in nodes}                          # 只有一个子节点的标签已被收拢
    header = next(n for n in nodes if n.title == "UDP 首部格式：固定 8 字节")
    assert header.kind == "point" and header.parent_id == group.parent_id  # 它的子节点顶到了节这一层
    tcp = next(p for p in points if p.title == "TCP三次握手")
    assert tcp.pending_review  # 回炉后仍非法 → 待人工确认（硬错误不送审）
    assert tcp.gate_errors and any("99999" in e for e in tcp.gate_errors)  # 节点级错误落库
    assert udp.gate_errors == [] and not udp.pending_review
    # 粗对齐快照落在任务上（评测/展示用）
    assert [a["title"] for a in job.alignment] == ["3.1 UDP", "3.2 TCP三次握手"]

    # 语义审计直改（P1）：嵌在分类标签下的知识点被改写并留变更日志；TCP 节跳过审计
    assert udp.content == "不保证可靠交付，也不保证按序到达"
    assert udp.audited is True and tcp.audited is False
    from app.models.entities import AuditChangeLog

    logs = db.query(AuditChangeLog).order_by(AuditChangeLog.id).all()
    assert [lg.action for lg in logs] == ["rewrite", "add"]                 # 补点落在它该在的分类标签下
    assert logs[0].evidence_pages == "200" and logs[1].after_title == "无连接：发送数据前不需要建立连接"
    added = next(n for n in nodes if n.title == logs[1].after_title)
    assert added.kind == "point" and added.parent_id == group.id
    gate_stage = next(s for s in job.stages if s["key"] == "gate")
    assert "审计改写" in gate_stage["detail"] and "待人工 1" in gate_stage["detail"]

    # 掌握度初始为灰：任意深度的知识点都有自己的掌握度
    assert db.get(MasteryState, udp.id).state == "unseen"
    assert db.get(MasteryState, added.id).state == "unseen"
    assert db.get(MasteryState, next(n for n in nodes if n.title == "没有拥塞控制").id) is None   # 细节不抽查

    # 导出
    from app.export.xmind import build_xmind, export_summary

    summary = export_summary(db, course)
    assert summary["pending"] == 1 and summary["total"] == 5
    data = build_xmind(db, course, include_pending=True)
    assert data[:2] == b"PK"

    # 视觉轨（P2）：示例课件的嵌入图直提 → figure 节点原图嵌入（红线2）
    figures = [n for n in nodes if n.kind == "figure"]
    assert len(figures) == 1
    fig = figures[0]
    assert fig.image and fig.image["src"] == "resources/ppt_p05_fig1.png"
    assert fig.image["width"] > 100
    assert not fig.pending_review  # 待人工确认是节点级：父节点出错不连坐合法的子节点
    assert fig.parent_id == tcp.id
    import io
    import json as _json
    import zipfile

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        content = _json.loads(zf.read("content.json"))
    assert "resources/ppt_p05_fig1.png" in names            # 原图入包
    dumped = _json.dumps(content, ensure_ascii=False)
    assert "xap:resources/ppt_p05_fig1.png" in dumped       # content.json 引用 xap:


@pytest.mark.asyncio
async def test_alignment_gate_correction_shows_in_the_event_stream(e2e, monkeypatch):
    """粗对齐把「3.2 TCP三次握手」对到了 3.3 的范围（P218-219）：回炉一次仍不重叠 → 按目录校正到 P214-217，
    实时对齐里显示为「回炉修复」并写明原因，不混在「已对齐」里。"""
    from app.models.entities import IngestEvent
    from app.pipeline.runner import _run

    real = fake_chat_json
    prompts = []

    async def misplaced(db, role, system, user, schema, **kw):
        if role == "coarse_align":
            prompts.append(user)
            return AlignmentResult(sections=[
                AlignedSection(title="3.1 UDP", slide_pages=[2, 3], textbook_start=200, textbook_end=201),
                AlignedSection(title="3.2 TCP三次握手", slide_pages=[4, 5, 6], textbook_start=218, textbook_end=219),
            ])
        return await real(db, role, system, user, schema, **kw)

    monkeypatch.setattr("app.pipeline.aligner.chat_json", misplaced)
    await _run(e2e[2].id)

    db, course, job = e2e
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done", job.error
    assert len(prompts) == 2 and "P218-219" in prompts[1] and "P214-217" in prompts[1]   # 回炉一次，带上错误清单
    assert [(a["textbook_start"], a["textbook_end"]) for a in job.alignment] == [(200, 201), (214, 217)]
    assert "P218-219" in job.alignment[1]["note"]

    events = db.execute(
        select(IngestEvent).where(IngestEvent.job_id == job.id).order_by(IngestEvent.id)
    ).scalars().all()
    first_by_section: dict[str, dict] = {}
    for ev in events:
        if ev.type == "alignment":
            first_by_section.setdefault(ev.data["section"], ev.data)
    assert first_by_section["3.1 UDP"]["status"] == "aligned"
    assert first_by_section["3.2 TCP三次握手"]["textbook"] == "P214-P217"
    assert first_by_section["3.2 TCP三次握手"]["status"] == "repair"
    assert "对齐闸门校正" in first_by_section["3.2 TCP三次握手"]["detail"]
    assert any(ev.type == "log" and "重排" in ev.data["message"] for ev in events)


@pytest.mark.asyncio
async def test_scanned_textbook_without_text_layer_fails_early(e2e, tmp_path):
    """扫描版教材（整本没有文字层）：本机没装 MinerU 时不能假装建库成功——否则整门课没有教材溯源。"""
    import fitz

    from app.pipeline.runner import _run

    doc = fitz.open()
    for _ in range(5):
        doc.new_page()          # 空白页：没有任何文字层
    scanned = tmp_path / "scanned.pdf"
    doc.save(str(scanned))
    doc.close()

    db, course, job = e2e
    job2 = IngestJob(course_id=course.id, chapter_name="第4章 扫描版",
                     pptx_path=job.pptx_path, pdf_path=str(scanned))
    db.add(job2)
    db.commit()
    await _run(job2.id)
    db.expire_all()
    job2 = db.get(IngestJob, job2.id)
    assert job2.status == "error"
    assert "文字层" in (job2.error or "") and "MinerU" in (job2.error or "")


@pytest.mark.asyncio
async def test_unparseable_section_is_marked_not_silent(e2e, monkeypatch):
    """模型输出被截断（解析失败）时：先换精简提示重试一次；仍失败则整节标 ⚠ 待人工，
    闸门统计里出现「失败节」——实测药理学第五节 15 页课件曾整节悄悄丢失。"""
    from app.pipeline import runner
    from app.services import llm

    real = fake_chat_json

    async def broken(db, role, system, user, schema, **kw):
        if role == "section_synth" and "3.1 UDP" in user:
            raise llm.LLMError("模型输出解析失败（角色 section_synth，3 轮）：Expecting ',' delimiter")
        return await real(db, role, system, user, schema, **kw)

    for mod in ("app.pipeline.aligner", "app.pipeline.synthesizer",
                "app.pipeline.textbook", "app.services.tutor", "app.agents.audit"):
        monkeypatch.setattr(f"{mod}.chat_json", broken)
    await runner._run(e2e[2].id)

    db, course, job = e2e
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done"                      # 单节失败不拖垮整章
    sec = db.execute(select(KnowledgeNode).where(
        KnowledgeNode.course_id == course.id, KnowledgeNode.title == "3.1 UDP")).scalars().one()
    assert sec.kind == "section" and sec.pending_review
    assert sec.gate_errors and "本节合成失败" in sec.gate_errors[0]
    gate_stage = next(s for s in job.stages if s["key"] == "gate")
    assert "失败节 1" in gate_stage["detail"]


@pytest.mark.asyncio
async def test_quiz_loop_e2e(e2e):
    """费曼抽查：出题 → 判分 → 状态转移（灰→黄）+ 待确认节点也可抽查。"""
    from app.pipeline.runner import _run
    from app.services.tutor import judge_answer, start_quiz

    await _run(e2e[2].id)
    db, course, _ = e2e

    node = db.execute(select(KnowledgeNode).where(
        KnowledgeNode.title == "尽最大努力交付：不保证可靠交付")).scalars().one()
    session = await start_quiz(db, node, course)
    result = await judge_answer(
        db, course, node, session, "因为两次握手会让失效的请求建立连接"
    )
    # mock 判分 partial=4/6 → 灰→黄，streak 归零
    assert result["judge"]["verdict"] == "partial"
    assert result["mastery_state"] == "reviewing"
    assert result["judge"]["reteach_analogy"]
    db.expire_all()
    assert db.get(MasteryState, node.id).state == "reviewing"
