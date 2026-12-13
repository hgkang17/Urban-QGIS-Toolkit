
import os

from qgis.core import (
    QgsDataSourceUri,
    QgsNetworkAccessManager,
    QgsProject,
    QgsRasterLayer,
    QgsSettings,
)
from qgis.PyQt import QtCore, QtGui, QtNetwork

SETTINGS = "khg_plugin/"
TMS_URL = "https://webgis.neins.go.kr/tms/{service}/{key}/{{z}}/{{x}}/{{y}}"
ZOOM_MIN, ZOOM_MAX = 8, 19
TOP_GROUP = "●국토환경성평가지도"
GUIDE_URL = "https://ecvam.neins.go.kr/contents/contents02.do"
CHECK_TILE = (13, 6986, 3180)

LAYERS = (
    ("cb_ecvam_total", "ECVAM_nem_ecvam", "국토환경성평가지도 (종합)"),
    ("cb_ecvam_law", "ECVAM_nem_law", "법제적 평가결과"),
    ("cb_ecvam_eco", "ECVAM_nem_eco", "환경·생태적 평가결과"),
)

COLOR_HINT = "rgb(85, 93, 109)"
COLOR_OK = "rgb(30, 120, 60)"
COLOR_WARN = "rgb(200, 90, 20)"


def ecvam_key(dock_widget):
    edit = getattr(dock_widget, "input_ecvam_key", None)
    return edit.text().strip() if edit is not None else ""


def bind_ecvam_key(dock_widget):
    edit = getattr(dock_widget, "input_ecvam_key", None)
    checkbox = getattr(dock_widget, "cb_save_ecvam_key", None)
    if edit is None or checkbox is None:
        return
    settings = QgsSettings()
    saved = settings.value(SETTINGS + "save_ecvam_key_checked", False, type=bool)
    checkbox.setChecked(saved)
    if saved:
        edit.setText(settings.value(SETTINGS + "ecvam_key", ""))
    icon = os.path.join(os.path.dirname(__file__), "icons", "check_white.svg").replace("\\", "/")
    checkbox.setStyleSheet(checkbox.styleSheet() + f"QCheckBox::indicator:checked {{ image: url({icon}); }}")

    def save(*_args):
        store = QgsSettings()
        checked = checkbox.isChecked()
        store.setValue(SETTINGS + "save_ecvam_key_checked", checked)
        if checked:
            store.setValue(SETTINGS + "ecvam_key", edit.text().strip())
        else:
            store.remove(SETTINGS + "ecvam_key")

    checkbox.toggled.connect(save)
    edit.editingFinished.connect(save)


def tile_url(service, key):
    return TMS_URL.format(service=service, key=key)


def xyz_source(url):
    uri = QgsDataSourceUri()
    uri.setParam("type", "xyz")
    uri.setParam("url", url)
    uri.setParam("zmin", str(ZOOM_MIN))
    uri.setParam("zmax", str(ZOOM_MAX))
    return bytes(uri.encodedUri()).decode()


def check_key(key, timeout_ms=10000):
    z, x, y = CHECK_TILE
    url = tile_url("ECVAM_nem_ecvam", key).replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
    request = QtNetwork.QNetworkRequest(QtCore.QUrl(url))
    request.setTransferTimeout(timeout_ms)
    reply = QgsNetworkAccessManager.instance().blockingGet(request)
    if reply.error() != QtNetwork.QNetworkReply.NoError:
        status = reply.attribute(QtNetwork.QNetworkRequest.HttpStatusCodeAttribute)
        return f"국토환경성평가지도 서버에 연결하지 못했습니다(HTTP {status or '-'})."
    body = bytes(reply.content())
    if not body.startswith(b"\x89PNG") and not body.startswith(b"\xff\xd8"):
        return "API KEY 가 맞지 않습니다. 설정 탭의 국토환경성 API KEY 를 확인하세요."
    return None


GRADE_COLORS = (
    (1, (51, 102, 0)),
    (2, (153, 204, 0)),
    (3, (204, 204, 0)),
    (4, (204, 153, 0)),
    (5, (204, 0, 0)),
)
GRADE_SERVICE = "ECVAM_nem_ecvam"
GRADE_ZOOM = 16
GRADE_MAX_TILES = 400


def _tile_range(rect_3857, zoom):
    world = 20037508.342789244
    size = 2 * world / (2 ** zoom)
    x0 = int((rect_3857.xMinimum() + world) // size)
    x1 = int((rect_3857.xMaximum() + world) // size)
    y0 = int((world - rect_3857.yMaximum()) // size)
    y1 = int((world - rect_3857.yMinimum()) // size)
    return x0, x1, y0, y1, size, world


def grade_array(rgba):
    import numpy

    rgb = rgba[..., :3].astype("int32")
    grades = numpy.zeros(rgba.shape[:2], dtype="uint8")
    best = numpy.full(rgba.shape[:2], 1 << 30, dtype="int64")
    for grade, color in GRADE_COLORS:
        distance = ((rgb - numpy.array(color)) ** 2).sum(axis=-1)
        closer = distance < best
        grades[closer] = grade
        best[closer] = distance[closer]
    grades[rgba[..., 3] < 128] = 0
    return grades


def build_grade_raster(key, rect_3857, output_tif, target_crs="EPSG:5186", cancel_event=None, progress=None):
    import numpy
    from osgeo import gdal, osr

    zoom = GRADE_ZOOM
    while True:
        x0, x1, y0, y1, size, world = _tile_range(rect_3857, zoom)
        if (x1 - x0 + 1) * (y1 - y0 + 1) <= GRADE_MAX_TILES or zoom <= ZOOM_MIN:
            break
        zoom -= 1
    width, height = (x1 - x0 + 1) * 256, (y1 - y0 + 1) * 256
    rgba = numpy.zeros((height, width, 4), dtype="uint8")
    total = (x1 - x0 + 1) * (y1 - y0 + 1)
    done = 0
    for ty in range(y0, y1 + 1):
        for tx in range(x0, x1 + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("취소했습니다")
            url = tile_url(GRADE_SERVICE, key).replace("{z}", str(zoom)).replace("{x}", str(tx)).replace("{y}", str(ty))
            request = QtNetwork.QNetworkRequest(QtCore.QUrl(url))
            request.setTransferTimeout(30000)
            reply = QgsNetworkAccessManager.instance().blockingGet(request)
            body = bytes(reply.content())
            done += 1
            if progress is not None:
                progress(done, total)
            if not body.startswith(b"\x89PNG"):
                if body[:15].lower().startswith((b"<!doctype", b"<html")):
                    raise RuntimeError("국토환경성평가지도 API KEY 가 맞지 않습니다(설정 탭 확인).")
                continue
            memory = f"/vsimem/ecvam_{zoom}_{tx}_{ty}.png"
            gdal.FileFromMemBuffer(memory, body)
            tile = gdal.Open(memory)
            if tile.RasterCount == 1 and tile.GetRasterBand(1).GetColorTable() is not None:
                expanded = f"/vsimem/ecvam_{zoom}_{tx}_{ty}_rgba.tif"
                tile = gdal.Translate(expanded, tile, options=gdal.TranslateOptions(rgbExpand="rgba"))
                bands = [tile.GetRasterBand(i + 1).ReadAsArray() for i in range(tile.RasterCount)]
                tile = None
                gdal.Unlink(expanded)
            else:
                bands = [tile.GetRasterBand(i + 1).ReadAsArray() for i in range(tile.RasterCount)]
                tile = None
            gdal.Unlink(memory)
            if len(bands) == 1:
                bands = [bands[0], bands[0], bands[0], numpy.full_like(bands[0], 255)]
            elif len(bands) == 2:
                bands = [bands[0], bands[0], bands[0], bands[1]]
            elif len(bands) == 3:
                bands.append(numpy.full_like(bands[0], 255))
            row, col = (ty - y0) * 256, (tx - x0) * 256
            rgba[row:row + 256, col:col + 256] = numpy.dstack(bands[:4])
    grades = grade_array(rgba)

    source = gdal.GetDriverByName("MEM").Create("", width, height, 1, gdal.GDT_Byte)
    pixel = size / 256
    source.SetGeoTransform((x0 * size - world, pixel, 0, world - y0 * size, 0, -pixel))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(3857)
    source.SetProjection(srs.ExportToWkt())
    band = source.GetRasterBand(1)
    band.WriteArray(grades)
    band.SetNoDataValue(0)
    result = gdal.Warp(output_tif, source, options=gdal.WarpOptions(
        format="GTiff", dstSRS=target_crs, resampleAlg="near", srcNodata=0, dstNodata=0,
        creationOptions=["COMPRESS=DEFLATE"],
    ))
    if result is None:
        raise RuntimeError(gdal.GetLastErrorMsg() or "국토환경성평가 등급 래스터를 만들지 못했습니다.")
    result = None
    source = None
    return total, zoom


def apply_grade_renderer(layer):
    from qgis.core import QgsColorRampShader, QgsRasterShader, QgsSingleBandPseudoColorRenderer

    items = [QgsColorRampShader.ColorRampItem(grade, QtGui.QColor(*color), f"{grade}등급")
             for grade, color in GRADE_COLORS]
    function = QgsColorRampShader()
    function.setColorRampType(QgsColorRampShader.Type.Discrete)
    function.setColorRampItemList(items)
    shader = QgsRasterShader()
    shader.setRasterShaderFunction(function)
    layer.setRenderer(QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, shader))
    layer.triggerRepaint()


class EcvamController:

    def __init__(self, iface, dock):
        self.iface = iface
        self.dock = dock
        self.checkboxes = {name: getattr(dock, name) for name, _service, _title in LAYERS}
        self.opacity = dock.spin_ecvam_opacity
        self.status = dock.label_ecvam_status
        self.add_button = dock.btn_ecvam_add
        dock.btn_ecvam_add.clicked.connect(self.add_layers)
        dock.btn_ecvam_site.clicked.connect(
            lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(GUIDE_URL)))
        self._bind_choices()

    def _bind_choices(self):
        settings = QgsSettings()
        for name, box in self.checkboxes.items():
            box.setChecked(settings.value(SETTINGS + "ecvam_" + name, box.isChecked(), type=bool))
            box.toggled.connect(lambda checked, name=name: QgsSettings().setValue(SETTINGS + "ecvam_" + name, checked))
        self.opacity.setValue(settings.value(SETTINGS + "ecvam_opacity", self.opacity.value(), type=int))
        self.opacity.valueChanged.connect(lambda value: QgsSettings().setValue(SETTINGS + "ecvam_opacity", value))

    def _set_status(self, text, color=None):
        from .error_text import humanize_status

        self.status.setText(humanize_status(text))
        self.status.setStyleSheet(f"color: {color or COLOR_HINT};")

    def chosen(self):
        return [(service, title) for name, service, title in LAYERS if self.checkboxes[name].isChecked()]

    def add_layers(self):
        chosen = self.chosen()
        if not chosen:
            self._set_status("올릴 지도를 하나 이상 고르세요.", COLOR_WARN)
            return
        key = ecvam_key(self.dock)
        if not key:
            self._set_status("설정 탭에 국토환경성평가지도 API KEY 를 넣어 주세요.", COLOR_WARN)
            return
        self._set_status("API KEY 확인 중...")
        QtCore.QCoreApplication.processEvents()
        problem = check_key(key)
        if problem:
            self._set_status(problem, COLOR_WARN)
            return

        project = QgsProject.instance()
        root = project.layerTreeRoot()
        group = root.findGroup(TOP_GROUP) or root.insertGroup(0, TOP_GROUP)
        existing = {node.name(): node for node in group.findLayers()}
        added, kept = [], []
        for service, title in reversed(chosen):
            if title in existing:
                layer = existing[title].layer()
                if layer is not None and layer.renderer() is not None:
                    layer.renderer().setOpacity(self.opacity.value() / 100)
                    layer.triggerRepaint()
                kept.append(title)
                continue
            layer = QgsRasterLayer(xyz_source(tile_url(service, key)), title, "wms")
            if not layer.isValid():
                self._set_status(f"{title} 레이어를 만들지 못했습니다.", COLOR_WARN)
                return
            layer.renderer().setOpacity(self.opacity.value() / 100)
            project.addMapLayer(layer, False)
            group.insertLayer(0, layer)
            added.append(title)
        group.setExpanded(True)

        parts = []
        if added:
            parts.append(f"{len(added)}개 추가")
        if kept:
            parts.append(f"{len(kept)}개는 이미 있어 불투명도만 맞춤")
        note = ""
        scale = self.iface.mapCanvas().scale() if self.iface else 0
        if scale and scale > 2_500_000:
            note = " · 지금 화면이 너무 넓어 보이지 않을 수 있습니다(시군구 정도로 확대하세요)"
        self._set_status("국토환경성평가지도 " + " · ".join(parts) + note, COLOR_OK)


def setup_ecvam(iface, dock_widget):
    bind_ecvam_key(dock_widget)
    if getattr(dock_widget, "btn_ecvam_add", None) is None:
        return None
    return EcvamController(iface, dock_widget)
