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
    from app.models.entities import IngestEvent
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

    # 全量终检：入库之后对落库的树再查一遍（图文件、空标题节点、层数）；这棵树是干净的
    events = db.execute(select(IngestEvent).where(IngestEvent.job_id == job.id)).scalars().all()
    assert next(ev.data for ev in events if ev.type == "done")["final_check"] == []


@pytest.mark.asyncio
async def test_unresolvable_figures_are_fixed_up_and_the_final_check_runs(e2e, monkeypatch):
    """解析不到图的 figure 不能原样入库成一个没有图的图（界面上只有一个点开什么都没有的 🖼）：
    有标题的降为知识点，没标题的连图注一起跳过，建库日志记「入库兜底」。
    入库之后的全量终检被调用：图文件丢了的有标题图节点按知识点留下，结果进 done 事件和建库日志。"""
    from pathlib import Path

    from app.models.entities import IngestEvent, MasteryState
    from app.pipeline import runner
    from app.quality import final_check
    from app.schemas.pipeline import AuditResult

    real = fake_chat_json

    def ppt(page):
        return SourceRef(type="ppt", ppt_page=page)

    async def fake(db, role, system, user, schema, **kw):
        if role == "audit":
            return AuditResult(findings=[])
        if role == "section_synth" and "3.2 TCP三次握手" in user:
            return SectionMap(section_title="3.2 TCP三次握手", nodes=[
                MapNode(title="TCP三次握手", kind="point",
                        sources=[ppt(5), SourceRef(type="textbook", chapter="第3章", start_page=215, end_page=216)],
                        children=[
                            MapNode(title="握手状态机流程图", kind="figure", image_ref="FIG1", sources=[ppt(5)]),  # 在图资产清单里
                            MapNode(title="报文段格式图", kind="figure", image_ref="FIG9", sources=[ppt(5)]),     # 不在 → 降为知识点
                            MapNode(title="", kind="figure", image_ref="FIG8", sources=[ppt(5)], children=[
                                MapNode(title="图注：SYN=1", kind="extension", sources=[ppt(5)]),
                            ]),                                                                            # 不在 → 连图注跳过
                        ]),
            ])
        return await real(db, role, system, user, schema, **kw)

    seen: dict = {}
    real_rebuild, real_check = runner._rebuild_nodes, final_check.check_course

    def rebuild_then_lose_the_file(db_, course_, chapter_name, results, *a, **kw):
        real_rebuild(db_, course_, chapter_name, results, *a, **kw)
        row = next(n for n in db_.query(KnowledgeNode) if n.title == "握手状态机流程图")
        seen["inserted"] = (row.kind, row.image["src"])
        (Path(course_.data_dir) / row.image["src"]).unlink()        # 入库之后图文件丢失

    def check(db_, course_):
        seen["checked_course"] = course_.id
        return real_check(db_, course_)

    for mod in ("app.pipeline.aligner", "app.pipeline.synthesizer", "app.agents.audit"):
        monkeypatch.setattr(f"{mod}.chat_json", fake)
    monkeypatch.setattr(runner, "_rebuild_nodes", rebuild_then_lose_the_file)
    monkeypatch.setattr(final_check, "check_course", check)
    await runner._run(e2e[2].id)

    db, course, job = e2e
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done", job.error
    assert seen["inserted"] == ("figure", "resources/ppt_p05_fig1.png")   # 引用得到的图节点带着原图入库

    nodes = db.execute(select(KnowledgeNode)).scalars().all()
    by_title = {n.title: n for n in nodes}
    downgraded = by_title["报文段格式图"]
    assert downgraded.kind == "point" and downgraded.image is None
    assert downgraded.parent_id == by_title["TCP三次握手"].id and db.get(MasteryState, downgraded.id) is not None
    assert "图注：SYN=1" not in by_title                                    # 没标题的纯图子节点连图注一起跳过
    assert not any(n.kind == "figure" for n in nodes)                      # 第三个的图文件被删：终检也按知识点留下
    lost = by_title["握手状态机流程图"]
    assert lost.kind == "point" and lost.image is None and db.get(MasteryState, lost.id) is not None

    events = db.execute(
        select(IngestEvent).where(IngestEvent.job_id == job.id).order_by(IngestEvent.id)
    ).scalars().all()
    logs = [ev.data["message"] for ev in events if ev.type == "log"]
    fixup = next(m for m in logs if m.startswith("入库兜底：2 个图节点引用不到图"))
    assert "「报文段格式图」引用的图（FIG9）不在本节图资产里，已按知识点入库" in fixup
    assert "一个没有标题的图节点（FIG8）解析不到图，已连同 1 个图注跳过" in fixup
    reported = "图节点「握手状态机流程图」的图文件不存在（resources/ppt_p05_fig1.png），已按知识点入库"
    assert seen["checked_course"] == course.id
    assert f"全量终检：发现 1 处问题 —— {reported}" in logs
    assert next(ev.data for ev in events if ev.type == "done")["final_check"] == [reported]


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


# ---------- 层次感闸门：太浅的节回炉一次（移植自用户的医学导图工作流） ----------

def _flat_udp() -> SectionMap:
    """3.1 节的「一步到底」版：6 个知识点各平铺 5 条细节（36 个节点，够得上闸门），溯源合法。"""
    return SectionMap(section_title="3.1 UDP", nodes=[
        MapNode(
            title=f"平铺概念{i}", kind="point",
            sources=[SourceRef(type="ppt", ppt_page=2),
                     SourceRef(type="textbook", chapter="第3章", start_page=200)],
            children=[MapNode(title=f"事实{i}-{j}", kind="extension", sources=[SourceRef(type="ppt", ppt_page=2)])
                      for j in range(5)],
        )
        for i in range(6)
    ])


def _deep_udp(bad_page: bool = False) -> SectionMap:
    """3.1 节的加深版：6 层满树。bad_page=True 时在顶层埋一处越界页码（没过硬闸门，不能采用）。"""
    def build(layer: int) -> list[MapNode]:
        if layer == 6:
            return [MapNode(title=f"细节6-{i}", kind="extension", sources=[SourceRef(type="ppt", ppt_page=2)])
                    for i in range(2)]
        return [
            MapNode(
                title=f"概念{layer}-{i}", kind="point",
                sources=[SourceRef(type="ppt", ppt_page=99999 if (bad_page and layer == 1 and i == 0) else 2)]
                + ([SourceRef(type="textbook", chapter="第3章", start_page=200)] if layer == 1 else []),
                children=build(layer + 1),
            )
            for i in range(2)
        ]
    return SectionMap(section_title="3.1 UDP", nodes=build(1))


async def _run_with_hierarchy_fake(monkeypatch, e2e, deep: SectionMap):
    """3.1 节首答是平铺版，层次回炉时给指定的加深版；其余角色与 3.2 节沿用默认 mock，审计无发现。"""
    from app.models.entities import IngestEvent
    from app.pipeline.runner import _run
    from app.schemas.pipeline import AuditResult

    async def fake(db, role, system, user, schema, **kw):
        if role == "audit":
            return AuditResult(findings=[])
        if role == "section_synth" and "3.1 UDP" in user:
            return deep if "层次太浅" in user else _flat_udp()
        return await fake_chat_json(db, role, system, user, schema, **kw)

    for mod in ("app.pipeline.aligner", "app.pipeline.synthesizer", "app.agents.audit"):
        monkeypatch.setattr(f"{mod}.chat_json", fake)
    await _run(e2e[2].id)
    db, _, job = e2e
    db.expire_all()
    events = db.execute(
        select(IngestEvent).where(IngestEvent.job_id == job.id).order_by(IngestEvent.id)
    ).scalars().all()
    return db, db.get(IngestJob, job.id), events


@pytest.mark.asyncio
async def test_shallow_section_is_resynthesized_and_the_deeper_version_wins(e2e, monkeypatch):
    """3.1 节首答一步到底 → 层次闸门带着指标回炉 → 加深版过硬闸门且确实更深 → 入库的是加深版。"""
    db, job, events = await _run_with_hierarchy_fake(monkeypatch, e2e, _deep_udp())
    assert job.status == "done", job.error
    titles = {n.title for n in db.execute(select(KnowledgeNode)).scalars().all()}
    assert "概念5-0" in titles and "平铺概念0" not in titles
    gate_stage = next(s for s in job.stages if s["key"] == "gate")
    assert "层次回炉 1 节、仍偏浅 0 节" in gate_stage["detail"]
    repair = [ev.data for ev in events
              if ev.type == "alignment" and ev.data["section"] == "3.1 UDP" and ev.data.get("status") == "repair"]
    assert any("层次偏浅" in d["detail"] for d in repair)            # 实时进度里说得出为什么回炉
    done = next(ev.data for ev in events if ev.type == "done")
    assert done["hierarchy"] == {"deepened": 1, "shallow": 0}


@pytest.mark.asyncio
async def test_deepened_version_that_fails_the_hard_gate_is_rejected(e2e, monkeypatch):
    """加深版里有一处越界页码（没过硬闸门）→ 不采用，保留回炉前过了闸门的版本，并如实记「仍偏浅」。"""
    db, job, events = await _run_with_hierarchy_fake(monkeypatch, e2e, _deep_udp(bad_page=True))
    assert job.status == "done", job.error
    titles = {n.title for n in db.execute(select(KnowledgeNode)).scalars().all()}
    assert "平铺概念0" in titles and "概念5-0" not in titles
    gate_stage = next(s for s in job.stages if s["key"] == "gate")
    assert "层次回炉 0 节、仍偏浅 1 节" in gate_stage["detail"]
    assert any(ev.type == "log" and "层次仍偏浅" in ev.data["message"] for ev in events)
    done = next(ev.data for ev in events if ev.type == "done")
    assert done["hierarchy"] == {"deepened": 0, "shallow": 1}


@pytest.mark.asyncio
async def test_truncated_deepening_retry_falls_back_to_the_compact_prompt(e2e, monkeypatch):
    """真机实测：加深后的输出更长，3.4 三次握手回炉时输出被截断、解析失败，这一节就停在比回炉前还浅的首答上。
    回炉遇到截断要和首答一样换精简提示再来一次（层数不变、只减并列数量），而不是直接放弃。"""
    from app.models.entities import IngestEvent
    from app.pipeline import runner
    from app.schemas.pipeline import AuditResult
    from app.services import llm

    deep, truncated = _deep_udp(), 0

    async def fake(db, role, system, user, schema, **kw):
        if role == "audit":
            return AuditResult(findings=[])
        if role == "section_synth" and "3.1 UDP" in user:
            if "层次太浅" not in user:
                return _flat_udp()
            if "输出体积限制" not in user:                  # 第一次回炉：输出过长被截断
                raise llm.LLMError("模型输出解析失败（角色 section_synth，3 轮）：Expecting ',' delimiter")
            return deep
        return await fake_chat_json(db, role, system, user, schema, **kw)

    for mod in ("app.pipeline.aligner", "app.pipeline.synthesizer", "app.agents.audit"):
        monkeypatch.setattr(f"{mod}.chat_json", fake)
    await runner._run(e2e[2].id)
    db, _, job = e2e
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done", job.error
    titles = {n.title for n in db.execute(select(KnowledgeNode)).scalars().all()}
    assert "概念5-0" in titles and "平铺概念0" not in titles          # 精简重试的加深版被采用
    events = db.execute(
        select(IngestEvent).where(IngestEvent.job_id == job.id).order_by(IngestEvent.id)
    ).scalars().all()
    retry = [ev.data["detail"] for ev in events
             if ev.type == "alignment" and ev.data["section"] == "3.1 UDP" and ev.data.get("status") == "repair"]
    assert any("精简输出重试" in d for d in retry)                   # 实时进度里看得到为什么重试
    assert not any(ev.type == "log" and "层次回炉未成功" in ev.data["message"] for ev in events)
    assert next(ev.data for ev in events if ev.type == "done")["hierarchy"] == {"deepened": 1, "shallow": 0}


# ---------- 提取阶段：裁图核验的接线（app/pipeline/figure_review.py） ----------

async def _no_local_model(db):
    return {"available": False, "models": []}


async def _no_ocr(*args, **kw):
    return 0


def _wire_vision_track(monkeypatch, tmp_path, verdicts: dict[str, str | None]) -> list[str]:
    """把渲染轨接上假视觉模型：P5 上有三张值得裁的图（流程图 / 曲线 / 机制图）和一张装饰图。
    每张非装饰图裁出来后交给核验；verdicts 是「图的描述 → 核验结论」（None = 没有可用的视觉模型）。
    返回核验看过的裁图描述（按先后）。裁剪、路由参数和计数走的都是真实代码。"""
    from PIL import Image

    from app.pipeline import figure_review
    from app.schemas.pipeline import FigureCheck, VisionFigure, VisionSlideCard
    from app.services import llm

    png = tmp_path / "slides" / "slide_05.png"
    png.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (400, 300), "white").save(png)
    reviewed: list[str] = []

    async def extract(db, slide_pngs, cards, course_data_dir, **kw):
        return {5: VisionSlideCard(page=5, bullets=["视觉要点"], figures=[
            VisionFigure(desc="握手流程图", bbox=[0.2, 0.2, 0.8, 0.7], kind="flow"),
            VisionFigure(desc="校徽", bbox=[0.0, 0.0, 0.1, 0.1], kind="decoration"),        # 装饰：不裁
            VisionFigure(desc="窗口曲线", bbox=[0.1, 0.6, 0.5, 0.9], kind="curve"),
            VisionFigure(desc="拥塞机制图", bbox=[0.5, 0.1, 0.9, 0.4], kind="mechanism"),
        ])}, ""

    async def review(db, crop_png, desc="", **kw):
        reviewed.append(desc)
        verdict = verdicts[desc]
        return None if verdict is None else FigureCheck(verdict=verdict, reason="" if verdict == "ok" else "示意")

    real_cfg = llm.load_llm_config
    monkeypatch.setattr("app.pipeline.runner.renderer.render_slides", lambda *a, **k: [png])
    monkeypatch.setattr(llm, "load_llm_config", lambda db: {**real_cfg(db), "vision": "fake-vlm"})   # 只改视觉这一项
    monkeypatch.setattr("app.services.local_vlm.probe", _no_local_model)
    monkeypatch.setattr("app.pipeline.textbook.ocr_hard_pages", _no_ocr)                             # 不去碰真实的转录
    monkeypatch.setattr("app.pipeline.extract_vision.run_vision_extract", extract)
    monkeypatch.setattr(figure_review, "review_crop", review)
    return reviewed


def _crops(course) -> list[str]:
    from pathlib import Path

    return sorted(p.name for p in (Path(course.data_dir) / "resources").glob("ppt_p05_crop*.png"))


@pytest.mark.asyncio
async def test_cropped_figures_go_through_review_and_the_tally_is_reported(e2e, monkeypatch, tmp_path):
    """VLM 给的坐标框裁出来的图先让视觉模型回看：通过 / 丢弃 / 没核验上各是多少，写进「逐页提取」的完成详情；
    被丢弃的裁图不进图资产清单，文件留在 resources/ 里备查；装饰图不裁。"""
    from app.models.entities import IngestEvent
    from app.pipeline import runner

    reviewed = _wire_vision_track(monkeypatch, tmp_path,
                                  {"握手流程图": "ok", "窗口曲线": "drop", "拥塞机制图": None})
    await runner._run(e2e[2].id)
    db, course, job = e2e
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done", job.error
    assert reviewed == ["握手流程图", "窗口曲线", "拥塞机制图"]      # 装饰图没裁，也就没送核验
    assert _crops(course) == ["ppt_p05_crop1.png", "ppt_p05_crop2.png", "ppt_p05_crop3.png"]   # 丢弃的也留着备查
    stage = next(s for s in job.stages if s["key"] == "extract")
    assert stage["detail"].endswith("图资产 3 张 · 裁图核验 1 张通过、1 张丢弃、1 张没核验上")   # 嵌入图 1 + 通过 1 + 没核验上 1
    logs = [ev.data["message"] for ev in db.execute(
        select(IngestEvent).where(IngestEvent.job_id == job.id)).scalars().all() if ev.type == "log"]
    assert any("P5 的裁图核验未通过（示意），不嵌进导图，图里的内容仍由文字节点承载" in m for m in logs)


@pytest.mark.asyncio
async def test_figure_review_can_be_switched_off(e2e, monkeypatch, tmp_path):
    """FIGURE_REVIEW=false：裁了就用，不调核验，完成详情里也没有核验的账。"""
    from app.pipeline import runner

    reviewed = _wire_vision_track(monkeypatch, tmp_path,
                                  {"握手流程图": "drop", "窗口曲线": "drop", "拥塞机制图": "drop"})
    monkeypatch.setattr(runner.env_settings, "figure_review", False)
    await runner._run(e2e[2].id)
    db, course, job = e2e
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done", job.error
    assert reviewed == [] and len(_crops(course)) == 3
    stage = next(s for s in job.stages if s["key"] == "extract")
    assert stage["detail"].endswith("图资产 4 张") and "裁图核验" not in stage["detail"]


@pytest.mark.asyncio
async def test_a_reviewer_that_rejects_every_crop_is_called_out(e2e, monkeypatch, tmp_path):
    """核验模型把所有裁图都判废（真机实测过：提示词稍一改动，本地 3B 模型就对每张图都判不合格）：
    除了逐张的丢弃日志，还要有一条提示说清多半是核验模型的问题、以及怎么办。"""
    from app.models.entities import IngestEvent
    from app.pipeline import runner

    _wire_vision_track(monkeypatch, tmp_path, {"握手流程图": "drop", "窗口曲线": "drop", "拥塞机制图": "drop"})
    await runner._run(e2e[2].id)
    db, course, job = e2e
    db.expire_all()
    job = db.get(IngestJob, job.id)
    assert job.status == "done", job.error
    logs = [ev.data["message"] for ev in db.execute(
        select(IngestEvent).where(IngestEvent.job_id == job.id)).scalars().all() if ev.type == "log"]
    assert sum("裁图核验未通过" in m for m in logs) == 3                        # 逐张的丢弃日志
    hint = next(m for m in logs if "没有一张通过核验" in m)
    assert "3 张裁图" in hint and "换视觉模型" in hint and "FIGURE_REVIEW=false" in hint
    stage = next(s for s in job.stages if s["key"] == "extract")
    assert stage["detail"].endswith("图资产 1 张 · 裁图核验 0 张通过、3 张丢弃")   # 只剩嵌入图直提的那一张
