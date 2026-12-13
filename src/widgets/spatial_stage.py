"""三维声像的三个正交视图：正视、侧视、顶视。

正交视图的意义：每个视图只承担两个轴，屏幕位移与参数位移成正比，
鼠标不会"飘"。三个视图共享同一组 (x, y, z)，任一视图拖动后另外两个
同步更新。

- 正视：横轴左右 ``x``，纵轴高度 ``z``
- 侧视：横轴前后 ``y``（右=前），纵轴高度 ``z``
- 顶视：横轴左右 ``x``，纵轴前后 ``y``（上=前）

纯 QPainter 线稿，不用位图素材：随主题色与 DPI 清晰，打包体积不变。
渲染依据见 ``steps/audio_utils/spatial.py``（只做电平、延迟与频谱倾斜）。
"""

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QSizePolicy, QWidget

from ..ui_theme import FONT_AUX, FONT_FAMILY

_BORDER = QColor("#e4e4ea")
_CARD = QColor("#fcfcfd")
_EDGE = QColor("#c9c9d2")
_GUIDE = QColor("#dcdce4")
_TEXT = QColor("#9a9aa4")
_HEAD = QColor("#b9b9c4")

SNAP_ANGLE = 15.0   # 左右吸附步进（度）
SNAP_PLANE = 0.25   # 前后 / 高度吸附步进
STEP_FINE = 0.01    # 方向键步进（相对 1.0）
STEP_COARSE = 0.05  # Shift + 方向键

VIEW_FRONT, VIEW_SIDE, VIEW_TOP = "front", "side", "top"


def _clamp(value):
    return max(-1.0, min(1.0, float(value)))


def _snap(value, step):
    return round(round(value / step) * step, 4)


class SpatialStage(QWidget):
    """三视图声源位置编辑控件。"""

    value_changed = pyqtSignal(float, float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._x = 0.0
        self._y = 0.0
        self._z = 0.0
        self._active = VIEW_TOP
        self._drag_view = None
        self.setFixedHeight(206)
        self.setMinimumWidth(360)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setToolTip(
            "在任一视图内拖动：该视图的横轴与纵轴同时改变，另外两个视图同步。\n"
            "滚轮：高度；方向键：精细微调（Shift 更大步）；按 0 回正中。\n"
            "默认吸附 15° / 25%，按住 Alt 可自由拖动。")

    # ---------- 对外接口 ----------
    def values(self):
        return self._x, self._y, self._z

    def set_values(self, x, y, z, notify=False):
        new = (_clamp(x), _clamp(y), _clamp(z))
        changed = new != (self._x, self._y, self._z)
        self._x, self._y, self._z = new
        if changed:
            self.update()
            if notify:
                self.value_changed.emit(*new)

    def nudge(self, dx=0.0, dy=0.0, dz=0.0):
        self.set_values(self._x + dx, self._y + dy, self._z + dz, notify=True)

    # ---------- 布局 ----------
    def _card_rects(self):
        gap = 8
        width = (self.width() - gap * 2) / 3.0
        height = self.height()
        return {
            VIEW_FRONT: QRectF(0, 0, width, height),
            VIEW_SIDE: QRectF(width + gap, 0, width, height),
            VIEW_TOP: QRectF((width + gap) * 2, 0, width, height),
        }

    @staticmethod
    def _unit(rect):
        return max(18.0, min(rect.width(), rect.height()) * 0.30)

    def _project(self, rect, view, x, y, z):
        """把三维坐标投影到某个视图的屏幕坐标。"""
        unit = self._unit(rect)
        cx, cy = rect.center().x(), rect.center().y() + 2
        if view == VIEW_FRONT:
            return QPointF(cx + x * unit, cy - z * unit)
        if view == VIEW_SIDE:
            return QPointF(cx + y * unit, cy - z * unit)
        return QPointF(cx + x * unit, cy - y * unit)

    # ---------- 绘制 ----------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for view, rect in self._card_rects().items():
            self._draw_card(painter, rect, view, view != self._active)
            self._draw_head(painter, rect, view)
            self._draw_axes(painter, rect, view)
            self._draw_marker(painter, rect, view)

    def _draw_card(self, painter, rect, view, dim):
        painter.setPen(QPen(_BORDER, 1))
        painter.setBrush(_CARD if not dim else QColor("#fafafc"))
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        font = QFont(FONT_FAMILY)
        font.setPixelSize(FONT_AUX)
        painter.setFont(font)
        painter.setPen(_TEXT if not dim else QColor("#b4b4bd"))
        label = {VIEW_FRONT: "正视", VIEW_SIDE: "侧视", VIEW_TOP: "顶视"}[view]
        painter.drawText(rect.adjusted(8, 6, -8, 0), Qt.AlignmentFlag.AlignLeft, label)

    def _draw_head(self, painter, rect, view):
        unit = self._unit(rect) * 1.15
        cx = rect.center().x()
        cy = rect.center().y() + 2
        painter.setPen(QPen(_HEAD, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)

        if view == VIEW_FRONT:
            self._head_front(painter, cx, cy, unit)
        elif view == VIEW_SIDE:
            self._head_side(painter, cx, cy, unit)
        else:
            self._head_top(painter, rect)

    def _head_front(self, painter, cx, cy, unit):
        """正面：颅顶椭圆 + 下颌收拢到下巴，两侧耳廓各一段弧。"""
        w, h = unit * 0.30, unit * 0.34
        painter.drawEllipse(QPointF(cx, cy - unit * 0.10), w, h)
        for sign in (-1, 1):
            jaw = QPainterPath()
            jaw.moveTo(cx + sign * w * 0.98, cy + unit * 0.04)
            jaw.cubicTo(cx + sign * w * 0.98, cy + unit * 0.26,
                        cx + sign * w * 0.55, cy + unit * 0.40,
                        cx, cy + unit * 0.42)
            painter.drawPath(jaw)
            ear = QPainterPath()
            ear.moveTo(cx + sign * w, cy - unit * 0.06)
            ear.cubicTo(cx + sign * (w + unit * 0.10), cy - unit * 0.02,
                        cx + sign * (w + unit * 0.10), cy + unit * 0.10,
                        cx + sign * w, cy + unit * 0.14)
            painter.drawPath(ear)
        # 颈线
        for sign in (-1, 1):
            painter.drawLine(QPointF(cx + sign * unit * 0.12, cy + unit * 0.40),
                             QPointF(cx + sign * unit * 0.16, cy + unit * 0.54))

    def _head_side(self, painter, cx, cy, unit):
        """侧面：后脑 → 颅顶 → 额头 → 鼻 → 唇 → 下巴，朝右。"""
        path = QPainterPath()
        path.moveTo(cx - unit * 0.28, cy + unit * 0.34)
        path.cubicTo(cx - unit * 0.36, cy + unit * 0.06,
                     cx - unit * 0.36, cy - unit * 0.24,
                     cx - unit * 0.12, cy - unit * 0.36)
        path.cubicTo(cx + unit * 0.08, cy - unit * 0.44,
                     cx + unit * 0.24, cy - unit * 0.28,
                     cx + unit * 0.26, cy - unit * 0.08)
        path.lineTo(cx + unit * 0.30, cy + unit * 0.04)   # 鼻梁
        path.lineTo(cx + unit * 0.34, cy + unit * 0.11)   # 鼻尖
        path.lineTo(cx + unit * 0.28, cy + unit * 0.17)   # 鼻底
        path.lineTo(cx + unit * 0.30, cy + unit * 0.22)   # 上唇
        path.lineTo(cx + unit * 0.26, cy + unit * 0.26)   # 下唇
        path.cubicTo(cx + unit * 0.24, cy + unit * 0.34,
                     cx + unit * 0.16, cy + unit * 0.38,
                     cx + unit * 0.08, cy + unit * 0.36)   # 下巴
        path.cubicTo(cx - unit * 0.04, cy + unit * 0.34,
                     cx - unit * 0.16, cy + unit * 0.36,
                     cx - unit * 0.28, cy + unit * 0.34)   # 下颌回到起点
        painter.drawPath(path)
        # 耳廓：头顶下方偏后
        painter.drawArc(QRectF(cx - unit * 0.12, cy - unit * 0.06,
                               unit * 0.16, unit * 0.24), 60 * 16, 240 * 16)

    def _head_top(self, painter, rect):
        """俯视：椭圆头形 + 两侧耳朵 + 指向正前方的鼻尖，四角标前后左右。"""
        unit = self._unit(rect) * 1.15
        cx = rect.center().x()
        cy = rect.center().y() + 2
        w, h = unit * 0.30, unit * 0.36
        painter.drawEllipse(QPointF(cx, cy), w, h)
        for sign in (-1, 1):
            painter.drawEllipse(QPointF(cx + sign * w, cy + unit * 0.02),
                                unit * 0.06, unit * 0.13)
        nose = QPainterPath()
        nose.moveTo(cx - unit * 0.05, cy - h * 0.94)
        nose.lineTo(cx, cy - h - unit * 0.10)
        nose.lineTo(cx + unit * 0.05, cy - h * 0.94)
        painter.drawPath(nose)

        # 方向标注贴在卡片边缘，避开头部与轴线
        font = QFont(FONT_FAMILY)
        font.setPixelSize(FONT_AUX)
        painter.setFont(font)
        painter.setPen(_TEXT)
        painter.drawText(QRectF(cx - 12, rect.top() + 24, 24, 14),
                         Qt.AlignmentFlag.AlignCenter, "前")
        painter.drawText(QRectF(cx - 12, rect.bottom() - 20, 24, 14),
                         Qt.AlignmentFlag.AlignCenter, "后")
        painter.drawText(QRectF(rect.left() + 4, cy - 22, 22, 14),
                         Qt.AlignmentFlag.AlignCenter, "左")
        painter.drawText(QRectF(rect.right() - 26, cy - 22, 22, 14),
                         Qt.AlignmentFlag.AlignCenter, "右")

    def _draw_axes(self, painter, rect, view):
        unit = self._unit(rect)
        cx = rect.center().x()
        cy = rect.center().y() + 2
        painter.setPen(QPen(_GUIDE, 1, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(rect.left() + 6, cy), QPointF(rect.right() - 6, cy))
        painter.drawLine(QPointF(cx, rect.top() + 20), QPointF(cx, rect.bottom() - 6))
        painter.setPen(QPen(QColor("#ececf2"), 1))
        painter.drawRect(QRectF(cx - unit, cy - unit, unit * 2, unit * 2))

    def _draw_marker(self, painter, rect, view):
        point = self._project(rect, view, self._x, self._y, self._z)
        painter.setPen(QPen(_GUIDE, 1, Qt.PenStyle.DotLine))
        painter.drawLine(QPointF(rect.left() + 6, point.y()), point)
        painter.drawLine(QPointF(point.x(), rect.bottom() - 6), point)

        accent = self.palette().highlight().color()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 40))
        painter.drawEllipse(point, 9, 9)
        painter.setBrush(accent)
        painter.drawEllipse(point, 4.5, 4.5)

    # ---------- 交互 ----------
    def _view_at(self, position):
        for view, rect in self._card_rects().items():
            if rect.contains(position):
                return view
        return None

    def _apply_drag(self, view, position, rect, snap):
        unit = self._unit(rect)
        cx = rect.center().x()
        cy = rect.center().y() + 2
        horizontal = (position.x() - cx) / unit
        vertical = (cy - position.y()) / unit
        if snap:
            horizontal = _snap(horizontal, SNAP_ANGLE / 60.0)
            vertical = _snap(vertical, SNAP_PLANE)
        x, y, z = self._x, self._y, self._z
        if view == VIEW_FRONT:
            x, z = _clamp(horizontal), _clamp(vertical)
        elif view == VIEW_SIDE:
            y, z = _clamp(horizontal), _clamp(vertical)
        else:
            x, y = _clamp(horizontal), _clamp(vertical)
        self.set_values(x, y, z, notify=True)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        view = self._view_at(event.position())
        if view is None:
            return
        self._drag_view = view
        self._active = view
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.update()
        self._apply_drag(view, event.position(), self._card_rects()[view],
                         snap=not (event.modifiers() & Qt.KeyboardModifier.AltModifier))

    def mouseMoveEvent(self, event):
        if self._drag_view is None:
            return
        self._apply_drag(self._drag_view, event.position(),
                         self._card_rects()[self._drag_view],
                         snap=not (event.modifiers() & Qt.KeyboardModifier.AltModifier))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_view = None
            self.setCursor(Qt.CursorShape.CrossCursor)

    def wheelEvent(self, event):
        step = 0.08 if event.angleDelta().y() > 0 else -0.08
        self.set_values(self._x, self._y, self._z + step, notify=True)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        self.set_values(0.0, 0.0, 0.0, notify=True)

    def keyPressEvent(self, event):
        fine = STEP_COARSE if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else STEP_FINE
        key = event.key()
        if key == Qt.Key.Key_Left:
            self.nudge(dx=-fine)
        elif key == Qt.Key.Key_Right:
            self.nudge(dx=fine)
        elif key == Qt.Key.Key_Up:
            self.nudge(dz=fine) if self._active != VIEW_TOP else self.nudge(dy=fine)
        elif key == Qt.Key.Key_Down:
            self.nudge(dz=-fine) if self._active != VIEW_TOP else self.nudge(dy=-fine)
        elif key == Qt.Key.Key_PageUp:
            self.nudge(dz=fine)
        elif key == Qt.Key.Key_PageDown:
            self.nudge(dz=-fine)
        elif key == Qt.Key.Key_0:
            self.set_values(0.0, 0.0, 0.0, notify=True)
        else:
            super().keyPressEvent(event)
