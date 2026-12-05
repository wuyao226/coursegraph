"""管线契约（pydantic）：SlideCard / 目录树 / 粗对齐 / 导图子树 / 判分卡。

溯源三红线（PLAN §2.2）在这里变成结构化契约：
- 定义与拓展直出子节点（kind=definition/extension），禁止藏进注释；
- 流程图节点 kind=figure（P0 文本占位，阶段三嵌原图）；
- 注释仅来源：SourceRef 渲染出的字符串必须能被 SOURCE_PATTERN 精确匹配。
"""
import re
from typing import ClassVar, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# 来源纯度正则：来源：PPT P18 | 教材第3章 P214-216 | 录音 41:20 | 录音 01:33-02:39
_SOURCE_PART = (
    r"(?:PPT P\d+(?:-\d+)?)"
    r"|(?:教材(?:第[0-9一二三四五六七八九十百]+[章节])? ?P\d+(?:-\d+)?)"
    r"|(?:录音 ?\d{1,3}:\d{2}(?::\d{2})?(?:-\d{1,3}:\d{2}(?::\d{2})?)?)"
)
SOURCE_PATTERN = re.compile(rf"^来源：(?:{_SOURCE_PART})(?: \| (?:{_SOURCE_PART}))*$")

KIND_POINT = Literal["group", "point", "definition", "extension", "figure", "steps"]
STATEMENT_KINDS = ("point", "definition", "extension", "steps")   # 承载一条知识的节点类型（group / figure 除外）


class SourceRef(BaseModel):
    """结构化溯源。渲染: 来源：PPT P18 | 教材第3章 P214-216 | 录音 41:20 | 录音 01:33-02:39

    只保留三种可被确定性校验的来源：PPT 页码、教材页码、录音时间戳。
    """
    type: Literal["ppt", "textbook", "audio"]
    ppt_page: int | None = None           # type=ppt
    chapter: str | None = None            # type=textbook，如「第3章」
    start_page: int | None = None         # type=textbook
    end_page: int | None = None           # type=textbook
    time: str | None = None               # type=audio，mm:ss 或 mm:ss-mm:ss

    def render(self) -> str:
        if self.type == "ppt":
            return f"PPT P{self.ppt_page}"
        if self.type == "textbook":
            chap = f"{self.chapter} " if self.chapter else ""
            if self.end_page and self.end_page != self.start_page:
                return f"教材{chap}P{self.start_page}-{self.end_page}"
            return f"教材{chap}P{self.start_page}"
        return f"录音 {self.time}" if self.time else "录音"

    @model_validator(mode="after")
    def _check_fields(self):
        if self.type == "ppt" and self.ppt_page is None:
            raise ValueError("ppt 类型缺 ppt_page")
        if self.type == "textbook" and self.start_page is None:
            raise ValueError("textbook 类型缺 start_page")
        if self.type == "audio" and not self.time:
            raise ValueError("audio 类型缺 time")
        if self.type == "audio" and not re.fullmatch(
            r"\d{1,3}:\d{2}(?::\d{2})?(?:-\d{1,3}:\d{2}(?::\d{2})?)?", self.time or ""
        ):
            raise ValueError("audio 的 time 应为 mm:ss（或 h:mm:ss、mm:ss-mm:ss）")
        return self


def render_sources(sources: list[SourceRef]) -> str:
    return "来源：" + " | ".join(s.render() for s in sources)


# ---------- 阶段①② 文本轨 ----------

class SlideCard(BaseModel):
    """P0 文本轨的逐页卡片：标题 / 要点 / 备注。"""
    page: int
    title: str = ""
    bullets: list[str] = Field(default_factory=list)
    notes: str = ""


# ---------- 阶段② 视觉轨（P2，VLM 逐页提取） ----------

class VisionFigure(BaseModel):
    """VLM 在整页渲染图上定位到的图表。"""
    desc: str = ""
    bbox: list[float] = Field(default_factory=list)   # [x1,y1,x2,y2] 归一化 0~1
    is_diagram: bool = True                           # 流程图/原理图（值得裁剪嵌入）
    kind: str = ""                                    # mechanism/curve/structure/flow/table/chart/photo/decoration


_FLAG_TRUE = {"ok", "yes", "true", "y", "1", "good", "pass", "是", "合格", "完整", "干净", "清晰"}
_FLAG_FALSE = {"no", "false", "n", "0", "bad", "fail", "否", "不合格", "不完整", "不干净", "不清晰"}


class FigureCheck(BaseModel):
    """裁图核验（pipeline/figure_review.py）：视觉模型回看一眼裁出来的图，判定能不能进导图。"""
    complete: bool = True         # 图形主体完整，没有被裁掉一截
    clean: bool = True            # 不带幻灯片标题栏、页脚、页码或旁边的无关文字
    legible: bool = True          # 图里的文字和线条看得清
    verdict: Literal["ok", "recrop", "drop"] = "ok"
    bbox_fixed: list[float] = Field(default_factory=list)   # verdict=recrop 时的修正框，相对这张裁图自身（见 figure_review.py）
    reason: str = ""

    @field_validator("complete", "clean", "legible", mode="before")
    @classmethod
    def _flag_words(cls, v):
        """三项判断不一定按 JSON 布尔回答：本地 qwen2.5vl:3b 实测把三项都写成 "ok"（真机 14 张裁图无一例外），
        严格校验会让每一次核验都失败——纯本地档下裁图核验形同虚设。认得出的说法照单全收；
        认不出的照旧报错（调用方按「没核验上」处理，图仍然保留）。"""
        if isinstance(v, str):
            word = v.strip().lower()
            if word in _FLAG_TRUE:
                return True
            if word in _FLAG_FALSE:
                return False
            raise ValueError(f"认不出的判断：{v!r}")
        return v

    @field_validator("verdict", mode="before")
    @classmethod
    def _verdict_word(cls, v):
        return v.strip().lower() if isinstance(v, str) else v


class VisionSlideCard(BaseModel):
    """VLM 逐页联合理解（slide 图 + 文本轨）的结构化输出。"""
    page: int
    title: str = ""
    bullets: list[str] = Field(default_factory=list)
    latex_formulas: list[str] = Field(default_factory=list)
    figures: list[VisionFigure] = Field(default_factory=list)


class TocEntry(BaseModel):
    """教材目录树条目（章→节→起始物理页）。"""
    title: str
    page: int                       # 物理页码（1-based）
    level: int = 1                  # 1=章 2=节
    children: list["TocEntry"] = Field(default_factory=list)


# ---------- 阶段③ 粗对齐 ----------

class AlignedSection(BaseModel):
    """一个 PPT 节 + 对齐的教材页码区间。note 非空表示区间被对齐闸门校正过（原因写在里面）。

    单源模式（只有课件、没上传教材）时 textbook_start / textbook_end 记 0：
    没有教材页可用，`textbook_pages` 为空，闸门也只接受 PPT 来源。
    """
    title: str
    slide_pages: list[int] = Field(default_factory=list)
    textbook_start: int
    textbook_end: int
    confidence: float = Field(default=1.0, ge=0, le=1)
    note: str = ""

    @property
    def has_textbook(self) -> bool:
        return self.textbook_start >= 1 and self.textbook_end >= self.textbook_start

    @property
    def textbook_pages(self) -> list[int]:
        if not self.has_textbook:
            return []
        return list(range(self.textbook_start, self.textbook_end + 1))


class AlignmentResult(BaseModel):
    sections: list[AlignedSection]


# ---------- 阶段④ 按节合成 ----------

class MapNode(BaseModel):
    """导图子树节点（与 .xmind content.json、GUI 详情卡一一对应）。

    kind 的含义（层次感导图，2026-11-28 起）：
    - group：分类标签，只负责分组（「形态结构」「功能」「类型」），自己不是一条知识；至少 2 个子节点；
    - point：知识点——一条完整的知识陈述或一个带属性的概念，可以在任意深度；可抽查、计入掌握度；
    - extension：细节——对上位节点的细化（属性、数值、例子、条件、步骤、提醒）；
    - figure：图节点，image_ref 从本节图资产清单里选，原图嵌入导图；
    - definition / steps：旧数据的类型，新合成不再输出（入库前由代码归一为 point）。
    """
    title: str
    kind: KIND_POINT = "point"
    content: str = ""
    priority: int = Field(default=0, ge=0, le=3)   # 1=高频考点
    sources: list[SourceRef]
    image_ref: str = ""    # 引用本节 figure 清单编号（FIG1…），由代码解析为 image 字段
    children: list["MapNode"] = Field(default_factory=list)

    @model_validator(mode="after")
    def _need_source(self):
        if not self.sources:
            raise ValueError(f"节点「{self.title}」缺溯源（红线3：注释仅来源，每节点必带）")
        return self


class SectionMap(BaseModel):
    """一节的合成结果：若干知识点子树。"""
    section_title: str
    nodes: list[MapNode]


# ---------- 阶段⑤ 语义审计（PLAN §4.3 第二层：审计直改） ----------

class AuditFinding(BaseModel):
    """审计员对单个节点/缺失点的处置。action=add 时为「漏掉的 slide 关键点」补节点。"""

    node_title: str = ""            # 被审节点标题（action=add 时为空）
    action: Literal["rewrite", "add", "delete"] = "rewrite"
    issue: str                      # 问题描述（对齐不忠实/定义有误/漏点/无依据…）
    rewritten_title: str = ""
    rewritten_content: str = ""
    parent_title: str = ""          # action=add 时建议挂在哪个节点下面（原样写该节点标题）；留空由代码按相关度安置
    reason: str = ""                # 判定理由（进变更日志）
    evidence_page: int | None = None  # 证据教材页（代码校验存在性，不信模型）


class AuditResult(BaseModel):
    findings: list[AuditFinding] = Field(default_factory=list)


# ---------- 费曼判分（PLAN §3.1 rubric） ----------

class QuizJudge(BaseModel):
    """三维 rubric 判分卡 + 靶向重讲素材。"""
    points: int = Field(ge=0, le=2)   # 要点命中率
    terms: int = Field(ge=0, le=2)    # 关键术语准确性
    logic: int = Field(ge=0, le=2)    # 逻辑链完整度
    key_error: bool = False
    key_error_detail: str = ""
    hits: list[str] = Field(default_factory=list)
    misses: list[str] = Field(default_factory=list)
    verdict: Literal["pass", "partial", "fail"]
    reteach_example: str = ""    # 教材原例题（红/黄节点）
    reteach_analogy: str = ""    # 通俗类比
    followup_question: str = ""  # 下一轮追问

    # PLAN §3.1 判定阈值：总分 ≥ 5 且无关键错误 = 准确完整；≥ 3 = 模糊；否则/关键错误 = 不通过
    PASS_TOTAL: ClassVar[int] = 5
    PARTIAL_MIN: ClassVar[int] = 3

    @property
    def total(self) -> int:
        return self.points + self.terms + self.logic

    @model_validator(mode="after")
    def _verdict_consistent(self):
        # 判定由代码按 rubric 阈值推导，不信任模型自报的 verdict 标签（杜绝「凭感觉打分」）
        if self.key_error or self.total < self.PARTIAL_MIN:
            self.verdict = "fail"
        elif self.total < self.PASS_TOTAL:
            self.verdict = "partial"
        else:
            self.verdict = "pass"
        return self


class QuizQuestion(BaseModel):
    """Agent 出的题（苏格拉底式追问 / 概念辨析）。"""
    question: str
    node_context: str = ""


# ---------- 考点加权（P4，PLAN 难题3：期末重点/真题 → 目标考点清单 → 匹配） ----------

class ExamPoint(BaseModel):
    topic: str                                  # 考点主题（规范化短语）
    weight: int = Field(default=1, ge=1, le=3)  # 1 出现过 / 2 反复强调 / 3 明确「必考」
    question_types: list[str] = Field(default_factory=list)  # 选择/大题/画图/计算…
    evidence: str = ""                          # 出处（「期末重点 P3」「真题2023 计算」）


class ExamFocus(BaseModel):
    points: list[ExamPoint] = Field(default_factory=list)


class ExamMatch(BaseModel):
    """考点 → 知识节点的匹配结果（代码侧再校验标题真实存在）。"""
    node_title: str
    point_topics: list[str] = Field(default_factory=list)
    hints: list[str] = Field(default_factory=list)  # 「真题出现：2023 计算」「必考：会画图说明」
    is_new: bool = False                            # 清单有但树上没有 → 建议新增待确认节点
    suggested_title: str = ""


class ExamMatchResult(BaseModel):
    matches: list[ExamMatch] = Field(default_factory=list)


# ---------- 录音挂载（P4，PLAN 难题3：语义匹配 + 考点关键词） ----------

class AudioMount(BaseModel):
    """一条录音要点：挂到知识点（sources 增 audio 时间戳/区间）或成为「课堂强调」子节点。"""
    section_title: str
    node_title: str = ""        # 挂载目标（树里已存在的知识点标题）
    time: str                   # 分段行首时间戳 mm:ss（代码会核对它确实是某个分段的起点）
    point: str = ""             # 纠正转写同音字后的通顺课堂要点（不得添加原句没有的信息）
    text: str = ""              # 兼容字段：未给 point 时退回转写原句
    is_emphasis: bool = False   # 命中考点关键词（必考/画星号/大题/注意看图…）


class AudioMountResult(BaseModel):
    mounts: list[AudioMount] = Field(default_factory=list)
