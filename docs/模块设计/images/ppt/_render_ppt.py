# -*- coding: utf-8 -*-
"""软件架构图。坐标按 1920×1080 书写，输出 2 倍并设为 16:9 幻灯片 DPI。"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent
S = 2
W, H = 1920, 1080

BG = (243, 246, 249)
WHITE = (255, 255, 255)
INK = (22, 36, 51)
MUTED = (86, 100, 116)
LINE = (198, 208, 218)
NAVY = (20, 52, 89)
TEAL = (14, 110, 104)
SLATE = (61, 78, 96)
UMBER = (138, 84, 32)
INDIGO = (52, 66, 120)
BOUND = (96, 118, 144)

REV = (26, 84, 148)
TIZ = (15, 110, 102)
EAR = (146, 90, 24)
RED = (70, 86, 104)

FONT = r"C:\Windows\Fonts\msyh.ttc"
FONTB = r"C:\Windows\Fonts\msyhbd.ttc"
WARNINGS: list[str] = []


def px(n: float) -> int:
    return int(round(n * S))


def font(size: int, bold: bool = False):
    return ImageFont.truetype(FONTB if bold else FONT, px(size))


def mix(color, toward=WHITE, t=0.92):
    return tuple(int(c + (b - c) * t) for c, b in zip(color, toward))


def wrap(text: str, fnt, max_w: float) -> list[str]:
    lines: list[str] = []
    for para in str(text).split("\n"):
        buf = ""
        for ch in para:
            trial = buf + ch
            if not buf or fnt.getlength(trial) <= max_w:
                buf = trial
            else:
                lines.append(buf)
                buf = ch
        lines.append(buf)
    return lines or [""]


def text_h(fnt) -> int:
    b = fnt.getbbox("国Ag")
    return b[3] - b[1]


class Arch:
    def __init__(self):
        self.im = Image.new("RGB", (px(W), px(H)), BG)
        self.d = ImageDraw.Draw(self.im)
        self.d.rectangle((0, 0, px(W), px(6)), fill=NAVY)

    def save(self, name: str):
        path = OUT / name
        self.im.save(path, dpi=(144 * S, 144 * S), optimize=True)
        print(f"wrote {path.name} {self.im.size[0]}x{self.im.size[1]}")

    def header(self, kicker: str, title: str, subtitle: str):
        self.d.text((px(40), px(18)), kicker, font=font(12, True), fill=TEAL)
        self.d.text((px(40), px(38)), title, font=font(26, True), fill=NAVY)
        self.d.text((px(40), px(72)), subtitle, font=font(13), fill=MUTED)

    def footer(self, legend: str):
        self.d.line((px(40), px(1028), px(W - 40), px(1028)), fill=LINE, width=px(1))
        self.d.text((px(40), px(1040)), legend, font=font(12), fill=MUTED)
        f = font(12)
        right = "云南中合数维科技有限责任公司"
        self.d.text((px(W - 40) - f.getlength(right), px(1040)), right, font=f, fill=MUTED)

    def put(self, x, y, text, size, fill, bold=False, max_w=None, max_lines=2):
        f = font(size, bold)
        lines = wrap(text, f, px(max_w)) if max_w else [text]
        if len(lines) > max_lines:
            WARNINGS.append(f"lines {text[:18]} -> {len(lines)}")
            lines = lines[:max_lines]
        lh = text_h(f) + px(3)
        for i, line in enumerate(lines):
            self.d.text((px(x), px(y) + i * lh), line, font=f, fill=fill)
            if max_w and f.getlength(line) > px(max_w) + 2:
                WARNINGS.append(f"wide {line}")
        return len(lines) * (lh / S)

    def zone(self, box, title, right, color, dashed=False):
        x0, y0, x1, y1 = box
        fill = mix(color, t=0.94)
        if dashed:
            self.d.rectangle((px(x0), px(y0), px(x1), px(y1)), fill=mix(UMBER, t=0.95))
            self.dash_rect(box, color, width=1.6)
        else:
            self.d.rectangle((px(x0), px(y0), px(x1), px(y1)), fill=fill, outline=mix(color, t=0.45))
        self.d.rectangle((px(x0), px(y0), px(x1), px(y0 + 26)), fill=color)
        self.put(x0 + 12, y0 + 5, title, 13, WHITE, True)
        if right:
            f = font(12)
            self.d.text((px(x1 - 12) - f.getlength(right), px(y0 + 6)), right, font=f, fill=WHITE)
        return (x0 + 10, y0 + 34, x1 - 10, y1 - 8)

    def comp(self, box, kind, name, detail, color):
        x0, y0, x1, y1 = box
        h = y1 - y0
        self.d.rectangle((px(x0), px(y0), px(x1), px(y1)), fill=WHITE, outline=LINE)
        self.d.rectangle((px(x0), px(y0), px(x0 + 4), px(y1)), fill=color)
        inner = x1 - x0 - 20
        if h >= 96:
            self.put(x0 + 12, y0 + 8, kind, 11, color, True, inner, 1)
            self.put(x0 + 12, y0 + 28, name, 15, INK, True, inner, 1)
            if detail:
                self.put(x0 + 12, y0 + 52, detail, 12, MUTED, False, inner, 2)
        elif h >= 72:
            self.put(x0 + 12, y0 + 6, kind, 11, color, True, inner, 1)
            self.put(x0 + 12, y0 + 24, name, 14, INK, True, inner, 1)
            if detail:
                self.put(x0 + 12, y0 + 46, detail, 12, MUTED, False, inner, 1)
        else:
            self.put(x0 + 12, y0 + 5, f"{kind}   {name}", 12, INK, True, inner, 1)
            if detail:
                self.put(x0 + 12, y0 + 26, detail, 11, MUTED, False, inner, 1)

    def dash_rect(self, box, color, width=1.5, dash=8, gap=5):
        x0, y0, x1, y1 = box
        self.dash(x0, y0, x1, y0, color, width, dash, gap)
        self.dash(x1, y0, x1, y1, color, width, dash, gap)
        self.dash(x1, y1, x0, y1, color, width, dash, gap)
        self.dash(x0, y1, x0, y0, color, width, dash, gap)

    def dash(self, x0, y0, x1, y1, color, width=1.5, dash=8, gap=5):
        dist = math.hypot(x1 - x0, y1 - y0) or 1
        ux, uy = (x1 - x0) / dist, (y1 - y0) / dist
        pos, draw = 0.0, True
        while pos < dist:
            step = dash if draw else gap
            nxt = min(pos + step, dist)
            if draw:
                self.d.line(
                    [(px(x0 + ux * pos), px(y0 + uy * pos)), (px(x0 + ux * nxt), px(y0 + uy * nxt))],
                    fill=color,
                    width=max(1, px(width)),
                )
            pos = nxt
            draw = not draw

    def arrow(self, x0, y0, x1, y1, color=SLATE, width=1.6, head=8):
        self.d.line((px(x0), px(y0), px(x1), px(y1)), fill=color, width=max(1, px(width)))
        ang = math.atan2(y1 - y0, x1 - x0)
        p1 = (x1 - head * math.cos(ang - 0.42), y1 - head * math.sin(ang - 0.42))
        p2 = (x1 - head * math.cos(ang + 0.42), y1 - head * math.sin(ang + 0.42))
        self.d.polygon([(px(x1), px(y1)), (px(p1[0]), px(p1[1])), (px(p2[0]), px(p2[1]))], fill=color)

    def chip(self, x, y, text, fg, bg):
        f = font(11, True)
        tw = f.getlength(text)
        h = text_h(f) + px(6)
        self.d.rectangle((px(x), px(y), px(x) + tw + px(12), px(y) + h), fill=bg)
        self.d.text((px(x + 6), px(y + 3)), text, font=f, fill=fg)
        return tw / S + 12


def boxes(x, y, w, h, n, gap=10):
    cw = (w - gap * (n - 1)) / n
    out = []
    for i in range(n):
        x0 = x + i * (cw + gap)
        out.append((x0, y, x0 + cw, y + h))
    return out


def slide_container():
    a = Arch()
    a.header(
        "容器视图  ·  C4 Container",
        "平台总体架构",
        "单进程部署。表现层经本机回环访问应用层；业务状态在进程内，在线模型在信任边界之外。",
    )
    a.comp((40, 100, 320, 156), "操作者", "技经人员", "结论经复核后才能对外使用", NAVY)
    a.arrow(258, 126, 318, 126, NAVY)
    a.put(262, 104, "操作", 11, NAVY, True)

    a.dash_rect((36, 164, 1884, 800), BOUND, width=1.4)
    f = font(12, True)
    label = "进程边界    desktop.py 创建窗口并拉起 server.py，关闭窗口则进程一起退出"
    tw = f.getlength(label)
    a.d.rectangle((px(52), px(154), px(64) + tw, px(176)), fill=BG)
    a.d.text((px(58), px(156)), label, font=f, fill=BOUND)

    a.zone((50, 186, 1870, 318), "表现层    Presentation", "WebView2  ·  静态资源随包", NAVY)
    for box, spec in zip(
        boxes(64, 222, 1792, 84, 4, 12),
        [
            ("宿主", "窗口与生命周期", "desktop.py  ·  菜单、端口、退出时停止本机模型"),
            ("应用壳", "唯一界面外壳", "侧栏、对话、工作台、登录与设置"),
            ("工作区视图", "六个视图模块", "评审、提资、价格库、知识库、土石方、脱敏"),
            ("本机计算引擎", "浏览器内执行", "土石方算量与三维场景，不向外部取数"),
        ],
    ):
        a.comp(box, *spec, NAVY)

    a.zone((50, 332, 1870, 548), "应用层    Application", "127.0.0.1:8766  ·  回环 HTTP", TEAL)
    for box, spec in zip(
        boxes(64, 368, 1792, 78, 4, 12),
        [
            ("横切", "认证与会话", "auth.py  ·  STATE 按评审、提资、土石方隔离"),
            ("横切", "技能装载", "pipeline_skills  ·  规则版本化，可校验可回退"),
            ("端口", "模型适配", "llm_client  ·  文字与视觉分路，密钥只在内存"),
            ("横切", "运行锁", "评审单活动任务；提资与脱敏不被该锁挡住"),
        ],
    ):
        a.comp(box, *spec, TEAL)
    for box, spec in zip(
        boxes(64, 456, 1792, 80, 6, 10),
        [
            ("服务", "物资评审", "清洗、数量、价格、报告"),
            ("服务", "图纸提资", "图编排、校验与导出"),
            ("服务", "土石方", "清洗、建模与参数归档"),
            ("服务", "价格库", "导入、比价、期次与回退"),
            ("服务", "知识库", "条款、领域知识与审核"),
            ("服务", "本地脱敏", "PDF 任务，独立于会话"),
        ],
    ):
        a.comp(box, *spec, TEAL)

    a.zone((50, 562, 1870, 784), "基础设施    Infrastructure", "进程内调用  ·  不直接对用户暴露", SLATE)
    for box, spec in zip(
        boxes(64, 598, 1792, 78, 4, 12),
        [
            ("网关", "文本脱敏", "发往在线模型前替换敏感文本"),
            ("网关", "视觉网关", "提资裁图限制尺寸与张数"),
            ("适配", "本机识别", "Windows OCR；脱敏可选本机小模型"),
            ("适配", "文件沙箱", "runtime 或打包后的本机数据目录"),
        ],
    ):
        a.comp(box, *spec, SLATE)
    for box, spec in zip(
        boxes(64, 686, 1792, 84, 4, 12),
        [
            ("存储", "会话快照", "评审、提资、土石方分目录保存"),
            ("存储", "提资工作区", "每会话一套目录、工作簿与检查点"),
            ("存储", "价格库与知识库", "全局数据，不随某次会话创建"),
            ("存储", "脱敏任务库", "任务队列独立于 STATE 会话"),
        ],
    ):
        a.comp(box, *spec, INDIGO)

    a.zone((50, 816, 1870, 1004), "信任边界之外", "进程不持有这些系统的状态", UMBER, dashed=True)
    for box, spec in zip(
        boxes(64, 852, 1792, 136, 3, 12),
        [
            ("外部", "文字模型 API", "OpenAI 兼容。用于数量评审、提资提议和土石方动作解析。不落数值。"),
            ("外部", "视觉模型 API", "独立地址与密钥。只参与提资的表头、扫描件和局部重读。"),
            ("外部", "工程源文件", "估算表、清册、图纸和勘察资料只读。DWG 不直接打开，需先转为 PDF。"),
        ],
    ):
        a.comp(box, *spec, UMBER)
    a.footer("自上而下是依赖方向。虚线区域在进程外。模型调用必须经过脱敏或视觉网关。")
    a.save("01-平台整体架构图.png")


def slide_logical():
    a = Arch()
    a.header(
        "逻辑视图  ·  Component",
        "平台总体功能结构",
        "按子系统划分职责。箭头向下表示依赖；子系统不反向驱动存储，存储也不推动流程。",
    )
    a.zone((36, 108, 1884, 214), "平台内核", "所有子系统经此进入", NAVY)
    for box, spec in zip(
        boxes(50, 144, 1820, 60, 6, 10),
        [
            ("路由", "会话分派", "评审、提资、土石方分开进入"),
            ("安全", "认证授权", "登录后才进入工作区"),
            ("端口", "模型端口", "文字、视觉分路"),
            ("拦截", "脱敏拦截", "在线调用前执行"),
            ("仓库", "技能仓库", "评审规则版本化"),
            ("恢复", "检查点", "上游变更使下游失效"),
        ],
    ):
        a.comp(box, *spec, NAVY)

    packages = [
        (REV, "物资智能评审", "子系统", [
            ("应用", "阶段编排", "清洗 → 数量 → 价格 → 报告"),
            ("领域", "管道技能", "匹配、换算、定档、修改校验"),
            ("代理", "追问循环", "工具提议，写入须批准"),
        ], "依赖  知识库 · 价格库 · 模型端口"),
        (TIZ, "图纸识别与提资", "子系统", [
            ("控制", "图运行时", "StateGraph，N1 至 N9"),
            ("领域", "确定性管道", "抽表、映射、校验、导出"),
            ("端口", "工具注册表", "读图、识别、补丁、导出"),
        ], "依赖  模型端口 · 工作区存储"),
        (EAR, "土石方数智化算量", "子系统", [
            ("服务", "数据准备", "清洗、三角网、地层"),
            ("引擎", "计算引擎", "浏览器内算量与寻优"),
            ("适配", "动作适配", "只提交白名单动作"),
        ], "依赖  工程文件 · 模型端口仅动作"),
        (RED, "本地脱敏", "子系统", [
            ("服务", "任务编排", "多任务，独立于会话"),
            ("引擎", "PDF 处理", "矢量删除或底色烧录"),
            ("适配", "本机识别", "OCR，可选本机小模型"),
        ], "依赖  任务库 · 不调用在线模型"),
    ]
    cols = boxes(36, 248, 1848, 360, 4, 14)
    for (x0, y0, x1, y1), (color, title, kind, parts, dep) in zip(cols, packages):
        a.d.rectangle((px(x0), px(y0), px(x1), px(y1)), fill=WHITE, outline=mix(color, t=0.35))
        a.d.rectangle((px(x0), px(y0), px(x1), px(y0 + 32)), fill=color)
        a.put(x0 + 12, y0 + 7, title, 15, WHITE, True)
        a.put(x1 - 64, y0 + 9, kind, 11, WHITE, True)
        inner = boxes(x0 + 10, y0 + 42, (x1 - x0) - 20, 78, 1, 0)
        # three stacked
        for i, spec in enumerate(parts):
            yy = y0 + 42 + i * 84
            a.comp((x0 + 10, yy, x1 - 10, yy + 76), *spec, color)
        a.d.rectangle((px(x0 + 10), px(y0 + 298), px(x1 - 10), px(y0 + 348)), fill=mix(color, t=0.9))
        a.put(x0 + 18, y0 + 312, dep, 12, color, True, x1 - x0 - 36, 1)
        a.arrow((x0 + x1) / 2, y1, (x0 + x1) / 2, y1 + 22, color, head=7)

    providers = [
        (INDIGO, "存储", "知识库 / 价格库", "评审读取。已审核知识才改变结论"),
        (INDIGO, "存储", "提资工作区", "工作簿是真源，检查点可恢复"),
        (INDIGO, "存储", "工程文件", "源图只读，清洗成果另存"),
        (SLATE, "存储", "脱敏任务库", "与三类会话状态分开"),
    ]
    for box, spec in zip(boxes(36, 630, 1848, 96, 4, 14), providers):
        a.comp(box, spec[1], spec[2], spec[3], spec[0])

    a.zone((36, 744, 1884, 1004), "架构约束", "依赖规则，不随界面文案改变", NAVY)
    rules = [
        ("调用方向", "子系统依赖内核和存储。存储不回调流程，也不主动推进阶段。"),
        ("模型边界", "在线模型只经模型端口。文字在脱敏之后发出，视觉另走限制裁图的网关。"),
        ("知识与价格", "知识库只有已审核条目能改变数量结论。价格比对在本机按税口径完成。"),
        ("状态隔离", "三类会话分开。提资和脱敏的写入不被物资评审的运行锁挡住。"),
    ]
    for box, (name, detail) in zip(boxes(50, 790, 1820, 190, 4, 12), rules):
        a.comp(box, "约束", name, detail, NAVY)
    a.footer("逻辑视图描述职责与依赖，不表示同一次请求会串行调用全部子系统。")
    a.save("02-平台总体功能结构图.png")


def slide_review():
    a = Arch()
    a.header(
        "分层架构  ·  Layered",
        "物资智能评审",
        "领域技能提交数量和价格结论。模型只在数量评审和追问中提议，写入必须经过校验、批准和检查点。",
    )
    layers = [
        (104, 118, NAVY, "表现层", "界面不承载计算", [
            ("视图", "任务步骤", "资料清洗、数量评审、价格评审"),
            ("视图", "对话", "范围过滤、继续、暂停、追问"),
            ("视图", "结果工作台", "四页签。修改落在副本，源表不动"),
        ]),
        (232, 118, TEAL, "应用层", "编排与事务", [
            ("编排", "阶段控制器", "按阶段推进，暂停停在步骤边界"),
            ("代理", "工具循环", "agent.py。单次追问最多 12 轮"),
            ("策略", "批准", "写入类动作先在对话中确认"),
            ("事务", "检查点与失效", "改上游后，下游结果作废"),
        ]),
    ]
    for y, h, color, title, right, specs in layers:
        a.zone((36, y, 1884, y + h), title, right, color)
        n = len(specs)
        for box, spec in zip(boxes(50, y + 34, 1820, h - 44, n, 10), specs):
            a.comp(box, *spec, color)

    a.zone((36, 360, 1884, 548), "领域层", "pipeline_skills  ·  规则可版本化", REV)
    domain = [
        ("技能", "清洗", "选表与列映射、逐行提取。不调用模型"),
        ("技能", "匹配", "候选配对、规则校验、成套多对多"),
        ("技能", "数量定档", "计量换算、逐行核对、组级结论"),
        ("规则", "价格比对", "信息价按税口径和构成系数换算"),
        ("守卫", "修改校验", "edit_check。业务规则都在技能里"),
    ]
    for box, spec in zip(boxes(50, 396, 1820, 136, 5, 10), domain):
        a.comp(box, *spec, REV)

    a.zone((36, 560, 1884, 688), "适配层", "端口，不含业务判断", SLATE)
    ports = [
        ("适配", "目录清洗", "识别估算表和设计清册"),
        ("网关", "文本脱敏", "数量评审外发前执行"),
        ("外部", "文字模型", "只接收脱敏后的文本"),
        ("端口", "知识库", "已审核条目参与定档"),
        ("端口", "价格库", "按编制基准期取信息价"),
        ("适配", "成果导出", "Excel 明细与 Word 总结"),
    ]
    for box, spec in zip(boxes(50, 594, 1820, 82, 6, 8), ports):
        a.comp(box, *spec, SLATE)

    a.zone((36, 700, 1884, 808), "写入路径", "从左到右，任一步失败则不落数", UMBER)
    steps = ["工具参数", "模式校验", "修改校验", "对话批准", "写检查点", "更新副本"]
    step_boxes = boxes(50, 738, 1820, 56, 6, 28)
    for i, (box, name) in enumerate(zip(step_boxes, steps)):
        a.comp(box, f"0{i+1}", name, "", UMBER)
        if i < 5:
            a.arrow(box[2] + 4, (box[1] + box[3]) / 2, step_boxes[i + 1][0] - 4, (box[1] + box[3]) / 2, UMBER, head=7)

    a.zone((36, 820, 1884, 1004), "数据对象", "源与派生物分离", INDIGO)
    stores = [
        ("存储", "源工作簿", "xls / xlsx，只读"),
        ("存储", "清洗副本", "可改字段。改动写入原因"),
        ("存储", "会话检查点", "可恢复到步骤边界"),
        ("存储", "导出成果", "表格留明细，Word 写总结"),
    ]
    for box, spec in zip(boxes(50, 856, 1820, 132, 4, 12), stores):
        a.comp(box, *spec, INDIGO)
    a.footer("清洗和价格比对不调用模型。数量评审在确认后，只把脱敏文本交给文字模型。")
    a.save("03-物资智能评审设计架构图.png")


def slide_tizi():
    a = Arch()
    a.header(
        "运行时架构  ·  Runtime",
        "图纸识别与提资",
        "控制流由状态图驱动。模型只能经网关提议，不能直接写工作簿；没有人工放行就不能导出。",
    )
    a.zone((36, 104, 1884, 162), "进程外依赖    只接入 L1", "单次不超过 3 张，长边不超过 1568", UMBER, dashed=True)
    a.put(52, 136, "文字模型    改表与重抽的提议            视觉模型    学表头、扫描件、局部重读            两路都要经过网关，不能直接写工作簿", 13, INK, False, 1780, 1)

    a.zone((36, 174, 1884, 348), "控制面    StateGraph", "TiziGraphRunner  ·  条件边", TIZ)
    nodes = [
        ("N1", "入库", "本机"),
        ("N2", "路由", "可学表头"),
        ("N3", "抽取", "管道"),
        ("N3-V", "扫描", "视觉"),
        ("N4", "校验", "规则"),
        ("N7", "门禁", "人工"),
        ("N8", "落实", "本机"),
        ("N9", "导出", "本机"),
    ]
    node_boxes = boxes(50, 210, 1820, 64, 8, 18)
    for i, (box, (code, name, tag)) in enumerate(zip(node_boxes, nodes)):
        color = UMBER if tag == "视觉" else (INDIGO if tag == "人工" else TIZ)
        a.comp(box, code, name, tag, color)
        if i < 7:
            a.arrow(box[2] + 2, 242, node_boxes[i + 1][0] - 2, 242, SLATE, head=6)
    a.d.rectangle((px(50), px(284), px(1834), px(336)), fill=mix(UMBER, t=0.9), outline=mix(UMBER, t=0.5))
    a.put(64, 298, "回边：未收敛且已配置视觉模型时，N5 按预算做确定性规划，N6 视觉重读后回到 N4。否则 N4 直接进入 N7。默认 2 轮、24 张。", 13, INK, False, 1750, 1)

    layers = [
        ("L1", "信息边界", [
            ("网关", "DesensitizeGateway", "路径和工程名双向替换，返回后还原"),
            ("网关", "VlmGateway", "限制尺寸、张数、并发和重试"),
            ("约束", "工件外置", "大对象落盘，状态里只留引用"),
        ]),
        ("L2", "工具系统", [
            ("注册", "ToolRegistry", "导入即注册，当前 22 个工具"),
            ("工具", "读图与识别", "PDF 网格、OCR、视觉读取"),
            ("工具", "变更与导出", "校验、补丁、工作簿写入、导出"),
        ]),
        ("L3", "执行编排", [
            ("控制", "条件边", "收敛进门禁，否则在预算内回看"),
            ("控制", "Send 扇出", "N6 按目标并行，结果再合并"),
            ("控制", "时间旅行", "可从检查点重放，不必重跑上游"),
        ]),
        ("L4", "记忆与状态", [
            ("存储", "TiziWorkspace", "01_catalog 至 11_exports，禁止越界"),
            ("存储", "工作簿真源", "人改过的格子在重算时优先保留"),
            ("存储", "SqliteSaver", "门禁可挂起，重启后从 N7 恢复"),
        ]),
        ("L5", "评估与观测", [
            ("观测", "TraceWriter", "调用轨迹写入会话目录"),
            ("观测", "SSE 桥", "/api/tizi/stream，断流后改为轮询"),
            ("观测", "格子溯源", "每格记录文件、页码和坐标"),
        ]),
        ("L6", "约束与恢复", [
            ("守卫", "Validator", "实体级冲突决定是否重读局部图"),
            ("守卫", "置信度", "未经印证的视觉值压低并标待复核"),
            ("守卫", "人工门禁", "未批准保持挂起，不进入导出"),
        ]),
    ]
    y = 360
    for code, name, specs in layers:
        a.d.rectangle((px(36), px(y), px(1884), px(y + 78)), fill=mix(TIZ, t=0.95), outline=mix(TIZ, t=0.55))
        a.d.rectangle((px(36), px(y), px(168), px(y + 78)), fill=TIZ)
        a.put(48, y + 16, code, 12, WHITE, True)
        a.put(48, y + 40, name, 15, WHITE, True)
        for box, spec in zip(boxes(180, y + 8, 1692, 62, 3, 10), specs):
            a.comp(box, *spec, TIZ)
        y += 84

    a.zone((36, y + 8, 1884, 1004), "确定性内核    Pipeline", "由 N3 调用，不经过模型", NAVY)
    steps = ["探查", "载体", "解析", "映射", "规则", "校验", "导出"]
    flow = boxes(50, 900, 1820, 88, 7, 24)
    for i, (box, name) in enumerate(zip(flow, steps)):
        a.comp(box, f"{i+1}", name, "本机", NAVY)
        if i < 6:
            a.arrow(box[2] + 3, 944, flow[i + 1][0] - 3, 944, NAVY, head=6)
    a.footer("同一份文字表连续解析两次，结果一致。对话里的改表和重抽只是提议，确认后才写入。")
    a.save("04-图纸识别与提资设计架构图.png")


def slide_earth():
    a = Arch()
    a.header(
        "部署与数据流  ·  Deployment",
        "土石方数智化算量",
        "算量、造价和寻优部署在浏览器引擎。Python 服务只生产模型数据并归档参数，不参与数值计算。",
    )
    a.zone((36, 108, 1368, 392), "浏览器运行时", "同源静态资源  ·  随包 three.js  ·  不出网", EAR)
    browser = [
        ("适配", "视图适配", "earthwork-ui.js，首次进入才加载"),
        ("表现", "三维场景", "scene.js。透视、剖切、点选构件"),
        ("引擎", "算量与寻优", "engine.js。挖填、挡墙、造价、标高"),
        ("引擎", "建构筑物", "structures_calc.js。开挖、换填、弃土"),
    ]
    for box, spec in zip(boxes(50, 148, 1304, 108, 4, 10), browser):
        a.comp(box, *spec, EAR)
    a.d.rectangle((px(50), px(268), px(1354), px(376)), fill=WHITE, outline=LINE)
    a.put(64, 280, "部署约束", 12, EAR, True)
    a.put(64, 304, "引擎随安装包发布，运行时不访问地形服务、价格服务或模型来计算工程量。\n方案对比和分层工程量都在这个运行时里完成。", 13, INK, False, 1260, 2)

    a.arrow(700, 392, 700, 428, EAR, head=8)
    a.put(716, 400, "model.json   ·   structures.json   ·   汇总快照", 12, EAR, True)

    a.zone((36, 436, 1368, 720), "Python 服务", "/api/earthwork  ·  同进程", TEAL)
    services = [
        ("服务", "资料清洗", "PDF 矢量、勘探点、钻孔分层"),
        ("服务", "三维建模", "三角网、格网 DEM、地层插值"),
        ("服务", "建构筑物参数", "目录、开挖参数、结构文件"),
        ("服务", "会话状态", "方案、进度和清洗报告"),
    ]
    for box, spec in zip(boxes(50, 476, 1304, 100, 4, 10), services):
        a.comp(box, *spec, TEAL)
    a.d.rectangle((px(50), px(588), px(1354), px(704)), fill=WHITE, outline=LINE)
    a.put(64, 600, "数据所有权", 12, TEAL, True)
    a.put(64, 624, "源图和勘察报告只读。清洗成果写到资料旁边的独立目录。服务不重算浏览器里已经得出的工程量。", 13, INK, False, 1260, 2)

    a.zone((36, 736, 1368, 860), "外部输入", "只读", UMBER, dashed=True)
    a.comp((50, 772, 690, 844), "外部", "布置图与勘察报告", "PDF。DWG 不直接进入清洗", UMBER)
    a.comp((702, 772, 1354, 844), "存储", "土石方清洗成果", "DXF、勘探点图、钻孔分层表", INDIGO)

    a.zone((1384, 108, 1884, 860), "模型适配    旁路", "不在算量链上", INDIGO)
    side = [
        ("输入", "用户语句", "标高、坡度或寻优要求"),
        ("变换", "白名单动作", "只能映射到引擎已有操作"),
        ("守卫", "取值校验", "超出范围的动作被拒绝"),
        ("执行", "引擎执行", "由浏览器引擎改方案并重算"),
        ("契约", "模型可见范围", "工程量汇总和统计量"),
        ("契约", "模型不可见", "坐标、三角网和地层网格"),
    ]
    for i, spec in enumerate(side):
        yy = 148 + i * 112
        a.comp((1398, yy, 1870, yy + 100), *spec, INDIGO)
        if i < 3:
            a.arrow(1634, yy + 100, 1634, yy + 112, INDIGO, head=6)

    a.zone((36, 876, 1884, 1004), "数据流", "主链自左向右，数值只在浏览器引擎产生", NAVY)
    flow = ["布置图\n勘察报告", "清洗成果\nDXF / CSV", "地形地层\nDEM", "场平方案\n寻优", "建构筑物\n参数", "工程量\n与造价"]
    flow_boxes = boxes(50, 912, 1820, 76, 6, 22)
    owners = ["外部只读", "Python", "Python", "浏览器", "两边归档", "浏览器"]
    for i, (box, name, owner) in enumerate(zip(flow_boxes, flow, owners)):
        color = EAR if owner == "浏览器" else (TEAL if owner == "Python" else (INDIGO if "两边" in owner else UMBER))
        a.comp(box, owner, name.replace("\n", " "), "", color)
        if i < 5:
            a.arrow(box[2] + 3, 950, flow_boxes[i + 1][0] - 3, 950, NAVY, head=6)
    a.footer("虚线框是旁路：模型把语句收成动作。挖填、造价和寻优不经过模型。")
    a.save("05-土石方数智化算量设计架构图.png")


if __name__ == "__main__":
    slide_container()
    slide_logical()
    slide_review()
    slide_tizi()
    slide_earth()
    if WARNINGS:
        print("WARNINGS")
        for item in WARNINGS:
            print(" -", item)
    else:
        print("no overflow warnings")
