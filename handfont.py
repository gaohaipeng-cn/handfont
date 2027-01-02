# -*- coding: utf-8 -*-
"""HandFont - 手写字体生成器"""
import sys, os, json, shutil, struct, sqlite3, zlib, math
from array import array
# Qt 绑定: 优先 PySide6(Qt6, 只有 64 位); 32 位 Python / Win7 上装不了 PySide6,
# 只能退到 PySide2(Qt5)。两者的类名一致, 只有极少数方法不同, 下面用 _evt_pos() 等兜住,
# 其余代码一份跑两边, 不给 32 位单独留分支。
try:
    from PySide6.QtCore import (
        Qt, QPointF, QEvent, QSize, Signal, QTimer, QTranslator, QLibraryInfo
    )
    from PySide6.QtWidgets import (
        QApplication, QMainWindow, QWidget, QListWidget, QListWidgetItem,
        QLineEdit, QPushButton, QHBoxLayout, QVBoxLayout, QSplitter,
        QLabel, QFileDialog, QMessageBox, QSlider, QSizePolicy, QProgressDialog,
        QCheckBox, QListView, QStyledItemDelegate, QStyle, QAbstractItemView,
        QComboBox, QTabWidget, QDialog, QTextBrowser, QSpinBox
    )
    from PySide6.QtGui import (
        QPainter, QPen, QColor, QFont, QFontMetricsF, QPainterPath,
        QPixmap, QCursor, QPalette, QTransform, QIcon, QPolygonF
    )
except ImportError:              # 32 位 Python 3.8 之类的环境
    from PySide2.QtCore import (
        Qt, QPointF, QEvent, QSize, Signal, QTimer, QTranslator, QLibraryInfo
    )
    from PySide2.QtWidgets import (
        QApplication, QMainWindow, QWidget, QListWidget, QListWidgetItem,
        QLineEdit, QPushButton, QHBoxLayout, QVBoxLayout, QSplitter,
        QLabel, QFileDialog, QMessageBox, QSlider, QSizePolicy, QProgressDialog,
        QCheckBox, QListView, QStyledItemDelegate, QStyle, QAbstractItemView,
        QComboBox, QTabWidget, QDialog, QTextBrowser, QSpinBox
    )
    from PySide2.QtGui import (
        QPainter, QPen, QColor, QFont, QFontMetricsF, QPainterPath,
        QPixmap, QCursor, QPalette, QTransform, QIcon, QPolygonF
    )
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont


def _app_dir():
    """可读写的数据目录(工程库等)。
    源码运行时=脚本目录; 打包成 exe 后=exe 所在目录 —— onefile 模式下 __file__
    指向临时解包目录, 工程库若跟着放那儿, 每次启动都会是一个空工程。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _res_dir():
    """只读资源目录: PyInstaller 用 --add-data 打进去的文件在 sys._MEIPASS 下"""
    return getattr(sys, "_MEIPASS", None) or _app_dir()


def _evt_pos(event):
    """取鼠标/数位板事件的坐标: Qt6 用 event.position() (QPointF),
    Qt5 只有 event.pos() (QPoint), 这里统一成 QPointF。"""
    pos = getattr(event, "position", None)
    if pos is not None:
        return pos()
    p = event.pos()
    return QPointF(float(p.x()), float(p.y()))


def _set_font_families(font, families):
    """按优先级设置字体族; Qt5 早期版本没有 setFamilies, 退回只设第一个"""
    setter = getattr(font, "setFamilies", None)
    if setter is not None:
        setter(list(families))
    else:
        font.setFamily(families[0])

# 半角 ASCII 不属于 GB2312 字符集(区 3 收的是全角 ！＂＃), 单独做成一张附录卡片,
# 不并进 GB2312 表, 否则整表的区位位置会整体偏移 94 位, 无法与编码表对照
ASCII_CHARS = [chr(c) for c in range(33, 127)]


def _gb2312_chars():
    """枚举 GB2312 全部双字节字符, 严格按区位表升序(0xA1A1 → 0xF7FE):
    区 1-9 符号 682 个(标点/拉丁/希腊/俄文/拼音/注音/制表符等),
    区 16-55 一级汉字 3755 个, 区 56-87 二级汉字 3008 个。"""
    out = []
    for hi in range(0xA1, 0xFF):
        for lo in range(0xA1, 0xFF):
            try:
                out.append(bytes((hi, lo)).decode("gb2312"))
            except UnicodeDecodeError:
                continue      # 该区位是空的
    return out


GB2312_CHARS = _gb2312_chars()


def gb2312_position(ch):
    """返回字符在 GB2312 表中的 (区号, 位号); 不属于 GB2312 时返回 None"""
    try:
        b = ch.encode("gb2312")
    except UnicodeEncodeError:
        return None
    if len(b) != 2:
        return None
    return b[0] - 0xA0, b[1] - 0xA0


# ---------- 字符集分组 ----------
# 卡片只收三部分, GB2312 其余符号区(平假名/片假名/希腊/俄文/拼音注音/制表符)一律不列:
#   GB2312 汉字: 区16-55 一级 3755 + 区56-87 二级 3008 = 6763
#   汉字标点:    GB2312 区1(标点/数学/箭头等) + 区3(全角 ASCII) + GB2312 以外的常用标点
#   半角 ASCII:  94 个(见 ASCII_CHARS)
# 丢掉的那部分只是"书写入口"没了: 工程库里已写的字形照常保存、照常导出。

# GB2312 汉字
GB2312_HANZI = [c for c in GB2312_CHARS if gb2312_position(c)[0] >= 16]

# GB2312 的标点区。中文标点并不都在区1 —— 最常用的 ，！？：；（） 全在区3 的全角 ASCII 区,
# 所以标点卡必须两区合并, 只取区1 会漏掉一半常用标点。
GB2312_PUNCT = [c for c in GB2312_CHARS if gb2312_position(c)[0] in (1, 3)]
GB2312_ZONE1 = [c for c in GB2312_PUNCT if gb2312_position(c)[0] == 1]   # 94 个
GB2312_ZONE3 = [c for c in GB2312_PUNCT if gb2312_position(c)[0] == 3]   # 94 个(全角 ASCII)

# GB2312 里没有、但中文排版常用的标点: — 破折号/连接号、· 间隔号(GB2312 只有形近的 ― 和 ・)、
# • 圆点、– 半字线、‐ 连字符、‥ 二点省略号、‧ 间隔点、〇 汉字数字零、﹏ 波浪线、〝〞 引号
PUNCT_EXTRA = "—·•–‐‥‧〇﹏〝〞"


def _punct_chars():
    """标点卡的内容, 按顺序: 区1(去掉全角空格 —— 空字形, 格子里什么都看不见, 没法写)
    → 区3 全角 ASCII → GB2312 以外的常用标点"""
    out = [c for c in GB2312_ZONE1 if c != "\u3000"]
    for ch in GB2312_ZONE3 + list(PUNCT_EXTRA):
        if ch not in out:
            out.append(ch)
    return out


PUNCT_CHARS = _punct_chars()


# ---------- 分区统计: 让用户看得见"还差多少字" ----------
HANZI_GROUPS = [
    (16, 55, "一级汉字"), (56, 87, "二级汉字"),
]


def hanzi_group_of(ch):
    """返回 GB2312 汉字所属的分区名(一级/二级); 不是 GB2312 汉字返回 None"""
    pos = gb2312_position(ch)
    if not pos:
        return None
    z = pos[0]
    for lo, hi, name in HANZI_GROUPS:
        if lo <= z <= hi:
            return name
    return None


def gb2312_coverage(saved_chars):
    """统计 GB2312 汉字各分区的书写进度 -> {分区名: [已写, 总数]}"""
    total = {name: 0 for _, _, name in HANZI_GROUPS}
    for ch in GB2312_HANZI:
        g = hanzi_group_of(ch)
        if g:
            total[g] += 1
    done = {name: 0 for _, _, name in HANZI_GROUPS}
    for ch in saved_chars:
        g = hanzi_group_of(ch)
        if g and g in done:
            done[g] += 1
    return {name: [done[name], total[name]] for name in total}


# ---------- 字频优先排序 ----------
FREQ_FILE = os.path.join(_res_dir(), "char_freq.txt")


def _load_freq_order():
    """读取字频排序文件: 汉字按语料频次从高到低排列, 文件未收录的罕见字按编码顺序补在末尾。
    数据由 wordfreq 中文语料生成; 文件缺失/损坏时返回 None, 调用方回退编码顺序。"""
    try:
        with open(FREQ_FILE, "r", encoding="utf-8") as fp:
            raw = fp.read()
    except OSError:
        return None
    valid = set(GB2312_HANZI)
    seen, out = set(), []
    for ch in raw:
        if ch in valid and ch not in seen:
            seen.add(ch)
            out.append(ch)
    if len(out) < 1000:          # 文件明显不完整, 不要用
        return None
    # 文件里漏掉的罕见字按编码顺序补在末尾
    for ch in GB2312_HANZI:
        if ch not in seen:
            out.append(ch)
            seen.add(ch)
    return out


_FREQ_CACHE = []


def gb2312_by_freq():
    """GB2312 汉字按使用频率排列 (汉字卡里只有汉字, 不再需要前置符号区)"""
    if _FREQ_CACHE:
        return _FREQ_CACHE[0]
    order = _load_freq_order()
    result = order if order is not None else list(GB2312_HANZI)
    _FREQ_CACHE.append(result)
    return result

# ---------- 补充字符: GB2312 之外的字与符号 ----------
# GB2312 只有 6763 个汉字, 珺/玥/瑀/喆/赟 这类人名常用字都不在表内;
# 平假名/片假名/希腊文/俄文等符号区也没有列进四张卡片。想写这些字符,
# 写进 extra_chars.txt 即可(单独一张文本表管理, 用户随时可加, 不必改代码)。


def _extra_dir():
    """补充字表所在目录 —— 全机只放一份, 用户改的就是这一份。
    源码运行: 脚本所在目录(项目根目录)。
    打包成 onedir: --add-data 打进去的文件落在 exe 旁的 _internal 里, 那是真实目录、
    可读可写, 直接用它, 不再往 exe 旁复制第二份。
    onefile: _MEIPASS 是临时解包目录, 用户改完退出就没了, 只好退回 exe 目录
    (首运行时从内置副本复制一份出来)。"""
    res = _res_dir()
    if not getattr(sys, "frozen", False):
        return res
    app = _app_dir()
    norm = os.path.normcase
    if norm(os.path.abspath(res)).startswith(norm(os.path.abspath(app)) + os.sep):
        return res                  # onedir: _MEIPASS 就在 exe 目录下, 是常驻的
    return app                      # onefile: 临时目录, 换个地方放


EXTRA_FILE = os.path.join(_extra_dir(), "extra_chars.txt")


def _ensure_extra_file():
    """只在 onefile 打包后需要: 把内置副本复制到 exe 旁, 让用户有得可改。
    onedir 与源码运行时 EXTRA_FILE 就是原件本身, 不会走到复制分支。"""
    if os.path.exists(EXTRA_FILE):
        return
    src = os.path.join(_res_dir(), "extra_chars.txt")
    if not os.path.exists(src) or os.path.abspath(src) == os.path.abspath(EXTRA_FILE):
        return
    try:
        shutil.copyfile(src, EXTRA_FILE)
    except OSError as e:
        print("补充字表复制失败:", e)


def _load_extra_chars():
    """读补充字符表: '#' 开头的行是注释, 其余行里的每个字符按出现顺序收录。
    汉字、标点、假名、希腊文、俄文……只要不是空白都收;
    已在另外三张卡片里的字符(GB2312 汉字、汉字标点、半角 ASCII)自动跳过, 免得同一个字出现在两张选项卡。
    文件缺失或损坏时返回空表, 界面照样能用。"""
    _ensure_extra_file()
    try:
        with open(EXTRA_FILE, "r", encoding="utf-8") as fp:
            raw = fp.read()
    except OSError:
        return []
    listed = set(GB2312_HANZI) | set(PUNCT_CHARS) | set(ASCII_CHARS)
    out, seen = [], set()
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for ch in line:
            if ch in seen or ch.isspace():
                continue
            if ch in listed:                        # 已在另外三张卡片里, 不重复收录
                continue
            seen.add(ch)
            out.append(ch)
    return out


EXTRA_CHARS = _load_extra_chars()

UNITS_PER_EM = 1000          # 画布预览用的字身单位; 导出的字身单位取模板的 unitsPerEm
REF_CELL_PX = 280.0          # 笔画粗细公式的参考格子边长(像素) —— 画布与导出共用
DEFAULT_STROKE_WIDTH = 18    # 「笔画粗细」滑块默认值
DEFAULT_SORT_BY_FREQ = True  # 「排序」默认: 字频优先(常用字在前, 写到 1000 字即覆盖日常文本约 92%)
DEFAULT_SLIM_EXPORT = True   # 导出默认: 精简模式, 只打包已经写过的字

GHOST_FILL = 0.86                                    # 汉字底字占格子边长的比例(拉丁底字按字体度量画, 不用这个值)
GHOST_COLOR = QColor(120, 120, 120, 40)              # 描红底色: 中性灰, 与黑色笔迹、红色活动框都不冲突，透明度40（0-255），数值越大越黑

# 格子线: 外框深而粗, 内部参考线浅而细 —— 方格边界一眼可辨, 又不会跟笔迹抢眼睛。
# 原来的外框是 1px 的 215 灰, 在白底上几乎看不见, 学生写字容易出格。
GRID_EDGE_COLOR = QColor(104, 104, 98)               # 外框: 深灰(不是纯黑, 免得像笔迹)
GRID_EDGE_WIDTH = 1.8                                # 外框宽度(px); 活动格红框 2.0 仍比它抢眼
GRID_LINE_COLOR = QColor(184, 184, 177)              # 内部参考线: 米字格对角线/中线、四线三格 x 高线
GRID_LINE_WIDTH = 1.1                                # 内部参考线宽度(px)

# 导出时对轮廓做 Douglas-Peucker 抽稀, 删掉"几乎共线"的冗余点。
# 单位是模板 em 的千分之一(与坐标同单位): 2.0 = 字身的 0.2%, 48px 字号下不足 0.1px, 视觉无差异。
# 实测 1592 字: 10.0MB → 3.8MB, 墨迹差 0.8%。设为 0 可完全关闭抽稀(恢复原始体积)。
SIMPLIFY_EPS = 2.0

# 丢弃面积小于此值的轮廓 (单位: em 的千分之一, 同坐标)。
# 逐点变宽描边后每笔只出一条闭合轮廓, 不再有布尔并集的退化碎屑;
# 这里只兜底极短的退化笔迹 (光标点一下的圆点面积也在 500 以上)。
UNION_MIN_AREA = 1.0

# ---- 字形在字身中的纵向位置与行高 (导出 TTF 专用, 不影响画布) ----
# 整个米字格在字身里占 1.0 em 高, 这里定格子底边落在基线的什么位置:
# -0.15 表示格子底边在基线下 0.15 em, 顶边在基线上 0.85 em, 格心正好落在 0.35 em 处。
# 实测宋体/黑体的字面中心在基线上方 0.36 em、楷体 0.30 em, 本设置与它们基本齐平。
GLYPH_BOTTOM_EM = -0.15
# 行框上下沿(em)。行高 = ASCENT_EM - DESCENT_EM = 1.00 em, 与米字格完全重合:
# 宋体/黑体/楷体都是 1.00 em, 模板华文楷体是 1.12 em(显松, 字会显小)。
# 圆头笔画会略微超出格线(约 0.04 em = 12 磅字号下半个像素), GDI 实测不裁切。
ASCENT_EM = 0.85
DESCENT_EM = -0.15

# ---- 拉丁字符(ASCII)专用: 四线三格 ----
# 米字格给的是"居中/对称"参考(对角线 + 中线), 汉字靠它判断结构;
# 拉丁字母靠的是基线、x 高和每个字母自己的字宽, 两者不是一回事 —— 用米字格写英文,
# 字母底部会浮在基线上方 0.05~0.21em, 且降部(p g y q j)在格子里没有空间。
# 所以 ASCII 字符单独用一套纵向映射: 格子覆盖 LATIN_BOTTOM_EM ~ LATIN_TOP_EM, 总高仍是 1.0em,
# 基线落在格子 75% 高度处。顶边 0.75 / 底边 -0.25 是按实际拉丁度量定的
# (Times 的 b/i 上沿 0.745em, g/p 下沿 -0.23em), 两侧刚好留一点点余量。
LATIN_BOTTOM_EM = -0.25      # 格子底边 = 降部线
LATIN_TOP_EM = 0.75          # 格子顶边 = 升部线(b d h k l) / 大写线
LATIN_X_HEIGHT_EM = 0.48     # x 高线; 汉字字面约 0.9em, 0.48 是 CJK 字体里拉丁的常规比例
LATIN_ADV_PAD_EM = 0.03      # 字宽虚线向内留的空隙, 免得相邻字母粘连
# 描红底字用衬线体: 与楷体手写的中英混排最协调; 依次尝试, 都没有就退回系统默认
LATIN_GHOST_FONTS = ["Times New Roman", "Segoe UI", "Arial"]
# 轮廓缓存的拉丁标志位: 拉丁字符换了纵向映射, 旧轮廓不能复用, 汉字继续用旧键(不必重算)
LATIN_OUTLINE_BIT = 1 << 48


def is_latin_char(ch):
    """ASCII 可见字符走四线三格; 汉字、全角符号、空格仍走米字格"""
    return len(ch) == 1 and ord(ch) < 128 and not ch.isspace()


def is_han_char(ch):
    """是否汉字(CJK 统一汉字 U+4E00-U+9FFF): GB2312 的 6763 个汉字和补充字表里的字都在这个范围。
    整体缩放只对汉字生效 —— 标点(。、，— 这类)本来就该待在格子的角落, 被"撑满格子"会跑偏;
    半角 ASCII 走四线三格, 也不参与。"""
    return len(ch) == 1 and "\u4e00" <= ch <= "\u9fff"


def _latin_ny(y_em):
    """拉丁纵向映射: 字体坐标(em) → 格子内的归一化高度(0 = 顶边, 1 = 底边)"""
    return (LATIN_TOP_EM - y_em) / (LATIN_TOP_EM - LATIN_BOTTOM_EM)


def stroke_width_em(avg_pressure, width_max, em):
    """笔画宽度, 单位 em。画布预览和导出 TTF 共用这一个公式, 保证所见即所得。
    画布里的像素宽度是 (1.5 + 压感*滑块值) * 格子边长/280;
    这里换算成 em: 像素 * em / 280。"""
    px_at_ref = 1.5 + avg_pressure * width_max
    return max(px_at_ref * em / REF_CELL_PX, em * 0.004)   # 兜底防 0 宽


# ---- 整体缩放: 把所有已写的汉字统一归一到格子百分比 ----
def _pen_radius_norm(stroke, width_max):
    """一笔里最粗处的笔尖半径, 归一化坐标(1 = 格子边长 = 1 em)。
    和 stroke_width_em 同一个公式, 只是换算成"占格子边长的比例":
    画布里笔宽 = (1.5 + 压感*滑块值) * 格子边长/280, 半径就是它的一半。"""
    r = 0.0
    for p in stroke:
        rr = 0.5 * (1.5 + p[2] * width_max) / REF_CELL_PX
        if rr > r:
            r = rr
    return r


def scale_strokes_to_fill(strokes, pct, width_max=DEFAULT_STROKE_WIDTH, ink=True):
    """把一个字形等比缩放到「较大的那边占格子 pct」, 另一边居中; 压力值不动,
    所以笔尖粗细不变。ink=True 时把笔尖粗细算进去(墨迹 = 中心线 + 笔尖半径),
    撑满的方向墨迹正好占 pct —— 不扣笔尖的话 100% 时墨迹会超出格线约 4%。
    返回 (新笔画, 倍数, 原中心x, 原中心y, 笔尖半径); 退化字形(单点/零大小)返回 None。
    逆运算 x = cx + (x' - 0.5) / 倍数, 撤销整体缩放就靠它。"""
    xs = [p[0] for s in strokes for p in s]
    ys = [p[1] for s in strokes for p in s]
    if not xs:
        return None
    mnx, mxx, mny, mxy = min(xs), max(xs), min(ys), max(ys)
    w, h = mxx - mnx, mxy - mny
    if max(w, h) <= 1e-9:
        return None
    # 笔尖半径取全字最粗处(保守): 细的地方够不到格线, 粗的地方不会出格
    r = max(_pen_radius_norm(s, width_max) for s in strokes) if ink else 0.0
    avail = pct - 2.0 * r
    if avail <= 1e-6:
        return None
    s = avail / max(w, h)
    cx, cy = (mnx + mxx) * 0.5, (mny + mxy) * 0.5
    out = [[(0.5 + (p[0] - cx) * s, 0.5 + (p[1] - cy) * s, p[2]) for p in st] for st in strokes]
    return out, s, cx, cy, r


# 模板字体: 依次尝试常见楷体, 都不存在则报错提示。
# 优先选 em 精度高的楷体(1000/2048), 避免 256em 模板导致轮廓量化锯齿。
TEMPLATE_CANDIDATES = [
    r"C:\Windows\Fonts\STKAITI.TTF",    # 华文楷体, upem=1000 (首选)
    r"C:\Windows\Fonts\simkai.ttf",     # 楷体(简体), upem=256 (备选)
    r"C:\Windows\Fonts\simfang.ttf",    # 仿宋, upem=256
    r"C:\Windows\Fonts\msyh.ttc",       # 微软雅黑, upem=2048
    r"C:\Windows\Fonts\simsun.ttc",     # 宋体, upem=256
]


def _template_font_path():
    """模板字体路径; 画布(取拉丁字宽)和导出(取度量)共用同一个选择逻辑"""
    return next((p for p in TEMPLATE_CANDIDATES if os.path.exists(p)), None)


_LATIN_ADV_CACHE = {}


def latin_advance(ch):
    """ASCII 字符在模板字体里的字宽(单位 em)。
    画布上的字宽虚线要用它: 拉丁字母宽度差别极大(i 0.23 / m 0.77 / W 0.89),
    不画出来就只能凭手感, 写出来自然疏密不均。读不到就按 0.5em 兜底。"""
    if not _LATIN_ADV_CACHE:
        adv = {}
        path = _template_font_path()
        if path:
            try:
                f = TTFont(path, lazy=True)      # 只读 cmap/hmtx, 不展开 2.5 万字轮廓
                em = f["head"].unitsPerEm
                hmtx = f["hmtx"]
                cmap = f.getBestCmap() or {}
                for cp in range(32, 127):
                    gn = cmap.get(cp)
                    if gn and gn in hmtx.metrics:
                        adv[chr(cp)] = hmtx.metrics[gn][0] / em
            except Exception as e:
                print("读取模板拉丁字宽失败(按 0.5em 兜底):", e)
        _LATIN_ADV_CACHE.update(adv)
    return _LATIN_ADV_CACHE.get(ch, 0.5)


def _simplify_poly(poly, eps):
    """Douglas-Peucker 轮廓抽稀(首尾点固定), 删除视觉上冗余的共线/近平共线点。
    描边轮廓的大头是圆头圆弧和直线上的密集采样点, 抽稀后体积可降到 1/3 而肉眼无差。
    eps=0 时原样返回, 完全跳过。"""
    if eps <= 0:
        return poly
    n = len(poly)
    if n < 3:
        return poly
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        x1, y1 = poly[a]
        x2, y2 = poly[b]
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        best, bi = -1.0, -1
        for i in range(a + 1, b):
            px, py = poly[i]
            if l2 == 0:
                d = ((px - x1) ** 2 + (py - y1) ** 2) ** 0.5
            else:
                t = ((px - x1) * dx + (py - y1) * dy) / l2
                t = 0.0 if t < 0 else (1.0 if t > 1 else t)
                d = ((px - (x1 + t * dx)) ** 2 + (py - (y1 + t * dy)) ** 2) ** 0.5
            if d > best:
                best, bi = d, i
        if best > eps:
            keep[bi] = True
            stack.append((a, bi))
            stack.append((bi, b))
    return [p for p, k in zip(poly, keep) if k]


# 笔画两端圆帽的半圆细分段数 (与画布 RoundCap 对齐)
CAP_STEPS = 5


def _point_in_poly(pt, poly):
    """射线法判断点是否在多边形内"""
    x, y = pt
    inside = False
    n = len(poly)
    for k in range(n):
        x1, y1 = poly[k]
        x2, y2 = poly[(k + 1) % n]
        if (y1 > y) != (y2 > y):
            if x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def _trim_lift_tail(stroke):
    """剔除末尾抬笔离纸的回缩/压力骤降采样点。

    手写板在笔尖离纸瞬间常产生 1~3 个点: 坐标往回弹、压力断崖下降。
    这些点并不着墨, 若照画会把笔画端点拉短、拉细 (例如「木」横右端缺失)。
    仅在「压力单步降幅超过一半」或「坐标回退且压力低于前段峰值 90%」时剔除,
    不误伤正常回锋钩。
    """
    s = list(stroke)
    while len(s) >= 4:
        p_last, p_prev = s[-1][2], s[-2][2]
        dx, dy = s[-1][0] - s[-2][0], s[-1][1] - s[-2][1]
        px, py = s[-2][0] - s[-3][0], s[-2][1] - s[-3][1]
        peak = max(q[2] for q in s[max(0, len(s) - 5):-1])
        cliff = p_last < 0.5 * p_prev
        retreat = (dx * px + dy * py < 0) and (p_last < 0.9 * peak)
        if cliff or retreat:
            s.pop()
        else:
            break
    return s


def _variable_stroke_contour(stroke, stroke_width, em, y_base):
    """把一笔描成一条逐点变宽的闭合轮廓 (TTF 整数坐标, 顺时针)。

    先剔除末尾抬笔回弹噪声, 再按每个采样点的压感直接定宽,
    左右两侧各走一遍并补半圆端帽, 一笔只出一条干净轮廓;
    多笔交叉处在 build_ttf 中做布尔并集并规范化绕向, 避免模拟加粗时重叠边缘自相交。
    """
    s = _smooth_stroke(_trim_lift_tail(stroke))
    # 画布 y 向下、TTF y 向上, 故 1-y 翻转并按 y_base 平移到字身
    pts = [(p[0] * em, (1.0 - p[1]) * em + y_base) for p in s]
    rs = [stroke_width_em(p[2], stroke_width, em) * 0.5 for p in s]
    # 去掉重合点, 免得切向出现零向量
    clean = [(pts[0], rs[0])]
    for pt, r in zip(pts[1:], rs[1:]):
        if (pt[0] - clean[-1][0][0]) ** 2 + (pt[1] - clean[-1][0][1]) ** 2 > 1e-6:
            clean.append((pt, r))
    if len(clean) < 2:
        return None
    pts = [p for p, _ in clean]
    rs = [r for _, r in clean]
    n = len(pts)

    # 中心差分求单位切向, 法向为切向逆时针转 90°: N = (-ty, tx)
    normals = []
    prev_t = (1.0, 0.0)
    for i in range(n):
        if i == 0:
            dx, dy = pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]
        elif i == n - 1:
            dx, dy = pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1]
        else:
            dx, dy = pts[i + 1][0] - pts[i - 1][0], pts[i + 1][1] - pts[i - 1][1]
        d = math.hypot(dx, dy)
        if d < 1e-9:
            tx, ty = prev_t
        else:
            tx, ty = dx / d, dy / d
            prev_t = (tx, ty)
        normals.append((-ty, tx))

    left = [(pts[i][0] + rs[i] * normals[i][0],
             pts[i][1] + rs[i] * normals[i][1]) for i in range(n)]
    right = [(pts[i][0] - rs[i] * normals[i][0],
              pts[i][1] - rs[i] * normals[i][1]) for i in range(n)]

    # 端点圆帽: 末端从 L 绕 +T 到 R, 起点从 R 绕 -T 到 L, 全程顺时针闭合
    a_start = math.atan2(normals[0][1], normals[0][0])
    a_end = math.atan2(normals[-1][1], normals[-1][0])
    cap_end = [(pts[-1][0] + rs[-1] * math.cos(a_end - math.pi * k / CAP_STEPS),
                pts[-1][1] + rs[-1] * math.sin(a_end - math.pi * k / CAP_STEPS))
               for k in range(1, CAP_STEPS)]
    cap_start = [(pts[0][0] + rs[0] * math.cos(a_start + math.pi - math.pi * k / CAP_STEPS),
                  pts[0][1] + rs[0] * math.sin(a_start + math.pi - math.pi * k / CAP_STEPS))
                 for k in range(1, CAP_STEPS)]

    poly = left + cap_end + right[::-1] + cap_start
    poly = _simplify_poly(poly, SIMPLIFY_EPS)
    if len(poly) < 3:
        return None
    pts_i = [(int(round(x)), int(round(y))) for x, y in poly]
    area = 0.5 * sum(pts_i[i][0] * pts_i[(i + 1) % len(pts_i)][1]
                     - pts_i[(i + 1) % len(pts_i)][0] * pts_i[i][1]
                     for i in range(len(pts_i)))
    if abs(area) < UNION_MIN_AREA:
        return None
    if area > 0:                 # TrueType 外轮廓须顺时针 (y 向上时面积 < 0)
        pts_i.reverse()
    return pts_i


PROJECT_FILE = os.path.join(_app_dir(), "handfont_project.json")
PROJECT_DB = os.path.join(_app_dir(), "handfont_project.db")


# ---------------- 工程数据存储 ----------------
# 旧做法是把整个工程序列化成一份 JSON 反复重写: 5000 字时文件已 55 MB,
# 每点一次「保存」就要重新序列化 + 覆盖写一遍, 实测 4.2 秒, 且随字数线性变慢。
# 现在每个字单独存一行, 保存只改这一行, 耗时与总字数无关 (实测约 6 毫秒)。

def _pack_strokes(strokes):
    """笔画 → 紧凑二进制。
    格式: b'HF1' + 笔画数(u16) + 每笔点数(u32 × n) + 点坐标(float32 × 3 × 总点数)
    坐标是 [0,1] 的归一化值, float32 精度约 1e-7 em, 换算到 280px 格子上是 0.00003 像素,
    肉眼看不出差别, 体积却只有 JSON 文本的 1/5。"""
    counts = array("I", (len(s) for s in strokes))
    flat = array("f")
    for s in strokes:
        for pt in s:
            flat.append(pt[0])
            flat.append(pt[1])
            flat.append(pt[2] if len(pt) > 2 else 0.5)   # 老数据可能只有 x,y
    return b"HF1" + struct.pack("<H", len(strokes)) + counts.tobytes() + flat.tobytes()


def _unpack_strokes(blob):
    """_pack_strokes 的逆过程, 还原成 [[(x, y, 压力), ...], ...]"""
    if blob[:3] != b"HF1":
        raise ValueError("未知的笔画数据格式")
    n = struct.unpack_from("<H", blob, 3)[0]
    off = 5
    counts = struct.unpack_from("<%dI" % n, blob, off) if n else ()
    off += 4 * n
    total = sum(counts)
    flat = array("f")
    flat.frombytes(blob[off:off + 12 * total])
    # zip(it, it, it) 一次切出三个分量, 比逐点索引快得多
    it = iter(flat)
    triples = list(zip(it, it, it))
    out, k = [], 0
    for c in counts:
        out.append(triples[k:k + c])
        k += c
    return out


# ---------------- 轮廓缓存 ----------------
# 导出的真正耗时不在写字, 而在每个字的「描边 + 布尔并集」: 实测每字 52 毫秒,
# 5000 字要 4 分多钟, 其中约 3/4 花在 QPainterPath.simplified() 上。
# 而轮廓只跟笔画、粗细、em 精度有关, 写完就不再变 —— 所以算完就存起来,
# 之后导出直接取用, 全量从 4 分钟降到约 3 秒。
# TTF 坐标本来就是整数(em 单位), 用 int16 存是零损失: 取出来的就是最终写进字体的那些值。
# 体积每字约 500 字节(zlib 后), 6887 字实测主库 17.9 MB -> 21.7 MB (增加约 21%)。
# v2: 改为逐点变宽描边(一笔一条顺时针闭合轮廓), 不再分段 + simplified() 布尔并集
OUTLINE_CACHE_VER = 3      # 改了描边/抽稀算法就把这个加 1, 旧缓存自动失效重算


def _outline_key(stroke_width, em, latin=False):
    """缓存失效键: 粗细、em 精度、算法版本, 任一项变了都不能复用旧轮廓。
    拉丁字符另加一个标志位(纵向映射不同), 且不改变汉字已有的键, 避免全量重算。"""
    key = (int(OUTLINE_CACHE_VER) << 32) | (int(round(stroke_width)) << 16) | int(em)
    return key | (LATIN_OUTLINE_BIT if latin else 0)


def _pack_outline(contours):
    """轮廓 → 紧凑二进制 + zlib。
    格式: b'HFO1' + 轮廓数(u16) + 每轮廓点数(u16 × n) + 坐标(int16 × 2 × 总点数)
    坐标是字体单位(如 1000 em 下 0..1000), int16 装得下且与 TTF 存储精度完全一致。"""
    counts = array("H", (len(c) for c in contours))
    flat = array("h")
    for c in contours:
        for x, y in c:
            flat.append(int(x))
            flat.append(int(y))
    raw = b"HFO1" + struct.pack("<H", len(contours)) + counts.tobytes() + flat.tobytes()
    return zlib.compress(raw, 6)


def _unpack_outline(blob):
    """_pack_outline 的逆过程 → [[(x, y), ...], ...]"""
    raw = zlib.decompress(blob)      # 必须解压后再校验: 压缩后的头 4 字节是 zlib 头, 不是魔数
    if raw[:4] != b"HFO1":
        raise ValueError("未知的轮廓缓存格式")
    n = struct.unpack_from("<H", raw, 4)[0]
    off = 6
    counts = struct.unpack_from("<%dH" % n, raw, off) if n else ()
    off += 2 * n
    flat = array("h")
    flat.frombytes(raw[off:off + 4 * sum(counts)])
    it = iter(flat)
    pairs = list(zip(it, it))
    out, k = [], 0
    for c in counts:
        out.append(pairs[k:k + c])
        k += c
    return out


def _is_project_db(path):
    """path 是不是 HandFont 工程库(里面有 glyphs 表)。不是 sqlite 或没有这张表都算不是。"""
    try:
        con = sqlite3.connect(path)
        try:
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='glyphs'").fetchone()
        finally:
            con.close()
        return row is not None
    except Exception:
        return False


class ProjectStore:
    """工程存储: SQLite 单表, 一个字一行。
    保存 = 只 REPLACE 该行 (毫秒级, 与总字数无关);
    事务保证原子性, 不会因为写盘中断把整个工程写坏。"""

    def __init__(self, path):
        self.path = path
        self.con = sqlite3.connect(path)
        # WAL: 提交不必每次把整个库 fsync 一遍, 单行提交只需毫秒级
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.execute("CREATE TABLE IF NOT EXISTS glyphs("
                         "ch TEXT PRIMARY KEY, strokes BLOB NOT NULL)")
        # 轮廓缓存两列 + 拉丁字宽一列: 老库在这里自动升级, 不用手工迁移
        cols = {row[1] for row in self.con.execute("PRAGMA table_info(glyphs)")}
        if "outline" not in cols:
            self.con.execute("ALTER TABLE glyphs ADD COLUMN outline BLOB")
        if "out_key" not in cols:
            self.con.execute("ALTER TABLE glyphs ADD COLUMN out_key INTEGER")
        if "adv" not in cols:
            self.con.execute("ALTER TABLE glyphs ADD COLUMN adv REAL")
        self.con.commit()

    def load(self):
        """读出全部字形。单行损坏只跳过那一行, 不牵连整个工程。"""
        data = {}
        for ch, blob in self.con.execute("SELECT ch, strokes FROM glyphs"):
            try:
                data[ch] = _unpack_strokes(blob)
            except Exception as e:
                print(f"跳过损坏的字形 {ch!r}:", e)
        return data

    def load_adv(self):
        """读出全部自定义拉丁字宽 {字符: em 值}。没设过的字不在字典里(用模板默认)。"""
        return {ch: adv for ch, adv in
                self.con.execute("SELECT ch, adv FROM glyphs WHERE adv IS NOT NULL")}

    def put_many(self, items, progress=None):
        """批量写入(旧工程迁移用); progress(done, total) 用于迁移时报告进度"""
        total = len(items)
        if not total:
            return
        if progress is None:
            with self.con:
                self.con.executemany("REPLACE INTO glyphs(ch, strokes) VALUES(?,?)",
                                     ((ch, _pack_strokes(v)) for ch, v in items))
            return
        step = max(1, total // 100)
        for i in range(0, total, step):
            chunk = items[i:i + step]
            with self.con:
                self.con.executemany("REPLACE INTO glyphs(ch, strokes) VALUES(?,?)",
                                     ((ch, _pack_strokes(v)) for ch, v in chunk))
            progress(i + len(chunk), total)

    def flush_all(self, items, adv_map, changed=None):
        """「保存」/ 另存为 / 新建时把内存里的字形写进工程库, 返回 (写入字数, 删除字数)。
        changed=None: 内存里的全部字都和库里比对一遍(新建/另存为, 库里是空的或状态未知);
        changed 给出一组字: 只处理这些字, 其余字认为内存与库一致, 不打包也不扫描整张表
        —— 「保存」只写暂存改动过的字, 工程库有几千个字时也不会慢。
        写之前仍逐字比对: 笔画字节与字宽都一致的行不重写, 它的轮廓缓存原样保留;
        改过的行 REPLACE 重写(缓存随之清掉); 内存里没有的字从库里删掉。单事务。"""
        want = {ch: st for ch, st in items}
        if changed is None:
            changed = set(want)
            dels = [ch for ch, _, _ in self.con.execute("SELECT ch, strokes, adv FROM glyphs")
                    if ch not in want]
        else:
            dels = [ch for ch in changed if ch not in want]
        chs = [ch for ch in changed if ch in want]
        pack = {ch: (_pack_strokes(want[ch]), adv_map.get(ch)) for ch in chs}
        cur = {}
        for i in range(0, len(chs), 500):        # 分块查, 免得 SQL 参数个数超限
            part = chs[i:i + 500]
            cur.update({ch: (blob, adv) for ch, blob, adv in self.con.execute(
                "SELECT ch, strokes, adv FROM glyphs WHERE ch IN (%s)"
                % ",".join("?" * len(part)), part)})
        rows = [(ch, blob, adv) for ch, (blob, adv) in pack.items()
                if ch not in cur or cur[ch] != (blob, adv)]
        with self.con:
            removed = 0
            for ch in dels:
                removed += self.con.execute("DELETE FROM glyphs WHERE ch=?", (ch,)).rowcount
            if rows:
                self.con.executemany(
                    "REPLACE INTO glyphs(ch, strokes, adv) VALUES(?,?,?)", rows)
        return len(rows), removed

    def get_outline(self, ch, key):
        """取该字的轮廓缓存; 没算过、参数对不上或数据坏了都返回 None (调用方现算)"""
        row = self.con.execute(
            "SELECT outline, out_key FROM glyphs WHERE ch=?", (ch,)).fetchone()
        if not row or row[0] is None or row[1] != key:
            return None
        try:
            return _unpack_outline(row[0])
        except Exception:
            return None          # 缓存坏了就当没有, 不影响导出

    def put_outlines(self, items):
        """批量存轮廓缓存: items = [(ch, key, contours), ...], 一个事务写完。
        只 UPDATE 不 INSERT —— 轮廓缓存永远依附于已有的笔画行。"""
        if not items:
            return
        with self.con:
            self.con.executemany(
                "UPDATE glyphs SET outline=?, out_key=? WHERE ch=?",
                ((_pack_outline(c), k, ch) for ch, k, c in items))

    def count(self):
        return self.con.execute("SELECT COUNT(*) FROM glyphs").fetchone()[0]

    def close(self):
        try:
            self.con.close()
        except Exception:
            pass


class CharCellDelegate(QStyledItemDelegate):
    """把每个格子画成带细边框的方格, 只显示字符本身 (不显示 U+ 码位)
    颜色随系统明暗主题自适应; 已写的字正常色, 未写的字灰显"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.side = 32          # 由 CharGridView 按列宽同步
        # 已写字符的判定集合, 由 CharGridView.set_written_source() 指向
        # MainWindow.saved_data —— 只做 in 判断, 不复制数据, 存盘后立刻生效
        self.written = {}

    def sizeHint(self, option, index):
        # 让绘制区域铺满整个网格单元, 否则只在网格里居中画一小块
        return QSize(self.side, self.side)

    def paint(self, painter, option, index):
        r = option.rect
        state = option.state
        pal = option.palette
        dark_bg = pal.color(QPalette.ColorRole.Base).lightness() < 128
        selected = bool(state & QStyle.StateFlag.State_Selected)
        if selected:
            painter.fillRect(r, QColor(38, 79, 120) if dark_bg else QColor(198, 226, 250))
        elif state & QStyle.StateFlag.State_MouseOver:
            painter.fillRect(r, QColor(58, 62, 68) if dark_bg else QColor(242, 246, 250))
        else:
            painter.fillRect(r, pal.color(QPalette.ColorRole.Base))

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setPen(QColor(72, 72, 76) if dark_bg else QColor(232, 232, 226))
        painter.drawRect(r.adjusted(0, 0, -1, -1))
        painter.restore()

        ch = index.data(Qt.ItemDataRole.UserRole) or ""
        written = ch in self.written
        painter.save()
        f = QFont(option.font)
        f.setPixelSize(max(10, int(min(r.width(), r.height()) * 0.45)))
        painter.setFont(f)
        if selected:
            pen = QColor(235, 244, 255) if dark_bg else QColor(12, 44, 84)
            if not written:
                pen.setAlpha(140)      # 选中格底色重, 未写的字用半透明保留灰显感
        elif written:
            pen = QColor(226, 226, 226) if dark_bg else QColor(24, 24, 24)
        else:
            # 未写: 明显淡一档, 但仍能看清是哪个字, 便于扫视"还差哪些"
            pen = QColor(112, 112, 116) if dark_bg else QColor(160, 160, 164)
        painter.setPen(pen)
        painter.drawText(r, Qt.AlignmentFlag.AlignCenter, ch)
        painter.restore()


class CharGridView(QListWidget):
    """固定 10 列的字符表格: 用 IconMode 让格子按网格排列, 列宽随窗口宽度自动均分"""
    COLUMNS = 10

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)                       # 满 10 列自动换行
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)  # 禁止拖动图标位置
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._delegate = CharCellDelegate(self)
        self.setItemDelegate(self._delegate)
        self._side = -1
        self._syncing = False

    def set_written_source(self, db):
        """告诉绘制代理"哪些字已经写了"(直接引用工程字典, 不复制内容)。
        字典变化后调用 viewport().update() 重绘即可看到颜色更新。"""
        self._delegate.written = db

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync_grid()

    def sync_grid(self):
        """把可用宽度均分成 10 等份, 每格取正方形。
        不能用视口宽度算: 视口宽度会随竖向滚动条的出现/消失变化一个滚动条宽,
        而"要不要出滚动条"又取决于格子排完后的内容高度 —— 两者互相影响成回路,
        94 个 ASCII 字符(10 行)的高度刚好卡在临界值时, 格子边长会在 27↔29 之间
        反复横跳, 切到那张卡片就能看见格子不停重排闪动。
        这里按"控件宽度 - 边框 - 固定的滚动条预留"算, 宽度不再随滚动条变化, 回路断开。"""
        if self._syncing:
            return                      # doItemsLayout 可能再次触发 resize, 防止递归
        sb = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent,
                                      None, self.verticalScrollBar())
        avail = self.width() - 2 * self.frameWidth() - sb
        if avail <= 0:
            return
        side = max(16, avail // self.COLUMNS)
        if side == self._side:
            return
        self._syncing = True
        try:
            self._side = side
            d = self.itemDelegate()
            if isinstance(d, CharCellDelegate):
                d.side = side
            self.setGridSize(QSize(side, side))
            self.doItemsLayout()
        finally:
            self._syncing = False


class CharCard(QWidget):
    """左侧的一张字符卡片: 书写进度 + 字符表格
    (几张卡片放进 QTabWidget, 单击上方卡片名即可切换, 一次只显示一张)"""

    def __init__(self, parent=None):
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(6, 6, 6, 6)
        box.setSpacing(3)
        self.prog = QLabel("—")
        self.prog.setWordWrap(True)     # 左栏收窄时第二行放不下就折成三行, 不截断
        f = QFont("Microsoft YaHei", 8)
        self.prog.setFont(f)
        # 高度保底一行, 其余交给 wordWrap 的 heightForWidth 自动撑高
        fm = self.prog.fontMetrics()
        self.prog.setMinimumHeight(fm.height() + 2)
        box.addWidget(self.prog)
        self.view = CharGridView()
        self.view.setFont(QFont("Microsoft YaHei", 10))
        box.addWidget(self.view, stretch=1)


class GlyphCanvas(QWidget):
    # 方向键微调: 平移当前格内已写的笔画, 直接改归一化坐标
    # (这样画布显示和导出 TTF 用的是同一份数据, 不会出现"看着动了导出没动")
    nudgeRequested = Signal(float, float)   # dx, dy (归一化, 右/下为正)
    resetRequested = Signal()               # Ctrl+0 复位本格偏移
    scaleRequested = Signal(float)          # +/- 缩放本格笔画
    resetScaleRequested = Signal()          # Ctrl+Shift+0 复位本格缩放
    statusChanged = Signal()                # 当前字/偏移变了, 通知底部状态栏刷新
    advEdited = Signal(str)                 # 字宽虚线被拖完/双击复位了, 主窗口负责落库

    NUDGE_LIMIT = 0.15      # 允许超出米字格边界的最大比例, 防止把字拖飞
    SCALE_MIN = 0.5         # 累计缩放下限
    SCALE_MAX = 2.0         # 累计缩放上限(2 倍)
    ADV_GRAB_PX = 7         # 鼠标离字宽虚线多近算"抓住"了它(像素)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)   # 需要键盘焦点才能收方向键
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        # 2x2 米字格, 画布最小 200x200 → 单格最小 100x100, 低分辨率小屏也能缩到很小
        self.setMinimumSize(200, 200)
        self.cell_size = 280
        self.offset_x = 0
        self.offset_y = 0
        self.cells = [[], [], [], []]
        self.cell_offsets = [[0.0, 0.0] for _ in range(4)]  # 每格累计偏移, 仅用于显示/复位
        # 每格累计缩放倍数与缩放锚点(缩放前坐标系的包围盒中心, 未缩放时为 None)
        self.cell_scales = [1.0] * 4
        self.cell_anchors = [None] * 4
        self.active_cell = 0
        self.current = None
        self.current_char = ""
        self._last_pt = None
        self.stroke_width_max = DEFAULT_STROKE_WIDTH
        self._cursor_is_dot = False
        self.dot_cursor = self._make_dot_cursor()
        # 描红底字: 每个格子里都用淡色画出当前要写的字, 方便照着笔画写
        self.show_ghost = True
        self._ghost_key = None
        self._ghost_path = None
        # 自定义拉丁字宽 {字符: em}: 直接引用 MainWindow 的字典, 拖虚线改的就是它
        self._adv_map = None
        self._adv_drag = None       # 拖拽中: (字符, 拖拽起始格子的左边缘 x)
        self._cursor_is_h = False    # 光标是否已切成"左右拖动"形状

    def _make_dot_cursor(self):
        """黑色圆点光标, 带白色描边保证压在笔画上也看得见"""
        pm = QPixmap(32, 32)
        pm.fill(QColor(0, 0, 0, 0))
        qp = QPainter(pm)
        qp.setRenderHint(QPainter.RenderHint.Antialiasing)
        qp.setPen(Qt.PenStyle.NoPen)
        qp.setBrush(QColor(255, 255, 255, 210))
        qp.drawEllipse(10, 10, 12, 12)
        qp.setBrush(QColor(15, 15, 15))
        qp.drawEllipse(13, 13, 6, 6)
        qp.end()
        return QCursor(pm, 16, 16)

    def _in_grid(self, px, py):
        """判断坐标是否落在 2x2 米字格区域内"""
        lx = px - self.offset_x
        ly = py - self.offset_y
        return 0 <= lx < 2 * self.cell_size and 0 <= ly < 2 * self.cell_size

    def _update_cursor(self, px, py):
        # 贴着字宽虚线: 换成左右箭头, 提示这条线可以拖
        if self._near_adv_line(px, py):
            if not self._cursor_is_h:
                self.setCursor(Qt.CursorShape.SizeHorCursor)
                self._cursor_is_h = True
                self._cursor_is_dot = False
            return
        if self._cursor_is_h:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self._cursor_is_h = False
        want_dot = self._in_grid(px, py)
        if want_dot != self._cursor_is_dot:
            self.setCursor(self.dot_cursor if want_dot else Qt.CursorShape.ArrowCursor)
            self._cursor_is_dot = want_dot

    def enterEvent(self, event):
        p = _evt_pos(event)
        self._update_cursor(p.x(), p.y())
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._cursor_is_dot = False
        self._cursor_is_h = False
        super().leaveEvent(event)

    def resizeEvent(self, event):
        # 正方形 2x2, 在画布内居中
        side = min(self.width(), self.height())
        self.cell_size = side // 2
        self.offset_x = (self.width() - 2*self.cell_size) // 2
        self.offset_y = (self.height() - 2*self.cell_size) // 2
        self.update()

    def set_char(self, ch, saved_strokes=None):
        self.current_char = ch
        self._adv_drag = None      # 切字时撤销进行中的字宽拖拽, 免得宽度算到新字头上
        self.cells = [[], [], [], []]
        self.cell_offsets = [[0.0, 0.0] for _ in range(4)]
        self.cell_scales = [1.0] * 4
        self.cell_anchors = [None] * 4
        self.current = None
        self.active_cell = 0
        if saved_strokes:
            self.cells[0] = [list(s) for s in saved_strokes]
        self.update()
        self.statusChanged.emit()

    def set_stroke_width(self, w):
        self.stroke_width_max = w
        self.update()

    def set_show_ghost(self, on):
        """淡显底字开关"""
        self.show_ghost = bool(on)
        self.update()

    def set_adv_source(self, adv_map):
        """告诉画布"哪些字设过自定义字宽"(直接引用工程字典, 不复制)。
        拖动字宽虚线会直接写进这个字典, 落库由 MainWindow 在拖拽结束时负责。"""
        self._adv_map = adv_map

    def _char_adv(self):
        """当前字的字宽(em): 自定义优先, 没设过用模板默认"""
        if self._adv_map and self.current_char in self._adv_map:
            return self._adv_map[self.current_char]
        return latin_advance(self.current_char)

    def _adv_cell_at(self, px, py):
        """px/py 落在哪个格子里, 返回该格 (原点x, 原点y); 不在格子里返回 None"""
        lx = px - self.offset_x
        ly = py - self.offset_y
        if not (0 <= lx < 2 * self.cell_size and 0 <= ly < 2 * self.cell_size):
            return None
        col = min(1, int(lx // self.cell_size))
        row = min(1, int(ly // self.cell_size))
        return (self.offset_x + col * self.cell_size,
                self.offset_y + row * self.cell_size)

    def _near_adv_line(self, px, py):
        """鼠标是否贴在字宽虚线上(只有拉丁字符有这条线)"""
        if self._adv_drag or not self._is_latin() or self._adv_map is None:
            return bool(self._adv_drag)
        adv = self._char_adv()
        if not (0.05 < adv < 0.995):
            return False
        cell = self._adv_cell_at(px, py)
        if cell is None:
            return False
        return abs(px - (cell[0] + self.cell_size * adv)) <= self.ADV_GRAB_PX

    def _is_latin(self):
        """当前字是 ASCII 时用四线三格, 否则用米字格"""
        return is_latin_char(self.current_char)

    def _ghost(self, cs):
        """当前字符的淡色字形轮廓 (以格子左上角为原点), 按格子边长缓存。
        汉字用楷体制形——笔画起收与手写最接近, 照着写比黑体容易;
        拉丁字符另走 _ghost_latin(按基线定位, 不做包围盒归一化);
        标点另走 _ghost_punct(同样不按包围盒归一化, 否则「。」会撑满整格)。"""
        ch = self.current_char
        if is_latin_char(ch):
            return self._ghost_latin(cs)
        if not is_han_char(ch):
            return self._ghost_punct(cs)
        key = (ch, cs)
        if key == self._ghost_key:
            return self._ghost_path
        self._ghost_key = key
        self._ghost_path = None
        if not ch or ch.isspace():
            return None                      # 空格、全角空格没有笔画可描
        f = QFont("KaiTi")
        f.setPixelSize(max(12, int(cs * 0.92)))
        path = QPainterPath()
        path.addText(0.0, 0.0, f, ch)
        br = path.boundingRect()
        if br.width() <= 0.5 or br.height() <= 0.5:
            return None
        # 按字形实际外框等比缩放并居中: 「一」和「口」的包围盒差很多, 不归一化会大小不一
        target = cs * GHOST_FILL
        s = min(target / br.width(), target / br.height())
        tr = QTransform()
        tr.translate(cs / 2.0, cs / 2.0)
        tr.scale(s, s)
        tr.translate(-br.center().x(), -br.center().y())
        self._ghost_path = tr.map(path)
        return self._ghost_path

    def _ghost_punct(self, cs):
        """标点底字: 按字体度量摆放, 不做包围盒归一化。
        「。」「、」「，」的墨迹只占字身左下角一小块, 像汉字那样按包围盒缩放到满格,
        句号就会变成一个铺满格子的大圆圈。这里把字身框(上伸 + 下伸)居中放进格子,
        字符在字身框里的位置原样保留 —— 和楷体字帖上的位置一致。"""
        ch = self.current_char
        key = ("P", ch, cs)
        if key == self._ghost_key:
            return self._ghost_path
        self._ghost_key = key
        self._ghost_path = None
        if not ch or ch.isspace():
            return None
        f = QFont("KaiTi")
        f.setPixelSize(max(12, int(cs * 0.92)))
        fm = QFontMetricsF(f)
        asc, desc = fm.ascent(), fm.descent()
        adv = fm.horizontalAdvance(ch)
        path = QPainterPath()
        # 字身框居中: 基线 = 框顶 + 上伸, 横向按字宽居中
        path.addText((cs - adv) / 2.0, (cs - (asc + desc)) / 2.0 + asc, f, ch)
        br = path.boundingRect()
        if br.width() <= 0.5 or br.height() <= 0.5:
            return None
        self._ghost_path = path
        return self._ghost_path

    def _ghost_latin(self, cs):
        """拉丁底字: 不做包围盒归一化, 而是把 x 高对齐到格线、基线钉在基线上。
        这一点很关键——归一化会把 i / a / m / H 撑成一样大, 等于在教人"写满格",
        相对高度(b 比 a 高、p 向下伸)全丢掉了。"""
        ch = self.current_char
        key = ("L", ch, cs)
        if key == self._ghost_key:
            return self._ghost_path
        self._ghost_key = key
        self._ghost_path = None
        if not ch or ch.isspace():
            return None
        f = QFont()
        _set_font_families(f, LATIN_GHOST_FONTS)
        probe = 200
        f.setPixelSize(probe)
        fm = QFontMetricsF(f)
        xh = fm.xHeight()
        if xh <= 1.0:
            return None                      # 字体没有 x 高度量, 放弃底字(不影响书写)
        f.setPixelSize(max(8, int(round(probe * (LATIN_X_HEIGHT_EM * cs) / xh))))
        y_base = cs * _latin_ny(0.0)         # 基线位置(格子 75% 高度处)
        path = QPainterPath()
        path.addText(0.0, y_base, f, ch)
        br = path.boundingRect()
        if br.width() <= 0.5 or br.height() <= 0.5:
            return None
        tr = QTransform()
        tr.translate(cs * LATIN_ADV_PAD_EM - br.left(), 0.0)   # 起笔贴左线内侧
        self._ghost_path = tr.map(path)
        return self._ghost_path

    def _to_norm(self, px, py):
        lx = px - self.offset_x
        ly = py - self.offset_y
        col = max(0, min(1, int(lx // self.cell_size)))
        row = max(0, min(1, int(ly // self.cell_size)))
        idx = row * 2 + col
        nx = max(0.0, min(1.0, (lx - col*self.cell_size) / self.cell_size))
        ny = max(0.0, min(1.0, (ly - row*self.cell_size) / self.cell_size))
        return idx, nx, ny

    def _to_norm_active(self, px, py):
        """笔画进行中专用: 坐标始终锁定在当前活动格子的局部坐标系。
        修复"笔尖碰到米字格边线, 笔迹跳到格子另一侧"的 bug ——
        之前每一点都按笔尖当下所在的格子换算局部坐标, 越过边线的一瞬
        col/row 翻转, 坐标从 0.99 跳到 0.01。现在只按活动格子计算并
        钳制到 [0,1], 出界笔迹贴边不跳格。"""
        ax = self.offset_x + (self.active_cell % 2) * self.cell_size
        ay = self.offset_y + (self.active_cell // 2) * self.cell_size
        nx = max(0.0, min(1.0, (px - ax) / self.cell_size))
        ny = max(0.0, min(1.0, (py - ay) / self.cell_size))
        return nx, ny

    def undo_stroke(self):
        if self.cells[self.active_cell]:
            self.cells[self.active_cell].pop()
            self.update()
            self.statusChanged.emit()

    def clear_active(self):
        self.cells[self.active_cell] = []
        self.current = None
        self.cell_offsets[self.active_cell] = [0.0, 0.0]   # 没笔画了, 偏移归零
        self.cell_scales[self.active_cell] = 1.0
        self.cell_anchors[self.active_cell] = None
        self.update()
        self.statusChanged.emit()

    def clear_all(self):
        self.cells = [[], [], [], []]
        self.cell_offsets = [[0.0, 0.0] for _ in range(4)]
        self.cell_scales = [1.0] * 4
        self.cell_anchors = [None] * 4
        self.current = None
        self.update()
        self.statusChanged.emit()

    # ---------- 方向键微调 ----------
    def has_active_strokes(self):
        return bool(self.cells[self.active_cell]) and self.current is None

    @staticmethod
    def _clamp_delta(d, lo, hi):
        if hi < lo:
            return 0.0
        return max(lo, min(d, hi))

    def nudge_active_cell(self, dx, dy):
        """平移当前格内全部已写笔画。返回实际生效的 (dx, dy), 无变化返回 None。
        以整体包围盒为约束做限位, 不是逐点截断 —— 逐点截断会把字压扁变形。"""
        if not self.has_active_strokes():
            return None
        strokes = self.cells[self.active_cell]
        xs = [p[0] for s in strokes for p in s]
        ys = [p[1] for s in strokes for p in s]
        if not xs:
            return None
        lo, hi = -self.NUDGE_LIMIT, 1.0 + self.NUDGE_LIMIT
        adx = self._clamp_delta(dx, lo - min(xs), hi - max(xs))
        ady = self._clamp_delta(dy, lo - min(ys), hi - max(ys))
        if adx == 0.0 and ady == 0.0:
            return None
        for s in strokes:
            for i, (nx, ny, pr) in enumerate(s):
                s[i] = (nx + adx, ny + ady, pr)
        off = self.cell_offsets[self.active_cell]
        off[0] += adx
        off[1] += ady
        self.update()
        self.statusChanged.emit()
        return adx, ady

    def reset_active_offset(self):
        """把本格累计的偏移整体退回原位"""
        off = self.cell_offsets[self.active_cell]
        if abs(off[0]) < 1e-9 and abs(off[1]) < 1e-9:
            return None
        dx, dy = -off[0], -off[1]
        off[0] = off[1] = 0.0
        for s in self.cells[self.active_cell]:
            for i, (nx, ny, pr) in enumerate(s):
                s[i] = (nx + dx, ny + dy, pr)
        self.update()
        self.statusChanged.emit()
        return dx, dy

    # ---------- 缩放 ----------
    def scale_active_cell(self, factor):
        """以当前格笔画包围盒中心为锚点缩放。压力值原样保留, 只改坐标 →
        笔尖粗细固定, 笔画绝对宽度不变, 只是整体变大变小。
        累计倍数限 50%~200%, 包围盒不得超出格子 ±NUDGE_LIMIT。
        返回实际生效的倍数, 无变化返回 None。"""
        if not self.has_active_strokes():
            return None
        idx = self.active_cell
        strokes = self.cells[idx]
        xs = [p[0] for s in strokes for p in s]
        ys = [p[1] for s in strokes for p in s]
        if not xs:
            return None
        lo, hi = -self.NUDGE_LIMIT, 1.0 + self.NUDGE_LIMIT
        cur = self.cell_scales[idx]
        mnx, mxx, mny, mxy = min(xs), max(xs), min(ys), max(ys)
        cx, cy = (mnx + mxx) * 0.5, (mny + mxy) * 0.5
        f_lo, f_hi = self.SCALE_MIN / cur, self.SCALE_MAX / cur
        # 四个方向各自的"刚好贴到边界"倍数, 取最紧的那个
        if mxx > cx:
            f_hi = min(f_hi, (hi - cx) / (mxx - cx))
        if mnx < cx:
            f_hi = min(f_hi, (cx - lo) / (cx - mnx))
        if mxy > cy:
            f_hi = min(f_hi, (hi - cy) / (mxy - cy))
        if mny < cy:
            f_hi = min(f_hi, (cy - lo) / (cy - mny))
        f = max(f_lo, min(factor, f_hi))
        if abs(f - 1.0) < 1e-9:
            return None
        off = self.cell_offsets[idx]
        anchor = self.cell_anchors[idx]
        if anchor is None:
            anchor = (cx, cy)                 # 首次缩放: 锚点 = 此刻的包围盒中心
            self.cell_anchors[idx] = anchor
        for s in strokes:
            for i, (nx, ny, pr) in enumerate(s):
                s[i] = (anchor[0] + (nx - off[0] - anchor[0]) * f + off[0],
                        anchor[1] + (ny - off[1] - anchor[1]) * f + off[1], pr)
        self.cell_scales[idx] = cur * f
        self.update()
        self.statusChanged.emit()
        return f

    def reset_active_scale(self):
        """把本格缩放还原到 100%。锚点与累计倍数都是精确记录, 逆运算可完全复原,
        不会因为反复缩放累积误差; 偏移是另一套记录, 不受影响。"""
        idx = self.active_cell
        cur = self.cell_scales[idx]
        anchor = self.cell_anchors[idx]
        if anchor is None or abs(cur - 1.0) < 1e-9:
            return None
        off = self.cell_offsets[idx]
        for s in self.cells[idx]:
            for i, (nx, ny, pr) in enumerate(s):
                s[i] = (anchor[0] + (nx - off[0] - anchor[0]) / cur + off[0],
                        anchor[1] + (ny - off[1] - anchor[1]) / cur + off[1], pr)
        self.cell_scales[idx] = 1.0
        self.cell_anchors[idx] = None
        self.update()
        self.statusChanged.emit()
        return cur

    def _commit_current(self):
        """把刚写完的笔收进当前格。缩放过的格子再落新笔时清掉缩放记录
        (笔迹留在原处), 免得之后"复位缩放"把新写的这一笔也挪走。"""
        if self.current is not None and len(self.current) >= 2:
            idx = self.active_cell
            self.cells[idx].append(self.current)
            if abs(self.cell_scales[idx] - 1.0) > 1e-9:
                self.cell_scales[idx] = 1.0
                self.cell_anchors[idx] = None
            self.statusChanged.emit()      # 状态栏要显示「未落盘」
        self.current = None
        self._last_pt = None

    def keyPressEvent(self, event):
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            step = 0.005                      # 默认 0.5% 字宽
            if shift:
                step = 0.025                  # Shift 大步 2.5%
            elif ctrl:
                step = 0.001                   # Ctrl 细调 0.1%
            dx = -step if key == Qt.Key.Key_Left else (step if key == Qt.Key.Key_Right else 0.0)
            dy = -step if key == Qt.Key.Key_Up else (step if key == Qt.Key.Key_Down else 0.0)
            if self.has_active_strokes():
                self.nudgeRequested.emit(dx, dy)
                event.accept()
                return
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal,
                     Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            # 只改大小不改宽: 压力不动, 笔画粗细在缩放的任何倍数下都一致
            up = key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal)
            pct = 10.0 if shift else (1.0 if ctrl else 5.0)
            if self.has_active_strokes():
                self.scaleRequested.emit(1.0 + pct / 100.0 if up else 1.0 - pct / 100.0)
                event.accept()
                return
        elif key == Qt.Key.Key_0 and ctrl:
            if shift:
                self.resetScaleRequested.emit()
            else:
                self.resetRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def tabletEvent(self, event):
        p = _evt_pos(event)
        self._update_cursor(p.x(), p.y())
        pressure = event.pressure()
        etype = event.type()
        if etype == QEvent.Type.TabletPress:
            if pressure <= 0:
                event.accept(); return
            self.setFocus(Qt.FocusReason.MouseFocusReason)   # 选中格子后方向键才生效
            idx, nx, ny = self._to_norm(p.x(), p.y())
            self.active_cell = idx
            self.current = [(nx, ny, pressure)]
            self._last_pt = (nx, ny)
        elif etype == QEvent.Type.TabletMove and self.current is not None:
            ax = self.offset_x + (self.active_cell % 2)*self.cell_size
            ay = self.offset_y + (self.active_cell // 2)*self.cell_size
            dx = p.x() - ax - self._last_pt[0]*self.cell_size
            dy = p.y() - ay - self._last_pt[1]*self.cell_size
            if dx*dx + dy*dy < 2.0:
                event.accept(); return
            nx, ny = self._to_norm_active(p.x(), p.y())
            self.current.append((nx, ny, pressure))
            self._last_pt = (nx, ny)
        elif etype == QEvent.Type.TabletRelease and self.current is not None:
            self._commit_current()
        event.accept()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.current is None:
            self.setFocus(Qt.FocusReason.MouseFocusReason)   # 选中格子后方向键才生效
            p = _evt_pos(event)
            # 先判"抓住字宽虚线": 抓住就是拖宽度, 不再起笔画
            # (数位笔的 tablet 事件总是被 accept, 不会派生鼠标事件, 用笔写不受影响;
            #  这条线只认真实鼠标 —— 拖线是偶尔的调整动作, 用鼠标, 落笔是高频动作, 用笔)
            if self._is_latin() and self._adv_map is not None:
                adv = self._char_adv()
                cell = self._adv_cell_at(p.x(), p.y())
                if cell is not None and 0.05 < adv < 0.995 \
                        and abs(p.x() - (cell[0] + self.cell_size * adv)) <= self.ADV_GRAB_PX:
                    self._adv_drag = (self.current_char, cell[0])
                    self._update_cursor(p.x(), p.y())
                    return
            idx, nx, ny = self._to_norm(p.x(), p.y())
            self.active_cell = idx
            self.current = [(nx, ny, 0.5)]
            self._last_pt = (nx, ny)

    def mouseMoveEvent(self, event):
        p = _evt_pos(event)
        if self._adv_drag is not None:
            ch, ax = self._adv_drag
            adv = (p.x() - ax) / self.cell_size
            # 钳制到 0.10~0.99em, 0.005em 一档(状态栏两位小数稳定显示)
            adv = max(0.10, min(0.99, round(adv * 200) / 200.0))
            self._adv_map[ch] = adv
            self.statusChanged.emit()
            self.update()
            return
        self._update_cursor(p.x(), p.y())
        if self.current is not None and event.buttons() & Qt.MouseButton.LeftButton:
            p = _evt_pos(event)
            nx, ny = self._to_norm_active(p.x(), p.y())
            dx = nx - self._last_pt[0]
            dy = ny - self._last_pt[1]
            if dx*dx + dy*dy < 0.00005:
                return
            self.current.append((nx, ny, 0.5))
            self._last_pt = (nx, ny)
            self.update()

    def mouseReleaseEvent(self, event):
        if self._adv_drag is not None:
            ch = self._adv_drag[0]
            self._adv_drag = None
            self.advEdited.emit(ch)     # 拖完了, 让主窗口把宽度写进库
            self._update_cursor(_evt_pos(event).x(), _evt_pos(event).y())
            return
        if self.current is not None:
            self._commit_current()
        self.update()

    def mouseDoubleClickEvent(self, event):
        """双击字宽虚线: 恢复模板默认宽度。连点两下的过程里虚线可能被拖动过,
        无所谓 —— 这里的恢复一定发生在最后, 以这里为准。"""
        if event.button() == Qt.MouseButton.LeftButton and self._adv_drag is None \
                and self._is_latin() and self._adv_map is not None \
                and self.current is None:
            p = _evt_pos(event)
            if self._near_adv_line(p.x(), p.y()) \
                    and self.current_char in self._adv_map:
                ch = self.current_char
                self._adv_map.pop(ch)
                self.advEdited.emit(ch)
                self.statusChanged.emit()
                self.update()
                return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event):
        qp = QPainter(self)
        qp.setRenderHint(QPainter.RenderHint.Antialiasing)
        qp.fillRect(self.rect(), QColor(250, 250, 245))
        cs = self.cell_size
        for idx in range(4):
            col = idx % 2; row = idx // 2
            ox = self.offset_x + col*cs
            oy = self.offset_y + row*cs
            self._draw_one_cell(qp, ox, oy, cs, idx)

    def hint_text(self):
        """底部状态栏用的提示文字: 当前字 + 方向键微调说明 + 当前格的偏移。
        (原来直接画在画布顶部, 会压住米字格干扰书写, 改由 MainWindow 显示)"""
        hint = f"当前: {self.current_char}"
        if is_latin_char(self.current_char):
            # 拉丁字符的要点与汉字不同, 放在最前面: 标签被截断时这句也要留得住
            if self._adv_map and self.current_char in self._adv_map:
                hint += (f"（四线三格 · 字宽 {self._adv_map[self.current_char]:.2f}"
                         f" / 默认 {latin_advance(self.current_char):.2f}"
                         " · 双击虚线恢复）")
            else:
                hint += "（四线三格 · 字母压基线 · 拖右虚线可改字宽）"
        off = self.cell_offsets[self.active_cell]
        if abs(off[0]) > 1e-9 or abs(off[1]) > 1e-9:
            # 横向右为正; 纵向按字体坐标系显示, 向上为正
            hint += f"　偏移 {off[0]*100:+.1f}% / {-off[1]*100:+.1f}%"
        sc = self.cell_scales[self.active_cell]
        if abs(sc - 1.0) > 1e-9:
            hint += f"　缩放 {sc*100:.0f}%"
        # 微调说明放最后: 标签窄到要截断时, 先保住偏移数值, 被截的是这段固定说明
        # (精简成一行, 完整说明在「帮助」里; 鼠标悬停状态栏也能看到全文)
        hint += "　方向键微调 · +/- 缩放 · 复位 Ctrl+0 / Ctrl+Shift+0"
        return hint

    def _draw_one_cell(self, qp, ox, oy, cs, idx):
        # 先画淡色底字, 网格线与笔迹压在上面, 线条不会被底字糊掉
        if self.show_ghost:
            ghost = self._ghost(cs)
            if ghost is not None:
                qp.save()
                qp.translate(ox, oy)
                qp.fillPath(ghost, GHOST_COLOR)
                qp.restore()
        if self._is_latin():
            self._draw_latin_grid(qp, ox, oy, cs, idx)
        else:
            self._draw_mi_grid(qp, ox, oy, cs)
        if idx == self.active_cell:
            hp = QPen(QColor(220, 80, 80)); hp.setWidth(2)
            qp.setPen(hp)
            qp.drawRect(ox+1, oy+1, cs-3, cs-3)
        for stroke in self.cells[idx]:
            self._draw_stroke(qp, stroke, ox, oy, cs)
        if idx == self.active_cell and self.current:
            self._draw_stroke(qp, self.current, ox, oy, cs)

    def _draw_mi_grid(self, qp, ox, oy, cs):
        """米字格: 外框 + 两条对角线 + 两条中线, 给出居中和对称的参考"""
        ep = QPen(GRID_EDGE_COLOR); ep.setWidthF(GRID_EDGE_WIDTH)
        qp.setPen(ep)
        qp.drawRect(ox, oy, cs-1, cs-1)
        pen = QPen(GRID_LINE_COLOR); pen.setWidthF(GRID_LINE_WIDTH)
        qp.setPen(pen)
        qp.drawLine(ox, oy, ox+cs-1, oy+cs-1)
        qp.drawLine(ox+cs-1, oy, ox, oy+cs-1)
        qp.drawLine(ox+cs//2, oy, ox+cs//2, oy+cs-1)
        qp.drawLine(ox, oy+cs//2, ox+cs-1, oy+cs//2)

    def _draw_latin_grid(self, qp, ox, oy, cs, idx):
        """四线三格: 顶边(升部/大写线)、x 高线、基线、底边(降部线) + 该字母的字宽虚线。
        横线只给高度参考, 纵向居中的中线对字母没有任何意义, 所以不画。"""
        ep = QPen(GRID_EDGE_COLOR); ep.setWidthF(GRID_EDGE_WIDTH)
        qp.setPen(ep)
        qp.drawRect(ox, oy, cs-1, cs-1)                       # 顶边 / 底边
        pen = QPen(GRID_LINE_COLOR); pen.setWidthF(GRID_LINE_WIDTH)
        qp.setPen(pen)
        y_xh = oy + cs * _latin_ny(LATIN_X_HEIGHT_EM)
        qp.drawLine(QPointF(ox, y_xh), QPointF(ox+cs-1, y_xh))  # x 高线
        # 基线用略深一点的冷灰蓝, 比其他线更醒目: 所有字母都要压在这条线上
        bp = QPen(QColor(130, 148, 168)); bp.setWidthF(1.5)
        qp.setPen(bp)
        y_bl = oy + cs * _latin_ny(0.0)
        qp.drawLine(QPointF(ox, y_bl), QPointF(ox+cs-1, y_bl))
        # 字宽虚线: 这条线右侧就是下一个字母的地盘, 越线就会与后一个字粘连。
        # 鼠标贴线变左右箭头即可拖动改宽度; 设过自定义宽度后颜色加深并在顶端标数值
        adv = self._char_adv()
        if 0.05 < adv < 0.995:
            custom = self._adv_map is not None and self.current_char in self._adv_map
            ap = QPen(QColor(226, 143, 68) if custom else QColor(203, 176, 132))
            ap.setWidthF(2.0 if custom else 1.0)
            ap.setStyle(Qt.PenStyle.DashLine)
            qp.setPen(ap)
            x_adv = ox + cs * adv
            qp.drawLine(QPointF(x_adv, oy+1), QPointF(x_adv, oy+cs-1))
            if custom and idx == self.active_cell:
                # 顶端小三角 + 宽度数值: "这条线被你改过了"一眼可见(只标活动格)
                qp.save()                       # 画完恢复画刷, 别把后面画框的填充也染了
                qp.setBrush(QColor(226, 143, 68))
                qp.drawPolygon(QPolygonF([QPointF(x_adv, oy+9), QPointF(x_adv-4, oy+2),
                                          QPointF(x_adv+4, oy+2)]))
                qp.restore()
                qp.drawText(QPointF(x_adv + 6, oy + 13), f"{adv:.2f}")


    def _draw_stroke(self, qp, stroke, ox, oy, cs):
        if len(stroke) < 2: return
        for i in range(len(stroke)-1):
            x1, y1, p1 = stroke[i]
            x2, y2, p2 = stroke[i+1]
            # 与导出共用同一个宽度公式, 只做 em -> 像素的换算, 保证预览=成品
            w = stroke_width_em((p1+p2)/2, self.stroke_width_max, UNITS_PER_EM) * cs / UNITS_PER_EM
            pen = QPen(QColor(30, 30, 30))
            pen.setWidthF(w)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            qp.setPen(pen)
            qp.drawLine(QPointF(ox+x1*cs, oy+y1*cs), QPointF(ox+x2*cs, oy+y2*cs))


def _smooth_stroke(stroke, win=2):
    """滑动平均去抖 (保留首尾端点), 压感取平均"""
    n = len(stroke)
    if n < 5:
        return stroke
    out = [stroke[0]]
    for i in range(1, n - 1):
        lo, hi = max(0, i - win), min(n, i + win + 1)
        seg = stroke[lo:hi]
        m = len(seg)
        out.append((sum(p[0] for p in seg) / m,
                    sum(p[1] for p in seg) / m,
                    sum(p[2] for p in seg) / m))
    out.append(stroke[-1])
    return out


def _safe_ps_name(name):
    """PostScript 名只能是 ASCII 且不含空格"""
    s = "".join(ch for ch in name if 32 < ord(ch) < 127).strip().replace(" ", "-")
    return s or "HandFont"


def _build_slim_font(tpl, built, built_cps, out_path, font_name, font_version,
                     EM, ASC, DESC, max_pts, max_contours, adv_map=None):
    """精简模式: 从零新建一个只包含手写字形的字体 (无楷体兜底)"""
    hmtx = tpl["hmtx"]
    notdef = TTGlyphPen(None).glyph()
    glyphs = {".notdef": notdef}
    metrics = {".notdef": (EM, 0)}
    order = [".notdef"]
    cmap = {}
    y_min, y_max, x_max = DESC, ASC, EM

    for cp, gname in built_cps:
        if gname in glyphs:          # 同一 glyph 名被多个码点引用
            cmap[cp] = gname
            continue
        g = built[gname]
        glyphs[gname] = g
        order.append(gname)
        # 字宽: 自定义优先; 没设过沿用模板, 保证与"含兜底"版本排版一致;
        # 模板没有的字按全角/半角估
        ch = chr(cp)
        if adv_map and ch in adv_map:
            adv = round(adv_map[ch] * EM)
        elif gname in hmtx.metrics:
            adv = hmtx.metrics[gname][0]
        else:
            adv = EM if cp > 0x2E80 else EM // 2
        lsb = getattr(g, "xMin", 0)
        metrics[gname] = (adv, lsb)
        cmap[cp] = gname
        y_min = min(y_min, getattr(g, "yMin", 0))
        y_max = max(y_max, getattr(g, "yMax", 0))
        x_max = max(x_max, getattr(g, "xMax", EM))

    # 空格类字符没有笔迹可写, 但字体必须给出宽度, 否则打字时空格消失、单词粘连。
    # 宽度取模板真实值(华文楷体: 半角空格 0.25em, 全角空格 1.0em), 模板没有则按 em 估算。
    for cp, gname, fallback in ((0x20, "space", EM // 4), (0x3000, "uni3000", EM)):
        if cp in cmap:
            continue
        adv = hmtx.metrics[gname][0] if gname in hmtx.metrics else fallback
        blank = TTGlyphPen(None).glyph()      # 无轮廓的空字形
        glyphs[gname] = blank
        order.append(gname)
        metrics[gname] = (adv, 0)
        cmap[cp] = gname

    fb = FontBuilder(EM, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap)
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=ASC, descent=DESC)
    fb.setupNameTable({
        "familyName": font_name,
        "styleName": "Regular",
        "uniqueFontIdentifier": f"{_safe_ps_name(font_name)};{font_version}",
        "fullName": f"{font_name} Regular",
        "psName": f"{_safe_ps_name(font_name)}-Regular",
        "version": f"Version {font_version}",
    })
    # OS/2 的垂直度量必须显式给, 默认全 0 会让 Windows 排版错乱
    fb.setupOS2(
        sTypoAscender=ASC, sTypoDescender=DESC, sTypoLineGap=0,
        # usWin 固定取常量, 不再按当次墨迹外扩: 外扩会让行高随数据浮动(1.00~1.11em),
        # 同一个字体重新导出后 Word 行距就变了。GDI 实测不按这个值裁切墨迹。
        usWinAscent=ASC, usWinDescent=-DESC,
        sxHeight=500, sCapHeight=700,
        fsSelection=0x40,                 # REGULAR
        ulCodePageRange1=(1 << 0) | (1 << 18),   # Latin1 + 简体中文(936)
        usFirstCharIndex=min(cmap), usLastCharIndex=max(cmap),
        achVendID="HFNT", usDefaultChar=0, usBreakChar=32,
    )
    fb.setupPost(keepGlyphNames=False)     # post 3.0, 不存字形名, 更小

    font = fb.font
    if hasattr(font["maxp"], "maxPoints"):
        font["maxp"].maxPoints = max(font["maxp"].maxPoints or 0, max_pts)
        font["maxp"].maxContours = max(font["maxp"].maxContours or 0, max_contours)
    head = font["head"]
    head.xMin, head.yMin, head.xMax, head.yMax = 0, y_min, max(x_max, EM), y_max
    head.macStyle = 0
    font.save(out_path)


def build_ttf(glyph_data, out_path, font_name="HandFont", font_version="1.0",
              progress_cb=None, slim=False, stroke_width=DEFAULT_STROKE_WIDTH,
              outline_cache=None, adv_map=None):
    """生成 TTF。
    slim=False: 以楷体为模板, 保留其 2.5 万字形, 只替换用户写过的字 (体积约 12MB, 有兜底)
    slim=True : 只打包用户写过的字, 从零新建字体 (体积约几百 KB, 未写的字为空白)
    stroke_width: 「笔画粗细」滑块值, 与画布预览用同一公式换算, 保证所见即所得
    outline_cache: 轮廓缓存(ProjectStore), 有则命中时跳过描边+并集(每字 52ms -> 0.6ms);
                   传 None 就是纯现算, 行为和以前完全一样
    adv_map: 自定义拉丁字宽 {字符: em}, 画布上拖字宽虚线得到的值;
             只改 hmtx 的 advance, 不碰字形轮廓, 所以轮廓缓存不受影响
    """

    def report(frac, msg):
        if progress_cb:
            progress_cb(frac, msg)

    report(0.02, "准备模板字体…")
    # 模板字体: 依次尝试常见楷体, 都不存在则报错提示 (候选表见 TEMPLATE_CANDIDATES)
    template = _template_font_path()
    if template is None:
        raise FileNotFoundError("找不到可用的模板字体, 已尝试: " + ", ".join(TEMPLATE_CANDIDATES))
    if slim:
        report(0.08, "正在读取模板字体 (仅取度量参考)…")
        f = TTFont(template)      # 精简模式不必复制模板文件, 直接读原文件取度量即可
    else:
        shutil.copy(template, out_path)
        report(0.08, "正在读取模板字体 (约 2.5 万字，请稍候)…")
        f = TTFont(out_path)
    # 关键提速: 关掉全局包围盒重算, 未改动的 2.5 万字直接复用原始二进制
    # (默认 True 会强制展开全部字形, 保存要十几秒)
    f.recalcBBoxes = False
    EM = f["head"].unitsPerEm  # 模板的 em-square (首选的华文楷体是 1000; 具体值随实际选中的模板而定)
    # 行高度量由常量给定, 不再照抄模板(华文楷体 986/-315 会让行高到 1.30em, 字在行里显小)。
    # 这两个值只用于精简模式; 完整模式沿用模板原值 —— 模板里还有 3083 个汉字低到 -0.315em、
    # 59 个高到 +0.986em, 压到 1.00em 会让这些楷体兜底字压进相邻行(手写字本身在 1.00em 内, 不受影响)。
    ASC = round(ASCENT_EM * EM)
    DESC = round(DESCENT_EM * EM)

    # 通过模板cmap反查每个字符对应的glyph名
    cmap0 = None
    for t in f["cmap"].tables:
        if t.platformID == 3:
            cmap0 = t.cmap
            break
    if cmap0 is None:
        cmap0 = f["cmap"].tables[0].cmap

    # 只替换写过的字的glyph, 其他保留模板原样
    glyf = None if slim else f["glyf"]
    built = {}          # slim 模式: glyph名 -> 新字形
    built_cps = []      # slim 模式: (码点, glyph名) 顺序
    added = []          # 完整模式: 模板(楷体)里没有的字 -> 新建字形后要登记的三个表
    pending_cache = []  # 本次现算出来的轮廓, 导出成功后一次性写回缓存
    n_cached = n_computed = 0   # 统计: 命中多少、现算多少, 供界面提示
    total = max(1, len(glyph_data))
    max_pts = 0
    max_contours = 0
    max_char = ""
    for i, (ch, strokes) in enumerate(glyph_data.items()):
        report(0.15 + 0.70 * i / total, f"正在生成字形 {i+1}/{total}：{ch}")
        cp = ord(ch)
        gname = cmap0.get(cp)
        if slim:
            # 精简模式: 模板里没有的字也照样打包, 用 uniXXXX 命名
            if not gname:
                gname = "uni%04X" % cp
        elif not gname or gname not in glyf.glyphs:
            # 完整模式下模板没收录这个字(人名用字很常见): 不能直接跳过 ——
            # 那会让用户辛苦写好的字在成品字体里凭空消失。
            # 按精简模式的办法新建字形, 循环结束后再补登记 glyf 顺序 / 宽度 / 码位映射,
            # 这样完整模式导出的字体里既保留楷体兜底, 也不丢后来补写的字。
            gname = "uni%04X" % cp
            added.append((cp, gname))
        # 轮廓来源: 缓存命中就直接取用(里面存的是已算完的最终轮廓), 否则现算后存起来
        # 拉丁字符按四线三格映射(基线在格子 75% 处), 汉字按米字格映射, 两者用不同缓存键
        latin = is_latin_char(ch)
        y_base = (LATIN_BOTTOM_EM if latin else GLYPH_BOTTOM_EM) * EM
        key = _outline_key(stroke_width, EM, latin)
        contours = outline_cache.get_outline(ch, key) if outline_cache is not None else None
        if contours is not None:
            n_cached += 1
        else:
            n_computed += 1
            # 逐点变宽描边 + 布尔并集 + 绕向规范化:
            # 每笔按采样点压感直接定宽, 不分段取平均, 保留连续压感;
            # 多笔交叉处做 WindingFill 并集, 消除重叠轮廓, 避免 Word 模拟加粗时
            # 在交叉的重叠边缘自相交导致「加粗后撇反而变细」;
            # 若最外层轮廓为逆时针则整体翻向, 使外轮廓顺时针以兼容 Word 打印驱动,
            # 同时保持内外轮廓绕向相反, 避免「口」「田」「O」中间的洞被填实。
            raw = []
            for s in strokes:
                if len(s) < 2: continue
                c = _variable_stroke_contour(s, stroke_width, EM, y_base)
                if c: raw.append(c)
            p_union = QPainterPath()
            p_union.setFillRule(Qt.FillRule.WindingFill)
            for c in raw:
                p_union.moveTo(c[0][0], c[0][1])
                for q in c[1:]: p_union.lineTo(q[0], q[1])
                p_union.closeSubpath()
            merged = p_union.simplified()
            polys = []
            for poly in merged.toSubpathPolygons():
                n = poly.count()
                if n < 3: continue
                pts = [(int(round(poly[k].x())), int(round(poly[k].y()))) for k in range(n)]
                a = sum(pts[k][0] * pts[(k + 1) % n][1] - pts[(k + 1) % n][0] * pts[k][1]
                        for k in range(n)) / 2.0
                if abs(a) < 1.0: continue
                polys.append((pts, a))
            outer_areas = []
            for i, (pts, a) in enumerate(polys):
                depth = sum(1 for j, (q, _) in enumerate(polys)
                            if i != j and _point_in_poly(pts[0], q)
                            and not _point_in_poly(q[0], pts))
                if depth == 0:
                    outer_areas.append(a)
            if outer_areas and sum(outer_areas) > 0:
                polys = [(pts[::-1], -a) for pts, a in polys]
            contours = [pts for pts, _ in polys]
            if outline_cache is not None:
                pending_cache.append((ch, key, contours))
        pen = TTGlyphPen(None)
        for c in contours:
            pen.moveTo(c[0])
            for q in c[1:]:
                pen.lineTo(q)
            pen.closePath()
        g = pen.glyph()
        g.recalcBounds(glyf)   # 手工重算这一个字的包围盒 (精简模式下 glyf 为 None 同样有效)
        if slim:
            built[gname] = g
            built_cps.append((cp, gname))
        else:
            glyf.glyphs[gname] = g
        # 手写轮廓点数远超模板原字形, 必须同步抬高 maxp 上限,
        # 否则 Windows(GDI/DirectWrite) 会因超限直接不渲染, 字体查看器全空白。
        # 每次导出按当次实际数据重算, 新增字/重写字都会自动跟上。
        n_coords = len(g.coordinates)
        if n_coords > max_pts:
            max_pts = n_coords
            max_char = ch
        if g.numberOfContours > max_contours:
            max_contours = g.numberOfContours

    # maxp 这两项是 uint16, 硬上限 65535, 超限会写出损坏字体, 提前报错 (两种模式都适用)
    if max_pts > 65535 or max_contours > 65535:
        try:
            os.remove(out_path)   # 清掉可能已复制出来的模板副本
        except OSError:
            pass
        raise ValueError(
            f"字形「{max_char}」的轮廓点数达到 {max_pts}，超过 TTF 规范上限 65535"
            "（maxp 字段为 uint16）。请把这个字重画一遍，笔画写快一些以减少采样点。")

    # 全部字形都算完才写缓存: 中途取消或失败就什么都不存, 不会留下半套数据
    if outline_cache is not None and pending_cache:
        report(0.86, f"正在保存轮廓缓存（{len(pending_cache)} 字）…")
        try:
            outline_cache.put_outlines(pending_cache)
        except Exception as e:
            print("轮廓缓存写入失败(不影响本次导出):", e)   # 缓存是附属数据, 坏了下次重算即可

    stats = {"cached": n_cached, "computed": n_computed}
    if slim:
        report(0.88, "正在打包精简字体…")
        _build_slim_font(f, built, built_cps, out_path, font_name, font_version,
                         EM, ASC, DESC, max_pts, max_contours, adv_map)
        report(1.0, "导出完成")
        return stats

    # 完整模式: 模板缺的字在这里补登记 —— 字形顺序(决定 loca 编号)、hmtx 宽度、cmap 码位。
    # 三处少任何一处, 保存时这个字形要么被丢掉, 要么在字体里查不到它。
    if added:
        hmtx_full = f["hmtx"]
        order = getattr(glyf, "glyphOrder", None)
        if order is None:
            order = f.getGlyphOrder()
            glyf.glyphOrder = order
        for cp, gname in added:
            if gname not in order:
                order.append(gname)
            if gname not in hmtx_full.metrics:
                hmtx_full.metrics[gname] = (EM, 0)   # 和模板汉字一样宽, 左边距 0
            for t in f["cmap"].tables:
                if t.format in (4, 12):              # 现代 Windows 只用这两种子表
                    t.cmap[cp] = gname

    # 完整模式: 自定义字宽逐字覆写 hmtx(只动 advance, 左边距保持模板原值)
    if adv_map:
        hmtx_full = f["hmtx"]
        for ch, adv in adv_map.items():
            gname = cmap0.get(ord(ch))
            if gname and gname in hmtx_full.metrics:
                old = hmtx_full.metrics[gname]
                hmtx_full.metrics[gname] = (round(adv * EM), old[1])

    maxp = f["maxp"]
    if hasattr(maxp, "maxPoints"):
        maxp.maxPoints = max(maxp.maxPoints, max_pts)
        maxp.maxContours = max(maxp.maxContours, max_contours)

    # 名称: 修改现有记录
    name_map = {1: font_name, 2: "Regular", 4: font_name+" Regular",
                5: "Version "+font_version,
                6: font_name+"-Regular", 16: font_name, 17: "Regular"}
    for rec in f["name"].names:
        if rec.nameID in name_map:
            rec.string = name_map[rec.nameID]

    report(0.88, "正在写入 TTF 文件…")
    f.save(out_path)
    report(1.0, "导出完成")
    return stats


class ElidedLabel(QLabel):
    """单行标签: 放不下时按右侧省略号截断。
    普通 QLabel 会把完整文本的宽度当成布局的最小宽度, 文字一变长就把窗口顶大,
    这里让它在空间不足时自动截断, 不再影响布局尺寸。"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        # 宽度 Ignored: 布局给多少就用多少, 不用文本長度参与最小宽度计算
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self):
        return QSize(0, super().sizeHint().height())

    def paintEvent(self, event):
        fm = self.fontMetrics()
        elided = fm.elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        qp = QPainter(self)
        qp.drawText(self.rect(), int(self.alignment()), elided)


def big_button(text):
    btn = QPushButton(text)
    btn.setMinimumHeight(44)
    btn.setFont(QFont("Microsoft YaHei", 10))
    # 收窄左右内边距: 默认边距让两字按钮宽 81px, 一排 6 个按钮会把窗口最小宽度顶得更大
    btn.setStyleSheet("QPushButton { padding-left: 6px; padding-right: 6px; }")
    # 点按钮不抢键盘焦点: 焦点留在画布上, 方向键 / +/- 接着就能用
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return btn


HELP_HTML = """
<h3 style="color:#1f4e79;">一、书写</h3>
<ul>
<li><b>选字</b>：左侧设有四张字符卡片，依次为「GB2312 汉字」「汉字标点」「半角 ASCII」「补充字符」。
灰色表示该字尚未书写，黑色表示已书写。可通过上方搜索框按字符查找；「GB2312 汉字」卡片可按字频排序，常用字排在前面。
「补充字符」卡片收录 GB2312 以外的常用字，以及假名、希腊文、俄文等字符，可在程序旁的 extra_chars.txt 中自行增删。</li>
<li><b>书写</b>：在右侧 2×2 的格子中使用鼠标或数位笔书写。
同一个字可多次书写，单击某一格即将其设为当前格（以红色边框标示）；保存时以当前格的内容为准。</li>
<li><b>修改</b>：「撤销」删除当前格的最后一笔，「清除」清空当前格，「全清」清空全部四格。
已书写的字被清空后，即恢复为未书写状态，导出时不包含该字。</li>
<li><b>笔画粗细</b>：拖动右侧滑块调整笔尖粗细，该设置对所有字符生效。</li>
<li><b>淡显底字</b>：勾选后在格内以淡色显示该字的楷体字形，供书写时参照；底字仅作参考，不写入导出字体。</li>
<li><b>拉丁字母</b>：当前字符为拉丁字母时，格子自动切换为四线三格。拖动右侧虚线可调整字宽，双击虚线恢复默认字宽。</li>
</ul>

<h3 style="color:#1f4e79;">二、调整位置与大小</h3>
<ul>
<li><b>移动</b>：方向键微调当前格内笔画的位置（Shift 为大步，Ctrl 为细调），Ctrl+0 复位。</li>
<li><b>单字缩放</b>：+ / - 缩放当前格内的笔画（Shift 为大步，Ctrl 为细调），Ctrl+Shift+0 复位。
缩放仅改变笔画位置，笔画粗细保持不变。</li>
<li><b>整体缩放</b>：通过「工具 → 整体缩放…」（Ctrl+G）将已书写的全部汉字统一缩放到格子的 50%～100%，
汉字标点与半角 ASCII 不参与。如需恢复，使用「工具 → 撤销整体缩放」。</li>
</ul>

<h3 style="color:#1f4e79;">三、保存与导出</h3>
<ul>
<li><b>保存</b>：书写、缩放、移动的结果先暂存于内存，状态栏显示「● 未落盘 N 字」。
点击底部「保存」或按 Ctrl+S 后，暂存的改动一次性写入工程文件。
底部「保存」按钮在保存后自动跳转到下一个字，Ctrl+S 则停留在当前字。</li>
<li><b>导出字体</b>：通过「文件 → 导出字体…」（Ctrl+E）设置字体名、版本与保存位置。
勾选「精简模式」时仅打包已书写的字；不勾选时以楷体字形兜底，未书写的字亦可正常显示。</li>
<li><b>工程文件</b>：通过「文件」菜单可新建（Ctrl+N）、打开（Ctrl+O）、另存为（Ctrl+Alt+S）工程文件。
关闭窗口或切换工程前，若存在未保存的改动，程序将提示确认。</li>
</ul>
"""

HELP_TIP = ("方向键：微调当前格位置（Shift 2.5%，Ctrl 0.1%）\n"
            "+ / -：缩放当前格（Shift 10%，Ctrl 1%）\n"
            "Ctrl+0：位置复位　Ctrl+Shift+0：缩放复位\n"
            "Ctrl+S：保存全部暂存改动　Ctrl+E：导出字体\n"
            "Ctrl+G：整体缩放所有已写的汉字\n"
            "完整说明见「帮助」菜单（F1）")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.resize(900, 600)      # 占位尺寸; 第一次显示时按屏幕大小再摆一次(_fit_initial_size)
        self._size_fitted = False
        self.saved_data = {}
        self.adv_data = {}         # 自定义拉丁字宽 {字符: em}(画布拖虚线得到)
        self._scale_undo = None    # 上一次整体缩放的 (逆变换记录, 缩放前的待落盘集合)
        # 写字/改字全部先暂存在内存里(saved_data), 只有按「保存」才一次性写进工程文件。
        # 下面两个集合记着"内存和工程文件不一样"的字, 状态栏据此显示「● 未落盘 N 字」。
        self._staged_writes = set()   # 内存里新写/改过, 还没写进工程文件的字
        self._staged_dels = set()     # 内存里删掉了, 工程文件里还留着的字
        self._disk_chars = set()      # 工程文件里现有的字
        self._saved_msg = ""          # 最近一次「保存」的状态栏提示(跳字后要补显示)
        self._load_project()
        self._update_title()       # 标题里带上当前工程文件名
        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget(); lout = QVBoxLayout(left)
        lout.setContentsMargins(4, 4, 4, 4)
        lout.setSpacing(4)
        left.setMinimumWidth(230)     # 占位: 标签栏建好后按它的实际宽度抬高(见下方)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索字符…")
        self.search.setMinimumHeight(30)
        self.search.textChanged.connect(self.filter_list)
        lout.addWidget(self.search)

        sort_row = QHBoxLayout()
        sort_row.addWidget(QLabel("排序:"))
        self.sort_combo = QComboBox()
        # 不要按最长条目计算宽度, 否则长文本"编码顺序（GB2312 区位）"会把左栏顶宽,
        # 导致整个窗口缩不下去; 按最短条目定宽, 窄窗口下长条目由下拉框自己截断
        self.sort_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.sort_combo.setMinimumContentsLength(4)
        self.sort_combo.addItems(["编码顺序（GB2312 区位）", "字频优先（常用字在前）"])
        self.sort_combo.setToolTip(
            "编码顺序：完全按 GB2312 区位表排列，便于与标准表逐格对照。\n"
            "字频优先：汉字按使用频率排列——\n"
            "　　　　　先写高频字，写到 1000 字即可覆盖日常文本约 92%。\n"
            "（排序只作用于「GB2312 汉字」卡片，标点卡和 ASCII 卡固定按编码顺序）")
        self.sort_combo.currentIndexChanged.connect(self.on_sort_changed)
        # 默认「字频优先」: 下拉框先摆好位置再连线, 避免初始化时白重建一遍表格
        self.sort_combo.blockSignals(True)
        self.sort_combo.setCurrentIndex(1 if DEFAULT_SORT_BY_FREQ else 0)
        self.sort_combo.blockSignals(False)
        sort_row.addWidget(self.sort_combo, stretch=1)
        lout.addLayout(sort_row)

        # 四张字符卡片做成选项卡(属性页样式): 单击左上角的卡片名切换,
        # 一次只显示一张, 不再上下堆叠抢走半屏高度。
        # 顺序: 汉字 → 汉字标点 → 半角 ASCII → 补充字符 (按使用频率从高到低)
        self.card_han = CharCard()
        self.card_punct = CharCard()
        self.card_ascii = CharCard()
        self.card_extra = CharCard()
        self.list_han = self.card_han.view
        self.list_punct = self.card_punct.view
        self.list_ascii = self.card_ascii.view
        self.list_extra = self.card_extra.view
        # 格子里已写的字画黑色、未写的画灰色: 数据源就是工程字典本身
        for v in (self.list_han, self.list_punct, self.list_ascii, self.list_extra):
            v.set_written_source(self.saved_data)
        self._fill_han(by_freq=DEFAULT_SORT_BY_FREQ)
        for ch in PUNCT_CHARS:
            self._add_item(self.list_punct, ch)
        for ch in ASCII_CHARS:
            self._add_item(self.list_ascii, ch)
        for ch in EXTRA_CHARS:
            self._add_item(self.list_extra, ch)
        self.tabs = QTabWidget()
        self.tabs.setTabPosition(QTabWidget.TabPosition.North)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.setFont(QFont("Microsoft YaHei", 9))
        # 四个标签挨在一起时糊成一团: 给标签文字前后各留 13px 空白(左右对称, 文字在标签里居中),
        # 相邻两个标签的文字之间就空出 26px, 不会紧挨着; 整排 319px, 左栏最窄 351px 放得下
        self.tabs.setStyleSheet("QTabBar::tab { padding: 2px 13px; }")
        self.tabs.addTab(self.card_han, "GB2312 汉字")
        self.tabs.addTab(self.card_punct, "汉字标点")
        self.tabs.addTab(self.card_ascii, "半角 ASCII")
        self.tabs.addTab(self.card_extra, "补充字符")
        self.tabs.setTabToolTip(0, "GB2312 全部 6763 个汉字：区16-55 一级 3755 + 区56-87 二级 3008。\n"
                                   "平假名、片假名、希腊文、俄文、拼音注音、制表符等符号区已不再列出")
        self.tabs.setTabToolTip(1, f"汉字标点共 {len(PUNCT_CHARS)} 个：GB2312 区1 标点/数学符号"
                                   f" + 区3 全角 ASCII（，！？：；（）等常用标点都在这一区）"
                                   f" + GB2312 以外常用标点 {len(PUNCT_EXTRA)} 个（— 破折号、· 间隔号等）。\n"
                                   "全角空格 U+3000 是空字形，格子里看不见，没有列入")
        self.tabs.setTabToolTip(2, "半角 ASCII 共 94 个（0x21-0x7E），不属于 GB2312 字符集，作附录单独一页")
        self.tabs.setTabToolTip(3, "GB2312 以外的常用字（人名用字为主），\n"
                                   "以及假名、希腊文、俄文等未列入其他卡片的字符。\n"
                                   "内容来自程序旁的 extra_chars.txt，可自行增减，重启生效")
        # 左栏最小宽度跟着标签栏走: 拖窄左栏时四个标签也不会被截断
        self.tabs.setMinimumWidth(self.tabs.tabBar().sizeHint().width() + 24)
        # 左栏本身也定死这个最小宽度 —— 否则分隔条能一直往左拖, 标签会被左栏裁掉右半截
        left.setMinimumWidth(self.tabs.minimumWidth() + 8)
        lout.addWidget(self.tabs, stretch=1)
        for v in (self.list_han, self.list_punct, self.list_ascii, self.list_extra):
            v.currentRowChanged.connect(
                lambda row, view=v: self.on_char_changed(view, row))
        self.tabs.currentChanged.connect(self.on_tab_changed)
        right = QWidget(); rout = QVBoxLayout(right)
        rout.setContentsMargins(4, 4, 4, 4)
        self.canvas = GlyphCanvas()
        rout.addWidget(self.canvas, stretch=1)
        self.canvas.nudgeRequested.connect(self.nudge_active)
        self.canvas.resetRequested.connect(self.reset_active_offset)
        self.canvas.scaleRequested.connect(self.scale_active)
        self.canvas.resetScaleRequested.connect(self.reset_active_scale)
        self.canvas.statusChanged.connect(self._refresh_status)
        self.canvas.set_adv_source(self.adv_data)
        self.canvas.advEdited.connect(self._adv_edited)
        slider_row = QHBoxLayout()
        slider_row.addWidget(QLabel("笔画粗细:"))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        # 范围 2-100: 2 已接近"细到极限"(再小受公式里 1.5 的常数项限制, 看不出差别);
        # 100 是全宽 0.36 em 的粗黑体级别, 再往上只会糊成一团黑块
        self.slider.setRange(2, 100); self.slider.setValue(DEFAULT_STROKE_WIDTH)
        self.slider.setMaximumWidth(180)
        self.slider.valueChanged.connect(self.canvas.set_stroke_width)
        self.slider_label = QLabel(str(DEFAULT_STROKE_WIDTH))
        self.slider.valueChanged.connect(lambda v: self.slider_label.setText(str(v)))
        slider_row.addWidget(self.slider); slider_row.addWidget(self.slider_label)
        self.ghost_cb = QCheckBox("淡显底字")
        self.ghost_cb.setChecked(True)
        self.ghost_cb.setToolTip("在格子里用淡色印出当前要写的字，照着笔画描——\n"
                                 "底字只作参考，不会写进导出的字体里。")
        self.ghost_cb.toggled.connect(self.canvas.set_show_ghost)
        slider_row.addWidget(self.ghost_cb)
        slider_row.addStretch()
        rout.addLayout(slider_row)
        # 字体名/版本不再常驻界面: 只在「导出字体」对话框里设置, 随导出的字体一起生效
        self.font_name = "HandFont"
        self.font_ver = "1.0"
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)          # 导出字体/帮助 移到菜单后剩 6 个按钮, 间距放宽
        self.btn_undo = big_button("撤销"); self.btn_undo.clicked.connect(
            lambda: self._act_on_canvas(self.canvas.undo_stroke))
        self.btn_clear = big_button("清除"); self.btn_clear.clicked.connect(
            lambda: self._act_on_canvas(self.canvas.clear_active))
        self.btn_clear_all = big_button("全清"); self.btn_clear_all.clicked.connect(
            lambda: self._act_on_canvas(self.canvas.clear_all))
        self.btn_prev = big_button("上一个"); self.btn_prev.clicked.connect(lambda: self._move(-1))
        self.btn_next = big_button("下一个"); self.btn_next.clicked.connect(lambda: self._move(1))
        self.btn_save = big_button("保存"); self.btn_save.clicked.connect(self.save_and_next)
        self.btn_save.setToolTip("把内存里暂存的改动一次性写入工程文件（Ctrl+S）。\n"
                                 "写字、缩放、移动后自动暂存在内存，点这里才真正落盘。\n"
                                 "保存后自动跳到下一个字。")
        for b in [self.btn_undo, self.btn_clear, self.btn_clear_all,
                  self.btn_prev, self.btn_next, self.btn_save]:
            btn_row.addWidget(b)
        rout.addLayout(btn_row)
        # 底部状态栏: 字数 + 当前字/微调提示, 空间不足时自动截断, 不撑大窗口
        self.info_label = ElidedLabel("已保存: 0 字")
        self.info_label.setFont(QFont("Microsoft YaHei", 9))
        self.info_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.info_label.setMinimumHeight(self.info_label.fontMetrics().height() + 2)
        rout.addWidget(self.info_label)
        splitter.addWidget(left); splitter.addWidget(right)
        splitter.setStretchFactor(0, 0); splitter.setStretchFactor(1, 1)
        # 左栏默认就停在最小宽度(标签栏实际宽度 + 边距, 当前 351), 启动即最窄, 再窄拖不动
        splitter.setSizes([left.minimumWidth(), 700])
        self.setCentralWidget(splitter)
        # 顶部菜单: 文件 / 工具 / 帮助。导出字体、帮助不再占按钮行
        mb = self.menuBar()
        m_file = mb.addMenu("文件(&F)")
        self.act_new = m_file.addAction("新建(&N)…", self.new_project)
        self.act_new.setShortcut("Ctrl+N")
        self.act_new.setStatusTip("新建一个空工程文件并切换过去")
        self.act_open = m_file.addAction("打开(&O)…", self.open_project)
        self.act_open.setShortcut("Ctrl+O")
        self.act_open.setStatusTip("打开一个已有的工程文件并切换过去")
        # 「保存」和底部按钮、Ctrl+S 是同一件事: 把内存里暂存的改动一次性写入工程文件
        self.act_save_proj = m_file.addAction("保存(&S)", self.save_current)
        self.act_save_proj.setShortcut("Ctrl+S")
        self.act_save_proj.setStatusTip("把内存里暂存的改动一次性写入工程文件（同底部「保存」按钮、Ctrl+S）")
        self.act_save_as = m_file.addAction("另存为(&A)…", self.save_project_as)
        self.act_save_as.setShortcut("Ctrl+Alt+S")
        self.act_save_as.setStatusTip("把当前工程复制成新文件并切换过去")
        m_file.addSeparator()
        self.act_export = m_file.addAction("导出字体(&E)…", self.export_ttf)
        self.act_export.setShortcut("Ctrl+E")
        self.act_export.setStatusTip("导出 TTF 字体文件（字体名和版本在导出窗口里设置）")
        tools = mb.addMenu("工具(&T)")
        self.act_scale_all = tools.addAction("整体缩放…", self.scale_all_glyphs)
        self.act_scale_all.setShortcut("Ctrl+G")
        self.act_scale_all.setStatusTip("把所有已写的汉字按格子百分比统一缩放（标点和 ASCII 不参与）")
        self.act_undo_scale = tools.addAction("撤销整体缩放", self.undo_scale_all)
        self.act_undo_scale.setEnabled(False)
        m_help = mb.addMenu("帮助(&H)")
        self.act_help = m_help.addAction("操作方法", self.show_help)
        self.act_help.setShortcut("F1")
        self.act_help.setStatusTip("查看操作方法与全部快捷键定义")
        self._suppress_canvas_focus = False   # 过滤自动跳字时用: 不把焦点从搜索框抢走
        # 卡片填充发生在画布创建之前, 这里把当前选中字补送到画布
        self.on_char_changed(self.list_han, self.list_han.currentRow())
        self._refresh_info()

    # ---------- 初始窗口大小 ----------
    def showEvent(self, event):
        super().showEvent(event)
        if not self._size_fitted:      # 只在第一次显示时摆一次, 之后用户拖多大就多大
            self._size_fitted = True
            self._fit_initial_size()

    def _fit_initial_size(self):
        """按屏幕定初始窗口大小。
        高度: 按物理像素封顶 690 —— 768 高的屏幕扣掉任务栏(约 40)和标题栏边框(约 38)正好装得下;
              125% / 150% 缩放的屏幕按缩放比例换算成逻辑像素, 任何缩放下都不会超出 768 高的屏幕。
        宽度: 跟着米字格走 —— 画布是 2×2 格, 让画布宽高相等(格子是正方形), 再加左栏和边框。"""
        scr = self.screen() or QApplication.primaryScreen()
        if scr is None:
            return
        dpr = scr.devicePixelRatio() or 1.0
        avail = scr.availableGeometry()               # 逻辑像素, 已扣掉任务栏
        sp = self.centralWidget()
        left_w = sp.sizes()[0]                        # 左栏(字符卡片)实际宽度
        # 画布以外的"框架": 高度含菜单栏/滑块行/按钮行/状态栏, 宽度含分隔条与边距
        chrome_h = self.height() - self.canvas.height()
        chrome_w = self.width() - self.canvas.width() - left_w
        h = int(min(690 / dpr, avail.height() - 24))  # 封顶 690 物理像素, 且不超过可用区域
        h = max(h, chrome_h + 200)                    # 至少让画布保住最小高度 200
        canvas_h = max(200, h - chrome_h)
        w = min(left_w + canvas_h + chrome_w, avail.width() - 24)
        self.resize(w, h)

    # ---------- 左侧四张字符卡片(选项卡切换) ----------
    def _add_item(self, view, ch):
        item = QListWidgetItem(ch)          # 只显示字符本身
        item.setData(Qt.ItemDataRole.UserRole, ch)
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        pos = gb2312_position(ch)
        if pos:
            # 码位与区位都放悬停提示, 不占格子; 便于和 GB2312 区位表逐格对照
            tip = f"{ch}   U+{ord(ch):04X}   GB2312 区{pos[0]:02d} 位{pos[1]:02d}"
            if ch in EXTRA_CHARS:
                # 假名、希腊文、俄文等本来在 GB2312 里, 但没列进四张卡片, 靠补充字符表收录
                tip += "（补充字符，见 extra_chars.txt）"
            item.setToolTip(tip)
        elif ord(ch) < 128:
            item.setToolTip(f"{ch}   U+{ord(ch):04X}   半角 ASCII（不属于 GB2312 字符集）")
        elif ch in PUNCT_EXTRA:
            item.setToolTip(f"{ch}   U+{ord(ch):04X}   常用标点（GB2312 里没有，补充收录）")
        else:
            item.setToolTip(f"{ch}   U+{ord(ch):04X}   GB2312 以外（补充字符，见 extra_chars.txt）")
        view.addItem(item)

    def _fill_han(self, by_freq):
        """重建汉字卡片的内容; by_freq=True 时汉字按使用频率排列"""
        v = self.list_han
        keep = None
        cur = v.currentItem()
        if cur is not None:
            keep = cur.data(Qt.ItemDataRole.UserRole)
        chars = gb2312_by_freq() if by_freq else GB2312_HANZI
        v.blockSignals(True)                 # 重建期间别触发选字回调
        v.setUpdatesEnabled(False)
        try:
            v.clear()
            for ch in chars:
                self._add_item(v, ch)
        finally:
            v.setUpdatesEnabled(True)
            v.blockSignals(False)
        # 卡片里全是汉字, 默认就落在第一行(字频优先时是"的", 编码顺序时是区16位1)
        row = chars.index(keep) if keep in chars else 0
        v.setCurrentRow(row)
        v.sync_grid()
        self.filter_list(self.search.text())  # 重建后重新套用当前搜索词

    def on_sort_changed(self, idx):
        self._fill_han(by_freq=(idx == 1))

    def _all_views(self):
        """四张卡片的表格, 顺序与选项卡一致(汉字 / 汉字标点 / 半角 ASCII / 补充字符)"""
        return (self.list_han, self.list_punct, self.list_ascii, self.list_extra)

    def _active_view(self):
        """当前所显示的那张卡片的表格 (选项卡切换后可见的那张)"""
        idx = self.tabs.currentIndex()
        views = self._all_views()
        return views[idx] if 0 <= idx < len(views) else self.list_han

    @staticmethod
    def _first_visible_row(view):
        """第一个没被搜索过滤掉的格子, 找不到返回 -1"""
        for i in range(view.count()):
            it = view.item(i)
            if it is not None and not it.isHidden():
                return i
        return -1

    def on_tab_changed(self, idx):
        """切到另一张卡片时, 把画布换到那张卡片当前选中的字符上"""
        views = self._all_views()
        if not (0 <= idx < len(views)):
            return
        view = views[idx]
        row = view.currentRow()
        if row < 0:
            # 这张卡片还没选过字: 落在第一个可见格上 (setCurrentRow 会触发 on_char_changed)
            row = self._first_visible_row(view)
            if row < 0:
                return
            view.setCurrentRow(row)
        else:
            self.on_char_changed(view, row)
        # 隐藏时算不出列宽, 显示后再排一次 10 列网格
        QTimer.singleShot(0, view.sync_grid)

    def filter_list(self, text):
        text = text.strip()
        for v in self._all_views():
            v.setUpdatesEnabled(False)       # 七千多项逐个显隐, 关掉重绘避免卡顿
            try:
                for i in range(v.count()):
                    item = v.item(i)
                    ch = item.data(Qt.ItemDataRole.UserRole)
                    item.setHidden(bool(text) and text not in ch)
            finally:
                v.setUpdatesEnabled(True)
        if not hasattr(self, "canvas") or not text:
            return                            # 初始化阶段还没有画布; 清空搜索时保持原位
        # 当前选中的格子可能被过滤掉了, 表格里会显得"一个都没选中";
        # 挪到第一个命中的格子, 本页没有命中就去别的卡片找
        view = self._active_view()
        cur = view.currentItem()
        if cur is not None and not cur.isHidden():
            return
        row = self._first_visible_row(view)
        if row >= 0:
            self._suppress_canvas_focus = True
            try:
                view.setCurrentRow(row)
            finally:
                self._suppress_canvas_focus = False
            return
        for i, other in enumerate(self._all_views()):     # 依次看其余几张卡片
            if other is view:
                continue
            row = self._first_visible_row(other)
            if row >= 0:
                self._suppress_canvas_focus = True
                try:
                    other.setCurrentRow(row)          # 触发 on_char_changed 换字
                    self.tabs.setCurrentIndex(i)
                finally:
                    self._suppress_canvas_focus = False
                return

    def on_char_changed(self, view, row):
        if row < 0:
            return
        item = view.item(row)
        if item is None:
            return
        ch = item.data(Qt.ItemDataRole.UserRole)
        if ch == self.canvas.current_char:
            self._refresh_info()
            self._focus_canvas()
            return
        self._sync_active()           # 当前字改到一半也先暂存进内存, 切走不丢
        # 每张卡片各自记住自己的选字位置, 切回来还停在原处;
        # 同时只有一张卡片可见, 所以不会出现两处同时高亮
        self.canvas.set_char(ch, self.saved_data.get(ch))
        self._refresh_info()
        self._focus_canvas()          # 切到哪个字, 画布就自动"选中", 不用再点一下

    def _focus_canvas(self):
        """把键盘焦点交给画布, 方向键 / +/- 直接作用在当前字上。
        搜索过滤引起的自动跳字不抢焦点(否则搜索框里后续的字符会打不进去);
        启动阶段窗口还没显示, 也不抢, 保持原来的初始焦点。"""
        if getattr(self, "_suppress_canvas_focus", False):
            return
        if not self.isVisible():
            return
        self.canvas.setFocus(Qt.FocusReason.OtherFocusReason)

    def _act_on_canvas(self, fn):
        """按钮触发的画布操作: 做完把键盘焦点还给画布"""
        fn()
        self.canvas.setFocus(Qt.FocusReason.OtherFocusReason)

    # ---------- 暂存与保存 ----------
    # 写字、撤销、清除、缩放、移动、整体缩放都只改内存里的字形(暂存),
    # 切字、搜索过滤不弹窗; 只有点「保存」(底部按钮 / 文件→保存 / Ctrl+S)
    # 才把全部暂存改动一次性写进工程文件。
    def _sync_active(self):
        """把画布上当前格的草稿并入内存(全自动暂存)。返回 True 表示内存有变化。
        内容没变就什么都不做 —— 不标记待落盘, 也不清掉整体缩放的撤销记录。"""
        ch = self.canvas.current_char
        cur = self.canvas.cells[self.canvas.active_cell]
        prev = self.saved_data.get(ch)
        if not cur:
            if prev is None:
                return False
            # 这一格被清空了: 这个字在内存里回到"未写"状态(自定义字宽也一并清掉)
            self._scale_undo = None
            self.saved_data.pop(ch, None)
            self.adv_data.pop(ch, None)
            self._staged_writes.discard(ch)
            if ch in self._disk_chars:
                self._staged_dels.add(ch)
            self._repaint_lists()
            return True
        if prev is not None and cur == prev:
            return False
        self._scale_undo = None          # 又改了字: 上一次整体缩放不再能整批撤销
        self.saved_data[ch] = [list(s) for s in cur]
        self._staged_writes.add(ch)
        self._staged_dels.discard(ch)
        self._repaint_lists()      # 这个字由灰变黑
        return True

    def _pending_count(self):
        """内存里和工程文件不一样的字数(待写入 + 待删除)"""
        n = len(self._staged_writes) + len(self._staged_dels)
        if self._canvas_dirty():
            ch = self.canvas.current_char
            if ch not in self._staged_writes and ch not in self._staged_dels:
                n += 1
        return n

    def save_current(self):
        """底部「保存」/ 菜单「文件→保存」/ Ctrl+S: 把内存里暂存的改动一次性写进工程文件。
        这里只管落盘, 不跳字(底部按钮跳字由 save_and_next 负责); 返回 True 表示内存与工程文件一致。"""
        self._sync_active()
        if self._pending_count() == 0:
            self._saved_msg = "没有需要保存的改动"
            self._flash(self._saved_msg)
            return True
        updated = removed = 0
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            # 只写暂存改动过的字: 其余字内存和工程文件本来就一致, 不用逐个打包比对
            updated, removed = self.store.flush_all(
                self.saved_data.items(), self.adv_data,
                changed=self._staged_writes | self._staged_dels)
            err = None
        except Exception as e:
            err = e
        finally:
            QApplication.restoreOverrideCursor()
        if err is not None:
            QMessageBox.warning(
                self, "保存失败",
                f"写入工程文件时出错，改动仍留在内存里，可以再点一次保存。\n{err}")
            return False
        self._staged_writes.clear()
        self._staged_dels.clear()
        self._disk_chars = set(self.saved_data)
        if self._scale_undo is not None:
            undo, pre, _saved = self._scale_undo
            self._scale_undo = (undo, pre, True)     # 撤销整体缩放时据此判断要不要重新记为待落盘
        parts = []
        if updated:
            parts.append(f"写入 {updated} 字")
        if removed:
            parts.append(f"删除 {removed} 字")
        self._refresh_info()
        self._saved_msg = (f"已保存到 {os.path.basename(self.project_path)}"
                           + (f"（{'，'.join(parts)}）" if parts else ""))
        self._flash(self._saved_msg)
        return True

    def save_and_next(self):
        """底部「保存」按钮: 落盘后跳到下一个字, 方便写完一个接着写下一个。
        菜单「文件 → 保存」和 Ctrl+S 只落盘、不跳字(备用的手动保存)。"""
        if not self.save_current():
            return
        self._move(1)                    # 跳到下一个字
        self._flash(self._saved_msg)     # 跳字会刷新状态栏, 把"已保存"的提示补回来

    def _flash(self, msg):
        """状态栏临时提示一句(不弹窗); 下次状态刷新会自然覆盖"""
        self.info_label.setText(f"{msg}　　{self.canvas.hint_text()}")
        self.info_label.setToolTip(HELP_TIP)

    def _load_project(self):
        """打开工程库; 首次运行(或旧版 JSON 还在)时自动迁移一次"""
        self.project_path = PROJECT_DB
        self.store = ProjectStore(PROJECT_DB)
        if self.store.count() == 0 and os.path.exists(PROJECT_FILE):
            self._migrate_from_json()
        self.saved_data.update(self.store.load())
        self.adv_data.update(self.store.load_adv())
        self._disk_chars = set(self.saved_data)     # 刚读进来, 内存与工程文件一致

    def _migrate_from_json(self):
        """旧版 handfont_project.json → 新的单字存储。
        成功后把 JSON 改名成 .json.bak 留在原处当备份, 不删用户数据。"""
        try:
            with open(PROJECT_FILE, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except Exception as e:
            print("读取旧工程失败, 跳过迁移:", e)
            return
        items = [(ch, [[tuple(pt) for pt in s] for s in v]) for ch, v in data.items()]
        dlg = QProgressDialog("正在把旧工程迁移到新格式（只做一次）…", None, 0, len(items), self)
        dlg.setWindowTitle("迁移工程")
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setMinimumDuration(0)
        dlg.setCancelButton(None)
        dlg.show()

        def report(done, total):
            dlg.setValue(done)
            QApplication.processEvents()

        try:
            self.store.put_many(items, report)
        except Exception as e:
            dlg.close()
            QMessageBox.warning(self, "迁移失败",
                                f"旧工程导入失败，原 handfont_project.json 未改动。\n{e}")
            return
        dlg.close()
        try:
            os.replace(PROJECT_FILE, PROJECT_FILE + ".bak")   # 原子改名, 不会丢文件
        except OSError as e:
            print("旧 JSON 改名失败(不影响使用):", e)

    # ---------- 工程文件: 新建 / 打开 / 另存为 ----------
    # 「保存」不在这里: 它和底部按钮、Ctrl+S 是同一件事(把暂存改动一次性落盘, 走 save_current)
    def _update_title(self):
        """标题栏带上当前工程文件名, 切换工程后一眼能看出在编辑哪个项目"""
        name = os.path.basename(self.project_path) if getattr(self, "project_path", "") else ""
        base = "HandFont - 手写字体生成器 v2.0"
        self.setWindowTitle(f"{base} - {name}" if name else base)

    def _ask_project_path(self, title, default_name, save=True):
        """选工程文件路径(.db)。save=True 用于新建/另存为(可输入新文件名),
        False 用于打开(只能选已有文件)。返回绝对路径, 取消返回 None"""
        folder = os.path.dirname(self.project_path)
        dlg = QFileDialog(self, title, folder, "HandFont 工程 (*.db)")
        dlg.setAcceptMode(QFileDialog.AcceptMode.AcceptSave if save
                          else QFileDialog.AcceptMode.AcceptOpen)
        if save:
            dlg.setDefaultSuffix("db")
            dlg.selectFile(os.path.join(folder, default_name))
        dlg.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dlg.setLabelText(QFileDialog.DialogLabel.LookIn, "查找范围(&I)：")
        dlg.setLabelText(QFileDialog.DialogLabel.FileName, "文件名(&N)：")
        dlg.setLabelText(QFileDialog.DialogLabel.FileType, "文件类型(&T)：")
        if not _qt_exec(dlg):
            return None
        files = dlg.selectedFiles()
        return os.path.abspath(files[0]) if files else None

    def _create_project_store(self, path, data, adv_map):
        """在 path 建一个工程库并把 data 写进去。同名文件先删掉(调用方已确认覆盖),
        WAL 的 -wal/-shm 也一并删, 免得旧数据残留。"""
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(path + suffix):
                os.remove(path + suffix)
        store = ProjectStore(path)
        try:
            store.flush_all(data.items(), adv_map)
        except Exception:
            store.close()
            raise
        return store

    def _adopt_project(self, store, path, data, adv_map):
        """换到另一个工程: 关旧库, 换数据, 画布/列表/标题/状态栏一起刷新"""
        self.store.close()
        self.store = store
        self.project_path = path
        self.saved_data.clear()            # 原地清空, 画布引用的 adv_data 字典不换对象
        self.saved_data.update(data)
        self.adv_data.clear()
        self.adv_data.update(adv_map)
        self._scale_undo = None
        self._staged_writes.clear()        # 换工程: 内存就是新文件里的内容, 没有待落盘的改动
        self._staged_dels.clear()
        self._disk_chars = set(self.saved_data)
        ch = self.canvas.current_char
        self.canvas.set_char(ch, self.saved_data.get(ch))
        self._repaint_lists()
        self._refresh_info()
        self._update_title()
        self._focus_canvas()

    def new_project(self):
        """文件→新建: 选个位置建一个空工程并切过去。"""
        if not self._confirm_unsaved("新建工程后这些改动会丢失。"):
            return
        path = self._ask_project_path("新建工程", "新项目.db")
        if not path:
            return
        if os.path.abspath(path) == os.path.abspath(self.project_path):
            QMessageBox.warning(
                self, "新建工程",
                "不能把新工程建在当前正在编辑的工程文件上。\n"
                "请换个文件名或位置；想保留当前工程的话，先用「另存为」备份一份。")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            new_store, err = self._create_project_store(path, {}, {}), None
        except Exception as e:
            new_store, err = None, e
        finally:
            QApplication.restoreOverrideCursor()
        if err is not None:
            QMessageBox.warning(self, "新建工程失败", f"无法创建工程文件。\n{err}")
            return
        self._adopt_project(new_store, path, {}, {})
        self._flash(f"已新建工程 {os.path.basename(path)}")

    def open_project(self):
        """文件→打开: 选一个已有的工程文件(.db)并切换过去。"""
        if not self._confirm_unsaved("打开别的工程后这些改动会丢失。"):
            return
        path = self._ask_project_path("打开工程", "", save=False)
        if not path:
            return
        if os.path.abspath(path) == os.path.abspath(self.project_path):
            return                      # 已经在这个工程里, 不用重新载入
        if not os.path.exists(path) or not _is_project_db(path):
            QMessageBox.warning(self, "打开工程失败",
                                f"这不是 HandFont 的工程文件（里面没有字形表）。\n{path}")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            store = ProjectStore(path)
            try:
                data, adv = store.load(), store.load_adv()
            except Exception:
                store.close()
                raise
            err = None
        except Exception as e:
            store, err = None, e
        finally:
            QApplication.restoreOverrideCursor()
        if err is not None:
            QMessageBox.warning(self, "打开工程失败", f"读取工程文件出错。\n{err}")
            return
        self._adopt_project(store, path, data, adv)
        self._flash(f"已打开工程 {os.path.basename(path)}")

    def save_project_as(self):
        """文件→另存为: 把当前工程(含内存里暂存的改动)复制成新文件并切过去继续编辑。"""
        self._sync_active()             # 当前格刚写的笔画也一并写进新文件
        path = self._ask_project_path("工程另存为", os.path.basename(self.project_path))
        if not path:
            return
        if os.path.abspath(path) == os.path.abspath(self.project_path):
            self.save_current()         # 选的还是当前工程文件: 等同于「保存」
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            new_store, err = self._create_project_store(
                path, self.saved_data, self.adv_data), None
        except Exception as e:
            new_store, err = None, e
        finally:
            QApplication.restoreOverrideCursor()
        if err is not None:
            QMessageBox.warning(self, "另存为失败", f"无法写入新工程文件。\n{err}")
            return
        self._adopt_project(new_store, path, dict(self.saved_data), dict(self.adv_data))
        self._flash(f"已另存为 {os.path.basename(path)}")

    def _adv_edited(self, ch):
        """画布上的字宽虚线拖完了/双击复位了: 先暂存在内存, 等「保存」时一起落盘。
        还没写过的字也留在内存里, 写完保存时随笔画一起写进库。"""
        if ch in self.saved_data:
            self._staged_writes.add(ch)
        self._refresh_status()

    def closeEvent(self, event):
        if not self._confirm_unsaved("关闭窗口后这些改动会丢失。"):
            event.ignore()          # 用户选择取消: 不关
            return
        self.store.close()
        super().closeEvent(event)

    def _refresh_status(self):
        """底部状态栏: 已写字数 + 未落盘提示 + 当前字/微调提示(提示原在画布顶部, 会挡住米字格)"""
        self._sync_active()          # 先把画布草稿并进内存, 未落盘字数才准
        act = getattr(self, "act_undo_scale", None)
        if act is not None:          # 改了字之后, 整体缩放的撤销项就作废了
            act.setEnabled(self._scale_undo is not None)
        n = self._pending_count()
        mark = f"　　● 未落盘 {n} 字" if n else ""
        self.info_label.setText(
            f"已写: {len(self.saved_data)} 字{mark}　　{self.canvas.hint_text()}")
        self.info_label.setToolTip(HELP_TIP)

    def _repaint_lists(self):
        """保存状态变了, 让四张卡片的格子重画一遍 (格子黑白取决于 saved_data)"""
        for v in self._all_views():
            v.viewport().update()

    def _refresh_info(self):
        self._refresh_status()
        self.act_undo_scale.setEnabled(self._scale_undo is not None)   # 有记录才能撤销
        # 汉字卡片: 一二级分区进度, 一眼看出还差多少
        cov = gb2312_coverage(self.saved_data)
        done = sum(v[0] for v in cov.values())
        total = sum(v[1] for v in cov.values())
        l1 = cov["一级汉字"]; l2 = cov["二级汉字"]
        self.card_han.prog.setText(
            f"已写 {done}/{total}（{done * 100.0 / total:.1f}%）\n"
            f"一级 {l1[0]}/{l1[1]}　二级 {l2[0]}/{l2[1]}")
        # 汉字标点卡片: 进度 (近 200 个, 缺的逐个列会撑爆左栏, 只报个数)
        n_punct = sum(1 for c in PUNCT_CHARS if c in self.saved_data)
        n_px = sum(1 for c in PUNCT_EXTRA if c in self.saved_data)
        self.card_punct.prog.setText(
            f"已写 {n_punct}/{len(PUNCT_CHARS)}（{n_punct * 100.0 / len(PUNCT_CHARS):.1f}%）\n"
            f"GB2312 以外标点 {n_px}/{len(PUNCT_EXTRA)}")
        # 半角 ASCII 卡片: 进度 + 还缺哪几个
        n_ascii = sum(1 for c in ASCII_CHARS if c in self.saved_data)
        miss = [c for c in ASCII_CHARS if c not in self.saved_data]
        tail = f"　缺 {len(miss)} 个：{''.join(miss)}" if miss else "　已写全"
        self.card_ascii.prog.setText(f"已写 {n_ascii}/{len(ASCII_CHARS)}{tail}")
        # 补充字符卡片: 进度 + 加字提示(总量是几十上百个, 缺的不逐个列, 会撑爆左栏)
        if EXTRA_CHARS:
            n_extra = sum(1 for c in EXTRA_CHARS if c in self.saved_data)
            self.card_extra.prog.setText(
                f"已写 {n_extra}/{len(EXTRA_CHARS)}　"
                f"（来自 extra_chars.txt，可自行增减）")
        else:
            self.card_extra.prog.setText(
                "补充字符表为空\n在程序目录放 extra_chars.txt 后重启")

    def _move(self, delta):
        view = self._active_view()
        row = view.currentRow()
        if 0 <= row+delta < view.count():
            view.setCurrentRow(row+delta)

    # ---------- 微调 / 缩放 ----------
    # 和写字一样: 这些操作只改画布上的笔画, 随后由 _sync_active 暂存进内存,
    # 要按「保存」(Ctrl+S) 才写进工程库。
    def _canvas_dirty(self):
        """画布上当前格的草稿有没有还没并进内存存档(正常为 False, 由 _sync_active 兜底)。"""
        ch = self.canvas.current_char
        cur = self.canvas.cells[self.canvas.active_cell]
        if not cur:
            return False
        saved = self.saved_data.get(ch)
        if not saved:
            return True
        return cur != saved

    def nudge_active(self, dx, dy):
        return self.canvas.nudge_active_cell(dx, dy) is not None

    def reset_active_offset(self):
        return self.canvas.reset_active_offset() is not None

    def scale_active(self, factor):
        return self.canvas.scale_active_cell(factor) is not None

    def reset_active_scale(self):
        return self.canvas.reset_active_scale() is not None

    # ---------- 整体缩放(所有已写的汉字) ----------
    # 和写字、单字缩放一样只改内存, 随「保存」一起落盘。
    # 汉字标点和拉丁字符都不参与; 改完可整批撤销一次(菜单「工具 → 撤销整体缩放」)。
    def _build_scale_all_dlg(self, n_han, n_other):
        """搭「整体缩放已写的字」弹窗(标题即此), 返回 (对话框, 比例输入框, 墨迹勾选框)"""
        dlg = QDialog(self)
        dlg.setWindowTitle("整体缩放已写的字")
        lay = QVBoxLayout(dlg)
        desc = (f"将作用于已写的 {n_han} 个汉字"
                + (f"，另有 {n_other} 个标点、拉丁字符等其他字符不参与" if n_other else "")
                + "。\n每个字按自身大小等比缩放，较大的一边撑到目标比例，另一边自动居中；\n"
                  "只改笔画位置，笔画粗细不变。")
        tip = QLabel(desc)
        tip.setWordWrap(True)
        lay.addWidget(tip)
        row = QHBoxLayout()
        row.addWidget(QLabel("目标比例:"))
        spin = QSpinBox()
        spin.setRange(50, 100)
        spin.setValue(100)
        spin.setSuffix(" %")
        spin.setMinimumWidth(80)
        row.addWidget(spin)
        for v in (100, 95, 90, 85, 80):
            b = QPushButton(f"{v}%")
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda _=False, val=v: spin.setValue(val))
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        ink_cb = QCheckBox("按实际墨迹计算（含笔尖粗细，100% 时墨迹正好贴格线）")
        ink_cb.setChecked(True)
        lay.addWidget(ink_cb)
        btns = QHBoxLayout()
        btns.addStretch()
        ok = QPushButton("确定")
        ok.setDefault(True)
        cancel = QPushButton("取消")
        ok.clicked.connect(dlg.accept)
        cancel.clicked.connect(dlg.reject)
        btns.addWidget(ok)
        btns.addWidget(cancel)
        lay.addLayout(btns)
        return dlg, spin, ink_cb

    def _ask_scale_all(self, n_han, n_other):
        """弹窗问目标比例和墨迹口径。返回 (比例 0~1, 是否含笔尖粗细), 取消返回 (None, None)"""
        dlg, spin, ink_cb = self._build_scale_all_dlg(n_han, n_other)
        if not _qt_exec(dlg):        # Accepted = 1, Rejected = 0
            return None, None
        return spin.value() / 100.0, ink_cb.isChecked()

    def _after_scale_change(self):
        """整体缩放/撤销之后: 画布重载当前字, 列表和状态栏跟着刷新"""
        ch = self.canvas.current_char
        self.canvas.set_char(ch, self.saved_data.get(ch))
        self._repaint_lists()
        self._refresh_info()
        self._focus_canvas()

    def scale_all_glyphs(self):
        """菜单「工具 → 整体缩放…」: 已写的汉字统一缩放到指定占格比例(只改内存)。
        只作用于汉字(is_han_char): 标点本来就该待在格子角落, 拉丁字符走四线三格,
        假名、希腊文、俄文等符号也一样 —— 否则 。、 这类小符号会被"撑满格子"放大并挪到格子正中间。"""
        self._sync_active()              # 当前格刚写的笔画也并入内存, 一起参与缩放
        if not self.saved_data:
            QMessageBox.information(self, "整体缩放", "还没有写任何字，先写几个字再来整体缩放。")
            return
        han = [ch for ch in self.saved_data if is_han_char(ch)]
        n_other = len(self.saved_data) - len(han)
        if not han:
            QMessageBox.information(self, "整体缩放",
                                    "已写的只有标点和拉丁字符，它们不参与整体缩放。")
            return
        pct, ink = self._ask_scale_all(len(han), n_other)
        if pct is None:
            return
        width_max = self.slider.value()      # 按当前「笔画粗细」算笔尖半径, 和导出口径一致
        undo, skipped = [], 0
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for ch in han:
                res = scale_strokes_to_fill(self.saved_data[ch], pct, width_max, ink)
                if res is None:
                    skipped += 1
                    continue
                new, s, cx, cy, _r = res
                self.saved_data[ch] = new
                undo.append((ch, s, cx, cy))
        finally:
            QApplication.restoreOverrideCursor()
        if not undo:
            QMessageBox.information(self, "整体缩放", "这些字的笔画太少，没法缩放。")
            return
        pre_staged = set(self._staged_writes)   # 撤销时据此还原"待落盘"状态
        self._staged_writes.update(ch for ch, *_ in undo)
        # 第三项: 缩放之后有没有点过「保存」。点过的话工程文件里已是缩放后的字形,
        # 撤销后这些字又和文件不一样了, 要重新记为待落盘。
        self._scale_undo = (undo, pre_staged, False)
        self._after_scale_change()
        msg = (f"已把 {len(undo)} 个汉字整体缩放为 {pct * 100:.0f}%"
               + ("（含笔尖粗细）" if ink else "（按中心线）"))
        if skipped:
            msg += f"，{skipped} 个退化字形跳过"
        if n_other:
            msg += f"；标点、拉丁字符等其他字符 {n_other} 个未参与"
        QMessageBox.information(self, "整体缩放完成",
                                msg + "。\n改动先暂存在内存，点「保存」（Ctrl+S）后写入工程文件。\n"
                                      "改错了可以用菜单「工具 → 撤销整体缩放」退回。")

    def undo_scale_all(self):
        """菜单「工具 → 撤销整体缩放」: 用逆变换把整批字形退回原样(只改内存, 随保存落盘)。"""
        if not self._scale_undo:
            return
        undo, pre_staged, saved = self._scale_undo
        restored = []
        for ch, s, cx, cy in undo:
            cur = self.saved_data.get(ch)
            if cur is None:
                continue
            restored.append((ch, [
                [(cx + (p[0] - 0.5) / s, cy + (p[1] - 0.5) / s, p[2]) for p in st]
                for st in cur]))
        for ch, strokes in restored:
            self.saved_data[ch] = strokes
        # 没保存过: 工程文件里还是缩放前的字形, 撤销后正好和它一致 → 待落盘状态退回缩放前;
        # 保存过: 文件里已是缩放后的字形 → 撤销后的这些字都成了待落盘。
        self._staged_writes = {ch for ch, _ in restored} if saved else set(pre_staged)
        self._scale_undo = None
        self._after_scale_change()
        self._flash(f"已撤销上一次整体缩放（{len(restored)} 字）")

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_S and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.save_current()
        else:
            # 方向键由画布自己处理(需要画布有焦点); 这里不再重复处理,
            # 免得在左侧列表里按方向键时误挪字符
            super().keyPressEvent(event)

    def show_help(self):
        """帮助对话框: 常用操作速查"""
        dlg = QDialog(self)
        dlg.setWindowTitle("帮助 - 操作方法")
        dlg.resize(620, 660)
        lay = QVBoxLayout(dlg)
        browser = QTextBrowser(dlg)
        browser.setHtml(HELP_HTML)
        browser.setFont(QFont("Microsoft YaHei", 10))
        browser.setStyleSheet("QTextBrowser { background:#ffffff; color:#1a1a1a; }")
        lay.addWidget(browser)
        row = QHBoxLayout()
        row.addStretch()
        ok = QPushButton("知道了")
        ok.setMinimumHeight(32)
        ok.clicked.connect(dlg.accept)
        row.addWidget(ok)
        lay.addLayout(row)
        _qt_exec(dlg)

    def _confirm_unsaved(self, consequence="直接导出字体不会包含这些改动。"):
        """内存里有暂存改动还没落盘时问一句(保存 / 放弃 / 取消)。返回 True 表示可以继续。
        consequence 说明"不保存继续会怎样", 用来拼提示文字。"""
        self._sync_active()
        n = self._pending_count()
        if not n:
            return True
        ret = QMessageBox.question(
            self, "有未保存的改动",
            f"有 {n} 个字的改动还没保存到工程文件。\n"
            f"{consequence}\n\n要先保存吗？",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save)
        if ret == QMessageBox.StandardButton.Cancel:
            return False
        if ret == QMessageBox.StandardButton.Save:
            return self.save_current()
        return True

    def export_ttf(self):
        if not self.saved_data:
            QMessageBox.warning(self, "提示", "还没有保存任何字")
            return
        if not self._confirm_unsaved("直接导出字体不会包含这些改动。"):
            return
        dlg = QFileDialog(self, "导出 TTF", f"{self.font_name or 'HandFont'}.ttf",
                          "TTF 字体 (*.ttf)")
        dlg.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dlg.setDefaultSuffix("ttf")
        dlg.setOption(QFileDialog.Option.DontUseNativeDialog, True)   # 才能塞进勾选框
        # Qt 官方的 qtbase_zh_CN 翻译漏了这几条, 自绘对话框里会露出英文, 手工补上
        dlg.setLabelText(QFileDialog.DialogLabel.LookIn, "查找范围(&I)：")
        dlg.setLabelText(QFileDialog.DialogLabel.FileName, "文件名(&N)：")
        dlg.setLabelText(QFileDialog.DialogLabel.FileType, "文件类型(&T)：")
        # 字体名/版本: 从主界面搬到这里, 导出时才填, 写进 TTF 内部并作为下次的默认值
        info = QWidget(dlg)
        il = QHBoxLayout(info)
        il.setContentsMargins(0, 0, 0, 0)
        il.addWidget(QLabel("字体名:"))
        name_edit = QLineEdit(self.font_name)
        name_edit.setMaximumWidth(150)
        il.addWidget(name_edit)
        il.addWidget(QLabel("版本:"))
        ver_edit = QLineEdit(self.font_ver)
        ver_edit.setMaximumWidth(60)
        il.addWidget(ver_edit)
        il.addStretch()
        info.setToolTip("字体名和版本号会写进 TTF 内部（字体名称、版本），下次导出沿用这次填写的值。")
        slim_cb = QCheckBox("精简模式（仅包含写过的字）")
        slim_cb.setChecked(DEFAULT_SLIM_EXPORT)   # 默认勾选: 只导出已写的字
        slim_cb.setToolTip(
            "勾选：只打包你写过的字，体积约几百 KB，缩小约 40 倍。\n"
            "　　　没写过的字在文档里会显示为空白缺字。\n"
            "不勾选：保留楷体模板的全部字形做兜底，体积约 12 MB。")
        # 必须整行跨列放, 不能只占第 0 列: QFileDialog 的网格里第 0 列是标签列,
        # 只占一格会把标签列撑到和输入框一样宽, "文件名""文件类型"后面就空出一大截
        lay = dlg.layout()
        row = lay.rowCount()
        lay.addWidget(info, row, 0, 1, 3)
        lay.addWidget(slim_cb, row + 1, 0, 1, 3)
        if not _qt_exec(dlg):
            return
        files = dlg.selectedFiles()
        if not files:
            return
        # 记下这次填的字体名/版本, 下次导出自动带出来
        self.font_name = name_edit.text().strip() or "HandFont"
        self.font_ver = ver_edit.text().strip() or "1.0"
        self._export_to(files[0], slim_cb.isChecked())

    def _export_to(self, path, slim):
        total = len(self.saved_data)
        dlg = QProgressDialog("准备导出…", "取消", 0, 100, self)
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setWindowTitle("导出 TTF")
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setValue(0)
        dlg.show()

        class _Cancelled(Exception):
            pass

        def cb(frac, msg):
            QApplication.processEvents()
            if dlg.wasCanceled():
                raise _Cancelled()
            dlg.setValue(int(frac * 100))
            dlg.setLabelText(msg)
            QApplication.processEvents()

        stats = None
        try:
            stats = build_ttf(self.saved_data, path,
                              self.font_name or 'HandFont',
                              self.font_ver or '1.0',
                              progress_cb=cb, slim=slim,
                              stroke_width=self.canvas.stroke_width_max,
                              outline_cache=self.store,
                              adv_map={ch: v for ch, v in self.adv_data.items()
                                       if is_latin_char(ch)})
        except _Cancelled:
            dlg.close()
            try:
                if os.path.exists(path):
                    os.remove(path)   # 清掉半截文件
            except Exception:
                pass
            QMessageBox.information(self, "已取消", "导出已取消，未生成字体文件。")
            return
        except Exception as e:
            dlg.close()
            # 导出中途失败时 out_path 里只剩模板副本, 删掉避免误以为导出成功
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass
            QMessageBox.critical(self, "导出失败", str(e))
            return
        dlg.setValue(100)
        dlg.close()
        try:
            mb = os.path.getsize(path) / 1048576.0
            size_txt = f"{mb:.2f} MB" if mb >= 1 else f"{os.path.getsize(path)/1024:.0f} KB"
        except OSError:
            size_txt = "?"
        mode_txt = "精简模式，仅含写过的字" if slim else "含楷体兜底字形"
        # 第一次(或改过粗细之后)要把所有轮廓现算一遍, 之后直接从缓存取, 快几十倍
        hint = ""
        if stats and stats["computed"] >= 200:
            hint = (f"\n\n本次为 {stats['computed']} 个字计算了轮廓并已缓存，"
                    f"字形和粗细不变的话下次导出只需几秒。")
        QMessageBox.information(self, "完成",
            f"已导出 {total} 个字符（{mode_txt}）\n文件大小: {size_txt}\n{path}{hint}")


def _qt_exec(obj):
    """Qt6 是 exec(), Qt5(PySide2) 是 exec_()。PySide6 里 exec_ 只是弃用别名,
    所以优先用 exec, 没有再退回 exec_。"""
    if hasattr(obj, "exec"):
        return obj.exec()
    return obj.exec_()


def _qt_translations_path():
    """Qt 内置翻译目录: Qt6 是 QLibraryInfo.path(...), Qt5 是 QLibraryInfo.location(...)"""
    if hasattr(QLibraryInfo, "path") and hasattr(QLibraryInfo, "LibraryPath"):
        return QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    return QLibraryInfo.location(QLibraryInfo.TranslationsPath)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    # 窗口/任务栏图标: app.ico 是唯一的图标源, 打包时会被打进资源目录, 源码运行时读旁边的
    _p = os.path.join(_res_dir(), "app.ico")
    if os.path.exists(_p):
        app.setWindowIcon(QIcon(_p))
    # Qt 自带对话框(比如关掉原生样式后自绘的"导出 TTF"保存框)的内置文字
    # ——Save / Cancel / File name 等——默认只有英文, 必须显式装上 Qt 的中文翻译才显示中文
    _tr = QTranslator(app)
    _tr_dir = _qt_translations_path()
    if _tr.load("qtbase_zh_CN", _tr_dir):
        app.installTranslator(_tr)
    win = MainWindow()
    win.show()
    sys.exit(_qt_exec(app))