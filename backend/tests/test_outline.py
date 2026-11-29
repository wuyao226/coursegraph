"""PPT 文本轨单测：SlideCard 抽取（内存构造 pptx）+ 标题编号节划分。"""
from pptx import Presentation

from app.pipeline.pptx_track import build_section_plans, extract_slides, split_by_title_numbers
from app.schemas.pipeline import SlideCard


def _make_pptx(tmp_path):
    prs = Presentation()
    for title, bullets, notes in [
        ("第3章 传输层", ["本章内容"], "开场"),
        ("3.1 UDP", ["无连接", "尽最大努力交付"], ""),
        ("UDP校验", ["伪首部"], "考试重点"),
        ("3.2 TCP", ["面向连接", "可靠传输"], ""),
        ("TCP三次握手", ["SYN", "SYN+ACK", "ACK"], ""),
    ]:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = "\n".join(bullets)
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
    path = tmp_path / "ch3.pptx"
    prs.save(str(path))
    return str(path)


def test_extract_slides(tmp_path):
    cards = extract_slides(_make_pptx(tmp_path))
    assert len(cards) == 5
    assert cards[0].title == "第3章 传输层"
    assert "无连接" in cards[1].bullets
    assert cards[2].notes == "考试重点"
    assert cards[0].page == 1


_PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB\x60\x82"
)


def test_extract_slides_picture_title_placeholder(tmp_path):
    """标题占位符里被图片填充（python-pptx 返回 PlaceholderPicture）时不能把建库打挂。

    真实现场：模板把封面/标题位换成一张图，p:pic 上仍挂着 p:ph idx=0，标题取到的就是
    PlaceholderPicture（没有 text_frame）。此时标题应退回「最靠上文本块」。
    """
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    body = slide.placeholders[1]
    body.text = "一、药物代谢\n首过效应"
    (tmp_path / "px.png").write_bytes(_PNG_1PX)
    pic = slide.shapes.add_picture(str(tmp_path / "px.png"), 0, 0)
    pic._element.nvPicPr.nvPr.get_or_add_ph().idx = 0  # 等价于标题占位符被图片替换
    title_sp = slide.shapes.title._element  # 原文字标题占位符已不存在
    title_sp.getparent().remove(title_sp)
    path = tmp_path / "pic_title.pptx"
    prs.save(str(path))

    cards = extract_slides(str(path))
    assert len(cards) == 1
    assert cards[0].title == "一、药物代谢"
    assert "首过效应" in cards[0].bullets


def test_split_by_title_numbers():
    cards = [
        SlideCard(page=1, title="第3章 传输层"),
        SlideCard(page=2, title="3.1 UDP"),
        SlideCard(page=3, title="UDP校验"),
        SlideCard(page=4, title="3.2 TCP"),
        SlideCard(page=5, title="握手细节"),
    ]
    plans = split_by_title_numbers(cards)
    assert plans is not None
    # 「第3章」是章标题页（一章一个文件），不单独成节，并入第一节：P1-3 一节、P4-5 一节
    assert [p.pages for p in plans] == [[1, 2, 3], [4, 5]]
    assert [p.title for p in plans] == ["3.1 UDP", "3.2 TCP"]


def test_split_fallback_to_none():
    cards = [SlideCard(page=i, title=f"要点{i}") for i in range(1, 9)]
    assert split_by_title_numbers(cards) is None


def test_build_section_plans_fallback_whole_chapter(tmp_path):
    """无编号也无 sections.xml 时整章一节（sections.xml 测试依赖真文件，此用例走兜底）。"""
    cards = [SlideCard(page=i, title=f"要点{i}") for i in range(1, 6)]
    # 传入不存在的 pptx 路径模拟 sections 解析失败 → 标题无编号 → 兜底
    plans = build_section_plans("not_exists.pptx", cards)
    assert len(plans) == 1
    assert plans[0].pages == [1, 2, 3, 4, 5]
