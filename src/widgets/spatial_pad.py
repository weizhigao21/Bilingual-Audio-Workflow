"""实验性三维声像的拖拽板：等轴测立方体上用鼠标摆放声源位置。

纯 QPainter 绘制，不引入 3D 引擎。三个维度：

- 左右 ``x``：−1 极左 … +1 极右
- 前后 ``y``：−1 正后 … +1 正前
- 高度 ``z``：−1 最低 … +1 最高

平面拖动改 x / y，滚轮改 z，双击回到正中。渲染依据见
``steps/audio_utils/spatial.py``（只做电平、延迟与频谱倾斜，不是 HRTF）。
"""
from PyQt6.QtCore import QPointF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QSizePolicy, QWidget

from ..ui_theme import FONT_AUX, FONT_FAMILY

_EDGE = QColor("#d4d4da")
_FLOOR = QColor("#f7f7f9")
_GUIDE = QColor("#c9c9d2")
_TEXT = QColor("#8f8f99")


def _clamp(value):
    return max(-1.0, min(1.0, float(value)))


class SpatialPad(QWidget):
    """三维位置拖拽板。"""

    value_changed = pyqtSignal(float, float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._x = 0.0
        self._y = 0.0
        self._z = 0.0
        self._press_pos = None
        self._press_values = None
        self.setMinimumSize(240, 200)
        self.setFixedHeight(240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setToolTip("平面拖动调整左右 / 前后；滚轮调整高度；双击回到正中。")

    # ---------- 对外接口 ----------
    def values(self):
        return self._x, self._y, self._z

    def set_values(self, x, y, z, notify=False):
        x, y, z = _clamp(x), _clamp(y), _clamp(z)
        changed = (x, y, z) != (self._x, self._y, self._z)
        self._x, self._y, self._z = x, y, z
        if changed:
            self.update()
            if notify:
                self.value_changed.emit(x, y, z)

    # ---------- 投影 ----------
    def _origin(self):
        return QPointF(self.width() / 2.0, self.height() / 2.0)

    def _unit(self):
        # 纵向半跨度为 1.9u（(x+y)/2 的 ±u 叠上 z 的 ±0.9u），横向半跨度为 2u；
        # 扣掉留白后取两者较小值，保证"前/后"文字不被裁掉。
        return max(18.0, min((self.width() - 72) / 4.2,
                             (self.height() - 30) / 3.9))

    def _project(self, x, y, z):
        unit = self._unit()
        origin = self._origin()
        return QPointF(origin.x() + (x - y) * unit,
                       origin.y() + (x + y) * unit * 0.5 - z * unit * 0.9)

    # ---------- 绘制 ----------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._draw_floor(painter)
        self._draw_box(painter)
        self._draw_labels(painter)
        self._draw_marker(painter)

    def _draw_floor(self, painter):
        corners = [self._project(sx, sy, -1.0)
                   for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        painter.setPen(QPen(_EDGE, 1))
        painter.setBrush(_FLOOR)
        painter.drawPolygon(QPolygonF(corners))

        # 地面十字网格，帮助判断"前后左右"
        painter.setPen(QPen(_GUIDE, 1, Qt.PenStyle.DotLine))
        painter.drawLine(self._project(-0.5, -0.5, -1.0), self._project(0.5, 0.5, -1.0))
        painter.drawLine(self._project(0.5, -0.5, -1.0), self._project(-0.5, 0.5, -1.0))

    def _draw_box(self, painter):
        # 四条立柱：后左、后右、前左、前右
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            painter.setPen(QPen(_GUIDE, 1, Qt.PenStyle.DashLine))
            painter.drawLine(self._project(sx, sy, -1.0), self._project(sx, sy, 1.0))
        # 顶部轮廓
        top = [self._project(sx, sy, 1.0)
               for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        painter.setPen(QPen(_EDGE, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(QPolygonF(top))
        # 中间高度参考线
        painter.setPen(QPen(_GUIDE, 1, Qt.PenStyle.DotLine))
        painter.drawLine(self._project(-1, -1, 0.0), self._project(1, 1, 0.0))

    def _draw_labels(self, painter):
        font = QFont(FONT_FAMILY)
        font.setPixelSize(FONT_AUX)
        painter.setFont(font)
        painter.setPen(_TEXT)
        spot = self._project(0.0, 1.0, -1.0)
        painter.drawText(spot + QPointF(-8, 16), "前")
        spot = self._project(0.0, -1.0, 1.0)
        painter.drawText(spot + QPointF(-8, -6), "后")
        spot = self._project(-1.0, 0.0, -1.0)
        painter.drawText(spot + QPointF(-22, 4), "左")
        spot = self._project(1.0, 0.0, -1.0)
        painter.drawText(spot + QPointF(8, 4), "右")
        spot = self._project(1.0, -1.0, 1.0)
        painter.drawText(spot + QPointF(8, 2), "高")
        spot = self._project(1.0, -1.0, -1.0)
        painter.drawText(spot + QPointF(8, 8), "低")

    def _draw_marker(self, painter):
        shadow = self._project(self._x, self._y, -1.0)
        marker = self._project(self._x, self._y, self._z)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 28))
        painter.drawEllipse(shadow, 6, 3)
        painter.setPen(QPen(_GUIDE, 1, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(shadow, marker)

        accent = self.palette().highlight().color()
        painter.setPen(QPen(accent.darker(120), 1))
        painter.setBrush(accent)
        painter.drawEllipse(marker, 6, 6)

    # ---------- 交互 ----------
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position()
            self._press_values = (self._x, self._y)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._press_pos is None or self._press_values is None:
            return
        unit = self._unit()
        dx_screen = event.position().x() - self._press_pos.x()
        dy_screen = event.position().y() - self._press_pos.y()
        # 投影：sx = (x−y)·u，sy = (x+y)·u/2 ⇒ 反解得 x、y 增量
        delta_x = (dx_screen / unit + 2.0 * dy_screen / unit) / 2.0
        delta_y = (2.0 * dy_screen / unit - dx_screen / unit) / 2.0
        start_x, start_y = self._press_values
        self.set_values(start_x + delta_x, start_y + delta_y, self._z, notify=True)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = None
            self._press_values = None
            self.setCursor(Qt.CursorShape.CrossCursor)

    def wheelEvent(self, event):
        step = 0.08 if event.angleDelta().y() > 0 else -0.08
        self.set_values(self._x, self._y, self._z + step, notify=True)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        self.set_values(0.0, 0.0, 0.0, notify=True)
