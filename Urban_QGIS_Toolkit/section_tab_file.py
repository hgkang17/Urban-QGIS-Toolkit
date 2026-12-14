
import bisect
import collections
import datetime
import math
import time
import os

from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsFeatureRequest, QgsFieldProxyModel, QgsGeometry,
                       QgsMapLayerProxyModel, QgsPointXY, QgsProject, QgsRasterLayer, QgsSpatialIndex,
                       QgsVectorLayer, QgsWkbTypes)
from qgis.gui import QgsFieldComboBox, QgsMapLayerComboBox, QgsMapTool, QgsRubberBand, QgsVertexMarker
from qgis.PyQt import QtCore, QtGui, QtWidgets, sip

SAMPLES = 240
COLORS = ("#d62728", "#1f5fbf", "#2ca02c", "#ff7f0e")
SETTINGS = "K_Auto/section/"
AUTO_MAX_SHEETS = 12
DRAW_TEXT = "지도에서 그리기\n(지점 선택)"
DRAWING_TEXT = "그리는 중...\n오른쪽 클릭으로 확정"
LIVE_MS = 90
FONT = "Malgun Gothic"


class SegmentSource:

    CACHE_SIZE = 200

    def __init__(self):
        self._cache = collections.OrderedDict()

    def profile(self, line):
        points = [QgsPointXY(v.x(), v.y()) for v in line.vertices()]
        distances, values = [], []
        offset = 0.0
        for a, b in zip(points, points[1:]):
            length = math.hypot(b.x() - a.x(), b.y() - a.y())
            if length <= 0:
                continue
            key = (a.x(), a.y(), b.x(), b.y())
            part = self._cache.get(key)
            if part is None:
                part = self._segment(a, b, length)
                self._cache[key] = part
                if len(self._cache) > self.CACHE_SIZE:
                    self._cache.popitem(last=False)
            for distance, value in part:
                distances.append(offset + distance)
                values.append(value)
            offset += length
        return distances, values

    def _segment(self, a, b, length):
        raise NotImplementedError


DXF_CONTOUR_EXPRESSION = "\"Layer\" LIKE 'F00171%'"


def dxf_contour_layer(layer):
    return (isinstance(layer, QgsVectorLayer) and QgsWkbTypes.hasZ(layer.wkbType())
            and layer.fields().indexOf("Layer") >= 0)


class ContourSource(SegmentSource):

    def __init__(self, layer, field):
        super().__init__()
        self.layer, self.field = layer, field
        self.index = QgsSpatialIndex()
        self.items = {}
        if field:
            request = QgsFeatureRequest().setSubsetOfAttributes([field], layer.fields())
        else:
            request = QgsFeatureRequest().setFilterExpression(DXF_CONTOUR_EXPRESSION)
        for feature in layer.getFeatures(request):
            geometry = feature.geometry()
            if geometry.isEmpty():
                continue
            if field:
                try:
                    height = float(feature[field])
                except (TypeError, ValueError):
                    continue
            else:
                first = next(iter(geometry.vertices()), None)
                height = first.z() if first is not None else float("nan")
                if not math.isfinite(height) or height == 0:
                    continue
            self.items[feature.id()] = (geometry, height)
            self.index.addFeature(feature)

    def _segment(self, a, b, length):
        segment = QgsGeometry.fromPolylineXY([a, b])
        dx, dy = (b.x() - a.x()) / length, (b.y() - a.y()) / length
        points = []
        for fid in self.index.intersects(segment.boundingBox()):
            geometry, height = self.items.get(fid, (None, None))
            if geometry is None or not segment.intersects(geometry):
                continue
            crossing = geometry.intersection(segment)
            for vertex in crossing.vertices():
                points.append(((vertex.x() - a.x()) * dx + (vertex.y() - a.y()) * dy, height))
        points.sort()
        return points


class RasterSource(SegmentSource):

    def __init__(self, layer):
        super().__init__()
        self.layer = layer
        self.provider = layer.dataProvider()
        self.pixel = max(layer.rasterUnitsPerPixelX(), 1e-9)

    def _segment(self, a, b, length):
        count = max(8, min(SAMPLES, int(length / self.pixel)))
        points = []
        for index in range(count + 1):
            t = index / count
            point = QgsPointXY(a.x() + (b.x() - a.x()) * t, a.y() + (b.y() - a.y()) * t)
            value, ok = self.provider.sample(point, 1)
            if ok and value == value and value > -9999:
                points.append((length * t, float(value)))
        return points


def zone_spans(line, zone_local):
    if zone_local is None:
        return []
    spans = []
    clipped = line.intersection(zone_local)
    for part in clipped.constParts():
        vertices = list(part.vertices())
        if len(vertices) >= 2:
            a = line.lineLocatePoint(QgsGeometry.fromPointXY(QgsPointXY(vertices[0].x(), vertices[0].y())))
            b = line.lineLocatePoint(QgsGeometry.fromPointXY(QgsPointXY(vertices[-1].x(), vertices[-1].y())))
            spans.append((min(a, b), max(a, b)))
    return spans


def stats_of(distances, values, spans, length):
    ranges = spans or [(0.0, length)]
    points = [(d, v) for d, v in zip(distances, values) if any(a - 1e-6 <= d <= b + 1e-6 for a, b in ranges)]
    if len(points) < 2 and spans:
        return stats_of(distances, values, [], length)
    if len(points) < 2:
        return None
    heights = [v for _d, v in points]
    slopes = [math.degrees(math.atan2(abs(v2 - v1), d2 - d1))
              for (d1, v1), (d2, v2) in zip(points, points[1:]) if d2 - d1 > 0.5]
    return {"min": min(heights), "max": max(heights), "rise": max(heights) - min(heights),
            "mean_slope": sum(slopes) / len(slopes) if slopes else 0.0, "max_slope": max(slopes) if slopes else 0.0,
            "length": sum(b - a for a, b in ranges)}


def nice_step(span, count=5):
    if span <= 0:
        return 1.0
    raw = span / count
    power = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 5, 10):
        if raw <= factor * power:
            return factor * power
    return 10 * power


class ProfileChart(QtWidgets.QWidget):

    hovered = QtCore.pyqtSignal(int, float)

    def __init__(self, parent=None, equal=False):
        super().__init__(parent)
        self.profiles = []
        self.equal = equal
        self.hover = None
        self._layouts = {}
        self._screen = False
        self.setMouseTracking(True)
        if equal:
            self.setMinimumHeight(120)
            self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding)
        else:
            self.setMinimumHeight(230)
            self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)

    def set_profiles(self, profiles):
        self.profiles = profiles
        self.hover = None
        if self.equal:
            self.update()
            return False
        height = max(230, 200 * max(1, len(profiles)))
        changed = height != self.height()
        if changed:
            self.setFixedHeight(height)
        self.update()
        return changed

    def paintEvent(self, _event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        self._screen = True
        self._layouts = {}
        try:
            self.paint(painter, QtCore.QRectF(self.rect()), 1.0)
        finally:
            self._screen = False
            painter.end()

    @staticmethod
    def _margins(line_h, scale):
        return 46 * scale, 12 * scale, line_h + 6 * scale, 2 * line_h + 8 * scale

    def paint(self, painter, rect, scale):
        painter.fillRect(rect, QtGui.QColor("white"))
        font = QtGui.QFont(FONT)
        font.setHintingPreference(QtGui.QFont.HintingPreference.PreferNoHinting)
        font.setPointSizeF(8 * scale)
        painter.setFont(font)
        if not self.profiles:
            painter.setPen(QtGui.QColor(120, 128, 142))
            painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter,
                             "[지도에서 그리기]를 누르고 지도에 점을 찍으면\n여기에 단면이 바로 나타납니다.")
            return
        rows = len(self.profiles)
        height = rect.height() / rows
        units = None
        if self.equal:
            left, right, top, bottom = self._margins(painter.fontMetrics().height(), scale)
            longest = max(max(p.get("length") or 1.0, 1e-6) for p in self.profiles)
            units = (rect.width() - left - right) / longest
            for profile in self.profiles:
                values = profile["values"]
                if len(values) >= 2:
                    span = (max(values) - min(values)) * 1.24 + 2.0
                    units = min(units, max(height - top - bottom, 20) / span)
        for index, profile in enumerate(self.profiles):
            self._paint_one(painter, QtCore.QRectF(rect.left(), rect.top() + index * height, rect.width(), height),
                            profile, scale, index, units)

    def _paint_one(self, painter, rect, profile, scale, index, units):
        line_h = painter.fontMetrics().height()
        left, right, top, bottom = self._margins(line_h, scale)
        plot = QtCore.QRectF(rect.left() + left, rect.top() + top, rect.width() - left - right,
                             rect.height() - top - bottom)
        distances, values = profile["distances"], profile["values"]
        length = max(profile.get("length") or (distances[-1] if distances else 1.0), 1e-6)
        if units is not None:
            plot.setWidth(length * units)
        name = profile["name"]
        painter.setPen(QtGui.QColor(30, 30, 30))
        title = QtCore.QRectF(rect.left(), rect.top() + 2 * scale, rect.width(), line_h)
        painter.drawText(title, QtCore.Qt.AlignmentFlag.AlignHCenter, f"{name}–{name}′ 단면")
        painter.drawText(QtCore.QRectF(plot.left(), title.top(), 40 * scale, title.height()),
                         QtCore.Qt.AlignmentFlag.AlignLeft, name)
        painter.drawText(QtCore.QRectF(plot.right() - 40 * scale, title.top(), 40 * scale, title.height()),
                         QtCore.Qt.AlignmentFlag.AlignRight, f"{name}′")
        if len(values) < 2:
            painter.setPen(QtGui.QColor(160, 90, 30))
            painter.drawText(plot, QtCore.Qt.AlignmentFlag.AlignCenter, "이 선 위에 표고 자료가 없습니다")
            painter.setPen(QtGui.QPen(QtGui.QColor(160, 160, 160), 0.8 * scale))
            painter.drawRect(plot)
            return
        low, high = min(values), max(values)
        if units is not None:
            half = plot.height() / units / 2
            y_min, y_max = (low + high) / 2 - half, (low + high) / 2 + half
        else:
            pad = max((high - low) * 0.12, 1.0)
            y_min, y_max = low - pad, high + pad

        def to_x(distance):
            return plot.left() + distance / length * plot.width()

        def to_y(value):
            return plot.bottom() - (value - y_min) / (y_max - y_min) * plot.height()

        for a, b in profile.get("spans") or []:
            painter.fillRect(QtCore.QRectF(to_x(a), plot.top(), to_x(b) - to_x(a), plot.height()),
                             QtGui.QColor(158, 158, 158, 55))
        grid_pen = QtGui.QPen(QtGui.QColor(225, 225, 225), 0.8 * scale)
        text_pen = QtGui.QPen(QtGui.QColor(90, 90, 90))
        step = nice_step(y_max - y_min, 4)
        value = math.ceil(y_min / step) * step
        while value <= y_max:
            y = to_y(value)
            painter.setPen(grid_pen)
            painter.drawLine(QtCore.QPointF(plot.left(), y), QtCore.QPointF(plot.right(), y))
            painter.setPen(text_pen)
            painter.drawText(QtCore.QRectF(rect.left(), y - line_h / 2, left - 4 * scale, line_h),
                             QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter, f"{value:g}")
            value += step
        step = nice_step(length, 5)
        value = 0.0
        while value <= length + 1e-6:
            x = to_x(value)
            painter.setPen(grid_pen)
            painter.drawLine(QtCore.QPointF(x, plot.top()), QtCore.QPointF(x, plot.bottom()))
            painter.setPen(text_pen)
            painter.drawText(QtCore.QRectF(x - 30 * scale, plot.bottom() + 2 * scale, 60 * scale, line_h),
                             QtCore.Qt.AlignmentFlag.AlignHCenter, f"{value:g}")
            value += step
        exaggeration = (plot.height() / (y_max - y_min)) / (plot.width() / length)
        ratio = "1:1(수직 과장 없음)" if units is not None else f"수직 과장 ×{exaggeration:.1f}"
        painter.drawText(QtCore.QRectF(rect.left(), title.top(), left - 4 * scale, line_h),
                         QtCore.Qt.AlignmentFlag.AlignRight, "EL.(m)")
        caption_row = QtCore.QRectF(plot.left(), plot.bottom() + 4 * scale + line_h, plot.width(), line_h)
        painter.drawText(caption_row, QtCore.Qt.AlignmentFlag.AlignRight, "거리(m)")
        caption = f"회색 = 사업대상지  ·  {ratio}" if profile.get("spans") else ratio
        metrics = painter.fontMetrics()
        room = int(caption_row.width() - metrics.horizontalAdvance("거리(m)") - 12 * scale)
        painter.drawText(caption_row, QtCore.Qt.AlignmentFlag.AlignLeft,
                         metrics.elidedText(caption, QtCore.Qt.TextElideMode.ElideRight, max(room, 0)))
        color = QtGui.QColor(profile["color"])
        path = QtGui.QPainterPath()
        path.moveTo(to_x(distances[0]), plot.bottom())
        for distance, height in zip(distances, values):
            path.lineTo(to_x(distance), to_y(height))
        path.lineTo(to_x(distances[-1]), plot.bottom())
        fill = QtGui.QColor(color)
        fill.setAlpha(40)
        painter.fillPath(path, fill)
        painter.setPen(QtGui.QPen(color, 1.6 * scale))
        points = [QtCore.QPointF(to_x(d), to_y(h)) for d, h in zip(distances, values)]
        painter.drawPolyline(QtGui.QPolygonF(points))
        if profile.get("dots"):
            painter.setBrush(color)
            for point in points:
                painter.drawEllipse(point, 1.8 * scale, 1.8 * scale)
            painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.setPen(QtGui.QPen(QtGui.QColor(160, 160, 160), 0.8 * scale))
        painter.drawRect(plot)
        if self._screen:
            self._layouts[index] = (plot, length)
            if self.hover is not None and self.hover[0] == index and self.hover[1] < len(points):
                self._paint_hover(painter, plot, profile, points, self.hover[1], color, line_h)

    @staticmethod
    def _paint_hover(painter, plot, profile, points, at, color, line_h):
        point = points[at]
        distances, values = profile["distances"], profile["values"]
        painter.setPen(QtGui.QPen(QtGui.QColor(70, 70, 70, 150), 1, QtCore.Qt.PenStyle.DashLine))
        painter.drawLine(QtCore.QPointF(point.x(), plot.top()), QtCore.QPointF(point.x(), plot.bottom()))
        painter.setBrush(QtGui.QColor("white"))
        painter.setPen(QtGui.QPen(color, 2))
        painter.drawEllipse(point, 4, 4)
        text = f"EL.{values[at]:.1f}m"
        if at > 0 and distances[at] - distances[at - 1] > 0.5:
            slope = math.degrees(math.atan2(values[at] - values[at - 1], distances[at] - distances[at - 1]))
            text += f" · 경사 {slope:+.1f}°"
        width = painter.fontMetrics().horizontalAdvance(text) + 12
        box = QtCore.QRectF(point.x() + 8, point.y() - line_h - 10, width, line_h + 6)
        if box.right() > plot.right():
            box.moveRight(point.x() - 8)
        if box.left() < plot.left():
            box.moveLeft(plot.left() + 2)
        if box.top() < plot.top():
            box.moveTop(point.y() + 8)
        painter.setBrush(QtGui.QColor(255, 255, 255, 235))
        painter.setPen(QtGui.QPen(QtGui.QColor(130, 130, 130), 0.8))
        painter.drawRoundedRect(box, 3, 3)
        painter.setPen(QtGui.QColor(30, 30, 30))
        painter.drawText(box, QtCore.Qt.AlignmentFlag.AlignCenter, text)
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)

    def point_at(self, x, y):
        for index, (plot, length) in self._layouts.items():
            if not (plot.top() - 4 <= y <= plot.bottom() + 4 and plot.left() - 8 <= x <= plot.right() + 8):
                continue
            distances = self.profiles[index]["distances"] if index < len(self.profiles) else []
            if not distances:
                return None
            distance = (x - plot.left()) / max(plot.width(), 1e-6) * length
            nearest = bisect.bisect_left(distances, distance)
            candidates = [i for i in (nearest - 1, nearest) if 0 <= i < len(distances)]
            return index, min(candidates, key=lambda i: abs(distances[i] - distance))
        return None

    def mouseMoveEvent(self, event):
        position = event.position() if hasattr(event, "position") else event.pos()
        found = self.point_at(position.x(), position.y())
        if found != self.hover:
            self.hover = found
            self.update()
            if found is None:
                self.hovered.emit(-1, 0.0)
            else:
                self.hovered.emit(found[0], self.profiles[found[0]]["distances"][found[1]])
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self.hover is not None:
            self.hover = None
            self.update()
            self.hovered.emit(-1, 0.0)
        super().leaveEvent(event)

    def save_png(self, path, width=1600):
        scale = width / max(self.width(), 1)
        image = QtGui.QImage(int(width), int(self.height() * scale), QtGui.QImage.Format.Format_ARGB32)
        image.fill(QtGui.QColor("white"))
        painter = QtGui.QPainter(image)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        self.paint(painter, QtCore.QRectF(0, 0, image.width(), image.height()), scale)
        painter.end()
        return image.save(path)


class EqualScaleDialog(QtWidgets.QDialog):

    def __init__(self, parent, profiles, on_hover=None):
        super().__init__(parent)
        self.setWindowTitle("표고 단면 1:1 (높이 = 거리 축척, 수직 과장 없음)")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.chart = ProfileChart(self, equal=True)
        self.chart.set_profiles(profiles)
        if on_hover is not None:
            self.chart.hovered.connect(on_hover)
        layout.addWidget(self.chart, 1)
        note = QtWidgets.QLabel("마우스를 올리면 점마다 표고가 보입니다. 창 크기를 바꾸면 그에 맞춰 다시 그립니다.", self)
        note.setStyleSheet("color: rgb(85, 93, 109);")
        layout.addWidget(note)
        screen = QtGui.QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else QtCore.QRect(0, 0, 1600, 900)
        width = int(area.width() * 0.8)
        plot_width = width - 80
        longest = max(max(p.get("length") or 1.0, 1e-6) for p in profiles)
        height = 60
        for profile in profiles:
            values = profile["values"]
            span = (max(values) - min(values)) * 1.24 + 2.0 if len(values) >= 2 else 10.0
            height += max(90, span / longest * plot_width) + 70
        self.resize(width, min(int(height), int(area.height() * 0.85)))


class SectionDrawTool(QgsMapTool):

    def __init__(self, canvas, on_change, on_finish, on_cancel):
        super().__init__(canvas)
        self.canvas = canvas
        self.on_change, self.on_finish, self.on_cancel = on_change, on_finish, on_cancel
        self.points = []
        self.band = QgsRubberBand(canvas, QgsWkbTypes.GeometryType.LineGeometry)
        self.band.setColor(QtGui.QColor(214, 39, 40))
        self.band.setWidth(2)
        self.setCursor(QtCore.Qt.CursorShape.CrossCursor)

    def _redraw(self, hover=None):
        points = self.points + ([hover] if hover is not None else [])
        self.band.reset(QgsWkbTypes.GeometryType.LineGeometry)
        for index, point in enumerate(points):
            self.band.addPoint(point, index == len(points) - 1)
        if len(points) >= 2:
            self.on_change(points)

    def canvasMoveEvent(self, event):
        if not self.points:
            return
        hover = self.toMapCoordinates(event.pos())
        if self.band.numberOfVertices() == len(self.points) + 1:
            self.band.movePoint(hover)
        else:
            self.band.addPoint(hover)
        self.on_change(self.points + [hover])

    def canvasReleaseEvent(self, event):
        point = self.toMapCoordinates(event.pos())
        if event.button() == QtCore.Qt.MouseButton.RightButton:
            self._finish()
            return
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            if self.points and self.points[-1] == point:
                return
            self.points.append(point)
            self._redraw()

    def canvasDoubleClickEvent(self, event):
        self._finish()

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.points = []
            self.band.reset(QgsWkbTypes.GeometryType.LineGeometry)
            self.on_cancel()

    def _finish(self):
        points = list(self.points)
        if len(points) >= 2:
            self._redraw()
            self.on_finish(points)
        self.points = []

    def deactivate(self):
        self.band.reset(QgsWkbTypes.GeometryType.LineGeometry)
        super().deactivate()


class SectionController(QtCore.QObject):
    def __init__(self, iface, dock):
        super().__init__(dock)
        self.iface = iface
        self.dock = dock
        self.source = None
        self.lines = []
        self.tool = None
        self.previous_tool = None
        self._pending = None
        self._live_ms = LIVE_MS
        self._zone_cache = None
        self._shown_lines = []
        self.result_bands = []
        self.hover_marker = None
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._update_live)
        page = getattr(dock, "tab_section", None)
        if page is None or page.layout() is None:
            return
        self._build(page)

    def _build(self, page):
        container = QtWidgets.QWidget(page)
        container.setObjectName("scroll_section_contents")
        source = getattr(self.dock, "scroll_zone_contents", None)
        if source is not None:
            container.setStyleSheet(source.styleSheet())
        outer = QtWidgets.QVBoxLayout(container)
        outer.setContentsMargins(6, 6, 6, 6)
        group = QtWidgets.QGroupBox("표고 단면 (실시간 · 등고선 · TIN)", container)
        outer.addWidget(group)
        outer.addStretch(1)
        page.layout().addWidget(container)
        form = QtWidgets.QFormLayout(group)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setVerticalSpacing(6)

        self.source_combo = QgsMapLayerComboBox(group)
        self.source_combo.setFilters(QgsMapLayerProxyModel.Filter.RasterLayer | QgsMapLayerProxyModel.Filter.LineLayer)
        self.source_combo.setAllowEmptyLayer(True, "등고선 또는 표고 래스터 선택")
        self.source_combo.setLayer(None)
        self._except_non_elevation()
        self.source_combo.setToolTip("등고선 선 레이어(SHP·DXF — 높이 필드) 또는 표고 래스터(TIN)")
        self.height_field = QgsFieldComboBox(group)
        self.height_field.setFilters(QgsFieldProxyModel.Filter.Numeric)
        self.height_label = QtWidgets.QLabel("높이 필드", group)
        self.source_combo.layerChanged.connect(self._on_source)
        self.height_field.fieldChanged.connect(lambda _name: self._reset_source())
        form.addRow("표고 자료", self.source_combo)
        form.addRow(self.height_label, self.height_field)

        self.zone_combo = QgsMapLayerComboBox(group)
        self.zone_combo.setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
        self.zone_combo.setAllowEmptyLayer(True, "없음")
        self.zone_combo.setLayer(None)
        self.zone_combo.setToolTip("고르면 그 구간을 회색 음영 + 통계 범위로")
        self.zone_combo.layerChanged.connect(lambda _layer: self._recompute())
        form.addRow("구역계", self.zone_combo)

        buttons = QtWidgets.QWidget(group)
        row = QtWidgets.QHBoxLayout(buttons)
        row.setContentsMargins(0, 0, 0, 0)
        self.draw_button = QtWidgets.QPushButton(DRAW_TEXT, buttons)
        self.draw_button.setCheckable(True)
        self.draw_button.setProperty("k_role", "primary")
        self.draw_button.setToolTip("왼쪽 클릭으로 점을 찍으면 단면이 바로 보입니다. 오른쪽 클릭·더블클릭 = 끝, ESC = 취소")
        self.draw_button.toggled.connect(self._toggle_draw)
        self.layer_button = QtWidgets.QPushButton("단면선 레이어 생성", buttons)
        self.layer_button.setProperty("k_role", "primary")
        self.layer_button.setToolTip("지금 단면선을 레이어 목록('●표고 단면' 묶음)에 선 레이어로 추가합니다.\n"
                                     "지도에 보이는 빨간 선은 임시 표시라 프로젝트 저장·인쇄(조판)에 남지 않습니다.")
        self.layer_button.clicked.connect(self.add_lines_layer)
        row.addWidget(self.draw_button, 1)
        row.addWidget(self.layer_button, 1)
        form.addRow(buttons)

        self.chart = ProfileChart(group)
        self.chart.hovered.connect(lambda index, distance: self._on_hover(index, distance, self._shown_lines))
        form.addRow(self.chart)
        self.status = QtWidgets.QLabel("표고 자료를 고르고 [지도에서 그리기]를 누르세요.", group)
        self.status.setWordWrap(True)
        policy = self.status.sizePolicy()
        policy.setHorizontalPolicy(QtWidgets.QSizePolicy.Policy.Ignored)
        self.status.setSizePolicy(policy)
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        form.addRow(self.status)

        saves = QtWidgets.QWidget(group)
        row = QtWidgets.QHBoxLayout(saves)
        row.setContentsMargins(0, 0, 0, 0)
        self.save_button = QtWidgets.QPushButton("그림 저장", saves)
        self.save_button.clicked.connect(self.save_png)
        self.equal_button = QtWidgets.QPushButton("1:1 보기", saves)
        self.equal_button.setToolTip("높이와 거리를 같은 축척(수직 과장 없음)으로 큰 창에 그립니다")
        self.equal_button.clicked.connect(self.show_equal)
        self.reset_button = QtWidgets.QPushButton("초기화", saves)
        self.reset_button.setToolTip("단면 그래프와 지도에 남은 단면선·표시를 모두 지웁니다\n"
                                     "([단면선 레이어 생성]으로 만든 레이어는 지우지 않음)")
        self.reset_button.clicked.connect(self.reset)
        row.addWidget(self.equal_button)
        row.addWidget(self.save_button)
        row.addWidget(self.reset_button)
        form.addRow(saves)
        self._sync_saves()
        self._fit_button_height()
        QtCore.QTimer.singleShot(0, self._fit_button_height)
        if self.iface is None:
            self.draw_button.setEnabled(False)
        self._pick_source()
        self._on_source(self.source_combo.currentLayer())
        QgsProject.instance().layersAdded.connect(self._on_layers_added)
        self.source_combo.destroyed.connect(self._detach)

    def _on_layers_added(self, _layers):
        if sip.isdeleted(self.source_combo):
            self._detach()
            return
        self._except_non_elevation()
        self._pick_source()

    def _fit_button_height(self):
        if sip.isdeleted(self.draw_button):
            return
        height = self.draw_button.fontMetrics().lineSpacing() * 2 + 18
        for button in (self.draw_button, self.layer_button):
            button.setMinimumHeight(height)

    def _except_non_elevation(self):
        excepted = [layer for layer in QgsProject.instance().mapLayers().values()
                    if isinstance(layer, QgsRasterLayer) and (layer.providerType() != "gdal" or layer.bandCount() != 1)]
        self.source_combo.setExceptedLayerList(excepted)

    def _detach(self, *_args):
        try:
            QgsProject.instance().layersAdded.disconnect(self._on_layers_added)
        except (TypeError, RuntimeError):
            pass
        canvas = self._canvas()
        if canvas is None or sip.isdeleted(canvas):
            return
        for item in self.result_bands + ([self.hover_marker] if self.hover_marker is not None else []):
            if not sip.isdeleted(item):
                canvas.scene().removeItem(item)
        self.result_bands, self.hover_marker = [], None

    def _sync_saves(self):
        has = bool(self.lines)
        self.save_button.setEnabled(has)
        self.layer_button.setEnabled(has)
        self.equal_button.setEnabled(has)
        self.reset_button.setEnabled(has or bool(self.result_bands))

    def reset(self):
        if self.draw_button.isChecked():
            self._timer.stop()
            self._pending = None
            self.draw_button.setChecked(False)
        self._clear_result_lines()
        if self.hover_marker is not None:
            self.hover_marker.hide()
        self.lines, self._shown_lines = [], []
        self.chart.set_profiles([])
        self._sync_saves()
        self._set_status("초기화했습니다. [지도에서 그리기]를 누르세요.")

    def _pick_source(self):
        if self.source_combo.currentLayer() is not None:
            return
        from .elevation_analysis_file import ElevationAnalysisController

        layers = list(QgsProject.instance().mapLayers().values())
        for layer in layers:
            if isinstance(layer, QgsRasterLayer) and "TIN 표고" in layer.name():
                self.source_combo.setLayer(layer)
                return
        for layer in layers:
            if (isinstance(layer, QgsVectorLayer) and layer.geometryType() == QgsWkbTypes.GeometryType.LineGeometry
                    and "등고" in layer.name() and ElevationAnalysisController._elevation_field_name_from_qgis(layer)):
                self.source_combo.setLayer(layer)
                return
        for layer in layers:
            if dxf_contour_layer(layer) and layer.geometryType() == QgsWkbTypes.GeometryType.LineGeometry:
                self.source_combo.setLayer(layer)
                return

    def _on_source(self, layer):
        from .elevation_analysis_file import ElevationAnalysisController

        vector = isinstance(layer, QgsVectorLayer)
        dxf = dxf_contour_layer(layer)
        self.height_field.setLayer(layer if vector else None)
        if vector:
            field = ElevationAnalysisController._elevation_field_name_from_qgis(layer)
            if field:
                self.height_field.setField(field)
            elif dxf:
                self.height_field.setField("")
        self.height_label.setVisible(vector)
        self.height_field.setVisible(vector)
        self.height_field.setToolTip("비워 두면 DXF 등고선(F00171…)의 Z 값을 높이로 씁니다" if dxf else "")
        self._reset_source()
        self._refit()

    def _reset_source(self):
        self.source = None
        self._recompute()

    def _get_source(self):
        if self.source is not None:
            return self.source
        layer = self.source_combo.currentLayer()
        if isinstance(layer, QgsRasterLayer):
            self.source = RasterSource(layer)
        elif isinstance(layer, QgsVectorLayer) and (self.height_field.currentField() or dxf_contour_layer(layer)):
            self._set_status("등고선 색인 만드는 중...")
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
            try:
                source = ContourSource(layer, self.height_field.currentField() or None)
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            if not source.items:
                self._set_status("이 레이어에서 높이가 있는 등고선을 찾지 못했습니다. 높이 필드를 고르거나 다른 레이어를 고르세요.",
                                 "rgb(200, 60, 60)")
                return None
            self.source = source
            self._set_status(f"등고선 {len(source.items):,}개 준비됨. [지도에서 그리기]를 누르세요.")
        return self.source

    def _set_status(self, text, color="rgb(85, 93, 109)", refit=True):
        style = f"color: {color};"
        if self.status.styleSheet() != style:
            self.status.setStyleSheet(style)
        self.status.setText(text)
        if refit:
            self._refit()

    def _refit(self):
        fitter = getattr(self.dock, "tab_height_fitter", None)
        if fitter is not None:
            QtCore.QTimer.singleShot(0, fitter.fit_pages)
            QtCore.QTimer.singleShot(80, fitter.fit_pages)

    def _source_crs(self):
        layer = self.source_combo.currentLayer()
        return layer.crs() if layer is not None else QgsProject.instance().crs()

    def _zone_local(self, cached=False):
        if cached and self._zone_cache is not None:
            return self._zone_cache[0]
        zone = self._read_zone()
        self._zone_cache = (zone,)
        return zone

    def _read_zone(self):
        from .zone_report_file import flat_geometry, transformed

        layer = self.zone_combo.currentLayer()
        if layer is None:
            return None
        features = list(layer.selectedFeatures()) or list(layer.getFeatures())
        geometries = [f.geometry() for f in features if not f.geometry().isEmpty()]
        if not geometries:
            return None
        return flat_geometry(transformed(QgsGeometry.unaryUnion(geometries), layer.crs(), self._source_crs()))

    def _profiles(self, lines, live=False):
        source = self._get_source()
        if source is None:
            return None
        zone_local = self._zone_local(cached=live)
        profiles = []
        for (name, line), color in zip(lines, COLORS):
            distances, values = source.profile(line)
            spans = zone_spans(line, zone_local)
            profiles.append({"name": name, "color": color, "distances": distances, "values": values, "spans": spans,
                             "length": line.length(), "dots": isinstance(source, ContourSource),
                             "stats": stats_of(distances, values, spans, line.length())})
        return profiles

    def _show(self, lines, final):
        profiles = self._profiles(lines, live=not final)
        if profiles is None:
            self._set_status("표고 자료(등고선 + 높이 필드 또는 표고 래스터)를 고르세요.", "rgb(200, 60, 60)")
            return
        resized = self.chart.set_profiles(profiles)
        self._shown_lines = list(lines)
        texts = []
        for profile in profiles:
            stats, name = profile["stats"], profile["name"]
            if not stats:
                texts.append(f"{name}–{name}′ 표고 없음")
                continue
            where = "사업대상지 구간" if profile["spans"] and stats["length"] < profile["length"] - 0.5 else "전체"
            texts.append(f"{name}–{name}′ 길이 {profile['length']:,.0f}m({where} {stats['length']:,.0f}m) · "
                         f"EL.{stats['min']:.1f}~{stats['max']:.1f}m · 고저차 {stats['rise']:.1f}m · "
                         f"평균경사 {stats['mean_slope']:.1f}° · 최대 {stats['max_slope']:.1f}°")
        self._set_status(" / ".join(texts), "rgb(22, 125, 72)" if final else "rgb(85, 93, 109)",
                         refit=final or resized)
        if final:
            self.lines = lines
            self._sync_saves()
            self._show_result_lines(lines)
            for text in texts:
                print(f"[표고단면] {text}")

    def _recompute(self):
        if self.lines and hasattr(self, "chart"):
            self._show(self.lines, True)

    def _canvas_to_source(self, points):
        canvas = self.iface.mapCanvas()
        transform = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), self._source_crs(),
                                           QgsProject.instance())
        return QgsGeometry.fromPolylineXY([transform.transform(QgsPointXY(point)) for point in points])

    def _toggle_draw(self, checked):
        canvas = self.iface.mapCanvas() if self.iface is not None else None
        if canvas is None:
            return
        if checked:
            if self._get_source() is None:
                self.draw_button.blockSignals(True)
                self.draw_button.setChecked(False)
                self.draw_button.blockSignals(False)
                if self.source_combo.currentLayer() is None and self._auto_download():
                    self.draw_button.setChecked(True)
                elif self.source_combo.currentLayer() is not None:
                    self._set_status("고른 표고 자료에서 높이를 읽지 못했습니다. 높이 필드를 고르거나 다른 자료를 고르세요.",
                                     "rgb(200, 60, 60)")
                return
            self._zone_cache = None
            self._clear_result_lines()
            self._live_ms = LIVE_MS
            self.previous_tool = canvas.mapTool()
            self.tool = SectionDrawTool(canvas, self._on_move, self._on_finish, self._on_cancel)
            canvas.setMapTool(self.tool)
            canvas.setFocus()
            self.draw_button.setText(DRAWING_TEXT)
            self._set_status("지도에 점을 찍으세요(왼쪽 클릭). 마우스를 움직이면 단면이 바로 바뀝니다. "
                             "오른쪽 클릭·더블클릭 = 끝, ESC = 취소")
        else:
            if self.tool is not None and canvas.mapTool() is self.tool:
                canvas.unsetMapTool(self.tool)
                if self.previous_tool is not None:
                    canvas.setMapTool(self.previous_tool)
            self.tool = None
            self.draw_button.setText(DRAW_TEXT)

    def _on_move(self, points):
        self._pending = list(points)
        if not self._timer.isActive():
            self._timer.start(self._live_ms)

    def _update_live(self):
        if not self._pending:
            return
        started = time.perf_counter()
        self._show([("A", self._canvas_to_source(self._pending))], False)
        spent = (time.perf_counter() - started) * 1000
        self._live_ms = int(min(600, max(LIVE_MS, spent * 2)))

    def _on_finish(self, points):
        self._timer.stop()
        self._pending = None
        self._show([("A", self._canvas_to_source(points))], True)
        self.draw_button.setChecked(False)

    def _on_cancel(self):
        self._timer.stop()
        self._pending = None
        self.draw_button.setChecked(False)
        if self.lines:
            self._show_result_lines(self.lines)
        self._set_status("그리기를 취소했습니다.")


    def _auto_download(self):


        import threading


        from . import ngii_api

        from .continuous_theme_file import run_without_freezing

        from .elevation_analysis_file import NGII_SCALE, default_data_root

        from .error_text import humanize

        from .topo_map_file import CRS_5179, TOP_FOLDER, find_sheets, have_sheet, read_index, scale_folder_name

        from .zone_report_file import transformed


        canvas = self._canvas()

        if canvas is None:

            return False

        area = transformed(QgsGeometry.fromRect(canvas.extent()), canvas.mapSettings().destinationCrs(),

                           QgsCoordinateReferenceSystem(CRS_5179))

        self._set_status("표고 자료가 없어 현재 화면에 걸친 수치지형도(1:5,000) 도엽을 찾는 중...")

        try:

            items = run_without_freezing(find_sheets, [area], NGII_SCALE)

        except Exception as error:

            self._set_status(f"수치지형도 도엽을 찾지 못했습니다: {humanize(error)}", "rgb(200, 60, 60)")

            return False

        usable = [item for item in items if ngii_api.downloadable(item)]

        if not usable:

            self._set_status("현재 화면에는 받을 수 있는 수치지형도(DXF) 도엽이 없습니다. 지도를 옮긴 뒤 다시 누르세요.",

                             "rgb(200, 60, 60)")

            return False

        if len(usable) > AUTO_MAX_SHEETS:

            self._set_status(f"현재 화면이 너무 넓습니다(도엽 {len(usable)}장). 단면을 그릴 곳으로 지도를 더 확대한 뒤 "

                             f"다시 누르세요({AUTO_MAX_SHEETS}장 이하).", "rgb(200, 60, 60)")

            return False

        topo = getattr(self.dock, "topo_map_controller", None)

        root = topo._effective_root() if topo is not None else default_data_root()

        folder = os.path.join(root, TOP_FOLDER, scale_folder_name(NGII_SCALE))

        todo = [item for item in usable if not have_sheet(folder, read_index(folder), item)]

        if todo:

            if not self._agree_sheets(topo, len(usable), len(todo)):

                return False

            self.draw_button.setEnabled(False)

            try:

                if not self._fetch_sheets(topo, folder, todo, threading.Event()):

                    return False

            finally:

                self.draw_button.setEnabled(True)

        layer = self._merge_sheet_contours(folder, usable)

        if layer is None:

            self._set_status("받은 수치지형도에 높이가 있는 등고선이 없습니다.", "rgb(200, 60, 60)")

            return False

        project = QgsProject.instance()

        tree = project.layerTreeRoot()

        group = tree.findGroup("●표고 단면") or tree.insertGroup(0, "●표고 단면")

        project.addMapLayer(layer, False)

        group.addLayer(layer)

        self.source_combo.setLayer(layer)

        self.height_field.setField("ELEV")

        return self._get_source() is not None


    def _agree_sheets(self, topo, count, new):


        agree = getattr(topo, "agree_checkbox", None)

        rule = ("" if agree is None or agree.isChecked() else

                "국토지리정보원 신청서의 '사용자 준수사항'에 동의하는 것으로 봅니다"

                "([수치지형도] 탭 동의 칸도 체크해 둡니다).\n")

        answer = QtWidgets.QMessageBox.question(

            self.dock, "표고 단면 — 수치지형도 받기",

            f"표고 자료가 없어 현재 화면에 걸친 수치지형도(1:5,000) {count}장 중 새로 {new}장을 "

            f"국토지리정보원에서 받아 등고선으로 단면을 그립니다.\n\n{rule}"

            "설정 탭 아이디로 국토지리정보원에 자동 로그인합니다. 시작할까요?",

            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,

            QtWidgets.QMessageBox.StandardButton.Yes,

        )

        if answer != QtWidgets.QMessageBox.StandardButton.Yes:

            self._set_status("수치지형도를 받지 않았습니다. 표고 자료를 직접 고르거나 다시 누르세요.")

            return False

        if agree is not None:

            agree.setChecked(True)

        return True


    def _ngii_login(self):


        from . import ngii_api

        from .continuous_theme_file import run_without_freezing

        from .ngii_login import ngii_login


        cookie = getattr(self.dock, "ngii_cookie", "")

        try:

            if cookie and run_without_freezing(ngii_api.is_logged_in, cookie):

                return True

        except Exception:

            pass

        self._set_status("국토지리정보원 로그인 중... (설정 탭 아이디·비밀번호)")

        state = {}

        ngii_login(self.dock, lambda ok, reason: state.update(done=True, ok=ok, reason=reason), quiet=True)

        deadline = time.monotonic() + 120

        while time.monotonic() < deadline:


            if state.get("done") or not getattr(self.dock, "_ngii_login_running", False):

                break

            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)

            time.sleep(0.02)

        ok = state["ok"] if state.get("done") else bool(getattr(self.dock, "ngii_cookie", ""))

        if not ok:

            self._set_status(f"국토지리정보원 로그인 실패: {state.get('reason') or '설정 탭 아이디·비밀번호를 확인하세요'}",

                             "rgb(200, 60, 60)")

        return ok


    def _fetch_sheets(self, topo, folder, todo, cancel_event):


        from . import ngii_api

        from .continuous_theme_file import run_without_freezing

        from .error_text import humanize

        from .topo_map_file import fetch_sheets, have_sheet, read_index


        purpose = (topo.purpose_combo.currentData() if topo is not None else None) or "CAAAB00002"

        posted = {"text": f"수치지형도 {len(todo)}장 받는 중... (국토지리정보원)"}

        timer = QtCore.QTimer(self)

        timer.timeout.connect(lambda: self._set_status(posted["text"], refit=False))

        timer.start(300)

        try:

            for attempt in range(2):

                if not self._ngii_login():

                    return False

                try:


                    run_without_freezing(fetch_sheets, cancel_event, todo, folder, purpose, self.dock.ngii_cookie,

                                         lambda _percent, text: posted.update(text=f"수치지형도: {text}"))

                    return True

                except ngii_api.NgiiLoginRequired:

                    if attempt:

                        raise

                    self.dock.ngii_cookie = ""

                    index = read_index(folder)

                    todo = [item for item in todo if not have_sheet(folder, index, item)]

        except Exception as error:

            timer.stop()

            self._set_status(f"수치지형도 받기 실패: {humanize(error)}", "rgb(200, 60, 60)")

            return False

        finally:

            timer.stop()

        return True


    def _merge_sheet_contours(self, folder, usable):


        from .topo_map_file import read_index


        index = read_index(folder)

        target = QgsProject.instance().crs()

        if not target.isValid():

            target = QgsCoordinateReferenceSystem("EPSG:5186")

        layer = QgsVectorLayer(f"LineString?crs={target.authid()}&field=ELEV:double",

                               f"등고선 (수치지형도 {len(usable)}장)", "memory")

        features = []

        self._set_status("받은 도엽의 등고선을 모으는 중...")

        for item in usable:

            entry = index.get(str(item["num"]))

            path = os.path.join(folder, entry.get("file", "")) if entry else ""

            if not entry or not os.path.isfile(path):

                continue

            options = QgsVectorLayer.LayerOptions()
            options.skipCrsValidation = True
            source = QgsVectorLayer(f"{path}|layername=entities|geometrytype=LineString", "dxf", "ogr", options)

            if not source.isValid():

                continue

            crs = QgsCoordinateReferenceSystem(entry.get("crs") or "EPSG:5186")

            transform = QgsCoordinateTransform(crs, target, QgsProject.instance())

            request = QgsFeatureRequest().setFilterExpression(DXF_CONTOUR_EXPRESSION)

            for feature in source.getFeatures(request):

                geometry = feature.geometry()

                first = next(iter(geometry.vertices()), None) if not geometry.isEmpty() else None

                height = first.z() if first is not None else float("nan")

                if not math.isfinite(height) or height == 0:

                    continue

                flat = QgsGeometry(geometry.constGet().clone())

                flat.get().dropZValue()

                flat.transform(transform)

                out = QgsFeature(layer.fields())

                out.setGeometry(flat)

                out.setAttributes([float(height)])

                features.append(out)

            QtWidgets.QApplication.processEvents()

        if not features:

            return None

        layer.dataProvider().addFeatures(features)

        layer.updateExtents()

        print(f"[표고단면] 현재 화면 수치지형도 {len(usable)}장 → 등고선 {len(features):,}개 (폴더 {folder})")

        return layer


    def _canvas(self):
        return self.iface.mapCanvas() if self.iface is not None else None

    def _clear_result_lines(self):
        canvas = self._canvas()
        for band in self.result_bands:
            band.reset(QgsWkbTypes.GeometryType.LineGeometry)
            if canvas is not None:
                canvas.scene().removeItem(band)
        self.result_bands = []

    def _show_result_lines(self, lines):
        canvas = self._canvas()
        if canvas is None:
            return
        self._clear_result_lines()
        crs = self._source_crs()
        for (_name, line), color in zip(lines, COLORS):
            band = QgsRubberBand(canvas, QgsWkbTypes.GeometryType.LineGeometry)
            band.setColor(QtGui.QColor(color))
            band.setWidth(3)
            band.setToGeometry(line, crs)
            self.result_bands.append(band)

    def _on_hover(self, index, distance, lines):
        canvas = self._canvas()
        if canvas is None:
            return
        if index < 0 or index >= len(lines):
            if self.hover_marker is not None:
                self.hover_marker.hide()
            return
        line = lines[index][1]
        point = line.interpolate(distance)
        if point.isEmpty():
            return
        transform = QgsCoordinateTransform(self._source_crs(), canvas.mapSettings().destinationCrs(),
                                           QgsProject.instance())
        if self.hover_marker is None:
            self.hover_marker = QgsVertexMarker(canvas)
            self.hover_marker.setIconType(QgsVertexMarker.IconType.ICON_CIRCLE)
            self.hover_marker.setIconSize(14)
            self.hover_marker.setPenWidth(3)
        self.hover_marker.setColor(QtGui.QColor(COLORS[index % len(COLORS)]))
        self.hover_marker.setCenter(transform.transform(point.asPoint()))
        self.hover_marker.show()

    def show_equal(self):
        if not self.lines:
            return
        profiles = self._profiles(self.lines)
        if not profiles:
            return
        lines = list(self.lines)
        dialog = EqualScaleDialog(self.dock, profiles,
                                  on_hover=lambda index, distance: self._on_hover(index, distance, lines))
        dialog.finished.connect(lambda _code: self._on_hover(-1, 0.0, lines))
        dialog.show()
        self.equal_dialog = dialog

    def _folder(self):
        from .elevation_analysis_file import default_data_root

        folder = os.path.join(default_data_root(), "●표고단면")
        os.makedirs(folder, exist_ok=True)
        return folder

    def save_png(self):
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            self.dock, "단면 그림 저장",
            os.path.join(self._folder(), f"표고단면_{datetime.datetime.now():%y%m%d_%H%M%S}.png"), "PNG (*.png)")
        if not path:
            return
        if self.chart.save_png(path):
            self._set_status(f"그림을 저장했습니다: {path}", "rgb(22, 125, 72)")
            print(f"[표고단면] 그림 저장: {path}")

    def add_lines_layer(self):
        from qgis.core import QgsLineSymbol, QgsPalLayerSettings, QgsRuleBasedRenderer, QgsVectorLayerSimpleLabeling

        from .zone_report_file import text_format

        if not self.lines:
            return
        crs = self._source_crs()
        layer = QgsVectorLayer(f"LineString?crs={crs.authid()}&field=name:string",
                               f"단면선 {datetime.datetime.now():%H%M%S}", "memory")
        features = []
        for name, line in self.lines:
            feature = QgsFeature(layer.fields())
            feature.setGeometry(line)
            feature.setAttributes([name])
            features.append(feature)
        layer.dataProvider().addFeatures(features)
        root = QgsRuleBasedRenderer.Rule(None)
        for (name, _line), color in zip(self.lines, COLORS):
            symbol = QgsLineSymbol.createSimple({"line_color": color, "line_width": "0.6", "line_width_unit": "MM"})
            root.appendChild(QgsRuleBasedRenderer.Rule(symbol, filterExp=f"\"name\" = '{name}'", label=f"{name}–{name}′"))
        layer.setRenderer(QgsRuleBasedRenderer(root))
        settings = QgsPalLayerSettings()
        settings.fieldName = "name"
        settings.setFormat(text_format(9, bold=True))
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(True)
        project = QgsProject.instance()
        tree = project.layerTreeRoot()
        group = tree.findGroup("●표고 단면") or tree.insertGroup(0, "●표고 단면")
        project.addMapLayer(layer, False)
        group.addLayer(layer)
        self._set_status(f"단면선을 지도에 올렸습니다: {layer.name()}", "rgb(22, 125, 72)")


def setup_section_tab(iface, dock):
    return SectionController(iface, dock)
