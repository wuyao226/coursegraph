"""自制课件里的示意图（样板课与现场演示课件共用）。只用 Pillow，不依赖任何 Office。

这些图是「用代码画的教学示意图」：时序图、首部格式、状态机、窗口示意、拥塞窗口曲线。
内容全是通识知识，没有版权问题；画出来给 VLM 逐页理解，也当「原图嵌入」红线的素材。
"""
import math
import os

from PIL import Image, ImageDraw, ImageFont

TEAL, RED, AMBER, GRAY, INK = "#0d9488", "#dc2626", "#d97706", "#64748b", "#1e293b"
GRID = (238, 242, 247)

_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]


def _font_path() -> str | None:
    return next((p for p in _FONT_CANDIDATES if os.path.exists(p)), None)


class Canvas:
    """一张带细网格底的画布。网格让 PNG 体积稳定超过装饰图的 4KB 过滤门槛，也更像真实课件截图。"""

    def __init__(self, w: int = 1280, h: int = 720):
        self.w, self.h = w, h
        self.img = Image.new("RGB", (w, h), "white")
        self.d = ImageDraw.Draw(self.img)
        for x in range(0, w, 40):
            self.d.line((x, 0, x, h), fill=GRID)
        for y in range(0, h, 40):
            self.d.line((0, y, w, y), fill=GRID)
        self._fonts: dict = {}

    def font(self, size: int):
        if size not in self._fonts:
            path = _font_path()
            self._fonts[size] = ImageFont.truetype(path, size) if path else ImageFont.load_default()
        return self._fonts[size]

    def text(self, xy, s: str, size: int = 22, fill: str = INK, anchor: str = "la"):
        self.d.text(xy, s, font=self.font(size), fill=fill, anchor=anchor)

    def box(self, rect, label: str = "", fill: str = "white", outline: str = TEAL, size: int = 22, radius: int = 14):
        self.d.rounded_rectangle(rect, radius=radius, fill=fill, outline=outline, width=3)
        if label:
            x1, y1, x2, y2 = rect
            self.text(((x1 + x2) / 2, (y1 + y2) / 2), label, size=size, anchor="mm")

    def arrow(self, p1, p2, color: str = TEAL, width: int = 4, head: int = 16, dashed: bool = False):
        """从 p1 指向 p2 的箭头。线只画到箭头根部，避免线头从三角里露出来。"""
        x1, y1 = p1
        x2, y2 = p2
        length = math.hypot(x2 - x1, y2 - y1) or 1.0
        ux, uy = (x2 - x1) / length, (y2 - y1) / length
        bx, by = x2 - ux * head, y2 - uy * head
        if dashed:
            step, gap, pos = 14, 8, 0.0
            while pos < length - head:
                end = min(pos + step, length - head)
                self.d.line((x1 + ux * pos, y1 + uy * pos, x1 + ux * end, y1 + uy * end), fill=color, width=width)
                pos += step + gap
        else:
            self.d.line((x1, y1, bx, by), fill=color, width=width)
        self.d.polygon(
            [(x2, y2), (bx - uy * head * 0.45, by + ux * head * 0.45), (bx + uy * head * 0.45, by - ux * head * 0.45)],
            fill=color,
        )

    def polyline(self, points, color: str = TEAL, width: int = 5):
        self.d.line(points, fill=color, width=width, joint="curve")

    def png(self) -> bytes:
        import io

        buf = io.BytesIO()
        self.img.save(buf, format="PNG")
        return buf.getvalue()


# ---------- 时序图 ----------

def sequence_diagram(messages, left: str = "客户端", right: str = "服务端", foot: str = "") -> bytes:
    """两条生命线之间的报文交互。messages: [(方向 'r'|'l', 标注, 颜色)]，自上而下。"""
    c = Canvas(1280, 720)
    lx, rx, step, bottom = 250, 1030, 92, 640
    top = 150 + max(0, (bottom - 150 - (len(messages) - 1) * step) // 2)   # 报文在两条生命线之间垂直居中
    c.box((lx - 150, 28, lx + 150, 80), left, fill="#e0f2fe", outline="#0284c7")
    c.box((rx - 150, 28, rx + 150, 80), right, fill="#dcfce7", outline="#16a34a")
    for x in (lx, rx):
        c.d.line((x, 80, x, bottom), fill=GRAY, width=2)
    for i, (direction, label, color) in enumerate(messages):
        y = top + i * step
        if direction == "r":
            c.arrow((lx, y), (rx, y), color=color)
        else:
            c.arrow((rx, y), (lx, y), color=color)
        c.text(((lx + rx) / 2, y - 14), label, size=22, fill=color, anchor="mb")
    if foot:
        c.text(((lx + rx) / 2, bottom + 26), foot, size=22, fill=GRAY, anchor="ma")
    return c.png()


# ---------- 首部格式 ----------

def header_diagram(rows, title: str, width_bits: int, foot: str = "") -> bytes:
    """按比特宽度比例画的字段排布。rows: [[(字段名, 比特宽), …], …]，每行合计 width_bits 比特。

    行高随行数自适应：两行的 UDP 首部画得高一些，五行多的 TCP 首部画得紧凑一些，都尽量占满画布。
    """
    c = Canvas(1280, 720)
    x0, y0, total_w = 60, 120, 1160
    row_h = max(80, min(170, 540 // len(rows)))
    c.text((x0, 40), title, size=28)
    for r, fields in enumerate(rows):
        x, y = x0, y0 + r * row_h
        for name, bits in fields:
            w = total_w * bits // width_bits
            c.d.rectangle((x, y, x + w, y + row_h - 10), outline=TEAL, width=3, fill="white")
            c.text((x + w / 2, y + (row_h - 10) / 2 - (18 if row_h >= 130 else 12)), name,
                   size=26 if row_h >= 130 else 22, anchor="mm")
            c.text((x + w / 2, y + (row_h - 10) / 2 + (30 if row_h >= 130 else 22)), f"{bits} 位",
                   size=18 if row_h >= 130 else 16, fill=GRAY, anchor="mm")
            x += w
    if foot:
        c.text((x0, y0 + len(rows) * row_h + 28), foot, size=20, fill=GRAY)
    return c.png()


# ---------- TCP 有限状态机 ----------

def state_machine() -> bytes:
    """TCP 连接管理的主路径（简化）：每条边显式写出起点、终点与标签位置，标签都落在空白处。"""
    c = Canvas(1280, 720)
    c.text((60, 36), "TCP 连接管理的主路径状态迁移", size=28)
    bw, bh = 180, 58
    pos = {  # 状态: 中心点
        "CLOSED": (160, 436), "LISTEN": (160, 156), "SYN-SENT": (500, 436), "SYN-RCVD": (500, 156),
        "ESTABLISHED": (800, 296), "FIN-WAIT-1": (800, 556), "FIN-WAIT-2": (1060, 556),
        "TIME-WAIT": (1060, 156), "CLOSE-WAIT": (540, 666), "LAST-ACK": (230, 666),
    }
    for name, (cx, cy) in pos.items():
        active = name == "ESTABLISHED"
        c.box((cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2), name, size=21,
              fill="#dcfce7" if active else "#ecfeff", outline="#16a34a" if active else TEAL)
    c.text((1060, 98), "等待 2MSL 后关闭", size=18, fill=GRAY, anchor="mb")

    def pt(state: str, side: str):
        x, y = pos[state]
        return {"top": (x, y - bh / 2), "bottom": (x, y + bh / 2), "left": (x - bw / 2, y), "right": (x + bw / 2, y)}[side]

    # (起点状态, 起点边, 终点状态, 终点边, 标签, 标签位置, 标签锚点, 颜色)
    edges = [
        ("CLOSED", "top", "LISTEN", "bottom", "被动打开", (144, 296), "rm", TEAL),
        ("LISTEN", "right", "SYN-RCVD", "left", "收到 SYN，发送 SYN+ACK", (330, 120), "mb", TEAL),
        ("CLOSED", "right", "SYN-SENT", "left", "主动打开：发送 SYN", (330, 400), "mb", TEAL),
        ("SYN-SENT", "top", "SYN-RCVD", "bottom", "收到 SYN+ACK，发送 ACK", (484, 296), "rm", TEAL),
        ("SYN-RCVD", "right", "ESTABLISHED", "left", "收到 ACK", (640, 206), "mb", TEAL),
        ("SYN-SENT", "right", "ESTABLISHED", "left", "发送 ACK", (668, 414), "ma", TEAL),
        ("ESTABLISHED", "bottom", "FIN-WAIT-1", "top", "主动关闭：发送 FIN", (816, 426), "lm", TEAL),
        ("FIN-WAIT-1", "right", "FIN-WAIT-2", "left", "收到 ACK", (930, 520), "mb", TEAL),
        ("FIN-WAIT-2", "top", "TIME-WAIT", "bottom", "收到 FIN，发送 ACK", (1044, 356), "rm", TEAL),
        ("ESTABLISHED", "bottom", "CLOSE-WAIT", "top", "被动关闭：收到 FIN", (636, 506), "rm", AMBER),
        ("CLOSE-WAIT", "left", "LAST-ACK", "right", "发送 FIN", (385, 630), "mb", AMBER),
        ("LAST-ACK", "top", "CLOSED", "bottom", "收到 ACK", (138, 551), "rm", AMBER),
    ]
    for a, a_side, b, b_side, label, at, anchor, color in edges:
        c.arrow(pt(a, a_side), pt(b, b_side), color=color)
        c.text(at, label, size=18, fill=color, anchor=anchor)
    return c.png()


# ---------- 窗口示意 ----------

def sliding_window(acked: int, sent: int, usable: int, total: int = 16, title: str = "发送窗口示意") -> bytes:
    """一格一个报文段：已确认 / 已发送未确认 / 可发送 / 暂不可发送。"""
    c = Canvas(1280, 720)
    c.text((60, 36), title, size=28)
    cell, x0, y0 = 66, 60, 130
    fill = {"acked": "#bbf7d0", "sent": "#fde68a", "ready": "#e0f2fe", "wait": "#f1f5f9"}
    for i in range(total):
        x = x0 + i * cell
        kind = "acked" if i < acked else "sent" if i < sent else "ready" if i < sent + usable else "wait"
        c.d.rectangle((x, y0, x + cell - 4, y0 + cell - 4), fill=fill[kind], outline=TEAL, width=2)
        c.text((x + cell / 2 - 2, y0 + cell / 2 - 2), str(i + 1), size=20, anchor="mm")

    def brace(a: int, b: int, y: int, label: str, color: str):
        xa, xb = x0 + a * cell, x0 + b * cell - 4
        c.d.line((xa, y, xa, y + 12, xb, y + 12, xb, y), fill=color, width=3)
        c.text(((xa + xb) / 2, y + 22), label, size=20, fill=color, anchor="ma")

    brace(0, acked, y0 + cell + 16, "已发送、已确认", "#16a34a")
    brace(acked, sent, y0 + cell + 86, "已发送、尚未确认", "#d97706")
    brace(sent, sent + usable, y0 + cell + 156, "可用窗口：可以继续发送", "#0284c7")
    c.text((x0, y0 + cell + 250), f"发送窗口 = {sent + usable - acked} 个报文段；收到新的确认后就向前滑动",
           size=22, fill=GRAY)
    return c.png()


# ---------- 停止等待协议的四种情况 ----------

def stop_and_wait() -> bytes:
    """无差错 / 超时重传 / 确认丢失 / 确认迟到（四个小图，两行两列）。"""
    c = Canvas(1280, 720)
    c.text((60, 30), "停止等待协议的四种情况", size=28)
    panels = [
        ("无差错情况", [("r", "M0", TEAL), ("l", "确认", GRAY)]),
        ("超时重传", [("r", "M0", RED), ("r", "M0（重传）", TEAL), ("l", "确认", GRAY)]),
        ("确认丢失", [("r", "M0", TEAL), ("l", "确认（丢失）", RED), ("r", "M0（重传）", TEAL), ("l", "确认", GRAY)]),
        ("确认迟到", [("r", "M0", TEAL), ("l", "确认（迟到）", AMBER), ("r", "M1", TEAL), ("l", "确认", GRAY)]),
    ]
    for idx, (title, msgs) in enumerate(panels):
        ox, oy = 40 + (idx % 2) * 630, 100 + (idx // 2) * 305
        c.d.rectangle((ox, oy, ox + 580, oy + 280), outline="#cbd5e1", width=2)
        c.text((ox + 20, oy + 12), f"{idx + 1}. {title}", size=22)
        ax, bx = ox + 120, ox + 460
        c.box((ax - 80, oy + 54, ax + 80, oy + 94), "发送方", size=18)
        c.box((bx - 80, oy + 54, bx + 80, oy + 94), "接收方", size=18)
        for j, (direction, label, color) in enumerate(msgs):
            y = oy + 138 + j * 36
            if direction == "r":
                c.arrow((ax, y), (bx, y), color=color, width=3, head=12)
            else:
                c.arrow((bx, y), (ax, y), color=color, width=3, head=12)
            c.text(((ax + bx) / 2, y - 8), label, size=16, fill=color, anchor="mb")
    return c.png()


# ---------- 拥塞窗口曲线 ----------

def cwnd_curve(fast_recovery: bool = False) -> bytes:
    """横轴传输轮次、纵轴拥塞窗口：慢开始（每轮翻倍）→ 拥塞避免（每轮加 1）→ 丢包后的两种反应。

    说明文字放在曲线之外的空白处：上左是慢开始区上方，上中是线性段上方，右下是丢包之后曲线的下方。
    """
    c = Canvas(1280, 720)
    title = "拥塞窗口的变化：快重传与快恢复" if fast_recovery else "拥塞窗口的变化：超时丢包"
    c.text((60, 30), title, size=28)
    x0, y0, w, h, unit, vy = 130, 640, 1040, 540, 74, 30   # 一轮 74px；cwnd 每 1 格 30px
    c.arrow((x0, y0), (x0 + w, y0), color=INK, width=3, head=14)
    c.arrow((x0, y0), (x0, y0 - h), color=INK, width=3, head=14)
    c.text((x0 + w, y0 + 16), "传输轮次", size=20, anchor="rt")
    c.text((x0 + 12, y0 - h), "cwnd", size=20, anchor="lb")
    growth = [(0, 1), (1, 2), (2, 4), (3, 8), (4, 12), (5, 13), (6, 14), (7, 15), (8, 16)]  # 到门限 12 后改线性
    tail = [(9, 8), (10, 9), (11, 10), (12, 11), (13, 12)] if fast_recovery else \
        [(9, 1), (10, 2), (11, 4), (12, 8), (13, 10)]                                       # 超时：回到 1 再慢开始
    points = growth + tail
    xy = [(x0 + r * unit, y0 - v * vy) for r, v in points]
    c.polyline(xy[:len(growth)], color=TEAL)
    c.polyline(xy[len(growth) - 1:], color=AMBER if fast_recovery else RED)
    for (r, v), (x, y) in zip(points, xy):
        c.d.ellipse((x - 7, y - 7, x + 7, y + 7), fill="white", outline=TEAL, width=3)
        c.text((x, y - 13), str(v), size=16, anchor="mb")
    sy = y0 - 12 * vy
    c.d.line((x0, sy, x0 + w, sy), fill=GRAY, width=2)
    c.text((x0 + w, sy - 14), "慢开始门限 ssthresh = 12", size=18, fill=GRAY, anchor="rb")
    c.text((x0 + 2.2 * unit, y0 - 15.5 * vy), "慢开始：每轮翻倍", size=20, fill=TEAL, anchor="mm")
    c.text((x0 + 6.5 * unit, y0 - 18.4 * vy), "拥塞避免：每轮加 1", size=20, fill=TEAL, anchor="mm")
    # 丢包之后的说明写在横轴下方、正对拐点：曲线右上左下都被占了，只有那里是整块空白
    c.text((x0 + (11.2 if fast_recovery else 10.2) * unit, y0 + 36),
           "快恢复：窗口减半后继续线性增大" if fast_recovery else "超时：cwnd 回到 1，重新慢开始",
           size=20, fill=AMBER if fast_recovery else RED, anchor="mm")
    return c.png()


# ---------- 协议栈位置 ----------

def protocol_stack() -> bytes:
    c = Canvas(1280, 720)
    c.text((60, 36), "传输层在 TCP/IP 体系结构中的位置", size=28)
    layers = [
        ("应用层", "HTTP、DNS、SMTP ……", False),
        ("传输层", "UDP、TCP：进程到进程的逻辑通信", True),
        ("网络层", "IP：主机到主机的通信", False),
        ("网络接口层", "相邻结点之间传送比特", False),
    ]
    for i, (name, desc, highlight) in enumerate(layers):
        y = 120 + i * 140
        c.box((300, y, 980, y + 108), "", fill="#ccfbf1" if highlight else "#ecfeff",
              outline="#0f766e" if highlight else TEAL)
        c.text((330, y + 20), name, size=26)
        c.text((330, y + 66), desc, size=19, fill=GRAY)
    c.arrow((220, 160), (220, 650), color=RED, width=4)
    c.text((234, 405), "发送方：逐层向下封装", size=18, fill=RED, anchor="lm")
    c.arrow((1060, 650), (1060, 160), color=TEAL, width=4)
    c.text((1046, 405), "接收方：逐层向上解封装", size=18, fill=TEAL, anchor="rm")
    return c.png()


# ---------- 操作系统 · 进程同步（现场演示课件用） ----------

def _diamond(c: Canvas, cx: float, cy: float, w: float, h: float, label: str) -> None:
    """流程图里的判断框。"""
    c.d.polygon([(cx, cy - h / 2), (cx + w / 2, cy), (cx, cy + h / 2), (cx - w / 2, cy)],
                outline=TEAL, fill="white", width=3)
    c.text((cx, cy), label, size=19, anchor="mm")


def semaphore_record() -> bytes:
    """记录型信号量的数据结构：一个整型变量 + 一个等待队列。"""
    c = Canvas(1280, 720)
    c.text((60, 36), "记录型信号量", size=28)
    c.d.rectangle((110, 130, 610, 470), outline=TEAL, width=4)
    c.text((360, 164), "semaphore S", size=24, anchor="ma")
    for top, name, desc in (
        (205, "value", "整型：剩余资源的数目，可以为负"),
        (345, "L", "等待该资源的进程队列（链表）"),
    ):
        c.box((150, top, 570, top + 110), "", outline=GRAY)
        c.text((180, top + 27), name, size=24)
        c.text((180, top + 69), desc, size=19, fill=GRAY)
    for i, (cond, desc) in enumerate((
        ("value > 0", "还有 value 个资源可用"),
        ("value = 0", "资源刚好用完，没有进程在等待"),
        ("value < 0", "有 |value| 个进程在队列 L 中等待"),
    )):
        y = 180 + i * 96
        c.text((700, y), cond, size=24, fill=TEAL)
        c.text((700, y + 36), desc, size=20)
    return c.png()


def pv_flowcharts() -> bytes:
    """P 操作与 V 操作的流程（记录型信号量），左右各一条。"""
    c = Canvas(1280, 720)
    c.text((60, 30), "记录型信号量的 P 操作与 V 操作", size=28)
    for cx, title, first, cond, branch in (
        (200, "P 操作（wait）", "S.value = S.value − 1", "S.value < 0 ?",
         ("把进程加入队列 S.L", "阻塞，让出处理机")),
        (790, "V 操作（signal）", "S.value = S.value + 1", "S.value ≤ 0 ?",
         ("从 S.L 中唤醒", "一个等待的进程")),
    ):
        c.text((cx, 104), title, size=24, anchor="mm")
        c.box((cx - 130, 128, cx + 130, 192), first, size=21)
        c.arrow((cx, 192), (cx, 228))
        _diamond(c, cx, 285, 220, 114, cond)
        c.arrow((cx, 342), (cx, 398))
        c.text((cx + 14, 370), "否", size=19, fill=GRAY, anchor="lm")
        c.box((cx - 130, 398, cx + 130, 462), "进程继续执行", size=21)
        c.arrow((cx + 110, 285), (cx + 150, 285))
        c.text((cx + 130, 272), "是", size=19, fill=GRAY, anchor="mb")
        c.box((cx + 150, 243, cx + 370, 327), "", outline=RED)
        c.text((cx + 260, 268), branch[0], size=20, anchor="mm")
        c.text((cx + 260, 302), branch[1], size=20, anchor="mm")
    c.text((640, 560), "P 操作：申请一个资源；没有可用的，就把自己阻塞。", size=21, anchor="ma")
    c.text((640, 602), "V 操作：释放一个资源；有进程在等待，就唤醒一个。", size=21, anchor="ma")
    return c.png()


def producer_consumer() -> bytes:
    """生产者—消费者：生产者 → n 个单元的缓冲区 → 消费者，以及三个信号量。"""
    c = Canvas(1280, 720)
    c.text((60, 36), "生产者—消费者问题（缓冲区有 n 个单元）", size=28)
    c.box((50, 170, 270, 310), "生产者", fill="#dcfce7", outline="#16a34a", size=26)
    c.box((1010, 170, 1230, 310), "消费者", fill="#e0f2fe", outline="#0284c7", size=26)
    x0, cell = 380, 90
    for i in range(6):
        x = x0 + i * cell
        c.d.rectangle((x, 180, x + cell - 8, 300), outline=TEAL, width=3, fill="#fde68a" if i in (0, 1) else "white")
        c.text((x + cell / 2 - 4, 240), str(i + 1), size=22, anchor="mm")
    c.text((x0 + 3 * cell - 4, 152), "缓冲区（临界资源）", size=20, fill=GRAY, anchor="mb")
    c.arrow((275, 240), (370, 240))
    c.text((322, 228), "放入", size=18, fill=TEAL, anchor="mb")
    c.arrow((925, 240), (1005, 240))
    c.text((965, 228), "取走", size=18, fill=TEAL, anchor="mb")
    for i, (name, desc) in enumerate((
        ("mutex = 1", "对缓冲区的访问必须互斥"),
        ("empty = n", "缓冲区中空单元的数目"),
        ("full = 0", "缓冲区中已有的产品数目"),
    )):
        x = 60 + i * 410
        c.box((x, 380, x + 370, 500), "", fill="#ecfeff")
        c.text((x + 24, 410), name, size=24, fill=TEAL)
        c.text((x + 24, 452), desc, size=20, fill=GRAY)
    c.text((60, 570), "生产者：P(empty) → P(mutex) → 放入产品 → V(mutex) → V(full)", size=22)
    c.text((60, 614), "消费者：P(full) → P(mutex) → 取走产品 → V(mutex) → V(empty)", size=22)
    return c.png()
