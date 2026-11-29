"""ORM 实体：课程 / 建库任务与事件 / 知识节点树 / 掌握度 / 抽查对话 / 设置。"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def _uid() -> str:
    return uuid.uuid4().hex[:12]


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------- 课程与建库 ----------

class Course(Base):
    __tablename__ = "courses"

    id: Mapped[str] = mapped_column(String(12), primary_key=True, default=_uid)
    name: Mapped[str] = mapped_column(String(200))
    chapter: Mapped[str] = mapped_column(String(200), default="")     # 当前章节名（如「第3章 传输层」）
    is_medical: Mapped[bool] = mapped_column(Boolean, default=False)  # 医学课标识（GUI 🩺）
    data_dir: Mapped[str] = mapped_column(String(500), default="")    # data/{course_id} 缓存目录
    # 样板课标识（P6）：由 samples/bundles/<bundle_key>.zip 导入而来；非空即样板课
    bundle_key: Mapped[str] = mapped_column(String(100), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    nodes: Mapped[list["KnowledgeNode"]] = relationship(
        back_populates="course", cascade="all, delete-orphan", foreign_keys="KnowledgeNode.course_id"
    )
    jobs: Mapped[list["IngestJob"]] = relationship(back_populates="course", cascade="all, delete-orphan")


class IngestJob(Base):
    """一次建库任务：六阶段状态 + 章节元信息（GUI §4.2 进度流数据源）。"""
    __tablename__ = "ingest_jobs"

    id: Mapped[str] = mapped_column(String(12), primary_key=True, default=_uid)
    course_id: Mapped[str] = mapped_column(ForeignKey("courses.id"))
    chapter_name: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="running")  # running|done|error|cancelled
    stages: Mapped[list] = mapped_column(JSON, default=list)            # [{key,label,status,detail,percent}]
    pptx_path: Mapped[str] = mapped_column(String(500), default="")
    pdf_path: Mapped[str] = mapped_column(String(500), default="")
    audio_path: Mapped[str] = mapped_column(String(500), default="")          # 课堂录音/转写（P4）
    focus_paths: Mapped[list] = mapped_column(JSON, default=list)             # 期末重点/真题（P4）
    alignment: Mapped[list] = mapped_column(JSON, default=list)               # 粗对齐结果快照（评测/展示用）
    total_pages: Mapped[int] = mapped_column(Integer, default=0)        # PPT 页数
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    course: Mapped[Course] = relationship(back_populates="jobs")
    events: Mapped[list["IngestEvent"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )


class IngestEvent(Base):
    """SSE 事件持久化：进度阶段、实时对齐流、日志（断线重连按 id 续传）。"""
    __tablename__ = "ingest_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("ingest_jobs.id"), index=True)
    type: Mapped[str] = mapped_column(String(30))   # stage|alignment|log|done|error
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    job: Mapped[IngestJob] = relationship(back_populates="events")


# ---------- 知识节点树 ----------

class KnowledgeNode(Base):
    """知识树节点。kind: chapter|section|point|definition|extension|figure|steps。

    chapter/section 是结构层；point 及以下是学习层（挂 MasteryState）。
    sources 存结构化溯源 JSON，渲染为「来源：PPT P18 | 教材第3章 P214-216」。
    """
    __tablename__ = "knowledge_nodes"

    id: Mapped[str] = mapped_column(String(12), primary_key=True, default=_uid)
    course_id: Mapped[str] = mapped_column(ForeignKey("courses.id"), index=True)
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_nodes.id"), nullable=True, index=True
    )
    order_idx: Mapped[int] = mapped_column(Integer, default=0)   # 同级排序
    title: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(20), default="point")
    content: Mapped[str] = mapped_column(Text, default="")
    sources: Mapped[list] = mapped_column(JSON, default=list)     # [{type,ppt_page,chapter,start_page,end_page,time}]
    priority: Mapped[int] = mapped_column(Integer, default=0)     # 1=高频考点（PLAN 难题3，P4 接考点加权）
    labels: Mapped[list] = mapped_column(JSON, default=list)      # 标签（高频考点/真题出现/课堂强调）
    exam_hints: Mapped[list] = mapped_column(JSON, default=list)  # 考点染色提示（「必考：会画图说明」…）
    pending_review: Mapped[bool] = mapped_column(Boolean, default=False)  # 闸门未过/审计待人工
    audited: Mapped[bool] = mapped_column(Boolean, default=False)         # 已过语义审计且忠实
    image: Mapped[dict | None] = mapped_column(JSON, nullable=True)       # figure 节点嵌入图 {src,width,height}
    gate_errors: Mapped[list] = mapped_column(JSON, default=list)         # 未过的具体校验错误
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    course: Mapped[Course] = relationship(back_populates="nodes", foreign_keys=[course_id])
    parent: Mapped["KnowledgeNode | None"] = relationship(
        remote_side="KnowledgeNode.id", uselist=False
    )
    mastery: Mapped["MasteryState | None"] = relationship(
        back_populates="node", cascade="all, delete-orphan", uselist=False
    )


class MasteryState(Base):
    """红黄绿状态机（PLAN §3.2）：绿需连续 2 次准确完整；遗忘衰减（P5）超期降黄。"""
    __tablename__ = "mastery_states"

    node_id: Mapped[str] = mapped_column(ForeignKey("knowledge_nodes.id"), primary_key=True)
    state: Mapped[str] = mapped_column(String(10), default="unseen")  # unseen|weak|reviewing|mastered
    streak: Mapped[int] = mapped_column(Integer, default=0)           # 连续「准确完整」次数
    last_quiz_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    node: Mapped[KnowledgeNode] = relationship(back_populates="mastery")


class MasteryHistory(Base):
    """抽查历史（P5）：按日聚合出学习曲线 / 连续天数 / 本周抽查次数。"""
    __tablename__ = "mastery_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[str] = mapped_column(String(12), index=True)
    node_id: Mapped[str] = mapped_column(String(12), index=True)
    verdict: Mapped[str] = mapped_column(String(10))          # pass|partial|fail
    score: Mapped[int] = mapped_column(Integer, default=0)    # 判分总分 0~6
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)


class QuizSession(Base):
    """一次费曼抽查会话（S3 右栏）。"""
    __tablename__ = "quiz_sessions"

    id: Mapped[str] = mapped_column(String(12), primary_key=True, default=_uid)
    node_id: Mapped[str] = mapped_column(ForeignKey("knowledge_nodes.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active|closed
    hint_level: Mapped[int] = mapped_column(Integer, default=0)        # 提示分级 0/1/2/3
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    messages: Mapped[list["QuizMessage"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )


class QuizMessage(Base):
    """对话消息 + 判分卡（ScoreCard 数据内嵌在 assistant 结果里）。"""
    __tablename__ = "quiz_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("quiz_sessions.id"), index=True)
    role: Mapped[str] = mapped_column(String(10))  # assistant|user|judge
    content: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # 判分卡（role=judge）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    session: Mapped[QuizSession] = relationship(back_populates="messages")


# ---------- 审计变更日志（P1，PLAN §4.3 审计直改护栏） ----------

class AuditChangeLog(Base):
    """审计直改的前后对比记录，保持可溯源（节点 ID、改写前后、理由、证据页码）。"""
    __tablename__ = "audit_change_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(12), index=True, default="")
    node_title: Mapped[str] = mapped_column(String(300), default="")   # 入库前的定位（节点可能未过闸）
    action: Mapped[str] = mapped_column(String(10), default="rewrite")  # rewrite | add
    before_title: Mapped[str] = mapped_column(String(300), default="")
    before_content: Mapped[str] = mapped_column(Text, default="")
    after_title: Mapped[str] = mapped_column(String(300), default="")
    after_content: Mapped[str] = mapped_column(Text, default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    evidence_pages: Mapped[str] = mapped_column(String(100), default="")  # "214,215"
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


# ---------- 设置 ----------

class AppSettings(Base):
    """S7 设置中心：DB 覆盖 env（API 端点/密钥/模型/路由档位，随时可切换）。"""
    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    base_url: Mapped[str] = mapped_column(String(300), default="")
    api_key: Mapped[str] = mapped_column(String(300), default="")
    model_strong: Mapped[str] = mapped_column(String(100), default="")
    model_flash: Mapped[str] = mapped_column(String(100), default="")
    model_vision: Mapped[str] = mapped_column(String(100), default="")   # P2 视觉轨 VLM
    # P3：三档路由与本地模型（敏感兜底不受 routing_mode 影响）
    routing_mode: Mapped[str] = mapped_column(String(20), default="")     # cloud_first|hybrid|local_only
    local_vlm_url: Mapped[str] = mapped_column(String(300), default="")  # Ollama
    local_vlm_model: Mapped[str] = mapped_column(String(100), default="")
    local_text_model: Mapped[str] = mapped_column(String(100), default="")
    deidentify: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)  # 本地脱敏开关
    decay_days: Mapped[int] = mapped_column(Integer, default=0)  # 遗忘衰减天数（0=关闭，默认 7 走 env）


# ---------- 敏感内容确认队列（P3，PLAN §4.4 第5层 / GUI §九） ----------

class SensitiveSlide(Base):
    """人工确认队列条目：仅全通路失败的 slide 进队列，绝不静默丢弃。"""
    __tablename__ = "sensitive_slides"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[str] = mapped_column(String(12), index=True)
    job_id: Mapped[str] = mapped_column(String(12), index=True, default="")
    page: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text, default="")            # 云端拒绝/审计未过等
    route_trace: Mapped[str] = mapped_column(JSON, default=list)     # 五层路由轨迹
    extracted_text: Mapped[str] = mapped_column(Text, default="")    # 文本降级已提取内容
    thumb_path: Mapped[str] = mapped_column(String(500), default="") # 脱敏缩略图（仅本机）
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|resolved
    resolution: Mapped[str] = mapped_column(String(300), default="")    # 处理动作与备注
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
