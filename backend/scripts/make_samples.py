"""生成演示语料：计算机网络·第3章 传输层（示例 PPT + 示例教材 PDF）。

用法：python scripts/make_samples.py [输出目录]
产物：ch3_transport.pptx（6页示例课件）+ textbook_cn.pdf（带书签的示例教材）
"""
import sys
from pathlib import Path

import fitz
from pptx import Presentation

PPT_SLIDES = [
    ("第3章 传输层", ["传输层提供端到端通信", "两大协议：UDP 与 TCP"], ""),
    ("3.1 UDP", ["无连接", "尽最大努力交付", "面向报文"], "UDP 考选择题"),
    ("UDP 校验", ["伪首部", "校验范围"], ""),
    ("3.2 TCP", ["面向连接", "可靠传输", "全双工", "面向字节流"], "TCP 是本章重点"),
    ("TCP 三次握手", ["SYN", "SYN+ACK", "ACK", "防止失效请求导致资源浪费"], "必考：为什么不能两次握手"),
    ("TCP 四次挥手", ["FIN", "ACK", "FIN", "ACK", "TIME_WAIT"], ""),
]


def _handshake_diagram() -> bytes:
    """生成一张简易三次握手流程图 PNG（演示「原图嵌入」红线2）。"""
    import io

    from PIL import Image, ImageDraw

    img = Image.new("RGB", (560, 320), "white")
    d = ImageDraw.Draw(img)
    # 细网格背景（模拟真实课件图的复杂度，避免纯色小体积被装饰图过滤误伤）
    for x in range(0, 560, 20):
        d.line((x, 0, x, 320), fill=(235, 240, 245))
    for y in range(0, 320, 20):
        d.line((0, y, 560, y), fill=(235, 240, 245))
    d.line((80, 40, 80, 300), fill="black", width=2)
    d.line((480, 40, 480, 300), fill="black", width=2)
    d.text((40, 12), "客户端", fill="black")
    d.text((448, 12), "服务端", fill="black")
    d.rectangle((60, 60, 100, 92), outline="#0d9488", width=2)
    d.rectangle((460, 60, 500, 92), outline="#0d9488", width=2)
    d.line((95, 80, 465, 80), fill="#0d9488", width=3)
    d.polygon([(465, 80), (450, 72), (450, 88)], fill="#0d9488")
    d.text((220, 60), "SYN(seq=x)", fill="#0d9488")
    d.line((465, 160, 95, 160), fill="#dc2626", width=3)
    d.polygon([(95, 160), (110, 152), (110, 168)], fill="#dc2626")
    d.text((200, 140), "SYN+ACK(ack=x+1)", fill="#dc2626")
    d.line((95, 240, 465, 240), fill="#0d9488", width=3)
    d.polygon([(465, 240), (450, 232), (450, 248)], fill="#0d9488")
    d.text((230, 220), "ACK(ack=y+1)", fill="#0d9488")
    d.ellipse((250, 268, 310, 300), outline="#64748b", width=2)
    d.text((258, 276), "ESTAB", fill="#64748b")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

TB_PAGES = {
    200: (
        "3.1 UDP 概述。UDP 是无连接的传输层协议，发送数据前不需要建立连接。UDP 提供尽最大努力交付，"
        "即不保证可靠交付，同时没有拥塞控制，适合实时应用。UDP 是面向报文的：应用层交给 UDP 多长的报文，"
        "UDP 就照样发送，既不拆分也不合并，保留报文边界。UDP 支持一对一、一对多、多对一和多对多的交互通信。"
        "UDP 首部只有 8 个字节，开销小。"
    ),
    201: (
        "UDP 校验和。发送方在计算校验和时，要在 UDP 用户数据报之前临时添加一个 12 字节的伪首部。"
        "伪首部包含源 IP 地址、目的 IP 地址、协议号（UDP 为 17）和 UDP 长度四个字段。"
        "校验和的计算范围包括伪首部、UDP 首部和 UDP 数据三部分。伪首部只用于校验和的计算，"
        "既不向下传递，也不向上递交。接收端根据收到的 IP 数据报首部和 UDP 首部重新构造伪首部，"
        "用同样的算法重新计算校验和；若不相等则丢弃该数据报。"
    ),
    202: (
        "3.1.3 UDP 的适用场景。UDP 适用于对实时性要求高、能容忍少量丢包的应用，"
        "例如视频会议、在线游戏、域名解析（DNS）和动态主机配置协议（DHCP）。"
        "由于没有拥塞控制，UDP 发送方可以按应用需要的速率发送数据，网络出现拥塞时也不会主动降低发送速率。"
    ),
    214: (
        "3.2 TCP 概述。TCP 是面向连接的传输层协议，应用程序在使用 TCP 通信之前必须先建立连接，"
        "数据传送结束后要释放连接。TCP 提供可靠交付的服务：通过序号、确认、超时重传等机制，"
        "保证传送的数据无差错、不丢失、不重复，并且按序到达。TCP 是面向字节流的："
        "TCP 把应用程序交下来的数据看成无结构的字节流，不保留报文边界。"
        "TCP 提供全双工通信，通信双方都可以同时发送和接收数据。每一条 TCP 连接只能是点对点的，不支持一对多。"
    ),
    215: (
        "3.2.1 TCP 三次握手。TCP 建立连接采用三次握手。第一次握手：客户端发送一个 SYN 报文段，序号为 x，"
        "进入 SYN-SENT 状态。第二次握手：服务端收到后回复一个 SYN+ACK 报文段，确认号为 x+1，"
        "同时带上自己的序号 y，进入 SYN-RCVD 状态。第三次握手：客户端收到后发送一个 ACK 报文段，"
        "确认号为 y+1，双方进入 ESTABLISHED 状态。为什么不能使用两次握手：若采用两次握手，"
        "已失效的连接请求报文段突然传送到服务端，服务端发出确认后就建立了连接，"
        "但客户端并没有请求数据，服务端一直等待，浪费了资源。因此必须采用三次握手，让客户端最后再确认一次。"
    ),
    216: (
        "3.2.2 TCP 四次挥手。TCP 连接的释放需要四次挥手。第一次挥手：主动关闭方发送一个 FIN 报文段，"
        "表示自己不再发送数据。第二次挥手：被动关闭方回复一个 ACK 报文段，此时连接处于半关闭状态，"
        "被动关闭方仍可继续发送数据。第三次挥手：被动关闭方发送完数据后，发送自己的 FIN 报文段。"
        "第四次挥手：主动关闭方回复 ACK，并进入 TIME_WAIT 状态，等待 2 个最长报文段寿命（2MSL）后才真正关闭连接。"
    ),
    217: (
        "TIME_WAIT 状态的作用有两个：第一，保证最后一个 ACK 报文段能够到达对方。"
        "如果被动关闭方没有收到最后的 ACK，会重传 FIN，主动关闭方在 2MSL 内可以重传确认。"
        "第二，让本连接持续时间内所产生的所有报文段都从网络中消失，"
        "防止已失效的连接请求报文出现在之后的连接中造成混乱。"
    ),
}
_CJK_FONT = "china-s"   # MuPDF 内置中文字体（默认西文字体无法编码中文，会被存成「?」）


def make_pptx(path: str) -> None:
    import io

    from pptx.util import Emu

    prs = Presentation()
    for title, bullets, notes in PPT_SLIDES:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = "\n".join(f"• {b}" for b in bullets)
        if title == "TCP 三次握手":
            slide.shapes.add_picture(io.BytesIO(_handshake_diagram()), Emu(1500000), Emu(2800000))
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
    prs.save(path)


def _wrap_cjk(text: str, width: int = 36) -> list[str]:
    """按字符数折行（中文没有空格，MuPDF 的文本框不会在字间断行）。"""
    lines, cur = [], ""
    for ch in text:
        cur += ch
        if len(cur) >= width and ch in "。；：，、":
            lines.append(cur)
            cur = ""
    if cur:
        lines.extend(cur[i : i + width] for i in range(0, len(cur), width))
    return lines


def make_pdf(path: str) -> None:
    doc = fitz.open()
    for _ in range(220):
        doc.new_page()
    for page_no, text in TB_PAGES.items():
        page = doc[page_no - 1]
        page.insert_text((72, 96), f"第 {page_no} 页", fontsize=14, fontname=_CJK_FONT)
        y = 130
        for line in _wrap_cjk(text):
            page.insert_text((72, y), line, fontsize=12, fontname=_CJK_FONT)
            y += 20
    doc.set_toc(
        [
            [1, "第1章 概述", 10],
            [2, "1.1 互联网概述", 11],
            [1, "第2章 物理层", 60],
            [1, "第3章 传输层", 200],
            [2, "3.1 UDP", 200],
            [2, "3.2 TCP", 214],
            [2, "3.3 TCP拥塞控制", 218],
            [1, "第4章 网络层", 240],
        ]
    )
    doc.save(path)
    doc.close()
    # 自检：中文必须能从 PDF 的文字层原样提取（曾被默认字体存成「?」，导致模型看到的教材全是乱码）
    check = fitz.open(path)
    extracted = check[199].get_text("text")
    check.close()
    assert "尽最大努力交付" in extracted, "示例教材中文编码失败：文字层无法提取中文"


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("samples")
    out.mkdir(parents=True, exist_ok=True)
    make_pptx(str(out / "ch3_transport.pptx"))
    make_pdf(str(out / "textbook_cn.pdf"))
    print(f"已生成：{out/'ch3_transport.pptx'} 与 {out/'textbook_cn.pdf'}")
