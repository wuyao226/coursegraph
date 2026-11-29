"""生成完整样板课的全部材料：计算机网络 · 第3章 传输层。

全部内容由本项目自己撰写，讲的都是教科书层面的通识知识，不含任何受版权保护的教材内容
（PLAN §十.6：预置进镜像的样板课只能用自制或开源授权材料）。

用法：cd backend && .venv/Scripts/python scripts/make_sample_course.py [输出目录]
产物（默认 samples/courseware/；文件名符合 scripts/e2e_real.py 的 --course-dir 约定，可直接用它建库）：
  课件_传输层.pptx           30 页课件、6 节：嵌入位图 13 张 + 形状拼接的封装图 1 张 + 对比表 1 张
  教材_传输层.pdf            24 页原创教材节选（带书签）
  录音_课堂讲稿.txt          带时间戳的课堂讲稿（可直接当转写文件上传，验证录音挂载）
  期末重点.pdf / 往年真题.txt  可选增强材料（验证考点加权）
  golden_传输层.yaml         人工写好的标准答案（材料是我们自己写的，页码是确定的）

建库与打包：
  .venv/Scripts/python scripts/e2e_real.py --course-dir samples/courseware \
      --name "计算机网络 · 传输层（样板课）" --no-quiz
  .venv/Scripts/python scripts/pack_course.py <课程id> --key computer-network-transport-layer

课件的两个刻意设计：
- 每节只有第一页带编号标题，其余页用描述性标题：文本轨的「按标题编号切节」才能切出干净的 6 节；
- 同时包含嵌入位图（走「原图直提」）和形状拼接的图（只能靠 VLM 定位裁剪），覆盖两条流程图提取路径。
"""
import re
import sys
from pathlib import Path

import fitz
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Emu, Inches, Pt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import diagrams  # noqa: E402

COURSE, CHAPTER = "计算机网络", "第3章 传输层"
BUNDLE_KEY = "computer-network-transport-layer"
DECK_FILE, BOOK_FILE, LECTURE_FILE, FOCUS_FILE, EXAM_FILE, GOLDEN_FILE = (
    "课件_传输层.pptx", "教材_传输层.pdf", "录音_课堂讲稿.txt", "期末重点.pdf", "往年真题.txt", "golden_传输层.yaml",
)

# 人工写好的标准答案：这份教材和课件都是我们自己写的，哪一节在哪几页、哪个知识点出自哪一页是确定的。
# 模型实际给出的节标题可能更具体，评测器按页码集合匹配，不依赖标题文字。
GOLDEN_YAML = """course: 计算机网络
chapter: 第3章 传输层
courseware: 课件_传输层.pptx
textbook: 教材_传输层.pdf
alignment:
  - section_title: 3.1 传输层概述
    slide_pages: [2, 3, 4, 5]
    textbook_start: 3
    textbook_end: 4
  - section_title: 3.2 用户数据报协议 UDP
    slide_pages: [6, 7, 8, 9]
    textbook_start: 5
    textbook_end: 7
  - section_title: 3.3 传输控制协议 TCP
    slide_pages: [10, 11, 12, 13, 14]
    textbook_start: 8
    textbook_end: 11
  - section_title: 3.4 TCP 连接管理
    slide_pages: [15, 16, 17, 18, 19, 20, 21]
    textbook_start: 12
    textbook_end: 15
  - section_title: 3.5 TCP 可靠传输的实现
    slide_pages: [22, 23, 24]
    textbook_start: 16
    textbook_end: 18
  - section_title: 3.6 流量控制与拥塞控制
    slide_pages: [25, 26, 27, 28, 29, 30]
    textbook_start: 19
    textbook_end: 22
citations:
  - {node_title: UDP 的特点, textbook_page: 5}
  - {node_title: UDP 首部格式, textbook_page: 6}
  - {node_title: 伪首部, textbook_page: 7}
  - {node_title: TCP 的特点, textbook_page: 8}
  - {node_title: TCP 报文段首部, textbook_page: 9}
  - {node_title: 停止等待协议, textbook_page: 10}
  - {node_title: 滑动窗口, textbook_page: 11}
  - {node_title: 三次握手, textbook_page: 12}
  - {node_title: 两次握手, textbook_page: 13}
  - {node_title: 四次挥手, textbook_page: 14}
  - {node_title: TIME_WAIT, textbook_page: 15}
  - {node_title: 超时重传, textbook_page: 17}
  - {node_title: 选择确认, textbook_page: 18}
  - {node_title: 流量控制, textbook_page: 19}
  - {node_title: 慢开始, textbook_page: 20}
  - {node_title: 快重传, textbook_page: 21}
  - {node_title: 发送窗口的上限, textbook_page: 22}
"""
INK = RGBColor(0x1E, 0x29, 0x3B)
MUTED = RGBColor(0x64, 0x74, 0x8B)
_CJK = "china-s"   # MuPDF 内置中文字体


# ---------- 课件 ----------

def _slides() -> list[dict]:
    """每页：title / bullets / notes / 可选 figure（位图）、table、shapes。"""
    return [
        {"title": CHAPTER, "notes": "本章是全书的重点章。传输层的两大协议 UDP 和 TCP 是考试的必考内容。"
                                    "先建立「进程到进程通信」这个视角，再分别理解可靠传输和拥塞控制。",
         "bullets": ["传输层为应用进程提供端到端的逻辑通信", "两大协议：UDP 与 TCP",
                     "核心问题：可靠传输、流量控制、拥塞控制"]},
        # 3.1
        {"title": "3.1 传输层概述", "figure": diagrams.protocol_stack(),
         "notes": "这一节是整章的地图。记住一句话：网络层的 IP 负责把分组送到主机，传输层负责把数据交给主机上正确的进程。",
         "bullets": ["传输层只在网络边缘的主机中实现", "为应用进程之间提供逻辑通信",
                     "路由器转发分组时只用到网络层的功能"]},
        {"title": "传输层：进程到进程的逻辑通信",
         "notes": "复用和分用是一对概念，常出选择题。发送方是复用，接收方是分用。",
         "bullets": ["IP 地址找到主机，端口号找到进程", "套接字地址 = IP 地址 + 端口号",
                     "复用：发送方多个应用进程共用同一个传输层协议发送数据",
                     "分用：接收方传输层按目的端口把数据交给对应的应用进程"]},
        {"title": "两大传输协议：UDP 与 TCP",
         "notes": "这张对比表几乎每年都以选择题或填空题出现，一定要记牢。",
         "table": [["比较项", "UDP", "TCP"], ["连接方式", "无连接", "面向连接"],
                   ["可靠性", "尽最大努力交付", "可靠交付"],
                   ["数据形式", "面向报文", "面向字节流"], ["拥塞控制", "没有", "有"],
                   ["通信方式", "一对一、一对多、多对多", "只能点对点"], ["首部开销", "8 个字节", "至少 20 个字节"]],
         "bullets": []},
        {"title": "数据单元在层层之间的封装", "shapes": "encapsulation",
         "notes": "每一层在数据前面加上自己的首部，接收方再逐层剥掉。传输层加上 TCP 首部后形成 TCP 报文段。",
         "bullets": ["应用层数据交给传输层，加上 TCP 首部，成为 TCP 报文段",
                     "TCP 报文段交给网络层，加上 IP 首部，成为 IP 数据报",
                     "接收方按相反的顺序逐层剥去首部"]},
        # 3.2
        {"title": "3.2 用户数据报协议 UDP",
         "notes": "UDP 的六个特点是选择题的高频考点。",
         "bullets": ["无连接：发送数据之前不需要建立连接", "尽最大努力交付：不保证可靠交付",
                     "面向报文：保留应用层交下来的报文边界", "没有拥塞控制",
                     "支持一对一、一对多、多对一和多对多的通信", "首部只有 8 个字节，开销小"]},
        {"title": "UDP 首部格式",
         "figure": diagrams.header_diagram(
             [[("源端口", 16), ("目的端口", 16)], [("长度", 16), ("校验和", 16)]],
             "UDP 首部（固定 8 个字节）", 32, "长度字段：首部 + 数据的总长度，最小值为 8"),
         "notes": "首部长度固定为 8 个字节，没有可变部分。",
         "bullets": ["四个字段，每个字段 16 位", "长度字段的最小值是 8（只有首部、没有数据）",
                     "校验和字段为全 0 表示不计算校验和"]},
        {"title": "UDP 校验和与伪首部",
         "figure": diagrams.header_diagram(
             [[("源 IP 地址", 32)], [("目的 IP 地址", 32)], [("全 0", 8), ("协议号 17", 8), ("UDP 长度", 16)]],
             "伪首部（12 个字节，只用于计算校验和）", 32, "校验范围 = 伪首部 + UDP 首部 + UDP 数据"),
         "notes": "这个细节常考填空题：伪首部只用于计算校验和，并不真正向下传递。",
         "bullets": ["发送方在计算校验和之前临时添加 12 个字节的伪首部",
                     "校验和覆盖伪首部、UDP 首部和数据三部分",
                     "伪首部既不向下传递，也不向上递交",
                     "作用：让校验和同时检查源、目的 IP 地址和协议号"]},
        {"title": "UDP 的适用场景",
         "notes": "一句话：UDP 适合「宁要快、不要重传」的场景。",
         "bullets": ["对实时性要求高、能容忍少量丢包：视频会议、在线游戏",
                     "报文短小、交互频繁：域名解析 DNS、动态主机配置 DHCP",
                     "需要一对多通信：多播、广播"]},
        # 3.3
        {"title": "3.3 传输控制协议 TCP",
         "notes": "TCP 的三大特点（面向连接、可靠、面向字节流）要能背出来。",
         "bullets": ["面向连接：通信之前必须先建立连接",
                     "可靠交付：数据无差错、不丢失、不重复、按序到达",
                     "面向字节流：把应用数据看成无结构的字节流",
                     "全双工通信：双方可以同时发送和接收",
                     "点对点：每条连接只有两个端点"]},
        {"title": "TCP 报文段首部",
         "figure": diagrams.header_diagram(
             [[("源端口", 16), ("目的端口", 16)], [("序号 seq", 32)], [("确认号 ack", 32)],
              [("数据偏移", 4), ("保留", 6), ("标志位", 6), ("窗口", 16)],
              [("校验和", 16), ("紧急指针", 16)]],
             "TCP 报文段首部（前 20 个字节）", 32, "标志位共 6 个：URG、ACK、PSH、RST、SYN、FIN"),
         "notes": "三次握手和四次挥手靠的就是 SYN、ACK、FIN 三个标志位。",
         "bullets": ["序号：本报文段数据部分第一个字节的编号",
                     "确认号：期望收到对方下一个字节的编号",
                     "六个标志位：URG、ACK、PSH、RST、SYN、FIN"]},
        {"title": "可靠传输的基本原理：停止等待协议", "figure": diagrams.stop_and_wait(),
         "notes": "停止等待协议是理解可靠传输的起点，核心就两个字：确认。",
         "bullets": ["发送方每发完一个分组就停下来，等待接收方的确认",
                     "超时没有收到确认就重传同一个分组（超时重传）",
                     "接收方收到重复的分组就丢弃，但要重发确认"]},
        {"title": "连续 ARQ 与滑动窗口",
         "figure": diagrams.sliding_window(5, 9, 4, title="发送窗口：窗口内的分组可以连续发送"),
         "notes": "滑动窗口把「发一个等一个」变成「连续发一批」，是 TCP 提高效率的关键。",
         "bullets": ["发送方维持一个发送窗口，窗口内的分组可以连续发送",
                     "收到确认后窗口向前滑动",
                     "接收方一般采用累计确认：只对按序到达的最后一个分组发送确认"]},
        {"title": "累计确认的优缺点",
         "notes": "累计确认的缺点引出了选择确认 SACK，后面会讲。",
         "bullets": ["优点：确认段数量少，开销小", "缺点：不能向发送方反映已正确收到的全部分组",
                     "回退 N 帧：一个分组出错，其后的分组都要重传"]},
        # 3.4
        {"title": "3.4 TCP 连接的建立：三次握手",
         "figure": diagrams.sequence_diagram(
             [("r", "SYN = 1, seq = x", diagrams.TEAL),
              ("l", "SYN = 1, ACK = 1, seq = y, ack = x + 1", diagrams.RED),
              ("r", "ACK = 1, seq = x + 1, ack = y + 1", diagrams.TEAL)],
             foot="三次握手之后，双方都进入 ESTABLISHED 状态"),
         "notes": "必考：三次握手的过程，要能画出时序图并标出每一步的序号和确认号。",
         "bullets": ["第一次：客户端发送 SYN 报文段，序号为 x，进入 SYN-SENT 状态",
                     "第二次：服务端回复 SYN+ACK，确认号为 x + 1，序号为 y，进入 SYN-RCVD 状态",
                     "第三次：客户端发送 ACK，确认号为 y + 1，双方进入 ESTABLISHED 状态"]},
        {"title": "为什么不能采用两次握手",
         "notes": "这道题几乎每年都考，简答题必考，画个星号。答题要抓住「已失效的连接请求报文段突然传送到服务端」这个关键场景。",
         "bullets": ["已失效的连接请求报文段可能迟到达服务端",
                     "两次握手时，服务端回复确认后就以为建立了连接",
                     "客户端并没有请求连接，不会发送数据",
                     "服务端白白等待，浪费资源",
                     "第三次握手让客户端有机会否认这个连接"]},
        {"title": "SYN Flood 攻击与半连接队列",
         "notes": "这是三次握手的拓展考点，了解思路即可，一般不出大题。",
         "bullets": ["攻击者伪造源地址，大量发送 SYN 却不回 ACK",
                     "服务端为每个半开的连接分配资源，半连接队列被占满",
                     "防御：缩短超时时间、SYN Cookie、增大半连接队列"]},
        {"title": "TCP 连接的释放：四次挥手",
         "figure": diagrams.sequence_diagram(
             [("r", "FIN = 1, seq = u", diagrams.TEAL), ("l", "ACK = 1, ack = u + 1", diagrams.GRAY),
              ("l", "FIN = 1, ACK = 1, seq = w, ack = u + 1", diagrams.RED),
              ("r", "ACK = 1, ack = w + 1", diagrams.TEAL)],
             foot="主动关闭方发送最后一个 ACK 后进入 TIME-WAIT，等待 2MSL"),
         "notes": "四次挥手也常出简答题。要能说明为什么是四次而不是三次：被动关闭方可能还有数据没发完。",
         "bullets": ["第一次：主动关闭方发送 FIN，不再发送数据",
                     "第二次：被动关闭方回复 ACK，连接处于半关闭状态",
                     "第三次：被动关闭方发完数据后发送 FIN",
                     "第四次：主动关闭方回复 ACK，进入 TIME-WAIT 状态"]},
        {"title": "TIME_WAIT 状态与 2MSL",
         "notes": "TIME_WAIT 的两个作用是简答题的常客，注意看图里主动关闭方的位置。",
         "bullets": ["MSL：最长报文段寿命，报文段在网络中存活的最长时间",
                     "作用一：保证最后一个 ACK 能到达对方；丢失了可以在 2MSL 内重传",
                     "作用二：让本连接的所有报文段从网络中消失，避免影响新连接"]},
        {"title": "TCP 的有限状态机", "figure": diagrams.state_machine(),
         "notes": "状态机不要求全背，但要能沿着主路径走一遍。建议课后自己画一次。",
         "bullets": ["客户端：CLOSED → SYN-SENT → ESTABLISHED",
                     "服务端：CLOSED → LISTEN → SYN-RCVD → ESTABLISHED",
                     "释放连接：主动关闭方进入 FIN-WAIT，被动关闭方进入 CLOSE-WAIT"]},
        {"title": "TCP 的保活功能", "notes": "保活功能了解即可。",
         "bullets": ["连接建立后，双方可能长时间没有数据传输",
                     "保活计时器到期后，一方每隔一段时间发送探测报文段",
                     "连续多次没有响应就关闭连接"]},
        # 3.5
        {"title": "3.5 以字节为单位的滑动窗口",
         "figure": diagrams.sliding_window(0, 0, 7, title="发送窗口（按字节编号，这里简化为若干个报文段）"),
         "notes": "TCP 的窗口以字节为单位；课件里为了直观，画成了报文段。",
         "bullets": ["TCP 把应用数据看成一串无结构的字节流，给每个字节编号",
                     "发送窗口内的字节可以连续发送",
                     "窗口后沿：最近一次收到的确认号；前沿：后沿加上窗口值"]},
        {"title": "超时重传与自适应的超时时间",
         "notes": "记住加权平均的思想：最近的样本占更大的权重。",
         "bullets": ["超时计时器到期还没收到确认，就重传这一报文段",
                     "超时时间 RTO 应当略大于一个往返时间 RTT",
                     "RTT 随网络状况变化，TCP 要不断测量并自适应地调整",
                     "新的平滑 RTT = (1 − α) × 旧的平滑 RTT + α × 新的 RTT 样本"]},
        {"title": "选择确认 SACK",
         "notes": "SACK 是选学内容，了解它解决了累计确认的哪个缺点即可。",
         "bullets": ["累计确认无法告知发送方哪些不连续的报文段已经正确到达",
                     "接收方在首部的选项中附加上已收到报文段的边界",
                     "发送方据此只重传真正丢失的报文段"]},
        # 3.6
        {"title": "3.6 流量控制：接收窗口",
         "notes": "流量控制是端到端的，考虑的是接收方；拥塞控制考虑的是整个网络，两者不要混淆。",
         "bullets": ["目的：不让发送方发得过快，使接收方来不及接收",
                     "接收方在首部的「窗口」字段中告知接收窗口 rwnd 的大小",
                     "发送方的发送窗口不能超过 rwnd",
                     "rwnd 为 0 时发送方停止发送，但会定时发送零窗口探测报文段"]},
        {"title": "拥塞控制：慢开始与拥塞避免", "figure": diagrams.cwnd_curve(),
         "notes": "拥塞控制是本章最难的考点，大题常考画拥塞窗口曲线。",
         "bullets": ["拥塞：对网络中某一资源的需求超过了它所能提供的可用部分",
                     "发送方维持一个拥塞窗口 cwnd",
                     "慢开始：cwnd 从 1 开始，每经过一个传输轮次就加倍",
                     "达到慢开始门限 ssthresh 后改用拥塞避免：每轮 cwnd 只加 1"]},
        {"title": "快重传与快恢复", "figure": diagrams.cwnd_curve(fast_recovery=True),
         "notes": "区分两种丢包反应：超时则 cwnd 回到 1；收到三个重复确认则 cwnd 减半。",
         "bullets": ["快重传：接收方收到失序的报文段后立即发送重复确认",
                     "发送方连续收到三个重复确认，就立即重传丢失的报文段",
                     "快恢复：把 ssthresh 和 cwnd 都设为当前窗口的一半，然后执行拥塞避免"]},
        {"title": "发送窗口、拥塞窗口与接收窗口", "notes": "",
         "bullets": ["发送窗口的上限 = min (rwnd, cwnd)",
                     "rwnd 由接收方控制，防止接收方来不及接收",
                     "cwnd 由发送方根据网络拥塞程度调整",
                     "乘法减小：出现拥塞时把窗口减半；加法增大：每轮线性加 1"]},
        {"title": "本章小结", "notes": "这六条就是本章的骨架。",
         "bullets": ["传输层提供进程到进程的逻辑通信", "UDP：无连接、尽最大努力、面向报文",
                     "TCP：面向连接、可靠、面向字节流", "可靠传输：序号、确认、重传、滑动窗口",
                     "连接管理：三次握手、四次挥手、TIME_WAIT", "流量控制与拥塞控制"]},
        {"title": "思考题", "notes": "课后请大家对照教材把这四道题写一遍。",
         "bullets": ["为什么三次握手不能改成两次？", "为什么释放连接需要四次挥手？",
                     "流量控制和拥塞控制的区别是什么？", "超时丢包与快重传后，拥塞窗口分别怎样变化？"]},
    ]


def _text(slide, x, y, w, h, lines, size, bold=False, color=INK):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = box.text_frame
    frame.word_wrap = True
    for i, line in enumerate(lines if isinstance(lines, list) else [lines]):
        para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        run = para.add_run()
        run.text = line
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = color
    return box


def _shape_box(slide, x, y, w, h, label, fill):
    shp = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = RGBColor.from_string(fill)
    shp.line.color.rgb = RGBColor.from_string("0D9488")
    shp.text_frame.text = label
    for para in shp.text_frame.paragraphs:   # 形状文字默认继承主题的白色，落在浅色底上看不清
        for run in para.runs:
            run.font.size = Pt(16)
            run.font.color.rgb = INK
    return shp


def _add_encapsulation(slide):
    """用形状拼出来的封装图（不是位图）：只能靠 VLM 定位后裁剪。占幻灯片上半部，要点放在图下方。"""
    for row, (units, label) in enumerate((
        (("应用层数据", "TCP 首部"), "TCP 报文段"),
        (("TCP 报文段", "IP 首部"), "IP 数据报"),
    )):
        y = 1.6 + row * 1.75
        x = 0.5
        for side, fill in (("before", "E0F2FE"), ("after", "FDE68A")):
            for i, unit in enumerate(units):
                w = 2.2 if i == 0 else 1.5
                _shape_box(slide, x, y, w, 0.8, unit, fill if i == 0 else "CCFBF1")
                x += w
                if side == "before" and i == 0:
                    _text(slide, x, y + 0.14, 0.4, 0.5, "＋", 22)
                    x += 0.4
            if side == "before":
                arrow = slide.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, Inches(x + 0.1), Inches(y + 0.22),
                                               Inches(0.6), Inches(0.36))
                arrow.fill.solid()
                arrow.fill.fore_color.rgb = RGBColor.from_string("0D9488")
                x += 0.9
        _text(slide, x + 0.25, y + 0.17, 2.6, 0.5, label, 20, bold=True)


def build_deck(path: Path) -> int:
    import io

    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)   # 16:9
    slides = _slides()
    for spec in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[6])   # 空白版式
        _text(slide, 0.6, 0.35, 12.1, 0.9, spec["title"], 32, bold=True)
        if "figure" in spec:            # 要点在上、示意图在下：图尽量大，演示时后排也看得清
            _text(slide, 0.6, 1.25, 12.1, 1.5, spec["bullets"], 18)
            slide.shapes.add_picture(io.BytesIO(spec["figure"]), Inches(2.57), Inches(2.85), Inches(8.2))
        elif "table" in spec:
            rows = spec["table"]
            table = slide.shapes.add_table(len(rows), 3, Inches(0.6), Inches(1.6), Inches(12.1),
                                           Inches(0.66 * len(rows))).table
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    table.cell(r, c).text = value
                    for para in table.cell(r, c).text_frame.paragraphs:
                        for run in para.runs:
                            run.font.size = Pt(18)
                            run.font.bold = r == 0
        elif spec.get("shapes") == "encapsulation":
            _add_encapsulation(slide)
            _text(slide, 0.6, 5.4, 12.1, 1.6, spec["bullets"], 18)
        else:
            _text(slide, 0.6, 1.6, 12.1, 5.2, spec["bullets"], 22)
        if spec["notes"]:
            slide.notes_slide.notes_text_frame.text = spec["notes"]
    prs.save(str(path))
    return len(slides)


# ---------- 教材节选 ----------

TEXTBOOK = [
    ("计算机网络原理", ["第3章 传输层（教学节选）", "本节选由知脉 CourseGraph 项目撰写，仅供课程教学与学习使用。"], None),
    ("本章导读", ["本章讨论传输层。学完本章之后，应当能够：说明传输层在网络体系结构中的地位和作用；"
                "说出 UDP 和 TCP 各自的特点；解释可靠传输的工作原理；画出 TCP 三次握手和四次挥手的时序图；"
                "区分流量控制和拥塞控制，并画出拥塞窗口的变化曲线。"], None),
    ("3.1 传输层概述", [
        "3.1.1 传输层的地位与作用",
        "　　从通信和信息处理的角度看，传输层属于面向通信部分的最高一层，同时也是用户功能中的最低一层。"
        "它只在网络边缘的主机中实现：源主机的传输层把应用进程交下来的数据加工后交给网络层，目的主机的传输层"
        "把网络层交上来的数据交给对应的应用进程。网络核心部分的路由器在转发分组时只用到网络层的功能，不处理"
        "传输层的数据。",
        "　　网络层负责把分组从源主机送到目的主机，解决的是「主机到主机」的通信。但是一台主机上同时运行着许多"
        "应用进程，分组到达主机之后还必须找到真正的接收者。传输层解决的就是这个「最后一步」的问题：它为运行在"
        "不同主机上的应用进程提供逻辑通信。所谓逻辑通信，是指从应用进程的角度看，它们好像直接相连；实际上数据"
        "的传送要经过复杂的网络结构，应用进程感觉不到这些细节。",
        "　　传输层还有两项重要的职责。第一是可靠传输：网络层提供的是尽最大努力交付，分组可能出错、丢失、重复"
        "或失序，而许多应用（例如文件传输）要求收到完全正确的数据，传输层用序号、确认和重传等机制把不可靠的"
        "底层服务变成可靠的服务。第二是流量控制和拥塞控制：发送方不能发得太快，否则接收方来不及接收，或者网络"
        "会发生拥塞。"], ("3.1 传输层概述", 3)),
    ("3.1 传输层概述（续）", [
        "3.1.2 端口号、复用与分用",
        "　　传输层用端口号来标识主机中的应用进程。端口号长度为 16 位，取值范围是 0 到 65535。IP 地址确定要访问"
        "哪一台主机，端口号确定要访问该主机上的哪个进程，两者合起来称为套接字地址（IP 地址：端口号）。",
        "　　发送方的多个应用进程都可以通过同一个传输层协议把数据发送出去，这叫做复用；接收方的传输层把交付"
        "上来的数据根据目的端口号分别交给对应的应用进程，这叫做分用。复用与分用是成对出现的概念。",
        "3.1.3 两大传输协议",
        "　　TCP/IP 的传输层有两个协议，它们在设计思想上截然不同。用户数据报协议（UDP）是无连接的，发送数据"
        "之前不需要建立连接，提供尽最大努力交付，不保证可靠，是面向报文的，没有拥塞控制，支持一对一、一对多、"
        "多对一和多对多的交互通信，首部只有 8 个字节。传输控制协议（TCP）是面向连接的，提供可靠交付，面向字节流，"
        "有拥塞控制，提供全双工通信，每一条连接只能点对点，首部最少 20 个字节。",
        "　　UDP 简单、开销小、时延短，适合实时应用；TCP 可靠但复杂，适合要求无差错传输的场合，例如万维网、"
        "电子邮件和文件传输。"], None),
    ("3.2 用户数据报协议 UDP", [
        "3.2.1 UDP 的特点",
        "　　UDP 是无连接的：发送数据之前不需要建立连接，当然也就不需要释放连接，减少了开销和发送数据之前的时延。",
        "　　UDP 尽最大努力交付：它不保证可靠交付，主机不需要维持复杂的连接状态。UDP 没有拥塞控制：网络出现"
        "拥塞时不会降低发送速率，这对实时应用很重要，但也可能加剧拥塞。",
        "　　UDP 是面向报文的：应用层交给 UDP 多长的报文，UDP 就照样发送，既不拆分也不合并，保留报文的边界。"
        "因此应用进程必须选择合适大小的报文：太长，IP 层就要分片，降低效率；太短，首部开销相对过大。",
        "　　UDP 支持一对一、一对多、多对一和多对多的交互通信。UDP 的首部只有 8 个字节，非常短，开销很小。"],
     ("3.2 用户数据报协议 UDP", 5)),
    ("UDP 的首部格式", [
        "3.2.2 UDP 的首部格式",
        "　　UDP 用户数据报由两个字段组成：首部和数据。首部固定为 8 个字节，由四个字段组成，每个字段长 16 位"
        "（2 个字节）。",
        "　　源端口：在需要对方回信时选用，不需要时置为全 0。目的端口：在终点交付报文时必须使用。长度：UDP 用户"
        "数据报的长度，包括首部和数据，其最小值是 8（只有首部，没有数据）。校验和：检验 UDP 用户数据报在传输中"
        "是否出错。",
        "　　在计算校验和时，要在 UDP 用户数据报之前临时增加一个 12 个字节的伪首部。伪首部既不向下传递，也不向上"
        "递交，只用于计算校验和。"], None),
    ("UDP 的校验和与伪首部", [
        "3.2.3 UDP 的校验和与伪首部",
        "　　伪首部包含源 IP 地址、目的 IP 地址、协议号和 UDP 长度四个字段。协议号字段填 17，表示这是 UDP 数据报；"
        "UDP 长度字段填 UDP 用户数据报的长度。",
        "　　发送方把伪首部、UDP 首部和数据一起进行二进制反码求和，把结果写入校验和字段。接收方收到后，根据收到"
        "的 IP 数据报首部和 UDP 首部重新构造出伪首部，用同样的方法再计算一次。如果结果正确，就把数据交给上层；"
        "否则就丢弃这个数据报。",
        "　　加入伪首部的意义在于：校验和不仅检查 UDP 用户数据报本身，还顺便检查了源 IP 地址和目的 IP 地址是否"
        "正确、协议号是否正确。如果分组被送到了错误的主机，接收方计算出的校验和一定不对，这个数据报就会被丢弃。",
        "3.2.4 UDP 的适用场景",
        "　　UDP 适合对实时性要求较高、可以容忍少量丢包的应用，例如视频会议和在线游戏；适合报文短小、交互频繁的"
        "应用，例如域名解析（DNS）和动态主机配置协议（DHCP）；还适合需要一对多通信的场合，例如多播和广播。"], None),
    ("3.3 传输控制协议 TCP", [
        "3.3.1 TCP 的特点",
        "　　TCP 是面向连接的传输层协议。应用程序在使用 TCP 通信之前，必须先建立 TCP 连接；数据传送结束后，必须"
        "释放已经建立的 TCP 连接。",
        "　　TCP 提供可靠交付的服务：通过 TCP 连接传送的数据，无差错、不丢失、不重复，并且按序到达。",
        "　　TCP 是面向字节流的：TCP 把应用程序交下来的数据看成无结构的字节流，并不关心应用层的报文边界。TCP 不"
        "保证发送方写出的数据块与接收方读出的数据块大小一一对应，但保证接收方收到的字节流与发送方发出的字节流"
        "完全一致。",
        "　　TCP 提供全双工通信：TCP 连接的两端都设有发送缓存和接收缓存，通信双方都可以同时发送和接收数据。"
        "TCP 连接只能是点对点的，每一条 TCP 连接只能有两个端点，不支持一对多的通信。"],
     ("3.3 传输控制协议 TCP", 8)),
    ("TCP 报文段的首部格式", [
        "3.3.2 TCP 报文段的首部格式",
        "　　TCP 把连接传送的数据看成一个字节流，并把字节流分成一个个报文段传送。一个 TCP 报文段分为首部和数据"
        "两部分，首部的前 20 个字节是固定的，后面有 4N 个字节是根据需要增加的选项，所以 TCP 首部的最小长度是 "
        "20 个字节。",
        "　　源端口和目的端口各占 16 位，用来寻找发送端和接收端的应用进程。序号占 32 位，表示本报文段所发送数据"
        "的第一个字节的序号。确认号占 32 位，表示期望收到对方下一个报文段的第一个数据字节的序号。数据偏移占 "
        "4 位，指出 TCP 报文段的数据起始处距离报文段起始处有多远，实际上就是首部长度。",
        "　　首部中有六个控制位。紧急位 URG 表示紧急指针有效；确认位 ACK 表示确认号有效；推送位 PSH 表示尽快"
        "交付给应用进程；复位位 RST 表示连接出现严重差错，必须释放连接再重新建立；同步位 SYN 在建立连接时用来"
        "同步序号；终止位 FIN 用来释放一个连接。窗口占 16 位，指出对方发送窗口的上限，用于流量控制。"], None),
    ("可靠传输的基本原理：停止等待协议", [
        "3.3.3 可靠传输的基本原理：停止等待协议",
        "　　理想的传输条件有两个：信道不产生差错；不论发送方发送多快，接收方总能处理过来。实际的网络并不满足"
        "这两个条件，因此需要可靠的传输协议。最简单的可靠传输协议是停止等待协议。它的要点是：发送方每发送完"
        "一个分组就停止发送，等待对方的确认；收到确认后再发送下一个分组。",
        "　　在无差错的情况下，接收方收到分组 M 后就发送确认，发送方收到确认后发送下一个分组。如果分组在传输"
        "过程中丢失了，或者出了差错，接收方就收不到正确的分组，也不会发送确认。发送方只要超过一段时间没有收到"
        "确认，就认为刚才的分组丢失了，于是重传前面发送过的分组，这叫做超时重传。",
        "　　如果接收方发送的确认丢失了，发送方同样会超时重传。接收方会收到重复的分组，这时应当丢弃重复的分组，"
        "并向发送方发送确认，否则发送方还会重传。如果确认迟到了，发送方会重传一次分组，接收方同样丢弃重复的分组"
        "并重传确认。"], None),
    ("连续 ARQ 与滑动窗口", [
        "3.3.4 连续 ARQ 与滑动窗口",
        "　　停止等待协议的信道利用率很低：发送方大部分时间都在等待确认。为了提高效率，发送方可以连续发送多个"
        "分组，不必每发完一个分组就停下来等待确认，这叫做连续 ARQ 协议。",
        "　　连续 ARQ 协议的工作基础是滑动窗口。发送方维持一个发送窗口，窗口内的分组可以连续发送出去，而不需要"
        "等待对方的确认。发送方每收到一个确认，窗口就向前滑动一个分组的位置，新的分组进入窗口后又可以发送。",
        "　　接收方一般采用累积确认：接收方不必对收到的分组逐个发送确认，而是在收到几个分组后，对按序到达的最后"
        "一个分组发送确认，表示到这个分组为止的所有分组都已经正确收到了。累积确认的优点是实现简单，确认段的"
        "数目少；缺点是不能向发送方反映出接收方已经正确收到的所有分组的信息。"], None),
    ("3.4 TCP 连接管理", [
        "3.4.1 TCP 连接的建立",
        "　　TCP 建立连接采用三次握手的办法。三次握手的目的是同步连接双方的序号和确认号，并交换 TCP 窗口大小"
        "信息。",
        "　　第一次握手：客户端向服务端发送一个 SYN 报文段，其中同步位 SYN=1，序号 seq=x。SYN 报文段不能携带"
        "数据，但要消耗掉一个序号。发送后，客户端进入 SYN-SENT 状态。",
        "　　第二次握手：服务端收到 SYN 报文段后，如果同意建立连接，则向客户端发送一个 SYN+ACK 报文段，其中 "
        "SYN=1，ACK=1，确认号 ack=x+1，序号 seq=y。发送后，服务端进入 SYN-RCVD 状态。",
        "　　第三次握手：客户端收到 SYN+ACK 报文段后，还要向服务端发送一个确认报文段，其中 ACK=1，确认号 "
        "ack=y+1，序号 seq=x+1。发送后，客户端和服务端都进入 ESTABLISHED 状态，完成三次握手。"],
     ("3.4 TCP 连接管理", 12)),
    ("为什么不能采用两次握手", [
        "3.4.2 为什么不能采用两次握手",
        "　　假设只采用两次握手：客户端发送 SYN，服务端回复 SYN+ACK 后就认为连接已经建立。考虑这样一种情况："
        "客户端发出的第一个连接请求报文段并没有丢失，而是在网络中滞留了很长时间，以致延误到连接释放以后的某个"
        "时间才到达服务端。这本是一个早已失效的报文段，但服务端收到这个失效的连接请求报文段后，误以为是客户端"
        "又发出的一次新的连接请求，于是向客户端发出确认报文段，同意建立连接。",
        "　　采用三次握手时，客户端不会向服务端的确认发出确认，连接就没有建立。由于客户端没有发出建立连接的"
        "请求，因此不会向服务端发送数据。但采用两次握手时，连接已经建立，服务端一直等待客户端发送数据，白白"
        "浪费了许多资源。",
        "3.4.3 SYN Flood 攻击",
        "　　SYN Flood 是一种利用三次握手的缺陷进行的拒绝服务攻击。攻击者伪造源地址，向服务端大量发送 SYN 报文段，"
        "但不回应第三次握手的 ACK。服务端为每个半开的连接分配资源并保存在半连接队列中，队列被占满后，正常的"
        "连接请求就无法得到响应。常见的防御方法有缩短 SYN 超时时间、使用 SYN Cookie，以及增大半连接队列。"], None),
    ("TCP 连接的释放", [
        "3.4.4 TCP 连接的释放",
        "　　数据传输结束后，通信的双方都可以发出释放连接的请求。假设客户端先发出连接释放报文段，TCP 连接的"
        "释放需要经过四次挥手。",
        "　　第一次挥手：客户端发送一个 FIN 报文段，其中终止位 FIN=1，序号 seq=u，它等于前面已传送过的数据的最后"
        "一个字节的序号加 1。FIN 报文段即使不携带数据，也要消耗掉一个序号。发送后，客户端进入 FIN-WAIT-1 状态。",
        "　　第二次挥手：服务端收到 FIN 报文段后，立即发出确认报文段，其中 ACK=1，确认号 ack=u+1，自己的序号 "
        "seq=v。发送后，服务端进入 CLOSE-WAIT 状态。这时连接处于半关闭状态：客户端到服务端方向的连接已经关闭，"
        "客户端不再发送数据，但服务端若还有数据要发送，仍然可以继续发送。",
        "　　第三次挥手：服务端把剩下的数据发送完毕后，就发送自己的 FIN 报文段，其中 FIN=1，ACK=1，确认号 "
        "ack=u+1，序号 seq=w。发送后，服务端进入 LAST-ACK 状态。",
        "　　第四次挥手：客户端收到 FIN 报文段后，发出确认报文段，其中 ACK=1，确认号 ack=w+1。发送后，客户端进入 "
        "TIME-WAIT 状态；服务端收到确认后进入 CLOSED 状态。"], None),
    ("TIME_WAIT 状态与保活功能", [
        "3.4.5 TIME_WAIT 状态",
        "　　客户端在发送最后一个确认报文段后，并不直接进入 CLOSED 状态，而是要等待 2 个最长报文段寿命（2MSL）"
        "的时间，才真正关闭连接。MSL 叫做最长报文段寿命。",
        "　　TIME_WAIT 状态有两个作用。第一，保证最后一个 ACK 报文段能够到达服务端。这个 ACK 有可能丢失，如果"
        "服务端收不到确认，会超时重传 FIN 报文段；客户端处于 TIME_WAIT 状态时可以重传确认。第二，让本连接持续"
        "时间内所产生的所有报文段都从网络中消失，防止已失效的连接请求报文段出现在之后的连接中造成混乱。",
        "3.4.6 TCP 的保活功能",
        "　　在实际应用中，客户端和服务端之间可能长时间没有数据传输。保活功能就是为了检测这种连接：每建立一个 "
        "TCP 连接，就启动一个保活计时器（通常设置为 2 小时）。计时器到期后，一方就每隔一段时间发送一个保活探测"
        "报文段；如果连续多次探测都没有得到响应，就关闭这条连接。"], None),
    ("3.5 TCP 可靠传输的实现", [
        "3.5.1 以字节为单位的滑动窗口",
        "　　TCP 的可靠传输以字节为单位的滑动窗口为基础。TCP 把应用层交下来的数据看成一串无结构的字节流，并为"
        "每个字节编号。发送方维持一个发送窗口，它的位置和大小由对方赠送的窗口值和自己的网络状况决定。",
        "　　发送窗口左边的字节是已经发送并已收到确认的字节，窗口内的字节可以连续发送，窗口右边的字节暂时不能"
        "发送。发送窗口的后沿表示最近一次收到的确认号，前沿等于后沿加上窗口的值。收到新的确认后，窗口的后沿向前"
        "移动，窗口就向前滑动；接收方通过首部中的窗口字段告知发送方自己当前接收窗口的大小，从而控制发送窗口的"
        "上限。"], ("3.5 TCP 可靠传输的实现", 16)),
    ("超时重传与自适应的超时时间", [
        "3.5.2 超时重传与自适应的超时时间",
        "　　TCP 发送一个报文段后就启动一个超时计时器。如果计时器到期还没有收到确认，就要重传这一报文段。超时"
        "重传的关键是超时时间 RTO 的设置：太短会导致大量不必要的重传，太长则会让网络的空闲时间增大，降低传输"
        "效率。",
        "　　超时时间应当略大于一个往返时间 RTT，即报文段从发出到收到确认所经历的时间。实际的 RTT 随网络负载"
        "变化很大，所以 TCP 要不断测量 RTT，并自适应地调整超时时间。TCP 保留 RTT 的一个加权平均往返时间（平滑 "
        "RTT），每测量到一个新的 RTT 样本，就按公式重新计算：新的平滑 RTT 等于（1 − α）乘以旧的平滑 RTT 加上 α "
        "乘以新的 RTT 样本，其中 α 的典型取值是 0.125。这样，最近的样本占较大的权重，平滑 RTT 能较快地跟上网络"
        "的变化。"], None),
    ("选择确认 SACK", [
        "3.5.3 选择确认 SACK",
        "　　TCP 接收方采用累积确认，只确认按序到达的最后一个字节。如果报文段没有按序到达，接收方无法告诉发送方"
        "哪些报文段已经正确到达，发送方只能重传丢失的那个报文段之后的全部报文段（回退 N 帧），这样做会降低传输"
        "效率。",
        "　　选择确认（Selective ACK，SACK）就是一种改进措施。接收方在 TCP 报文段首部的选项部分附加上已经收到的"
        "报文段的边界信息，告诉发送方哪些字节块已经收到。发送方据此只重传真正丢失的报文段，而不必重传后面已经"
        "正确到达的部分。"], None),
    ("3.6 流量控制与拥塞控制", [
        "3.6.1 流量控制",
        "　　流量控制的目的是不让发送方发送的数据过快，以致接收方来不及接收。TCP 利用滑动窗口实现流量控制："
        "接收方在返回的报文段首部的「窗口」字段中写入自己的接收窗口 rwnd 的大小，告诉发送方自己的接收缓存还有"
        "多少剩余空间；发送方的发送窗口不能超过接收窗口的值。",
        "　　接收方在自己的接收缓存变满时，会把窗口字段置为 0，发送方收到之后就停止发送数据。如果之后接收方的"
        "应用进程读取了数据，接收缓存又有了空间，接收方会发送一个新的窗口值通知发送方。但这个通知报文段有可能"
        "丢失，而发送方因为窗口为 0 一直不发送数据，双方就会互相等待而死锁。为了解决这个问题，TCP 为每个连接设有"
        "一个持续计时器：只要发送方收到零窗口通知，就启动持续计时器；计时器到期就发送一个零窗口探测报文段，提醒"
        "接收方重新发送窗口值。"], ("3.6 流量控制与拥塞控制", 19)),
    ("拥塞控制：慢开始与拥塞避免", [
        "3.6.2 拥塞控制：慢开始与拥塞避免",
        "　　拥塞是指对网络中某一资源的需求超过了该资源所能提供的可用部分，网络性能开始下降。流量控制只考虑"
        "一个发送方和一个接收方，拥塞控制则要考虑整个网络，它是一个全局性的过程。",
        "　　TCP 的拥塞控制采用慢开始和拥塞避免两种算法。发送方维持一个拥塞窗口 cwnd，它取决于网络的拥塞程度，"
        "并动态地变化。发送方让自己的发送窗口等于拥塞窗口；如果还考虑到接收方的接收能力，则发送窗口取拥塞窗口和"
        "接收窗口中较小的一个。",
        "　　慢开始算法的思路是：由小到大逐渐增大拥塞窗口。连接建立时把拥塞窗口设置为一个最大报文段长度（MSS），"
        "每收到一个对新报文段的确认，就把拥塞窗口加一个 MSS；每经过一个传输轮次，拥塞窗口就加倍。为了防止拥塞"
        "窗口增长过大，设置一个慢开始门限 ssthresh：当拥塞窗口小于门限时使用慢开始算法，大于或等于门限时改用"
        "拥塞避免算法。拥塞避免算法的思路是让拥塞窗口缓慢地增大，每经过一个传输轮次只把拥塞窗口加 1。"], None),
    ("快重传与快恢复", [
        "3.6.3 快重传与快恢复",
        "　　如果发送方设置的超时计时器到期还没有收到确认，TCP 就认为网络出现了拥塞。这时要把慢开始门限 "
        "ssthresh 设置为出现拥塞时拥塞窗口的一半（但不能小于 2），然后把拥塞窗口重新设置为 1，重新执行慢开始"
        "算法。这一过程常常称为「乘法减小」，而拥塞避免阶段线性增大拥塞窗口则称为「加法增大」。",
        "　　快重传可以让发送方尽早知道发生了报文段丢失。接收方收到一个失序的报文段后就立即发送重复确认，发送方"
        "只要连续收到三个重复确认，就立即重传对方尚未收到的报文段，而不必继续等待重传计时器到期。",
        "　　与快重传配合使用的是快恢复算法：发送方收到三个重复确认时，认为网络只是出现了轻微拥塞，于是把慢开始"
        "门限和拥塞窗口都设置为当前拥塞窗口的一半，并开始执行拥塞避免算法。"], None),
    ("发送窗口的上限", [
        "3.6.4 发送窗口的上限",
        "　　把流量控制和拥塞控制放在一起考虑，发送窗口的上限应当取接收窗口 rwnd 和拥塞窗口 cwnd 中较小的一个，"
        "即发送窗口的上限等于 min (rwnd, cwnd)。",
        "　　接收窗口由接收方根据其接收缓存的大小决定，体现的是接收方的接收能力；拥塞窗口由发送方根据网络的"
        "拥塞程度估计出来，体现的是网络的承载能力。两者都是动态变化的，任何一个变小都会限制发送窗口。"], None),
    ("本章小结", [
        "　　传输层为应用进程之间提供端到端的逻辑通信，它的两大职责是可靠传输，以及流量控制和拥塞控制。IP 地址"
        "加端口号构成套接字地址，发送方复用、接收方分用。",
        "　　UDP 是无连接的、尽最大努力交付的、面向报文的传输层协议，没有拥塞控制，首部只有 8 个字节，校验和的"
        "计算要用到 12 个字节的伪首部。",
        "　　TCP 是面向连接的、可靠的、面向字节流的传输层协议，提供全双工通信，只能点对点。TCP 用序号、确认、"
        "重传和滑动窗口实现可靠传输；用三次握手建立连接、四次挥手释放连接，TIME_WAIT 状态要等待 2MSL。",
        "　　TCP 的流量控制由接收窗口实现；拥塞控制有慢开始、拥塞避免、快重传和快恢复四个算法。拥塞窗口和接收"
        "窗口中较小的一个决定了发送窗口的上限。"], ("本章小结", 23)),
    ("习题", [
        "　　1. 简述 UDP 的主要特点，并说明 UDP 适用于哪些应用场景。",
        "　　2. 画出 TCP 三次握手的时序图，说明为什么不能采用两次握手。",
        "　　3. 说明 TIME_WAIT 状态的作用，以及为什么要等待 2MSL。",
        "　　4. 流量控制和拥塞控制有什么区别？",
        "　　5. 设 TCP 的慢开始门限 ssthresh 初始值为 12，拥塞窗口从 1 开始。画出前 8 个传输轮次中拥塞窗口的变化"
        "情况；如果在第 9 轮发生了超时，接下来的拥塞窗口如何变化？",
        "　　6. 接收方收到一个失序的报文段后，发送方在什么情况下会立即重传？这与超时重传后拥塞窗口的处理有什么"
        "不同？"], ("习题", 24)),
]

LECTURE = """[00:00] 同学们好，今天我们讲第三章传输层。这一章是全书的重点，也是考试的重头，大家要认真听。
[00:14] 先建立一个视角：网络层的 IP 把分组送到主机，传输层负责把数据交给主机上正确的进程，这叫做进程到进程的逻辑通信。
[00:40] 找到进程靠的是端口号，IP 地址加端口号就是套接字。发送方多个进程共用一个协议往外发叫复用，接收方按端口号分发叫分用，这对概念常出选择题。
[01:12] 传输层有两个协议，UDP 和 TCP。UDP 无连接、尽最大努力交付、面向报文，没有拥塞控制，首部只有八个字节，开销很小。
[01:40] UDP 的校验和要用到一个十二字节的伪首部。注意，伪首部只用于计算校验和，并不真正向下传递，这个细节要记住，填空题考过。
[02:10] TCP 是本章的重点。它是面向连接的、可靠的、面向字节流的协议，提供全双工通信，而且只能是点对点。
[02:34] 可靠传输最简单的做法是停止等待：发一个分组就停下来等确认，超时没收到就重传。这样做可靠，但是效率太低。
[02:58] 所以 TCP 用滑动窗口，窗口内的数据可以连续发送，收到确认窗口就往前滑，注意看图。
[03:20] 接下来是连接管理。TCP 建立连接要三次握手。第一步，客户端发 SYN，序号是 x；第二步，服务端回 SYN 加 ACK，确认号是 x 加一；第三步，客户端再回 ACK。这三步一定要会画。
[03:52] 那为什么不能两次握手？这个必考，画个星号。如果只握手两次，一个早已失效的连接请求报文突然传到服务端，服务端发出确认就建立了连接，但客户端根本没有请求，不会发数据，服务端就一直白等，浪费资源。这道题经常出大题，大家要会结合图说明。
[04:40] 释放连接是四次挥手。主动关闭方发 FIN，对方回 ACK，这时是半关闭，对方还能继续发数据；等对方数据发完再发 FIN，主动关闭方回 ACK，然后进入 TIME_WAIT，等待两倍的 MSL。
[05:16] TIME_WAIT 的作用有两个：一是保证最后一个 ACK 能到达对方，丢了可以重传；二是让本次连接的报文都在网络里消失，不干扰新连接。简答题重点。
[05:50] 可靠传输怎么实现？给每个字节编号，收到确认窗口滑动，超时就重传。超时时间要根据往返时间自适应地调整。
[06:20] 流量控制看的是接收方：接收方用窗口字段告诉发送方自己还能接收多少，窗口为零时发送方要定时发探测报文。
[06:50] 最后是拥塞控制，这一块最难，也最容易出计算题。慢开始阶段拥塞窗口每轮翻倍，到门限以后改成每轮加一，叫做拥塞避免。
[07:24] 出现超时，拥塞窗口回到一，重新慢开始；如果收到三个重复确认，就快重传，拥塞窗口减半，这叫快恢复。大家一定要会画这条曲线。
[08:02] 本章的重点就是三次握手、四次挥手和拥塞控制，其它的以选择题和填空题为主。下课。
"""

FOCUS_PDF = """《计算机网络原理》期末复习重点（第3章 传输层）
一、选择题：UDP 与 TCP 的特点对比（连接方式、可靠性、面向报文与面向字节流、拥塞控制、通信方式、首部长度）。
二、填空题：UDP 首部的长度；伪首部的长度与作用；TCP 首部的最小长度。
三、简答题（必考）：TCP 三次握手的过程，并结合时序图说明为什么不能采用两次握手。
四、简答题：TCP 四次挥手的过程；TIME_WAIT 状态等待 2MSL 的原因。
五、计算题：拥塞窗口的变化——慢开始、拥塞避免、超时与快恢复。
六、名词解释：套接字、复用与分用、累积确认。
"""

EXAM_TXT = """2024—2025 学年《计算机网络原理》期末试题（节选）
一、选择题：下列关于 UDP 的说法中，正确的是（　）。
二、选择题：主机甲向主机乙发送一个 TCP 报文段，SYN=1，seq=1000；乙正确收到后回复的报文段中，确认号应为（　）。
三、简答题：画出 TCP 连接建立的时序图，并说明为什么不能使用两次握手。（10 分）
四、简答题：简述 TCP 连接释放的过程，并说明 TIME_WAIT 等待 2MSL 的目的。（8 分）
五、计算题：某 TCP 连接的 ssthresh 为 16，cwnd 从 1 开始按慢开始算法增大，画出 cwnd 随传输轮次变化的示意图，并说明第 5 轮之后转为拥塞避免的原因。（10 分）
"""


_LINE_WIDTH = 34   # A4 正文一行的中文字数：页面宽 595pt，左右各留 72pt，12pt 的字一行放得下 37 个
_NO_LINE_START = "。，；：、）」』！？"   # 这些标点不能出现在行首，挤到上一行末尾（避头尾）


def _wrap(text: str, width: int = _LINE_WIDTH) -> list[str]:
    """按固定字数折行并做避头尾。MuPDF 的文本框不会在中文的字与字之间断行，长句必须自己折。"""
    lines: list[str] = []
    i = 0
    while i < len(text):
        end = min(i + width, len(text))
        if end < len(text) and text[end] in _NO_LINE_START:   # 下一行以标点开头 → 标点挂到本行末尾
            end += 1
        lines.append(text[i:end])
        i = end
        while i < len(text) and text[i] == " ":   # 折在空格上：空格不留到下一行行首
            i += 1
    return lines or [""]


def _write_line(page, x: float, y: float, line: str, size: float) -> None:
    """写一行字：中文用内置 CJK 字体，英文与数字用比例字体。

    内置的 CJK 字体是等宽的，英文数字排进去会被拉得很开（UDP 变成 U D P）。按字符类型分段、
    各用各的字体，再按实际字宽推进笔位置。
    """
    cjk, latin = fitz.Font("china-s"), fitz.Font("helv")
    writer = fitz.TextWriter(page.rect)
    cx = x
    for run in re.findall(r"[\x00-\x7f]+|[^\x00-\x7f]+", line):
        font = latin if run.isascii() else cjk
        writer.append((cx, y), run, font=font, fontsize=size)
        cx += font.text_length(run, fontsize=size)
    writer.write_text(page)


def save_pdf(doc, path: Path) -> None:
    """保存 PDF，只嵌入实际用到的字形。

    TextWriter 会把整份 CJK 字体（约 3.5 MB）原样嵌进去；示例材料要进仓库，必须先做字体子集化
    （需要 fonttools）。子集化没做成时不阻断，只提示文件会偏大。
    """
    try:
        failures = doc.subset_fonts() or []
    except Exception as e:  # noqa: BLE001
        failures = [f"{type(e).__name__}: {e}"]
    if failures:
        print(f"提示：{path.name} 的字体子集化没做成（{failures[0][:120]}），文件会偏大几 MB", file=sys.stderr)
    doc.save(str(path), garbage=4, deflate=True)
    doc.close()


def build_textbook(path: Path) -> int:
    """每页：标题 + 若干段落；第三项非空时登记书签。正文万一超过一页会自动续页（书签只记起始页）。"""
    doc = fitz.open()
    toc = []
    for heading, paragraphs, bookmark in TEXTBOOK:
        first_page = len(doc) + 1
        page, y = None, 0.0
        sub = re.compile(r"^\d\.\d+(\.\d+)? ")   # 小节标题（如 3.1.2）用稍大的字号
        for line in [heading] + [ln for para in paragraphs for ln in _wrap(para)]:
            if page is None or y > 790:
                page, y = doc.new_page(width=595, height=842), 96.0
                _write_line(page, 72, 64, f"第3章 传输层 · {len(doc)}", 9)
            if line == heading:
                size, step = 17, 30
            elif sub.match(line) and len(line) < 30:
                size, step = 13.5, 26
            else:
                size, step = 12, 21
            _write_line(page, 72, y, line, size)
            y += step
        if bookmark:
            toc.append([2, bookmark[0], first_page])
    doc.set_toc([[1, CHAPTER, 3]] + toc)
    save_pdf(doc, path)
    check = fitz.open(str(path))
    pages, bookmarks = len(check), check.get_toc()
    flat = [_squash(p.get_text("text")) for p in check]   # 每页的文字层，去掉全部空白
    widest = max(
        line["bbox"][2] - 72
        for pno in range(len(check)) for block in check[pno].get_text("dict")["blocks"] if block.get("type") == 0
        for line in block["lines"]
    )
    check.close()
    # 文字层必须能原样取回每一段：模型读到的是它，界面的「教材原文」抽屉显示的也是它
    for heading, paragraphs, _ in TEXTBOOK:
        for segment in [heading, *paragraphs]:
            assert any(_squash(segment) in page for page in flat), f"教材文字层缺段落：{heading}｜{segment[:24]}"
    assert widest <= 455, f"教材有行超出右边距：最宽的一行到 {widest:.0f}pt（可用宽度 451pt）"
    return pages, bookmarks


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _write_pdf(path: Path, text: str, size: int = 12, width: int = 30) -> None:
    """把一篇纯文本排成 PDF（逐行写入并折行，保证不出页）。"""
    doc = fitz.open()
    page, y = None, 0.0
    for para in text.strip().splitlines():
        for line in _wrap(para, width):
            if page is None or y > 790:
                page, y = doc.new_page(width=595, height=842), 96.0
            _write_line(page, 72, y, line, size)
            y += size * 1.9
    save_pdf(doc, path)
    check = fitz.open(str(path))
    extracted = _squash("".join(p.get_text("text") for p in check))
    check.close()
    assert all(_squash(para) in extracted for para in text.strip().splitlines()), f"{path.name} 的文字层与原文不一致"


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "samples" / "courseware"
    out.mkdir(parents=True, exist_ok=True)
    for stale in ("transport_ch3.pptx", "transport_ch3_textbook.pdf", "transport_ch3_lecture.txt"):
        (out / stale).unlink(missing_ok=True)   # 早期版本的文件名，按新约定改名后清掉
    slides = build_deck(out / DECK_FILE)
    pages, bookmarks = build_textbook(out / BOOK_FILE)
    (out / LECTURE_FILE).write_text(LECTURE, encoding="utf-8")
    _write_pdf(out / FOCUS_FILE, FOCUS_PDF)
    (out / EXAM_FILE).write_text(EXAM_TXT, encoding="utf-8")
    (out / GOLDEN_FILE).write_text(GOLDEN_YAML, encoding="utf-8")

    # 自检：课件文本轨能切出 6 节；教材书签与页数对得上；标准答案自己能被评测器读出来
    from app.pipeline.pptx_track import extract_slides, split_by_title_numbers
    from app.quality.golden import load_golden_file
    from scripts.e2e_real import resolve_course_dir

    cards = extract_slides(str(out / DECK_FILE))
    plans = split_by_title_numbers(cards)
    assert len(cards) == slides == 30, len(cards)
    assert [p.title for p in plans] == ["3.1 传输层概述", "3.2 用户数据报协议 UDP", "3.3 传输控制协议 TCP",
                                        "3.4 TCP 连接的建立：三次握手", "3.5 以字节为单位的滑动窗口",
                                        "3.6 流量控制：接收窗口"], [p.title for p in plans]
    assert plans[0].pages[0] == 1   # 章标题页并入第一节
    assert pages == 24 and [b[2] for b in bookmarks] == [3, 3, 5, 8, 12, 16, 19, 23, 24], (pages, bookmarks)
    sections, citations = load_golden_file(out / GOLDEN_FILE)
    assert len(sections) == 6 and len(citations) == 17
    # 标准答案的对齐区间必须落在教材书签给出的位置上（书签页码就是这一节开始的地方）
    starts = {title.strip(): page for _, title, page in bookmarks}
    for sec in sections:
        assert starts.get(sec.section_title.strip()) == sec.textbook_start, (sec, starts.get(sec.section_title))
    # 材料目录本身就能被 e2e 的 --course-dir 认出来
    found = resolve_course_dir(out, name="x", chapter="第3章 传输层")
    assert (found.courseware.name, found.textbook.name, found.audio.name, found.golden.name) == (
        DECK_FILE, BOOK_FILE, LECTURE_FILE, GOLDEN_FILE), (
        found.courseware, found.textbook, found.audio, found.golden)
    assert sorted(f.name for f in found.focus) == sorted([FOCUS_FILE, EXAM_FILE])
    assert (out / LECTURE_FILE).read_text(encoding="utf-8").startswith("[00:00] 同学们好")

    print(f"样板课材料已生成：{out}")
    print(f"  {DECK_FILE}：{slides} 页，{len(plans)} 节")
    print(f"  {BOOK_FILE}：{pages} 页，{len(bookmarks)} 个书签")
    print(f"  {LECTURE_FILE}：{len(LECTURE.strip().splitlines())} 段带时间戳的讲稿")
    print(f"  {FOCUS_FILE}、{EXAM_FILE}：考点加权材料")
    print(f"  {GOLDEN_FILE}：标准答案，{len(sections)} 节对齐 + {len(citations)} 条溯源")
    return 0


if __name__ == "__main__":
    sys.exit(main())
