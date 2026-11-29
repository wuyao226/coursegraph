"""按节合成（阶段④，PLAN §4.2）：本节 slide + 映射教材页 → 导图子树（逐节点溯源）。

导图的形态（2026-11-28 起，按用户手做的导图反推出来的做法）：**逐层细化**。
读的人顺着枝干从概括走到细节，所以每一层只做一件事——
- 分类标签（group）负责分组：「形态结构」「功能」「类型」；
- 知识点（point）是一条完整的陈述或一个带属性的概念，可以在任意深度；
- 细节（extension）是对上位节点的细化，能再分就再往下一层。
一句话只说一件事；上位写了「三种类型」，下级就得有三个子节点。知识不写进正文段落，全部写成节点。

三红线（PLAN §2.2）直接写进 prompt 约束，并由确定性闸门硬校验：
1. 定义与拓展 → 展开为子节点（kind=point/extension），禁止藏进注释或省略；
2. 流程图节点 kind=figure 且必须从「图资产清单」里选 image_ref（原图嵌入，红线2）；
3. 每节点 sources 必须只含真实来源，且只能取本节证据边界内的页码：
   ppt_page ∈ 本节 slide 页；教材页码 ∈ 本节对齐区间；禁止编造页码、禁止把知识内容写进来源。
引文规则：直接引用教材原文必须逐字复制并用「」括起（闸门按节点引用页逐字校验），非原文不加「」。
few-shot 按本节真实页码动态生成，避免模型照抄示例页码造成「看似合法」的假溯源。
"""
import json

from sqlalchemy.orm import Session

from app.pipeline.renderer import FigureAsset
from app.pipeline.textbook import load_cached_pages
from app.schemas.pipeline import AlignedSection, SectionMap, SlideCard
from app.services.llm import chat_json

SYNTH_SYSTEM = (
    "你是按节知识合成师。基于给定材料（PPT 页和教材页原文，可能只有其中一种），产出一棵逐层细化的知识导图子树。\n"
    "导图的价值在层次：读的人顺着枝干，从概括一路走到细节。做法只有一条——每个节点只装一条信息；"
    "几条信息就分成几个节点，用上下级表达它们的关系。\n"
    "\n"
    "## 节点类型（只用这四种）\n"
    "- group 分类标签：一个方面的名字，只负责分组，自己不是知识。2~10 字的名词短语：「形态结构」「组成」「功能」"
    "「类型」「形成过程」「原因」「例子」「注意事项」。至少 2 个子节点。可以出现在任意深度——一个概念的事实多时，"
    "按更小的方面再分组。\n"
    "- point 知识点，有两种形态：\n"
    "  · 概念：一个有名字的事物（结构、物质、机制、状态、算法、字段、报文、过程、步骤），标题就是这个名字，"
    "它的事实作为子节点；\n"
    "  · 陈述：一条独立成立的知识，一般不超过 25 字，它的具体表现作为子节点。\n"
    "  知识点可以出现在任意深度，会被抽查。\n"
    "- extension 细节：上位节点的一条具体事实，是叶子节点——属性、取值、组成、条件、例子、原因、一步。"
    "写成简短的短语或短句：「有核糖体附着」「多呈扁平囊状」「含量 30%~40%」「5~30 个氨基酸」。\n"
    "- figure 图：从「图资产清单」里选 image_ref，原图会嵌进导图。标题写图名；图里的各部分、步骤、标注用子节点分层写出。\n"
    "\n"
    "## 搭层次的步骤\n"
    "1) 分方面：节下面先按方面分组（方面名称和顺序以教材的讲法为准），方面下面才是知识。内容很少的小节（不超过 3 条）"
    "可以直接写知识点。\n"
    "2) 找概念：材料里有名字的事物（结构、物质、机制、状态、字段、算法、过程、步骤）各自成一个概念节点，"
    "不要把概念和它的事实揉成一句话。\n"
    "3) 挂事实：每个概念下面挂它的事实，一条一个节点；事实到了四条，就看能不能按更小的方面分组"
    "（组成 / 作用 / 取值 / 过程 / 原因 / 例子 / 优缺点 / 适用情况）——找得到自然的方面名就分，找不到就平铺，不要硬造标签。\n"
    "4) 再往下：过程、组成、分类天然是多层——过程 → 步骤 → 这一步的细节（字段、动作、状态变化）；"
    "组成 → 部分 → 这一部分的取值或作用；分类 → 类别 → 这一类别的特点和例子。事实本身还有取值、例子、条件时，继续往下一层。"
    "上位概括、下位展开：写了「三种类型」「四个方面」，下级就必须是对应数目的子节点，每一项各自的事实再往下一层。\n"
    "5) 深度：大多数分支要分到第 3~5 层，内容多的分支到 6~7 层。宁可多分一层，也不要把细节平铺或挤进一个节点。"
    "每个节点 2~10 个子节点，最多 12 个。\n"
    "\n"
    "## 标题怎么写\n"
    "- 一个节点一条信息：不要用「、」「，」「；」在一个标题里并列多项内容，并列的各项各自成节点，上位只留概括。\n"
    "- 不写「名称：内容」，也不写「属性名：取值」：名称做节点，内容做它的子节点。例：\n"
    "  不要：手冲咖啡的水温影响萃取率，水温过高会萃取出苦味物质，水温过低则萃取不足、味道偏酸\n"
    "  要：  水温\n"
    "          影响萃取率\n"
    "          过高 → 萃取出苦味物质\n"
    "          过低 → 萃取不足、味道偏酸\n"
    "  不要：法压壶：粉水一起浸泡约 4 分钟，然后压下滤网过滤\n"
    "  要：  法压壶\n"
    "          粉水一起浸泡\n"
    "            约 4 分钟\n"
    "          压下滤网过滤\n"
    "- 标题里不加「机制」「定义」「拓展」「补充」「对照」「特点」这类前缀词——归类交给分类标签，标题只写内容本身。\n"
    "- 细节尽量短，4~12 字的短语最好。上位节点已经说明了主语，下级就不要每条都重复：上位是「UDP」，写「无连接」「面向报文」，"
    "不写「UDP 是无连接的」「UDP 是面向报文的」。\n"
    "- 每个节点单独拿出来能读懂；细节短没关系，但要让人知道说的是什么（「一次性给完糖」可以，「主要」「功能多」不行）。\n"
    "- 术语和分类以教材的用语为准；课件的例子、老师的强调、考点提示并入它对应的位置。\n"
    "\n"
    "## 教材与课件\n"
    "- 课件是骨架，教材是血肉：教材讲到的机制细节、分类依据、参数、例子，按层次并入它该在的位置，和课件内容长成同一棵树，"
    "不要另起「教材补充」分支，也不要写「教材第 N 页说…」。\n"
    "- 课件与教材在分类、数字、说法上不一致时，在相应知识点下加一个子节点，把两边说法都写明。\n"
    "- 「」只用于逐字引用该节点自己引用的那几页的原文（不超过一句）；自己概括的、图里的标注不加「」，"
    "标题里不用引号强调。\n"
    "\n"
    "## kind 怎么定\n"
    "- 有下级的概念或陈述是 point；没有下级、但本身独立成立的一条知识陈述也是 point。\n"
    "- 只是一条具体事实、不再往下分的叶子节点是 extension。\n"
    "- 方面名是 group。\n"
    "\n"
    "## 溯源（闸门硬校验）\n"
    "- 每个节点（包括分类标签）都要有 sources，只写真实来源：ppt 用本节 slide 页码，textbook 用本节对齐区间内的页码，"
    "尽量写到具体的那一页；禁止编造页码，禁止把知识内容写进来源。\n"
    "- 只用给出的材料，不要用你自己的课外知识补充；ppt_page 只能取「允许的溯源取值」里的页码，章节标注按给定值填写。\n"
    "- 两者都有时，节下面第一层的知识点必须至少带一条 textbook 来源；只有课件时全部用 ppt 来源，只有教材时全部用教材来源。\n"
    "\n"
    "## 其他\n"
    "- content 一律留空：所有知识都写成节点，不写解释段落。\n"
    "- priority 只在 slide 备注/页面明确写了「必考/重点」时才置 1。\n"
    "- 不创建转述页面元信息的节点（「PPT 页面标题是…」「教材第 N 页讲了…」），不创建教学安排或备课提示类节点"
    "（「课后练习」「课件备注：…」「学习定位：…」「示例参数：…」）：演讲者备注只用来理解老师的意图。"
    "某页没有实质内容就跳过。\n"
    "- 同一节内知识点的标题不要重复。\n"
    "- 只输出 JSON。"
)


def _fewshot(section: AlignedSection, chapter_label: str, has_fig: bool,
             has_slides: bool, has_textbook: bool) -> str:
    """按本节真实页码生成的输出示例（尖括号处由模型替换为真实内容）。

    形状就是目标——和用户手做的导图同一个骨架：方面 → 概念 → 事实 → 事实的取值，最深示范到第 5 层。
    示例用程序拼成合法 JSON：模型是照抄的，示例里出现任何非 JSON 的示意写法都会被原样抄进输出。
    单源模式下示例里不出现不存在的那种来源：只有课件就全部是 ppt，只有教材就全部是教材页码。
    """
    ppt = min(section.slide_pages) if section.slide_pages else 1
    a, b = section.textbook_start, section.textbook_end
    chap = f'"chapter": "{chapter_label}", ' if chapter_label else ""
    ppt_ref = {"type": "ppt", "ppt_page": ppt} if has_slides else None
    tb_range = json.loads(f'{{"type": "textbook", {chap}"start_page": {a}, "end_page": {b}}}') if has_textbook else None
    tb_one = json.loads(f'{{"type": "textbook", {chap}"start_page": {a}}}') if has_textbook else None

    def pool(*refs):
        out = [r for r in refs if r is not None]
        if not out:  # 防御：两者都没有时不该走到这里，给一个 schema 能通过的 PPT 来源
            out = [{"type": "ppt", "ppt_page": 1}]
        return out

    def node(title: str, kind: str, sources: list[dict], children: list[dict] | None = None, **extra) -> dict:
        out = {"title": title, "kind": kind, "sources": sources, **extra}
        out["children"] = children or []
        return out

    def fact(title: str) -> dict:                      # 细节：一条事实，叶子
        return node(title, "extension", pool(ppt_ref, tb_one))

    def value(title: str) -> dict:                     # 更深一层的取值 / 例子
        return node(title, "extension", pool(tb_one, ppt_ref))

    both = pool(ppt_ref, tb_one)
    ranged = pool(ppt_ref, tb_range)
    example = {
        "section_title": section.title,
        "nodes": [
            node("<方面名，如：化学组成>", "group", ranged, [
                node("<概念：一个有名字的事物>", "point", both, [
                    fact("<它的一条事实，短句>"),
                    node("<更小的方面，事实多时才分>", "group", pool(ppt_ref, tb_one), [
                        node("<具体情况一，能独立成立>", "point", pool(tb_one, ppt_ref), [
                            value("<它的取值 / 例子 / 条件>"),
                        ]),
                        fact("<具体情况二，只是一条事实>"),
                    ]),
                ]),
                node("<更小的方面，如：主要成分>", "group", pool(ppt_ref, tb_one), [
                    node("<组成部分一>", "point", pool(tb_one, ppt_ref), [value("<含量 / 取值>"), value("<例子>")]),
                    node("<组成部分二>", "point", pool(tb_one, ppt_ref), [fact("<它的一条事实>")]),
                ]),
            ]),
            node("<方面名，如：功能>", "group", ranged, [
                # 上位说「三种」，下级就是三个并列的节点，每一项的事实再往下一层
                node("<一句概括，如：由三种不同类型的囊泡组成>", "point", both, [
                    node("<第一种>", "point", pool(ppt_ref, tb_one), [fact("<它的特点>"), fact("<它的例子>")]),
                    node("<第二种>", "point", pool(ppt_ref, tb_one), [fact("<它的特点>")]),
                    node("<第三种>", "point", pool(tb_one, ppt_ref)),
                ]),
                node("<一条概括>", "point", both, [
                    fact("<它的具体表现>"),
                    value("<它的具体表现，来自更细的证据页>"),
                ]),
                node("<一条独立成立的陈述，没有可拆的细节>", "point", both),
                *([node("<图名>", "figure", pool(ppt_ref), [
                    node("<图里的一部分>", "point", pool(ppt_ref), [fact("<这一部分的标注 / 一步>")]),
                ], image_ref="FIG1")] if has_fig else []),
            ]),
        ],
    }
    return json.dumps(example, ensure_ascii=False, indent=1)


def _render_section_slides(cards: list[SlideCard]) -> str:
    lines = []
    for c in cards:
        bullets = "\n    ".join(c.bullets[:15])
        notes = f"\n  [备注] {c.notes[:300]}" if c.notes else ""
        lines.append(f"[P{c.page}] {c.title}\n    {bullets}{notes}")
    return "\n".join(lines)


def _render_figures(assets: list[FigureAsset]) -> str:
    if not assets:
        return "（本节无已提取的图资产：不要创建 figure 节点，image_ref 留空）"
    return "\n".join(
        f"- FIG{i}: 第{a.page}页的图片（{a.width}×{a.height}{'，' + a.desc if a.desc else ''}）"
        for i, a in enumerate(assets, 1)
    )


async def synthesize_section(
    db: Session | None,
    chapter_name: str,
    section: AlignedSection,
    cards: list[SlideCard],
    course_data_dir: str,
    sec_assets: list[FigureAsset] | None = None,
    repair_errors: list[str] | None = None,
    chapter_label: str = "",
    compact: bool = False,
) -> SectionMap:
    """合成一节；闸门未过时传入 repair_errors 带错误回炉（≤1 轮）。

    单源模式由材料自动判断：cards 为空 = 没有课件页（只用教材）；section.has_textbook=False =
    没有教材（只用 PPT）。两者都没有是调用方的错误，这里直接报出来。

    compact=True 是「上一轮输出过长被截断」时的兜底：按更小的输出预算重来一次，
    否则同一节会连续三轮都截断在同一个位置（实测第五节 15 页课件就是这样整节丢掉的）。
    """
    has_slides = bool(cards)
    has_textbook = section.has_textbook
    if not has_slides and not has_textbook:
        raise ValueError(f"节「{section.title}」既没有课件页也没有教材页，无法合成")

    textbook_text = load_cached_pages(course_data_dir, section.textbook_pages) if has_textbook else ""
    a, b = section.textbook_start, section.textbook_end
    pages_hint = f"P{a}" + (f"-P{b}" if b != a else "")
    allowed_ppt = sorted(section.slide_pages)
    head = f"章：{chapter_name}｜节：{section.title}" + (
        f"（教材 {pages_hint}）" if has_textbook else "（仅课件，没有教材）"
    )
    allowed_lines = []
    if has_slides:
        allowed_lines.append(f"- ppt_page 只能是 {allowed_ppt}")
    if has_textbook:
        allowed_lines.append(f"- 教材 start_page/end_page 只能在 {a}~{b} 之间")
        if chapter_label:
            allowed_lines.append(f'- textbook 来源的 chapter 字段固定填 "{chapter_label}"')
    user = (
        f"{head}\n\n"
        "## 允许的溯源取值（闸门硬校验，越界即判不合格）\n"
        + "\n".join(allowed_lines)
    )
    if not has_textbook:
        user += (
            "\n\n## 本节只有课件（没有教材）\n"
            "- 所有节点只用 ppt_page 溯源，不要输出 textbook 来源，也不要写「教材补充 / 教材对照」；\n"
            "- 「」只能逐字引用上面给出的课件页文字（含备注）；图里的标注请用自己的话转述，不要加「」。"
        )
    elif not has_slides:
        user += (
            "\n\n## 本节只有教材（没有课件页）\n"
            "- 所有节点只用教材页码溯源，不要输出 ppt 来源；导图完全依据教材原文；\n"
            "- 「」只能逐字引用上面给出的教材原文。"
        )
    if has_slides:
        user += (
            f"\n\n## 本节 PPT 页面\n{_render_section_slides(cards)}\n\n"
            f"## 本节图资产清单（figure 节点的 image_ref 只能从这里选）\n"
            f"{_render_figures(sec_assets or [])}"
        )
    if has_textbook:
        user += f"\n\n## 本节教材原文（含 [PAGE N] 锚点，溯源页码以此为准）\n{textbook_text[:45000]}"
    user += (
        f"\n\n## 输出示例（页码即本节真实页码；尖括号处替换为真实内容，节点的数量、层数按材料实际内容定）\n"
        f"{_fewshot(section, chapter_label, bool(sec_assets), has_slides, has_textbook)}\n"
    )
    if repair_errors:
        user += (
            "\n## 上一轮校验未过，必须逐条修复\n"
            + "\n".join(f"- {e}" for e in repair_errors)
            + "\n请修正这些问题后重新输出完整 JSON（溯源取值务必落在允许范围内）。"
        )
    if compact:
        user += (
            "\n## 输出体积限制（上一轮因过长被截断，整节作废）\n"
            "本次务必精简：每个知识点只保留 2~4 个最重要的细节，节以下不超过 4 层，只保留最重要的分类标签；"
            "宁可少写两个次要节点，也要保证 JSON 完整闭合。"
        )
    user += '\n输出格式同示例：{"section_title": "...", "nodes": [节点树]}。'

    return await chat_json(db, "section_synth", SYNTH_SYSTEM, user, SectionMap, max_tokens=16000)
