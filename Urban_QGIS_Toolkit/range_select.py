
import re

from qgis.core import QgsCoordinateReferenceSystem, QgsGeometry, QgsMapLayerProxyModel, QgsSettings
from qgis.PyQt import QtCore, QtWidgets

RANGE_ZONE = "zone"
RANGE_CANVAS = "canvas"
RANGE_DISTRICT = "district"
CANVAS_NAME = "현재화면"
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
METRIC_CRS = QgsCoordinateReferenceSystem("EPSG:5186")
ZONE_SCALE = 2.5
CANVAS_MARGIN = 200


def range_rect(geometry, crs, zone=True):
    from .zone_report_file import transformed

    rect = transformed(geometry, crs, METRIC_CRS).boundingBox()
    if zone:
        rect.scale(ZONE_SCALE)
    else:
        rect.grow(CANVAS_MARGIN)
    return rect


def range_text(zone=True):
    return f"구역계 {ZONE_SCALE:g}배 범위" if zone else f"화면 + {CANVAS_MARGIN}m"


def safe_name(text):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", text or "").strip("_") or "구역계"


class RangeSelector(QtCore.QObject):

    changed = QtCore.pyqtSignal()

    def __init__(self, parent, dock, prefix, settings_key, default=RANGE_DISTRICT, iface=None):
        super().__init__(parent)
        self.iface = iface
        self.settings_key = settings_key
        self.layer_combo = getattr(dock, f"combo_{prefix}_zone_layer", None)
        self.radios = {
            RANGE_ZONE: getattr(dock, f"rb_{prefix}_range_zone", None),
            RANGE_CANVAS: getattr(dock, f"rb_{prefix}_range_canvas", None),
            RANGE_DISTRICT: getattr(dock, f"rb_{prefix}_range_district", None),
        }
        self.radios = {key: radio for key, radio in self.radios.items() if radio is not None}
        self.available = self.layer_combo is not None and RANGE_ZONE in self.radios and RANGE_DISTRICT in self.radios
        if not self.available:
            return
        self.layer_combo.setFilters(QgsMapLayerProxyModel.PolygonLayer)
        try:
            self.layer_combo.setAllowEmptyLayer(True, "구역계 레이어 선택")
        except TypeError:
            self.layer_combo.setAllowEmptyLayer(True)
        self.layer_combo.setLayer(None)
        self.group = QtWidgets.QButtonGroup(self)
        for radio in self.radios.values():
            self.group.addButton(radio)
        saved = QgsSettings().value(settings_key, default)
        (self.radios.get(saved) or self.radios[default]).setChecked(True)
        for radio in self.radios.values():
            radio.toggled.connect(self._on_toggled)

    def _on_toggled(self, checked):
        if not checked:
            return
        QgsSettings().setValue(self.settings_key, self.value())
        self.changed.emit()

    def value(self):
        if not self.available:
            return RANGE_DISTRICT
        for key, radio in self.radios.items():
            if radio.isChecked():
                return key
        return RANGE_DISTRICT

    def is_area(self):
        return self.value() in (RANGE_ZONE, RANGE_CANVAS)

    def set_value(self, key):
        radio = self.radios.get(key)
        if radio is not None:
            radio.setChecked(True)

    def apply_ui(self, busy=False):
        if not self.available:
            return
        self.layer_combo.setEnabled(self.value() == RANGE_ZONE and not busy)
        for radio in self.radios.values():
            radio.setEnabled(not busy)

    def area(self):
        if self.value() == RANGE_CANVAS:
            return canvas_area(self.iface)
        from .zone_report_file import zone_geometry

        layer = self.layer_combo.currentLayer() if self.available else None
        if layer is None:
            return None, "받을 구역계(면) 레이어를 골라 주세요."
        if not layer.crs().isValid():
            return None, f"'{layer.name()}' 레이어의 좌표계가 정해져 있지 않습니다."
        zone, _count = zone_geometry(layer)
        if zone is None or zone.isEmpty():
            return None, f"'{layer.name()}' 레이어에 도형이 없습니다."
        return (zone, layer.crs(), layer.name()), None


def canvas_area(iface):
    canvas = iface.mapCanvas() if iface is not None else None
    if canvas is None:
        return None, "지도 화면을 찾지 못했습니다."
    extent = canvas.extent()
    crs = canvas.mapSettings().destinationCrs()
    if extent.isEmpty() or not crs.isValid():
        return None, "지도 화면 범위(좌표계)를 알 수 없습니다. 레이어를 하나 불러온 뒤 해 주세요."
    return (QgsGeometry.fromRect(extent), crs, CANVAS_NAME), None
