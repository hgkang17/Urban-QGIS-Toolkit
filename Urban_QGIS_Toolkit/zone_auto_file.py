
import hashlib
import json
import os
import threading

from osgeo import ogr

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt import QtCore, QtGui, QtWidgets

from .city_bbox_data import CITY_BBOX
from . import continuous_theme_file as theme

WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
WORK_CRS = QgsCoordinateReferenceSystem("EPSG:5186")
CADASTRAL_CODE = "LP_PA_CBND_BUBUN"
SIGG_CODE = "LT_C_ADSIGG_INFO"
OWNER_FIELD = "소유_소유대분류"
CONTOUR_MARGIN = 200.0
POLL_MS = 400
MAX_SPLIT_DEPTH = 4
VIEW_MARGIN_RATIO = 0.4
VIEW_MARGIN_MIN = 200.0
VIEW_MARGIN_MAX = 1500.0
DATA_GROW_RATIO = 0.15

PLAN_THEMES = (
    ("zoning", "용도지역", ("LT_C_UQ111", "LT_C_UQ112", "LT_C_UQ113", "LT_C_UQ114"), "uname"),
    ("use_district", "용도지구",
     ("LT_C_UQ121", "LT_C_UQ123", "LT_C_UQ124", "LT_C_UQ125", "LT_C_UQ126", "LT_C_UQ128", "LT_C_UQ129", "LT_C_UQ130"),
     "uname"),
    ("facility", "도시계획시설",
     ("LT_C_UPISUQ151", "LT_C_UPISUQ152", "LT_C_UPISUQ153", "LT_C_UPISUQ154", "LT_C_UPISUQ155",
      "LT_C_UPISUQ156", "LT_C_UPISUQ157", "LT_C_UPISUQ158"), "atrb_se"),
    ("unit_plan", "지구단위계획구역", ("LT_C_UPISUQ161",), "atrb_se"),
)


def view_margin(rect):
    side = max(rect.width(), rect.height())
    return min(VIEW_MARGIN_MAX, max(VIEW_MARGIN_MIN, side * VIEW_MARGIN_RATIO))


def view_rect(zone, zone_crs):
    from .zone_report_file import MAP_ASPECT, transformed

    rect = transformed(zone, zone_crs, WORK_CRS).boundingBox()
    margin = view_margin(rect)
    rect = rect.buffered(margin)
    width, height = rect.width(), rect.height()
    if width < height * MAP_ASPECT:
        width = height * MAP_ASPECT
    else:
        height = width / MAP_ASPECT
    center = rect.center()
    return QgsRectangle(center.x() - width / 2, center.y() - height / 2,
                        center.x() + width / 2, center.y() + height / 2), margin


def data_rect(view):
    return view.buffered(max(view.width(), view.height()) * DATA_GROW_RATIO)


def run_blocking(func, *args, on_tick=None, **kwargs):
    box = {}

    def work():
        try:
            box["value"] = func(*args, **kwargs)
        except BaseException as error:
            box["error"] = error

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    while thread.is_alive():
        QtWidgets.QApplication.processEvents()
        if on_tick is not None:
            on_tick()
        thread.join(0.05)
    if on_tick is not None:
        on_tick()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def stable_color(text):
    digest = hashlib.md5(text.encode("utf-8")).digest()
    from qgis.PyQt import QtGui

    return QtGui.QColor.fromHsv(digest[0] * 359 // 255, 110 + digest[1] % 80, 200 + digest[2] % 50).name()


def resolve_region(sido, name):
    from .elevation_analysis_file import DISTRICTS

    candidates = [p for p in theme.PROVINCES if sido == p[0] or sido in p[1] or sido in p[2]]
    for province in candidates:
        token = province[4]
        if token == "세종" or name in DISTRICTS.get(token, []):
            return province, token
    if candidates:
        return candidates[0], candidates[0][4]
    return None, None


def regions_from_codes(codes):
    regions = []
    for code in sorted(set(codes)):
        if code not in CITY_BBOX:
            continue
        sido, name = CITY_BBOX[code][:2]
        province, token = resolve_region(sido, name)
        if province is None:
            continue
        regions.append({"code": code, "sido": sido, "name": name, "province": province, "token": token})
    return regions


def bbox_candidates(zone_4326):
    box = zone_4326.boundingBox()
    found = []
    for code, (_sido, _name, xmin, ymin, xmax, ymax) in CITY_BBOX.items():
        if QgsRectangle(xmin, ymin, xmax, ymax).intersects(box):
            found.append(code)
    return found


def geometry_from_geojson(geometry_json):
    ogr_geometry = ogr.CreateGeometryFromJson(json.dumps(geometry_json))
    if ogr_geometry is None:
        return QgsGeometry()
    return QgsGeometry.fromWkt(ogr_geometry.ExportToWkt())


def fetch_features(api_key, code, rect, fetch):
    params = {
        "service": "data",
        "request": "GetFeature",
        "format": "json",
        "data": code,
        "geomFilter": f"BOX({rect.xMinimum()},{rect.yMinimum()},{rect.xMaximum()},{rect.yMaximum()})",
        "crs": "epsg:4326",
        "key": api_key,
    }
    data = fetch(params)
    root = (data or {}).get("response", {})
    status = root.get("status")
    if status == "NOT_FOUND":
        return [], 0
    if status != "OK":
        text = (root.get("error") or {}).get("text") or f"응답 상태 {status}"
        raise RuntimeError(text.replace(api_key, "***"))
    features = root.get("result", {}).get("featureCollection", {}).get("features", []) or []
    try:
        total = int((root.get("record") or {}).get("total") or len(features))
    except (TypeError, ValueError):
        total = len(features)
    return features, total


def zone_region_codes(zone_4326, api_key, fetch, shapes=None):
    candidates = bbox_candidates(zone_4326)
    if api_key:
        try:
            features, _total = fetch_features(api_key, SIGG_CODE, zone_4326.boundingBox(), fetch)
            codes = []
            for feature in features:
                props = {str(k).lower(): v for k, v in (feature.get("properties") or {}).items()}
                code = str(props.get("sig_cd") or "").strip()
                shape = geometry_from_geojson(feature.get("geometry"))
                if code and shape.intersects(zone_4326):
                    codes.append(code)
                    if shapes is not None:
                        shapes.append(shape)
            if codes:
                return codes, "VWorld 시군구 경계"
        except Exception as error:
            print(f"[종합분석] 시군구 경계 조회 실패, 경계 사각형으로 대신함: {error}")
    return candidates, "시군구 경계 사각형"


def fetch_cadastral_features(api_key, zone_4326, fetch, rect=None, depth=0, progress=None, code=CADASTRAL_CODE):
    rect = rect or zone_4326.boundingBox()
    features, total = fetch_features(api_key, code, rect, fetch)
    if progress:
        progress(len(features))
    if total <= len(features) or depth >= MAX_SPLIT_DEPTH:
        return features
    merged, seen = [], set()
    cx, cy = rect.center().x(), rect.center().y()
    quarters = (
        QgsRectangle(rect.xMinimum(), rect.yMinimum(), cx, cy),
        QgsRectangle(cx, rect.yMinimum(), rect.xMaximum(), cy),
        QgsRectangle(rect.xMinimum(), cy, cx, rect.yMaximum()),
        QgsRectangle(cx, cy, rect.xMaximum(), rect.yMaximum()),
    )
    for quarter in quarters:
        if not QgsGeometry.fromRect(quarter).intersects(zone_4326):
            continue
        for feature in fetch_cadastral_features(api_key, zone_4326, fetch, quarter, depth + 1, progress, code):
            key = feature_pnu(feature) or feature.get("id") or id(feature)
            if key in seen:
                continue
            seen.add(key)
            merged.append(feature)
    return merged


def feature_pnu(feature):
    props = feature.get("properties") or {}
    for key, value in props.items():
        if str(key).lower() == "pnu":
            return str(value or "").strip()
    return ""


def cadastral_layer(features, zone_4326, owner_by_pnu=None, name="연속지적도"):
    from qgis.core import QgsCoordinateTransform

    field_names = []
    for feature in features:
        for key in (feature.get("properties") or {}):
            if key not in field_names:
                field_names.append(key)
    layer = QgsVectorLayer(f"MultiPolygon?crs={WORK_CRS.authid()}", name, "memory")
    provider = layer.dataProvider()
    provider.addAttributes(
        [QgsField(key, QtCore.QMetaType.Type.QString) for key in field_names]
        + [QgsField(OWNER_FIELD, QtCore.QMetaType.Type.QString)]
    )
    layer.updateFields()
    transform = QgsCoordinateTransform(WGS84, WORK_CRS, QgsProject.instance())
    engine = QgsGeometry.createGeometryEngine(zone_4326.constGet())
    engine.prepareGeometry()
    rows = []
    for feature in features:
        geometry = geometry_from_geojson(feature.get("geometry"))
        if geometry.isEmpty() or not engine.intersects(geometry.constGet()):
            continue
        geometry.transform(transform)
        geometry.convertToMultiType()
        props = feature.get("properties") or {}
        row = QgsFeature(layer.fields())
        row.setGeometry(geometry)
        owner = (owner_by_pnu or {}).get(feature_pnu(feature), "")
        row.setAttributes([None if props.get(key) is None else str(props.get(key)) for key in field_names] + [owner])
        rows.append(row)
    provider.addFeatures(rows)
    layer.updateExtents()
    return layer


def owner_categories(api_key, pnus, progress=None):
    from .owner_classification_file import (
        aggregate_possession_records,
        fetch_possession_records,
        plan_pnu_queries,
    )

    pnus = {pnu for pnu in pnus if pnu}
    if not pnus:
        return {}
    queries = plan_pnu_queries(api_key, pnus)
    records = fetch_possession_records(api_key, queries, progress_callback=progress)
    aggregated = aggregate_possession_records(records, pnus)
    return {pnu: (aggregated.get(pnu) or {}).get("소유대분류") or "조회없음" for pnu in pnus}


def save_layer(layer, gpkg_path, layer_name, title):
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = layer_name
    options.fileEncoding = "UTF-8"
    options.actionOnExistingFile = (
        QgsVectorFileWriter.CreateOrOverwriteLayer if os.path.exists(gpkg_path)
        else QgsVectorFileWriter.CreateOrOverwriteFile
    )
    error = QgsVectorFileWriter.writeAsVectorFormatV3(layer, gpkg_path, QgsProject.instance().transformContext(), options)
    if error[0] != QgsVectorFileWriter.NoError:
        raise RuntimeError(f"저장 실패({layer_name}): {error[1]}")
    saved = QgsVectorLayer(f"{gpkg_path}|layername={layer_name}", title, "ogr")
    if not saved.isValid():
        raise RuntimeError(f"저장한 {title} 을(를) 열지 못했습니다.")
    return saved


def _prop(props, name):
    for key, value in props.items():
        if str(key).lower() == name:
            return None if value is None else str(value).strip()
    return None


UNCLASSIFIED_NAME = "미분류"


def plan_class(props, field):
    from .dict_DB import kcode_dict, kcode_dict_Reverse

    if field == "uname":
        name = _prop(props, "uname") or ""
        return kcode_dict_Reverse.get(name, ""), name
    code = _prop(props, "atrb_se") or ""
    name = kcode_dict.get(code, "") or _prop(props, "dgm_nm") or code
    if "?" in name or "\ufffd" in name:
        name = UNCLASSIFIED_NAME
    return code, name


def plan_color(code, name):
    from qgis.core import QgsApplication, QgsSymbol
    from .dict_DB import STYLES_RANDOM, STYLES_dict
    from .symbol_style_utils import build_symbol_from_style

    key = f"{code} {name}".strip()
    if code and code[:3] not in STYLES_RANDOM and key in STYLES_dict:
        try:
            symbol = QgsSymbol.defaultSymbol(QgsWkbTypes.PolygonGeometry)
            symbol.deleteSymbolLayer(0)
            build_symbol_from_style(symbol, dict(STYLES_dict[key]), QgsApplication.symbolLayerRegistry())
            return symbol.color().name()
        except Exception:
            pass
    return stable_color(name or code or "?")


def plan_symbol(code, name):
    from qgis.core import QgsApplication, QgsFillSymbol, QgsSymbol
    from .dict_DB import STYLES_RANDOM, STYLES_dict
    from .symbol_style_utils import build_symbol_from_style

    key = f"{code} {name}".strip()
    if code and code[:3] not in STYLES_RANDOM and key in STYLES_dict:
        try:
            symbol = QgsSymbol.defaultSymbol(QgsWkbTypes.PolygonGeometry)
            symbol.deleteSymbolLayer(0)
            build_symbol_from_style(symbol, dict(STYLES_dict[key]), QgsApplication.symbolLayerRegistry())
            if symbol.symbolLayerCount():
                return symbol
        except Exception:
            pass
    return QgsFillSymbol.createSimple({"color": "0,0,0,0", "style": "no", "outline_color": "230,0,0,255",
                                       "outline_width": "0.15"})


def plan_layer(features, field, title):
    from qgis.core import QgsCategorizedSymbolRenderer, QgsCoordinateTransform, QgsFillSymbol, QgsRendererCategory

    layer = QgsVectorLayer(f"MultiPolygon?crs={WORK_CRS.authid()}", title, "memory")
    provider = layer.dataProvider()
    provider.addAttributes([QgsField("코드", QtCore.QMetaType.Type.QString),
                            QgsField("분류명", QtCore.QMetaType.Type.QString)]
                           + [QgsField(name, QtCore.QMetaType.Type.QString) for name in ROAD_STAMP_FIELDS])
    layer.updateFields()
    transform = QgsCoordinateTransform(WGS84, WORK_CRS, QgsProject.instance())
    rows, names = [], {}
    for feature in features:
        geometry = geometry_from_geojson(feature.get("geometry"))
        if geometry.isEmpty():
            continue
        code, name = plan_class(feature.get("properties") or {}, field)
        if not name:
            continue
        geometry.transform(transform)
        geometry.convertToMultiType()
        row = QgsFeature(layer.fields())
        row.setGeometry(geometry)
        props = feature.get("properties") or {}
        row.setAttributes([code, name] + [_prop(props, field_name) for field_name in ROAD_STAMP_FIELDS])
        rows.append(row)
        names.setdefault(name, code)
    provider.addFeatures(rows)
    layer.updateExtents()
    categories = []
    for name in sorted(names, key=lambda item: (names[item], item)):
        categories.append(QgsRendererCategory(name, plan_symbol(names[name], name), name))
    layer.setRenderer(QgsCategorizedSymbolRenderer("분류명", categories))
    return layer


ROAD_STAMP_FIELDS = ("grad_se", "pmi_nam", "road_ty", "road_no")
ROAD_STAMP_EXPRESSION = (
    "CASE WHEN coalesce(\"road_no\", '') <> '' THEN "
    "coalesce(\"grad_se\", '') || '(' || left(coalesce(\"pmi_nam\", ''), 1) || ')' || '\n' || "
    "coalesce(\"road_ty\", '') || '-' || \"road_no\" END"
)
STAMP_FONT_SIZE = 7


def _stamp_format(color, background):
    from qgis.core import QgsTextFormat

    text = QgsTextFormat()
    text.setFont(QtGui.QFont("Malgun Gothic"))
    text.setSize(STAMP_FONT_SIZE)
    text.setSizeUnit(Qgis.RenderUnit.Points)
    text.setColor(QtGui.QColor(color))
    text.setBackground(background)
    return text


def zoning_stamp_labeling():
    from qgis.core import QgsPalLayerSettings, QgsTextBackgroundSettings, QgsVectorLayerSimpleLabeling

    box = QgsTextBackgroundSettings()
    box.setEnabled(True)
    box.setType(QgsTextBackgroundSettings.ShapeType.ShapeRectangle)
    box.setSizeType(QgsTextBackgroundSettings.SizeType.SizeBuffer)
    box.setSize(QtCore.QSizeF(1.2, 0.6))
    box.setSizeUnit(Qgis.RenderUnit.Millimeters)
    box.setFillColor(QtGui.QColor(0, 0, 0, 0))
    box.setStrokeColor(QtGui.QColor(0, 0, 0))
    box.setStrokeWidth(0.26)
    box.setStrokeWidthUnit(Qgis.RenderUnit.Millimeters)
    settings = QgsPalLayerSettings()
    settings.fieldName = "분류명"
    settings.placement = Qgis.LabelPlacement.Horizontal
    settings.setFormat(_stamp_format("#000000", box))
    return QgsVectorLayerSimpleLabeling(settings)


def road_stamp_labeling():
    from qgis.core import (QgsMarkerSymbol, QgsPalLayerSettings, QgsSimpleMarkerSymbolLayer,
                           QgsSimpleMarkerSymbolLayerBase, QgsTextBackgroundSettings, QgsVectorLayerSimpleLabeling)

    marker = QgsMarkerSymbol()
    marker.deleteSymbolLayer(0)
    circle = QgsSimpleMarkerSymbolLayer()
    circle.setColor(QtGui.QColor(0, 0, 0, 0))
    circle.setStrokeColor(QtGui.QColor("blue"))
    marker.appendSymbolLayer(circle)
    bar = QgsSimpleMarkerSymbolLayer()
    bar.setShape(QgsSimpleMarkerSymbolLayerBase.Shape.Line)
    bar.setAngle(90)
    bar.setColor(QtGui.QColor("blue"))
    bar.setStrokeColor(QtGui.QColor("blue"))
    marker.appendSymbolLayer(bar)
    background = QgsTextBackgroundSettings()
    background.setEnabled(True)
    background.setType(QgsTextBackgroundSettings.ShapeType.ShapeMarkerSymbol)
    background.setSizeType(QgsTextBackgroundSettings.SizeType.SizeBuffer)
    background.setSize(QtCore.QSizeF(1.5, 1.5))
    background.setSizeUnit(Qgis.RenderUnit.Millimeters)
    background.setMarkerSymbol(marker)
    settings = QgsPalLayerSettings()
    settings.fieldName = ROAD_STAMP_EXPRESSION
    settings.isExpression = True
    settings.multilineAlign = Qgis.LabelMultiLineAlignment.Center
    settings.placement = Qgis.LabelPlacement.Horizontal
    settings.setFormat(_stamp_format("#0000ff", background))
    return QgsVectorLayerSimpleLabeling(settings)


def building_layer(features, title):
    from qgis.core import QgsCategorizedSymbolRenderer, QgsCoordinateTransform, QgsFillSymbol, QgsRendererCategory
    from . import vworld_building_api as vapi

    layer = QgsVectorLayer(f"MultiPolygon?crs={WORK_CRS.authid()}", title, "memory")
    provider = layer.dataProvider()
    provider.addAttributes([QgsField("주용도", QtCore.QMetaType.Type.QString),
                            QgsField("건물명", QtCore.QMetaType.Type.QString)])
    layer.updateFields()
    transform = QgsCoordinateTransform(WGS84, WORK_CRS, QgsProject.instance())
    rows, uses = [], set()
    for feature in features:
        geometry = geometry_from_geojson(feature.get("geometry"))
        if geometry.isEmpty():
            continue
        row_values = vapi.building_row(feature, None)
        use = row_values.get("주용도") or "미분류"
        geometry.transform(transform)
        geometry.convertToMultiType()
        row = QgsFeature(layer.fields())
        row.setGeometry(geometry)
        row.setAttributes([use, row_values.get("건물명")])
        rows.append(row)
        uses.add(use)
    provider.addFeatures(rows)
    layer.updateExtents()
    categories = [
        QgsRendererCategory(use, QgsFillSymbol.createSimple(
            {"color": building_use_color(use), "outline_color": "#505050", "outline_width": "0.1"}), use)
        for use in sorted(uses)
    ]
    layer.setRenderer(QgsCategorizedSymbolRenderer("주용도", categories))
    return layer


BUILDING_USE_COLORS = {
    "단독주택": "#f6d26b", "공동주택": "#f0a542", "제1종근린생활시설": "#f28a8a", "제2종근린생활시설": "#e8627a",
    "판매시설": "#d94b8c", "업무시설": "#8f7fd6", "숙박시설": "#b38ad9", "공장": "#7f9fb5",
    "창고시설": "#9cb3c4", "위험물저장및처리시설": "#6c7f8f", "동물및식물관련시설": "#a7d17f",
    "교육연구시설": "#6fb3e0", "노유자시설": "#8fd0c8", "종교시설": "#c9a27a", "의료시설": "#78c6a3",
    "문화및집회시설": "#c78fd1", "운동시설": "#8fcf8f", "자동차관련시설": "#b0b0b0",
    "자원순환관련시설": "#8a9a7a", "미분류": "#d0d0d0",
}


def building_use_color(use):
    return BUILDING_USE_COLORS.get((use or "").replace(" ", ""), stable_color(use or "미분류"))


def renderer_codes(layer):
    from qgis.core import QgsCategorizedSymbolRenderer

    renderer = layer.renderer() if hasattr(layer, "renderer") else None
    if isinstance(renderer, QgsCategorizedSymbolRenderer):
        return {str(category.value()) for category in renderer.categories()}
    return set()


def sort_theme_layers(layers):
    from .farm_forest_file import FARMLAND_LEGEND, FOREST_LEGEND
    from .ecology_file import ECOLOGY_LEGEND

    farmland = {code for code, _label, _color in FARMLAND_LEGEND}
    forest = {code for code, _label, _color in FOREST_LEGEND}
    ecology = {code for code, _label, _color in ECOLOGY_LEGEND}
    found = {}
    for layer in layers:
        if not isinstance(layer, QgsVectorLayer) or layer.geometryType() != QgsWkbTypes.PolygonGeometry:
            continue
        if layer.customProperty("k_auto/jimok_of"):
            continue
        codes = renderer_codes(layer)
        if codes and codes <= farmland:
            key = "farmland"
        elif codes and codes <= forest:
            key = "forest"
        elif layer.name().startswith("생태자연도") or (codes and codes <= ecology):
            key = "ecology"
        else:
            continue
        if layer not in found.setdefault(key, []):
            found[key].append(layer)
    return found


def empty_theme_layer(name, legend):
    from .farm_forest_file import apply_legend

    layer = QgsVectorLayer(f"MultiPolygon?crs={WORK_CRS.authid()}&field=MNUM:string(40)", name, "memory")
    if legend:
        apply_legend(layer, legend)
    layer.setCustomProperty("k_auto/zone_empty", True)
    return layer


def group_layers(group_name):
    group = QgsProject.instance().layerTreeRoot().findGroup(group_name)
    if group is None:
        return []
    return [node.layer() for node in group.findLayers() if node.layer() is not None]


class ZoneAutoPipeline(QtCore.QObject):

    def __init__(self, dock, iface, zone, zone_crs, zone_title, folder, wanted, report, done, fetch=None):
        super().__init__(dock)
        self.dock = dock
        self.iface = iface
        self.zone_title = zone_title
        self.folder = folder
        self.wanted = set(wanted)
        self.report = report
        self.done = done
        if fetch is None:
            from .Kras_api_file import _fetch_vworld_2d_pages

            def fetch(params):
                return _fetch_vworld_2d_pages(params)
        self.fetch = fetch
        from .zone_report_file import transformed

        self.zone_4326 = transformed(zone, zone_crs, WGS84)
        self.zone, self.zone_crs = zone, zone_crs
        view_5186, self.view_margin = view_rect(zone, zone_crs)
        self.view_4326 = transformed(QgsGeometry.fromRect(data_rect(view_5186)), WORK_CRS, WGS84)
        self.view_5186 = view_5186
        self.region_shapes = []
        self.zone_pnus = set()
        self._cancel_event = threading.Event()
        self.sources = {}
        self.notes = []
        self.regions = []
        self.regions_failed = False
        self.cancelled = False
        self._steps = []
        self._waiting = None
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)
        self._busy_tab = None
        self._posted = None
        self._download_task = None
        self._ngii = None

    def api_key(self):
        edit = getattr(self.dock, "input_API", None)
        return edit.text().strip() if edit is not None else ""

    def logged_in(self):
        return bool(getattr(self.dock, "vworld_context", None))

    def _post(self, percent, text):
        self._posted = (percent, text)

    def _threaded(self, func, *args, **kwargs):
        def tick():
            if getattr(self, "_posted", None) is not None:
                percent, text = self._posted
                self._posted = None
                self.report(percent, text)

        return run_blocking(func, *args, on_tick=tick, **kwargs)

    def note(self, title, reason):
        self.notes.append((title, reason))
        print(f"[종합분석] {title} 건너뜀: {reason}")

    def start(self):
        steps = [(5, "시군구", "구역계가 걸친 시군구 찾는 중...", self.step_regions)]
        steps.append((10, "지목·소유자", "VWorld 연속지적도 받는 중...", self.step_cadastral))
        if "plan" in self.wanted:
            steps.append((22, "관리계획", "VWorld 관리계획(용도지역·지구·시설·지구단위) 받는 중...", self.step_plan))
        if "building" in self.wanted:
            steps.append((26, "건축물", "건축물 정보 받는 중...", self.step_building))
        if "elevation" in self.wanted:
            steps.append((30, "표고·경사", "수치지형도 준비 중...", self.step_elevation))
        if "farm" in self.wanted:
            steps.append((55, "농지·산지", "농지·산지 준비 중...", self.step_farm))
        if "ecology" in self.wanted:
            steps.append((70, "생태자연도", "생태자연도 준비 중...", self.step_ecology))
        self._steps = steps
        self._next()

    def cancel(self):
        self.cancelled = True
        self._cancel_event.set()
        from .vworld_login import cancel_download_task

        if self._download_task is not None:
            cancel_download_task(self._download_task)
        if self._busy_tab is not None and self._busy_tab._queue:
            self._busy_tab.cancel()

    def _next(self):
        if self.cancelled or not self._steps:
            self._timer.stop()
            self.done(self.sources, self.notes, self.cancelled)
            return
        percent, title, text, step = self._steps.pop(0)
        self._step_title = title
        if title in ("시군구", "지목·소유자", "관리계획", "건축물") or not self.regions_failed:
            self.report(percent, text)
            try:
                step()
            except Exception as error:
                if title == "시군구":
                    self.regions_failed = True
                self.note(title, str(error))
                QtCore.QTimer.singleShot(0, self._next)
        else:
            QtCore.QTimer.singleShot(0, self._next)

    def _wait(self, finished, then):
        self._waiting = (finished, then)
        self._timer.start()

    def _poll(self):
        if self._waiting is None:
            self._timer.stop()
            return
        finished, then = self._waiting
        if not finished():
            return
        self._waiting = None
        self._timer.stop()
        try:
            then()
        except Exception as error:
            self.note(getattr(self, "_step_title", "자료 준비"), str(error))
            QtCore.QTimer.singleShot(0, self._next)

    def step_regions(self):
        self.region_shapes = []
        codes, basis = self._threaded(zone_region_codes, self.zone_4326, self.api_key(), self.fetch,
                                      self.region_shapes)
        self.regions = regions_from_codes(codes)
        names = ", ".join(f"{r['sido']} {r['name']}" for r in self.regions) or "없음"
        self.report(None, f"구역계가 걸친 시군구({basis}): {names}")
        print(f"[종합분석] 시군구({basis}): {names}")
        if not self.regions:
            raise RuntimeError("구역계가 걸친 시군구를 찾지 못했습니다(구역계 좌표계를 확인하세요).")
        self._next()

    def step_cadastral(self):
        key = self.api_key()
        wanted = "cadastral" in self.wanted
        if not key:
            self.note("지목·소유자" if wanted else "지적 백판", "VWorld API 인증키가 없습니다(설정 탭)")
            self._next()
            return
        count = [0]

        def progress(added):
            count[0] += added
            self._post(None, f"VWorld 연속지적도 받는 중... {count[0]:,}필지 (구역계 주변까지 · 백판)")

        features = self._threaded(fetch_cadastral_features, key, self.view_4326, self.fetch, progress=progress)
        base = cadastral_layer(features, self.view_4326)
        if base.featureCount():
            self.sources["base"] = [save_layer(base, os.path.join(self.folder, "연속지적도.gpkg"), "base",
                                               f"지적 백판 ({self.zone_title})")]
        layer = cadastral_layer(features, self.zone_4326)
        if layer.featureCount() == 0:
            if wanted:
                self.note("지목·소유자", "구역계 안에 연속지적도 필지가 없습니다")
            self._next()
            return
        pnus = {str(f["pnu"] or "") for f in layer.getFeatures()} if layer.fields().indexOf("pnu") >= 0 else set()
        self.zone_pnus = {pnu for pnu in pnus if len(pnu) == 19}
        if not wanted:
            self._next()
            return
        self.report(18, f"소유자 조회 중... {len(pnus):,}필지 (VWorld 토지소유정보)")

        def owner_progress(query_index, query_total, page_number, page_total, record_count):
            self._post(None, f"소유자 조회 중... {query_index}/{query_total}묶음 · 응답 {record_count:,}건")

        owners = {}
        try:
            owners = self._threaded(owner_categories, key, pnus, progress=owner_progress)
        except Exception as error:
            self.note("소유자", f"소유정보 조회 실패: {error}")
        layer = cadastral_layer(features, self.zone_4326, owners)
        saved = save_layer(layer, os.path.join(self.folder, "연속지적도.gpkg"), "cadastral",
                           f"연속지적도 ({self.zone_title})")
        if not owners:
            saved.setCustomProperty("k_auto/zone_no_owner", True)
        self.sources["cadastral"] = [saved]
        self._next()

    def step_plan(self):
        key = self.api_key()
        if not key:
            self.note("관리계획", "VWorld API 인증키가 없습니다(설정 탭)")
            self._next()
            return
        gpkg = os.path.join(self.folder, "관리계획.gpkg")
        area = self.view_4326
        for theme_key, title, codes, field in PLAN_THEMES:
            if self.cancelled:
                break
            features = []
            for code in codes:
                self.report(None, f"관리계획: {title} 받는 중... ({code})")
                QtWidgets.QApplication.processEvents()
                try:
                    features += self._threaded(fetch_cadastral_features, key, area, self.fetch, code=code)
                except Exception as error:
                    print(f"[종합분석] {title} {code} 받기 실패: {error}")
            layer = plan_layer(features, field, title)
            renderer = layer.renderer()
            saved = save_layer(layer, gpkg, theme_key, f"{title} ({self.zone_title})")
            saved.setRenderer(renderer.clone())
            stamp = {"zoning": zoning_stamp_labeling, "facility": road_stamp_labeling}.get(theme_key)
            if stamp is not None:
                saved.setLabeling(stamp())
                saved.setLabelsEnabled(True)
            self.sources[theme_key] = [saved]
        self._next()

    def step_building(self):
        from . import building_register_api as api
        from . import vworld_building_api as vapi

        key = self.api_key()
        if key:
            self.report(None, "VWorld 건축물정보(건물 도형) 받는 중...")
            box = self.view_4326.boundingBox()
            try:
                features = run_blocking(vapi.fetch_buildings, key,
                                        (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()),
                                        cancel_event=self._cancel_event)
                layer = building_layer(features, f"건축물정보 ({self.zone_title})")
                renderer = layer.renderer()
                saved = save_layer(layer, os.path.join(self.folder, "건축물.gpkg"), "building",
                                   f"건축물정보 ({self.zone_title})")
                saved.setRenderer(renderer.clone())
                self.sources["building"] = [saved]
            except Exception as error:
                self.note("건축물", f"VWorld 건축물정보 받기 실패: {error}")
        else:
            self.note("건축물", "VWorld API 인증키가 없어 건물 도형을 못 받습니다(설정 탭)")

        edit = getattr(self.dock, "input_datagokr_key", None)
        register_key = edit.text().strip() if edit is not None else ""
        if not register_key:
            self.note("건축물", "공공데이터포털 인증키가 없어 건축물대장 주용도를 못 셉니다(설정 탭)")
        elif not self.zone_pnus:
            self.note("건축물", "구역계에 걸친 필지(PNU)가 없어 건축물대장을 조회하지 못했습니다")
        else:
            self.report(None, f"건축물대장 조회 중... 구역계 필지 {len(self.zone_pnus):,}개 (공공데이터포털)")

            def progress(stage, done, total, received):
                pass

            try:
                results, errors, _stats = run_blocking(api.fetch_many, register_key, self.zone_pnus,
                                                       cancel_event=self._cancel_event, progress=progress)
            except Exception as error:
                partial = getattr(error, "partial", None)
                if partial is None:
                    self.note("건축물", f"건축물대장 조회 실패: {error}")
                    results, errors = None, {}
                else:
                    results, errors = partial
                    self.note("건축물", f"건축물대장 일부만 조회: {error}")
            if results is not None:
                counts = {}
                for pnu, items in results.items():
                    for item in items:
                        use = api.building_row(pnu, item).get("주용도") or "미분류"
                        counts[use] = counts.get(use, 0) + 1
                self.sources["building_counts"] = counts
                if errors:
                    self.note("건축물", f"건축물대장 조회 오류 {len(errors):,}필지(그 필지 건물은 빠짐)")
        self._next()

    def elevation_controller(self):
        tools = getattr(self.dock, "spatial_tools_controller", None)
        return getattr(tools, "elevation_controller", None)

    def step_elevation(self):
        from .elevation_analysis_file import SOURCE_NGII

        ctrl = self.elevation_controller()
        if ctrl is None:
            raise RuntimeError("표고경사 탭을 찾지 못했습니다")
        source = getattr(ctrl, "source", lambda: None)()
        print(f"[종합분석] 표고·경사 자료: {'국토지리정보원 수치지형도' if source == SOURCE_NGII else 'VWorld 수치지형도'}"
              " (표고경사 탭 '자료 선택')")
        if source == SOURCE_NGII:
            self._step_elevation_ngii()
        else:
            self._step_elevation_vworld()

    def _step_elevation_vworld(self):
        ctrl = self.elevation_controller()
        self._elevation_zips = []
        self._elevation_missing = []
        for region in self.regions:
            district = "세종시" if region["token"] == "세종" else region["name"]
            filename = ctrl._vworld_filename(region["token"], district)
            analysis = os.path.splitext(filename)[0].replace("2MAP5000_SHP_", "")
            folders = ctrl._existing_zip_folders(filename, analysis)
            if folders:
                self._elevation_zips.append(os.path.join(folders[0], filename))
            else:
                self._elevation_missing.append((filename, analysis))
        if self._elevation_missing and not self.logged_in():
            names = ", ".join(name for name, _a in self._elevation_missing)
            self.note("표고·경사", f"받아 둔 수치지형도가 없고 브이월드 로그인이 안 돼 있습니다({names})")
            self._elevation_missing = []
            if not self._elevation_zips:
                self._next()
                return
        self._download_next_zip()

    def _download_next_zip(self):
        if self.cancelled:
            self._next()
            return
        if not self._elevation_missing:
            self._build_elevation_vworld()
            return
        from .vworld_login import vworld_download_named_file

        ctrl = self.elevation_controller()
        filename, analysis = self._elevation_missing.pop(0)
        self.report(None, f"수치지형도 받는 중... {filename} (크기가 커서 몇 분 걸릴 수 있습니다)")
        state = {"done": False}

        def completed(zip_path):
            from . import download_registry as registry

            registry.remember("수치지형도", filename, os.path.dirname(zip_path))
            self._elevation_zips.append(zip_path)
            state["done"] = True

        def failed(error_text, cancelled=False):
            self.note("표고·경사", f"{filename} 받기 실패: {error_text or '취소'}")
            state["done"] = True

        self._download_task = vworld_download_named_file(
            self.dock, filename, ctrl._output_directory(analysis), completed, failed_callback=failed
        )
        from .download_progress_file import DownloadWatcher
        self._watcher = getattr(self, "_watcher", None) or DownloadWatcher(None, lambda text: self.report(None, text))
        self._watcher.watch(self._download_task, f"수치지형도 받는 중... {filename}")
        if not self._download_task:
            self._download_task = None
            self.note("표고·경사", f"{filename} 받기를 시작하지 못했습니다")
            QtCore.QTimer.singleShot(0, self._download_next_zip)
            return
        self._wait(lambda: state["done"], self._after_zip)

    def _after_zip(self):
        self._download_task = None
        self._download_next_zip()

    def _build_elevation_vworld(self):
        from .zone_report_file import safe_name

        ctrl = self.elevation_controller()
        if not self._elevation_zips:
            self.note("표고·경사", "쓸 수 있는 수치지형도가 없습니다")
            self._next()
            return
        self.report(35, "수치지형도 압축 풀고 등고선 찾는 중...")
        contours = []
        broken = []
        for zip_path in self._elevation_zips:
            extracted = os.path.join(os.path.dirname(zip_path), "수치지형도_SHP")
            found = ctrl._find_contour_shapefiles(extracted) if ctrl._extracted_complete(extracted) else []
            if not found:
                ctrl._background(ctrl._extract_zip_safely, zip_path, extracted)
                found = ctrl._find_contour_shapefiles(extracted)
            broken += ctrl._extract_skipped(extracted)
            contours += found
            QtWidgets.QApplication.processEvents()
        if broken:
            shown = ", ".join(os.path.splitext(name)[0] for name in broken[:5]) + (" 등" if len(broken) > 5 else "")
            self.note("수치지형도 일부 도엽", f"VWorld 원본 ZIP 에서 깨진 도엽 {len(broken)}장 제외({shown})")
        if not contours:
            raise RuntimeError("수치지형도에서 등고선(F0010000)을 찾지 못했습니다")

        work = os.path.join(self.folder, "표고경사")
        os.makedirs(work, exist_ok=True)
        analysis_name = f"종합분석_{safe_name(self.zone_title)}"
        ctrl._remove_result_group(analysis_name)
        margin = ogr.CreateGeometryFromWkt(QgsGeometry.fromRect(data_rect(self.view_5186)).asWkt())
        near = ctrl._background(ctrl._contours_near, contours, margin, WORK_CRS.authid())
        if not near:
            raise RuntimeError("구역계 근처의 등고선 도엽이 없습니다(구역계 위치·좌표계 확인)")
        self.report(42, f"구역계 근처 등고선 {len(near)}개 도엽을 잘라 합치는 중... (전체 {len(contours)}장)")
        QtWidgets.QApplication.processEvents()
        source_gpkg = os.path.join(work, "원본등고선.gpkg")
        ctrl._background(ctrl._merge_contours, near, source_gpkg, WORK_CRS.authid(), margin)
        self._make_elevation_outputs(work, analysis_name, source_gpkg)

    def _make_elevation_outputs(self, work, analysis_name, source_gpkg):
        ctrl = self.elevation_controller()
        self.report(48, "TIN 표고·경사도 만드는 중...")
        QtWidgets.QApplication.processEvents()
        ctrl._build_elevation_outputs(
            work, analysis_name, source_gpkg, None,
            float(ctrl.pixel_size.value()), float(ctrl.contour_interval.value()), WORK_CRS.authid(),
            True, True, float(ctrl.slope_interval.value()),
        )
        project = QgsProject.instance()
        for key, name in (("elevation", f"{analysis_name}_TIN 표고"), ("slope", f"{analysis_name}_경사도(°)")):
            layers = [layer for layer in project.mapLayersByName(name) if isinstance(layer, QgsRasterLayer)]
            if layers:
                self.sources[key] = [layers[0].clone()]
                self.sources.setdefault("tab_layer_ids", []).append(layers[0].id())
            else:
                self.note("표고" if key == "elevation" else "경사", "결과 래스터를 만들지 못했습니다(표고경사 탭 상태 글 참고)")
        self._next()


    def topo_controller(self):
        return getattr(self.dock, "topo_map_controller", None)

    def _topo_folder(self):
        from .elevation_analysis_file import NGII_SCALE, default_data_root
        from .topo_map_file import TOP_FOLDER, scale_folder_name

        topo = self.topo_controller()
        root = topo._effective_root() if topo is not None else default_data_root()
        return os.path.join(root, TOP_FOLDER, scale_folder_name(NGII_SCALE))

    def _step_elevation_ngii(self):
        from . import ngii_api
        from .elevation_analysis_file import NGII_SCALE
        from .topo_map_file import CRS_5179, find_sheets, have_sheet, read_index
        from .zone_report_file import transformed

        if self.elevation_controller() is None:
            raise RuntimeError("표고경사 탭을 찾지 못했습니다")
        area = transformed(QgsGeometry.fromRect(data_rect(self.view_5186)), WORK_CRS,
                           QgsCoordinateReferenceSystem(CRS_5179))
        self.report(None, "국토정보플랫폼 수치지형도(1:5,000) 도엽 찾는 중...")
        items = self._threaded(find_sheets, [area], NGII_SCALE, self._cancel_event)
        usable = [item for item in items if ngii_api.downloadable(item)]
        if not usable:
            raise RuntimeError("구역계 범위에 받을 수 있는 수치지형도(DXF) 도엽이 없습니다")
        if len(usable) < len(items):
            self.note("수치지형도 일부 도엽", f"DXF 가 없는 도엽 {len(items) - len(usable)}장 제외")
        folder = self._topo_folder()
        index = read_index(folder)
        todo = [item for item in usable if not have_sheet(folder, index, item)]
        self._ngii = {"folder": folder, "usable": usable, "todo": todo, "relogged": False}
        print(f"[종합분석] 수치지형도 도엽 {len(usable)}장 (받아 둠 {len(usable) - len(todo)} · 새로 받을 것 {len(todo)})"
              f" · {folder}")
        if not todo:
            self._build_elevation_ngii()
            return
        if not self._ngii_agreed(len(todo)):
            self.note("표고·경사", "국토정보플랫폼 사용자 준수사항에 동의하지 않아 수치지형도를 받지 않았습니다")
            self._next()
            return
        self._ngii_login_then(self._fetch_sheets)

    def _ngii_agreed(self, count):
        topo = self.topo_controller()
        checkbox = getattr(topo, "agree_checkbox", None)
        if checkbox is not None and checkbox.isChecked():
            return True
        answer = QtWidgets.QMessageBox.question(
            self.dock, "국토정보플랫폼 수치지형도",
            f"표고·경사 분석에 쓸 수치지형도(1:5,000) {count}장을 국토정보플랫폼에서 받습니다.\n\n"
            "국토정보플랫폼 신청서의 '사용자 준수사항'에 동의합니까?\n"
            "(동의하면 [수치지형도] 탭의 동의 칸도 체크해 둡니다)",
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return False
        if checkbox is not None:
            checkbox.setChecked(True)
        return True

    def _ngii_login_then(self, then):
        from . import ngii_api
        from .ngii_login import ngii_login

        cookie = getattr(self.dock, "ngii_cookie", "")
        if cookie and self._threaded(ngii_api.is_logged_in, cookie):
            then()
            return
        self.report(None, "국토정보플랫폼 로그인 중... (설정 탭 아이디·비밀번호)")
        state = {}

        def done(ok, reason):
            state.update(done=True, ok=ok, reason=reason)

        ngii_login(self.dock, done, quiet=True)

        def after():
            ok = state["ok"] if state.get("done") else bool(getattr(self.dock, "ngii_cookie", ""))
            if not ok:
                self.note("표고·경사", state.get("reason") or "국토정보플랫폼 로그인 실패(설정 탭 아이디·비밀번호 확인)")
                self._next()
                return
            then()

        self._wait(lambda: state.get("done") or not getattr(self.dock, "_ngii_login_running", False), after)

    def _fetch_sheets(self):
        from . import ngii_api
        from .topo_map_file import fetch_sheets, have_sheet, read_index

        ngii = self._ngii
        topo = self.topo_controller()
        purpose = (topo.purpose_combo.currentData() if topo is not None else None) or "CAAAB00002"
        total = len(ngii["todo"])
        self.report(None, f"수치지형도 {total}장 받는 중... (국토정보플랫폼)")

        def progress(_percent, text):
            self._post(None, f"수치지형도: {text}")

        try:
            self._threaded(fetch_sheets, self._cancel_event, ngii["todo"], ngii["folder"], purpose,
                           self.dock.ngii_cookie, progress)
        except ngii_api.DownloadCancelled:
            self._next()
            return
        except ngii_api.NgiiLoginRequired:
            if ngii["relogged"]:
                raise
            ngii["relogged"] = True
            index = read_index(ngii["folder"])
            ngii["todo"] = [item for item in ngii["todo"] if not have_sheet(ngii["folder"], index, item)]
            self.dock.ngii_cookie = ""
            self._ngii_login_then(self._fetch_sheets)
            return
        self._build_elevation_ngii()

    def _build_elevation_ngii(self):
        from .topo_map_file import read_index
        from .zone_report_file import safe_name

        ctrl = self.elevation_controller()
        ngii = self._ngii
        index = read_index(ngii["folder"])
        sheets, missing = [], []
        for item in ngii["usable"]:
            entry = index.get(str(item["num"]))
            path = os.path.join(ngii["folder"], entry.get("file", "")) if entry else ""
            if entry and os.path.isfile(path):
                sheets.append((path, entry.get("crs") or "EPSG:5186"))
            else:
                missing.append(str(item["num"]))
        if not sheets:
            raise RuntimeError("받은 수치지형도 도엽이 없습니다")
        if missing:
            shown = ", ".join(missing[:5]) + (" 등" if len(missing) > 5 else "")
            self.note("수치지형도 일부 도엽", f"받지 못한 도엽 {len(missing)}장 제외({shown})")

        work = os.path.join(self.folder, "표고경사")
        os.makedirs(work, exist_ok=True)
        analysis_name = f"종합분석_{safe_name(self.zone_title)}"
        ctrl._remove_result_group(analysis_name)
        margin = ogr.CreateGeometryFromWkt(QgsGeometry.fromRect(data_rect(self.view_5186)).asWkt())
        self.report(40, f"수치지형도 도엽 {len(sheets)}장에서 등고선 모으는 중...")
        source_gpkg = os.path.join(work, "원본등고선.gpkg")
        ctrl._background(ctrl._merge_dxf_contours, sheets, source_gpkg, WORK_CRS.authid(), margin, with_report=True)
        self._make_elevation_outputs(work, analysis_name, source_gpkg)

    def tab_targets(self):
        targets = []
        for region in self.regions:
            province = region["province"]
            city = region["name"].split(" ", 1)[0] if theme.province_can_split(province) else None
            if (province, city) not in targets:
                targets.append((province, city))
        return targets

    def step_farm(self):
        ctrl = getattr(self.dock, "farm_forest_controller", None)
        if ctrl is None:
            raise RuntimeError("농지산지 탭을 찾지 못했습니다")

        rect = self._zone_range_rect()

        def configure():
            for name, checkbox in ctrl.checkboxes.items():
                checkbox.setChecked(True)
            for checkbox in ctrl.jimok_checkboxes.values():
                checkbox.setChecked(False)
            ctrl._area_override = (self.zone, self.zone_crs, self.zone_title, rect)

        self._run_tab(ctrl, "농지·산지", configure, ("farmland", "forest"), targets=self.tab_targets()[:1])

    def _zone_range_rect(self):
        from .range_select import range_rect

        rect = range_rect(self.zone, self.zone_crs, zone=True)
        rect.combineExtentWith(data_rect(self.view_5186))
        return rect

    def step_ecology(self):
        ctrl = getattr(self.dock, "ecology_controller", None)
        if ctrl is None:
            raise RuntimeError("생태자연도 탭을 찾지 못했습니다")

        rect = self._zone_range_rect()

        def configure():
            ctrl._zone_override = (self.zone, self.zone_crs, self.zone_title, rect)

        self._run_tab(ctrl, "생태자연도", configure, ("ecology",), targets=self.tab_targets()[:1])

    def _run_tab(self, ctrl, title, configure, keys, targets=None):
        self._tab = {"ctrl": ctrl, "title": title, "configure": configure, "keys": keys,
                     "targets": self.tab_targets() if targets is None else list(targets), "layers": []}
        self._tab_next()

    def _select_target(self, ctrl, province, city):
        index = ctrl.province_combo.findText(province[0])
        ctrl.province_combo.setCurrentIndex(max(0, index))
        city_index = ctrl.district_combo.findText(city) if city else 0
        ctrl.district_combo.setCurrentIndex(max(0, city_index))

    def _tab_next(self):
        tab = self._tab
        ctrl = tab["ctrl"]
        if self.cancelled or not tab["targets"]:
            self._busy_tab = None
            self._tab_finish()
            return
        province, city = tab["targets"].pop(0)
        where = f"{province[0]} {city or ''}".strip()
        self._select_target(ctrl, province, city)
        tab["configure"]()
        ctrl.load_checkbox.setChecked(True)
        ctrl._notes = []
        state = ctrl.local_state()
        api = getattr(ctrl, "uses_api", lambda: False)()
        if state == "all":
            self.report(None, f"{tab['title']}: {where} 받아 둔 파일 불러오는 중...")
            if api:
                ctrl.load_local()
            else:
                ctrl._load_jobs(ctrl.build_jobs(create=False))
            self._collect_tab(ctrl)
            QtCore.QTimer.singleShot(0, self._tab_next)
            return
        if api:
            if not ctrl._api_key():
                self.note(tab["title"], f"{where}: 받아 둔 파일이 없고 설정 탭에 공공데이터포털 인증키가 없습니다")
                QtCore.QTimer.singleShot(0, self._tab_next)
                return
            self.report(None, f"{tab['title']}: {where} 공공데이터 API(에코뱅크)로 받는 중... ([{tab['title']}] 탭에 진행 표시)")
            ctrl.start_download()
            if not ctrl._queue:
                self.note(tab["title"], f"{where}: 받기를 시작하지 못했습니다(생태자연도 탭 상태 글 참고)")
                QtCore.QTimer.singleShot(0, self._tab_next)
                return
            self._busy_tab = ctrl
            self._wait(lambda: not ctrl._queue and ctrl._mode is None, lambda: self._after_tab(ctrl))
            return
        if not self.logged_in():
            self.note(tab["title"], f"{where}: 받아 둔 파일이 없고 브이월드 로그인이 안 돼 있습니다")
            QtCore.QTimer.singleShot(0, self._tab_next)
            return
        self.report(None, f"{tab['title']}: {where} VWorld 에서 받는 중... ([{tab['title']}] 탭에 진행 표시)")
        ctrl._root_override = None
        ctrl._only_missing = state == "some"
        ctrl._start_queue("download")
        if not ctrl._queue:
            self.note(tab["title"], f"{where}: 받기를 시작하지 못했습니다")
            QtCore.QTimer.singleShot(0, self._tab_next)
            return
        self._busy_tab = ctrl
        self._wait(lambda: not ctrl._queue and ctrl._mode is None, lambda: self._after_tab(ctrl))

    def _after_tab(self, ctrl):
        self._busy_tab = None
        self._collect_tab(ctrl)
        self._tab_next()

    def _collect_tab(self, ctrl):
        groups = {job["top_group"] for job in ctrl.build_jobs(create=False)}
        if getattr(ctrl, "uses_api", lambda: False)():
            make_request = getattr(ctrl, "_api_request", None)
            request = make_request()[0] if make_request is not None else None
            if request is not None:
                groups.add(request["top_group"])
        for group in groups:
            for layer in group_layers(group):
                if layer not in self._tab["layers"]:
                    self._tab["layers"].append(layer)

    def _tab_finish(self):
        tab = self._tab
        found = sort_theme_layers(tab["layers"])
        names = {"farmland": "농지", "forest": "산지", "ecology": "생태자연도"}
        empty = self._empty_area_jobs(tab["ctrl"], [names[key] for key in tab["keys"] if not found.get(key)])
        for name in ("_zone_override", "_area_override"):
            if hasattr(tab["ctrl"], name):
                setattr(tab["ctrl"], name, None)
        for key in tab["keys"]:
            if found.get(key):
                self.sources[key] = [layer.clone() for layer in found[key]]
                self.sources.setdefault("tab_layer_ids", []).extend(layer.id() for layer in found[key])
            elif names[key] in empty:
                self.sources[key] = [empty_theme_layer(names[key], empty[names[key]])]
            elif not any(title == tab["title"] for title, _reason in self.notes):
                self.note(names[key], "불러온 레이어가 없습니다(해당 탭 상태 글 참고)")
        self._next()

    @staticmethod
    def _empty_area_jobs(ctrl, wanted_names):
        if not wanted_names or getattr(ctrl, "_area_override", None) is None:
            return {}
        try:
            jobs = ctrl.build_jobs(create=False)
        except Exception as error:
            print(f"[종합분석] 빈 자료 확인 실패: {error}")
            return {}
        empty = {}
        for job in jobs:
            area, folder = job.get("area"), job.get("area_folder")
            if job.get("name") not in wanted_names or not area or not folder or not os.path.isdir(folder):
                continue
            tag = f"_{area['tag']}"
            files = [os.path.splitext(name) for name in os.listdir(folder)]
            has_shp = any(stem.endswith(tag) and ext.lower() == ".shp" for stem, ext in files)
            has_empty = any(stem.endswith(tag) and ext == ".없음" for stem, ext in files)
            if has_empty and not has_shp:
                empty[job["name"]] = job.get("legend") or ()
        return empty
