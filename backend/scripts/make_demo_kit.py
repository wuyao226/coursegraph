"""生成路演用的现场演示课件：操作系统 · 第2章 进程同步（P6 · 6.5）。

用途是路演的「现场从零建库」环节（PLAN §九）：一份约 10 页、带流程图的轻量课件 + 配套教材片段，
现场上传、几分钟内建完库、下载 .xmind。内容全部由本项目自己撰写，不含受版权保护的教材内容。

用法：cd backend && .venv/Scripts/python scripts/make_demo_kit.py [输出目录]
产物（默认 samples/demo/，文件名符合 scripts/e2e_real.py 的 --course-dir 约定）：
  课件_进程同步.pptx      10 页、4 节：嵌入位图 3 张（信号量结构、PV 流程、生产者消费者）+ 形状拼接的临界区图 1 张
  教材_进程同步.pdf       7 页原创教材节选（带书签）
  重点_进程同步.txt       可选：期末重点（演示考点加权）
  golden_进程同步.yaml    标准答案（材料是我们自己写的，页码是确定的）

彩排：
  .venv/Scripts/python scripts/preflight_demo.py                   # 上台前自检
  .venv/Scripts/python scripts/e2e_real.py --course-dir samples/demo --name "操作系统 · 进程同步（现场演示）"
"""
import sys
from pathlib import Path

import fitz
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Emu, Inches, Pt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import diagrams  # noqa: E402
from scripts.make_sample_course import (  # noqa: E402
    _shape_box, _squash, _text, _wrap, _write_line, save_pdf,
)

COURSE, CHAPTER = "操作系统", "第2章 进程同步"
DECK_FILE, BOOK_FILE, FOCUS_FILE, GOLDEN_FILE = "课件_进程同步.pptx", "教材_进程同步.pdf", "重点_进程同步.txt", "golden_进程同步.yaml"


def _slides() -> list[dict]:
    return [
        {"title": CHAPTER, "notes": "进程同步与互斥是操作系统的必考内容，P、V 操作几乎年年考。",
         "bullets": ["进程同步与互斥是操作系统最基础的问题之一", "核心工具：信号量与 P、V 操作",
                     "经典问题：生产者—消费者问题"]},
        {"title": "2.1 进程同步的基本概念", "notes": "临界资源和临界区是一对基本概念，常出选择题。",
         "bullets": ["临界资源：一次仅允许一个进程使用的资源", "临界区：进程中访问临界资源的那段代码",
                     "互斥：一个进程在临界区内时，其他进程不能进入",
                     "同步：多个进程按一定的先后次序执行"]},
        {"title": "临界区的访问过程", "shapes": "critical_section", "notes": "四个区是就一个进程、一次访问而言的。",
         "bullets": ["进入区：检查临界资源是否空闲，并设置正在访问的标志",
                     "临界区：访问临界资源的代码",
                     "退出区：把临界资源恢复为空闲状态",
                     "剩余区：进程中除上面三部分之外的代码"]},
        {"title": "2.2 信号量机制", "figure": diagrams.semaphore_record(),
         "notes": "记住 value 的三种取值分别意味着什么。",
         "bullets": ["信号量是一个特殊的变量，它的值只能由 P、V 操作改变",
                     "整型信号量：一个整数，表示可用资源的数目，等待时会忙等",
                     "记录型信号量：增加一个等待队列，让等待的进程让出处理机"]},
        {"title": "P 操作与 V 操作", "figure": diagrams.pv_flowcharts(),
         "notes": "必考：要能默写 P、V 操作的流程，并说明 value 小于 0 的含义。",
         "bullets": ["P 操作（wait）：申请一个资源；没有可用的，就把进程阻塞",
                     "V 操作（signal）：释放一个资源；有进程在等待，就唤醒一个",
                     "P、V 操作都是原语，执行过程不能被中断"]},
        {"title": "用信号量实现互斥", "notes": "互斥信号量的初值一定是 1。",
         "bullets": ["为临界资源设置互斥信号量 mutex，初值为 1",
                     "进入临界区之前执行 P(mutex)，退出之后执行 V(mutex)",
                     "P(mutex) 和 V(mutex) 必须成对出现在同一个进程里"]},
        {"title": "2.3 生产者—消费者问题", "figure": diagrams.producer_consumer(),
         "notes": "必考：大题常考，要能写出 P、V 操作的顺序并说明每个信号量的作用。",
         "bullets": ["生产者往缓冲区放入产品，消费者从缓冲区取走产品",
                     "缓冲区有 n 个单元，是临界资源",
                     "需要三个信号量：mutex（互斥）、empty 与 full（同步）"]},
        {"title": "生产者与消费者的操作序列", "notes": "两个 P 操作颠倒会死锁，这是常见的丢分点。",
         "bullets": ["生产者：P(empty) → P(mutex) → 放入产品 → V(mutex) → V(full)",
                     "消费者：P(full) → P(mutex) → 取走产品 → V(mutex) → V(empty)",
                     "两个 P 操作的顺序不能颠倒：否则缓冲区满时生产者占着 mutex 等待，消费者进不来，造成死锁"]},
        {"title": "2.4 用信号量解决问题的步骤", "notes": "按这三步走，大题一般不会丢分。",
         "bullets": ["第一步：找出临界资源，以及必须满足先后次序的关系",
                     "第二步：每类约束设置一个信号量，互斥信号量初值为 1，同步信号量初值由资源数或次序决定",
                     "第三步：把 P、V 操作放到每个进程的恰当位置，特别注意多个 P 操作的次序"]},
        {"title": "本章小结", "notes": "这四条是本章的骨架。",
         "bullets": ["临界区：一次只允许一个进程进入", "信号量与 P、V 操作：申请资源与释放资源",
                     "互斥：mutex 初值为 1，P、V 成对出现", "生产者—消费者问题：mutex、empty、full 三个信号量"]},
    ]


def _add_critical_section(slide) -> None:
    """用形状拼的「临界区访问过程」：进入区 → 临界区 → 退出区 → 剩余区。"""
    parts = [("进入区", "检查并上锁", 2.4, "E0F2FE"), ("临界区", "访问临界资源", 3.4, "FDE68A"),
             ("退出区", "解锁", 2.4, "CCFBF1"), ("剩余区", "其余代码", 2.4, "F1F5F9")]
    x, y, h = 0.6, 1.8, 1.0
    for i, (name, caption, w, fill) in enumerate(parts):
        _shape_box(slide, x, y, w, h, name, fill)
        _text(slide, x, y + h + 0.12, w, 0.5, caption, 16, color=RGBColor(0x64, 0x74, 0x8B))
        x += w
        if i < len(parts) - 1:
            arrow = slide.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, Inches(x + 0.07), Inches(y + 0.32),
                                           Inches(0.46), Inches(0.36))
            arrow.fill.solid()
            arrow.fill.fore_color.rgb = RGBColor.from_string("0D9488")
            x += 0.6


def build_deck(path: Path) -> int:
    import io

    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)
    slides = _slides()
    for spec in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        _text(slide, 0.6, 0.35, 12.1, 0.9, spec["title"], 32, bold=True)
        if "figure" in spec:
            _text(slide, 0.6, 1.25, 12.1, 1.5, spec["bullets"], 18)
            slide.shapes.add_picture(io.BytesIO(spec["figure"]), Inches(2.57), Inches(2.85), Inches(8.2))
        elif spec.get("shapes") == "critical_section":
            _add_critical_section(slide)
            _text(slide, 0.6, 4.2, 12.1, 2.6, spec["bullets"], 20)
        else:
            _text(slide, 0.6, 1.6, 12.1, 5.2, spec["bullets"], 22)
        if spec["notes"]:
            slide.notes_slide.notes_text_frame.text = spec["notes"]
    prs.save(str(path))
    return len(slides)


TEXTBOOK = [
    ("2.1 进程同步的基本概念", [
        "　　在多道程序环境下，进程是并发执行的，它们之间存在两种相互制约的关系。间接制约源于资源共享："
        "若干进程都要使用同一类资源，一个进程在使用时其他进程必须等待，这叫做互斥。直接制约源于进程合作："
        "一个进程的执行依赖于另一个进程的消息，必须按一定的次序推进，这叫做同步。",
        "　　在一段时间内只允许一个进程使用的资源称为临界资源。许多物理设备，例如打印机，都是临界资源；"
        "一些变量、数据和表格也可以被若干进程共享，它们同样是临界资源。进程中访问临界资源的那段代码称为临界区。",
        "　　一个进程进入临界区之前必须先检查临界资源是否正在被访问。如果没有，它可以进入并设置标志；"
        "如果正在被访问，它必须等待。这段检查代码称为进入区。退出临界区之后，要把临界资源恢复为空闲状态，"
        "这段代码称为退出区。除进入区、临界区和退出区之外的代码称为剩余区。"], ("2.1 进程同步的基本概念", 1)),
    ("2.1 临界区管理的准则", [
        "　　为了使多个进程能够正确、有效地访问临界资源，临界区的管理必须遵循四条准则。",
        "　　空闲让进：临界资源空闲时，应当允许一个请求进入临界区的进程立即进入。忙则等待：已有进程在"
        "临界区内时，其他试图进入的进程必须等待。有限等待：进程等待进入临界区的时间不能太长，避免陷入"
        "饥饿甚至死锁。让权等待：进程不能进入自己的临界区时，应当立即释放处理机，避免陷入忙等的循环，"
        "白白浪费处理机资源。"], None),
    ("2.2 信号量机制", [
        "　　信号量机制是一种行之有效的进程同步工具。信号量是一个特殊的变量，它的值只能由 P 操作和 V 操作"
        "改变，一个信号量与一组资源相对应。",
        "　　整型信号量是一个整数 S，表示可用资源的数目。进程申请资源时执行 P 操作：先把 S 减 1；如果减 1 "
        "之后 S 小于 0，说明已经没有可用资源，进程必须等待，直到 S 大于或等于 0。整型信号量没有遵循让权等待"
        "的准则：等待的进程一直在循环测试，处于忙等状态。",
        "　　记录型信号量增加了进程等待队列，克服了忙等的缺点。它的数据结构包含两部分：整型变量 value 表示"
        "可用资源的数目，初值是可用资源的数目；进程链表 L 链接所有等待该资源的进程。当 value 小于 0 时，"
        "它的绝对值表示等待该资源的进程数目。"], ("2.2 信号量机制", 3)),
    ("2.2 P 操作与 V 操作", [
        "　　P 操作又称 wait 操作，用于申请资源：把 value 减 1。如果结果小于 0，说明资源已经分配完，调用"
        "进程被阻塞，把自己插入等待队列 L，然后转入进程调度；如果结果大于或等于 0，进程继续执行。",
        "　　V 操作又称 signal 操作，用于释放资源：把 value 加 1。如果结果小于或等于 0，说明等待队列 L 中"
        "还有被阻塞的进程，从中唤醒一个进程，把它插入就绪队列；如果结果大于 0，进程继续执行。",
        "　　P 操作和 V 操作都以原语的形式实现，执行过程不能被中断。"], None),
    ("2.2 用信号量实现互斥", [
        "　　要让多个进程互斥地访问一个临界资源，只需为它设置一个互斥信号量 mutex，初值设为 1，表示临界"
        "资源空闲。每个进程进入临界区之前先执行 P(mutex)，退出临界区之后执行 V(mutex)。",
        "　　第一个到达的进程执行 P 操作后 mutex 变为 0，顺利进入临界区。此后到达的进程执行 P 操作会使 "
        "mutex 变为负值，于是被阻塞。当第一个进程退出临界区执行 V 操作时，mutex 加 1 之后仍然小于或等于 0，"
        "它就唤醒等待队列中的一个进程。",
        "　　使用互斥信号量时要注意：P(mutex) 和 V(mutex) 必须成对出现在同一个进程中；P 操作必须在进入"
        "临界区之前执行，V 操作必须在退出临界区之后执行，两者的位置不能颠倒。"], None),
    ("2.3 经典进程同步问题：生产者—消费者", [
        "　　生产者进程不断地生产产品并放入缓冲区，消费者进程不断地从缓冲区取出产品并消费。缓冲区有 n 个"
        "单元，生产者和消费者共享它，所以缓冲区是临界资源。此外，缓冲区满时生产者必须等待，缓冲区空时"
        "消费者必须等待，这是两个同步关系。",
        "　　为此设置三个信号量：互斥信号量 mutex，初值为 1，保证对缓冲区的访问互斥；同步信号量 empty，"
        "初值为 n，表示缓冲区中空单元的数目；同步信号量 full，初值为 0，表示缓冲区中产品的数目。",
        "　　生产者的操作序列是：P(empty)，P(mutex)，把产品放入缓冲区，V(mutex)，V(full)。消费者的操作"
        "序列是：P(full)，P(mutex)，从缓冲区取出产品，V(mutex)，V(empty)。两个 P 操作的次序不能颠倒：如果"
        "生产者先执行 P(mutex) 再执行 P(empty)，当缓冲区已满时，生产者会因为等待空单元而阻塞，并且一直"
        "占着 mutex，消费者永远无法进入缓冲区取走产品，从而导致死锁。"], ("2.3 生产者—消费者问题", 6)),
    ("习题", [
        "　　1. 什么是临界资源？什么是临界区？",
        "　　2. 说明记录型信号量中 P 操作和 V 操作的执行过程。",
        "　　3. 有 n 个生产者和 m 个消费者共享一个有 10 个单元的缓冲区，用信号量描述生产者和消费者的操作。",
        "　　4. 在生产者—消费者问题中，为什么生产者的两个 P 操作不能颠倒？"], ("习题", 7)),
]

GOLDEN_YAML = """course: 操作系统
chapter: 第2章 进程同步
courseware: 课件_进程同步.pptx
textbook: 教材_进程同步.pdf
alignment:
  - section_title: 2.1 进程同步的基本概念
    slide_pages: [1, 2, 3]
    textbook_start: 1
    textbook_end: 2
  - section_title: 2.2 信号量机制
    slide_pages: [4, 5, 6]
    textbook_start: 3
    textbook_end: 5
  - section_title: 2.3 生产者—消费者问题
    slide_pages: [7, 8]
    textbook_start: 6
    textbook_end: 6
citations:
  - {node_title: 临界资源, textbook_page: 1}
  - {node_title: 信号量, textbook_page: 3}
  - {node_title: P 操作, textbook_page: 4}
  # 标注要唯一：「互斥」在 P1（概念）与 P5（实现）都出现，评测时说不清指哪页；用教材原标题
  - {node_title: 用信号量实现互斥, textbook_page: 5}
  - {node_title: 生产者, textbook_page: 6}
"""

FOCUS_TXT = """《操作系统》期末复习重点（第2章 进程同步）
一、选择题：临界资源与临界区的概念；记录型信号量中 value 的取值含义。
二、简答题（必考）：说明 P 操作与 V 操作的执行过程。
三、应用题：用信号量解决生产者—消费者问题，写出 P、V 操作并说明理由。
"""


def build_textbook(path: Path) -> tuple[int, list]:
    doc = fitz.open()
    toc = []
    for heading, paragraphs, bookmark in TEXTBOOK:
        page, y = doc.new_page(width=595, height=842), 96.0
        for line in [heading] + [ln for para in paragraphs for ln in _wrap(para)]:
            assert y <= 790, f"演示教材「{heading}」超过一页，请精简（每节必须独占一页）"
            _write_line(page, 72, y, line, 17 if line == heading else 12)
            y += 30 if line == heading else 21
        if bookmark:
            toc.append([2, bookmark[0], bookmark[1]])
    doc.set_toc([[1, CHAPTER, 1]] + toc)
    save_pdf(doc, path)
    check = fitz.open(str(path))
    flat = [_squash(p.get_text("text")) for p in check]
    bookmarks = check.get_toc()
    check.close()
    for heading, paragraphs, _ in TEXTBOOK:
        for segment in [heading, *paragraphs]:
            assert any(_squash(segment) in page for page in flat), f"演示教材文字层缺段落：{heading}｜{segment[:24]}"
    return len(TEXTBOOK), bookmarks


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "samples" / "demo"
    out.mkdir(parents=True, exist_ok=True)
    slides = build_deck(out / DECK_FILE)
    pages, bookmarks = build_textbook(out / BOOK_FILE)
    (out / FOCUS_FILE).write_text(FOCUS_TXT, encoding="utf-8")
    (out / GOLDEN_FILE).write_text(GOLDEN_YAML, encoding="utf-8")

    from app.pipeline.pptx_track import extract_slides, split_by_title_numbers
    from app.quality.golden import load_golden_file
    from scripts.e2e_real import resolve_course_dir

    plans = split_by_title_numbers(extract_slides(str(out / DECK_FILE)))
    assert slides == 10 and len(plans) == 4, [p.title for p in plans]
    assert [p.title for p in plans] == [
        "2.1 进程同步的基本概念", "2.2 信号量机制", "2.3 生产者—消费者问题", "2.4 用信号量解决问题的步骤"]
    assert plans[0].pages[0] == 1   # 章标题页并入第一节
    sections, citations = load_golden_file(out / GOLDEN_FILE)
    starts = {title.strip(): page for _, title, page in bookmarks}
    assert all(starts.get(sec.section_title.strip()) == sec.textbook_start for sec in sections)
    found = resolve_course_dir(out, name="x", chapter=CHAPTER)
    assert (found.courseware.name, found.textbook.name, found.golden.name) == (DECK_FILE, BOOK_FILE, GOLDEN_FILE)
    assert [f.name for f in found.focus] == [FOCUS_FILE] and found.audio is None

    print(f"现场演示材料已生成：{out}")
    print(f"  {DECK_FILE}：{slides} 页，{len(plans)} 节")
    print(f"  {BOOK_FILE}：{pages} 页，{len(bookmarks)} 个书签")
    print(f"  {FOCUS_FILE}：期末重点")
    print(f"  {GOLDEN_FILE}：标准答案，{len(sections)} 节对齐 + {len(citations)} 条溯源")
    return 0


if __name__ == "__main__":
    sys.exit(main())
