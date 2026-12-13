
import datetime
import json
import os
import re

from osgeo import gdal

from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsExpression,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFillSymbol,
    QgsSimpleFillSymbolLayer,
    QgsGeometry,
    QgsPointXY,
    QgsLayoutFrame,
    QgsLayoutItemLabel,
    QgsLayoutItemManualTable,
    QgsLayoutItemMap,
    QgsLayoutItemPage,
    QgsLayoutItemScaleBar,
    QgsLayoutMeasurement,
    QgsLayoutMultiFrame,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsLayoutTableColumn,
    QgsMapLayerProxyModel,
    QgsMessageLog,
    QgsPrintLayout,
    QgsProject,
    QgsRasterLayer,
    QgsRendererCategory,
    QgsSingleBandPseudoColorRenderer,
    QgsSingleSymbolRenderer,
    QgsTableCell,
    QgsTextFormat,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt import QtCore, QtGui, QtWidgets, sip


PROJECT_SCOPE = "k_auto"
PROJECT_KEY_PREFIX = "zone_report/"

THEMES = (
    ("elevation", "표고", "elevation", "raster"),
    ("slope", "경사", "slope", "raster"),
    ("ecology", "생태자연도", "ecology", "categorized"),
    ("ecvam", "국토환경성평가", "ecvam", "raster"),
    ("jimok", "지목", "cadastral", "jimok"),
    ("owner", "소유자", "cadastral", "owner"),
    ("landprice", "공시지가", "landprice", "categorized"),
    ("farmland", "농업진흥지역", "farmland", "categorized"),
    ("forest", "산지", "forest", "categorized"),
    ("plan", "도시관리계획", "plan", "plan"),
    ("road", "도로구역·접도구역", "road", "categorized"),
    ("river", "하천·수변구역", "river", "categorized"),
    ("building", "건축물 용도", "building", "count"),
    ("building_age", "건축물 노후도", "building_age", "count"),
    ("building_floor", "건축물 층수", "building_floor", "count"),
)
CHECKBOXES = (
    ("cb_zone_cadastral", "cadastral"),
    ("cb_zone_elevation", "elevation"),
    ("cb_zone_farm", "farm"),
    ("cb_zone_ecology", "ecology"),
    ("cb_zone_plan", "plan"),
    ("cb_zone_building", "building"),
    ("cb_zone_building_age", "building_age"),
    ("cb_zone_building_floor", "building_floor"),
    ("cb_zone_landprice", "landprice"),
    ("cb_zone_road", "road"),
    ("cb_zone_river", "river"),
    ("cb_zone_ecvam", "ecvam"),
)
THEME_CHECKBOX = {"jimok": "cadastral", "owner": "cadastral", "agri": "agri", "imya": "agri",
                  "elevation": "elevation", "slope": "elevation", "section": "elevation"}
FIGURE_TITLES = {"elevation": "표고분석도", "slope": "경사분석도", "section": "표고 단면 위치도",
                 "ecology": "생태자연도", "plan": "도시관리계획 총괄도",
                 "ecvam": "국토환경성평가도"}
RASTER_NOTES = {"ecvam": "국토환경성평가지도 오픈API(종합) 타일 색 → 등급"}
RASTER_NOUNS = {"slope": "경사도", "elevation": "표고", "ecvam": "국토환경성평가"}

TOPO_BASE_KEYS = ("road", "river")
TOPO_PLAN_KEY = "plan"
TOPO_PLAN_GROUP = "수치지형도 백판"

RESULT_FOLDER = "●종합분석"
RESULT_GROUP = "●종합분석"
THEME_PREFIX = "종합분석"


def result_names(zone_title):
    return f"{RESULT_GROUP} {zone_title}", f"{THEME_PREFIX} {zone_title}"
RESULT_PROPERTY = "k_auto/zone_report"
CLASS_FIELD = "분류"
AREA_FIELD = "면적_m2"
REMAINDER_LABEL = "해당 없음"
RASTER_NODATA = -9999.0
FILL_ALPHA = 1.0

PAGE_MARGIN = 10
SHEET_W, SHEET_H = 210, 297
SHEET_GAP = 20
SHEET_COLUMNS = 4
HEADER_H = 10
BLOCK_TOP = 22
BLOCK_H = 136
MAP_SIZE = 104
TABLE_X = PAGE_MARGIN + MAP_SIZE + 6
TABLE_W = 210 - PAGE_MARGIN - TABLE_X
ROW_H = 5.6
FONT_FAMILY = "Malgun Gothic"

OWNER_ORDER = ("사유지", "국유지", "공유지", "혼합", "미분류", "조회없음")
OWNER_ALWAYS = ("사유지", "국유지", "공유지")


def mm(value):
    return value, Qgis.LayoutUnit.Millimeters


def safe_name(text):
    return re.sub(r'[\\/:*?"<>|]+', "_", str(text)).strip() or "구역계"


def zone_geometry(layer):
    features = list(layer.getSelectedFeatures()) if layer.selectedFeatureCount() else list(layer.getFeatures())
    geometries = [feature.geometry() for feature in features if feature.hasGeometry()]
    if not geometries:
        return None, 0
    merged = flat_geometry(QgsGeometry.unaryUnion(geometries))
    if not merged.isGeosValid():
        merged = merged.makeValid()
    return merged, len(geometries)


def flat_geometry(geometry):
    if geometry is None or geometry.isNull():
        return geometry
    copy = QgsGeometry(geometry)
    abstract = copy.get()
    abstract.dropZValue()
    abstract.dropMValue()
    return copy


def short_error(error, limit=120):
    from .error_text import humanize

    return humanize(error, limit)


def distance_area(crs):
    measure = QgsDistanceArea()
    measure.setSourceCrs(crs, QgsProject.instance().transformContext())
    measure.setEllipsoid(crs.ellipsoidAcronym() or "EPSG:7019")
    return measure


def area_crs(crs):
    if not crs.isValid() or crs.isGeographic() or crs.projectionAcronym().lower().startswith("merc"):
        return QgsCoordinateReferenceSystem("EPSG:5186")
    return crs


def planar_area(geometry, source_crs, target_crs):
    return transformed(geometry, source_crs, target_crs).area()


def transformed(geometry, source_crs, target_crs):
    copy = QgsGeometry(geometry)
    if source_crs != target_crs:
        copy.transform(QgsCoordinateTransform(source_crs, target_crs, QgsProject.instance()))
    return copy


def find_field(layer, candidates):
    names = {field.name().casefold(): field.name() for field in layer.fields()}
    for candidate in candidates:
        if candidate and candidate.casefold() in names:
            return names[candidate.casefold()]
    return None


SCALE_LABEL_SPACE = 0.8
SCALE_TITLE = "SCALE = NONE"
SCALE_BOX_PAD = 1.5
SCALE_TITLE_GAP = 0.8

JIMOK_TABLE_FIRST = ("전", "답", "대", "도로", "임야", "구거", "하천", "공원", "공장용지", "창고용지")


def jimok_classifier(layer):
    from .jibun_export_file import JibunExportTabController as jibun
    from .farm_forest_file import JIBUN_FIELD_NAMES

    jimok_field = find_field(layer, (jibun.JIMOK_NAME_FIELD,) + tuple(jibun.JIMOK_FIELD_CANDIDATES))
    jibun_field = find_field(layer, JIBUN_FIELD_NAMES)
    if jimok_field is None and jibun_field is None:
        return None, "지목 필드도 지번 필드도 없습니다(지적도 도구 탭 지목 분류를 먼저 하세요)."

    def to_name(text):
        text = str(text or "").strip()
        if not text:
            return "미분류"
        return jibun.JIMOK_FULL_NAME_BY_CODE.get(text, text)

    def classify(feature):
        if jimok_field is not None:
            value = feature[jimok_field]
            if value not in (None, "") and str(value).strip():
                return to_name(value)
        if jibun_field is not None:
            jibun_text = str(feature[jibun_field] or "").strip()
            return to_name(jibun_text[-1:]) if jibun_text else "미분류"
        return "미분류"

    colors = {}
    for code, color in jibun.JIMOK_COLOR_BY_VALUE.items():
        colors[jibun.JIMOK_FULL_NAME_BY_CODE.get(code, code)] = color
    colors["미분류"] = "#A5A5A5"
    first = [name for name in JIMOK_TABLE_FIRST if name in jibun.JIMOK_FULL_NAMES]
    order = first + [name for name in jibun.JIMOK_FULL_NAMES if name not in first] + ["미분류"]
    return (classify, order, colors), f"'{jimok_field or jibun_field}' 필드 기준"


AGRI_ROWS = (
    ("전", "#FFFB7B"), ("답", "#C9FF53"), ("과수원", "#FF8888"),
    ("농어촌공사 구거", "#1f5fbf"), ("국유지 구거", "#5BAAFF"), ("공유지 구거", "#8fd3ff"), ("사유지 구거", "#c7e6ff"),
)
AGRI_UNKNOWN = "구거(소유 미상)"
AGRI_NOTE = "※ 국·공·사유지 구거는 농업용 구거(농지법상 농지)인지 확인 필요"
NOTE_PT = 9
NOTE_H = 9.0


def table_note(result):
    return AGRI_NOTE if result.get("key") == "agri" else ""
AGRI_OWNER_ROW = {"국유지": "국유지 구거", "공유지": "공유지 구거", "사유지": "사유지 구거", "혼합": "사유지 구거"}
IMYA_ROWS = (("국유지 임야", "#0A6600"), ("공유지 임야", "#3fa53a"), ("사유지 임야", "#9fd88f"))
IMYA_UNKNOWN = "임야(소유 미상)"
IMYA_OWNER_ROW = {"국유지": "국유지 임야", "공유지": "공유지 임야", "사유지": "사유지 임야", "혼합": "사유지 임야"}


def _jimok_and_owner(layer):
    from .zone_auto_file import KRC_FIELD, OWNER_FIELD

    classifier, note = jimok_classifier(layer)
    if classifier is None:
        return None, note
    classify_jimok = classifier[0]
    names = layer.fields().names()
    return (classify_jimok, OWNER_FIELD if OWNER_FIELD in names else None,
            KRC_FIELD if KRC_FIELD in names else None), note


def agri_classifier(layer):
    found, note = _jimok_and_owner(layer)
    if found is None:
        return None, note
    classify_jimok, owner_field, krc_field = found

    def classify(feature):
        jimok = classify_jimok(feature)
        if jimok in ("전", "답", "과수원"):
            return jimok
        if jimok != "구거":
            return None
        if krc_field and str(feature[krc_field] or "") == "Y":
            return "농어촌공사 구거"
        owner = str(feature[owner_field] or "") if owner_field else ""
        return AGRI_OWNER_ROW.get(owner, AGRI_UNKNOWN)

    order = [name for name, _color in AGRI_ROWS] + [AGRI_UNKNOWN]
    colors = dict(AGRI_ROWS, **{AGRI_UNKNOWN: "#9ab0c8"})
    return (classify, order, colors), "지목(연속지적도) · 소유(토지(임야)대장)"


def imya_classifier(layer):
    found, note = _jimok_and_owner(layer)
    if found is None:
        return None, note
    classify_jimok, owner_field, _krc = found

    def classify(feature):
        if classify_jimok(feature) != "임야":
            return None
        owner = str(feature[owner_field] or "") if owner_field else ""
        return IMYA_OWNER_ROW.get(owner, IMYA_UNKNOWN)

    order = [name for name, _color in IMYA_ROWS] + [IMYA_UNKNOWN]
    colors = dict(IMYA_ROWS, **{IMYA_UNKNOWN: "#b5c9a8"})
    return (classify, order, colors), "지목(연속지적도) · 소유(토지(임야)대장)"


def owner_classifier(layer):
    from .jibun_export_file import JibunExportTabController as jibun
    from .owner_classification_file import classify_owner_value

    recorded = layer.customProperty("k_auto/owner_source_field")
    field = find_field(layer, (recorded, "소유_소유대분류") + tuple(jibun.OWNER_FIELD_CANDIDATES))
    if field is None:
        return None, "소유자 필드가 없습니다(지적도 도구 탭 소유자 분류를 먼저 하세요)."
    joined = field.startswith("소유_")

    def classify(feature):
        value = feature[field]
        if value in (None, "") or not str(value).strip():
            return "조회없음" if joined else "미분류"
        return classify_owner_value(value)

    return (classify, list(OWNER_ORDER), dict(jibun.OWNER_COLORS)), f"'{field}' 필드 기준"


def symbol_display_color(symbol):
    if symbol is None:
        return "#888888"
    layer = symbol.symbolLayer(0) if symbol.symbolLayerCount() else None
    if isinstance(layer, QgsSimpleFillSymbolLayer) and layer.brushStyle() == QtCore.Qt.BrushStyle.NoBrush:
        return layer.strokeColor().name()
    return symbol.color().name()


def categorized_classifier(layer):
    renderer = layer.renderer()
    if not isinstance(renderer, QgsCategorizedSymbolRenderer):
        color = renderer.symbol().color().name() if hasattr(renderer, "symbol") and renderer.symbol() else "#888888"
        name = layer.name()
        return (lambda _feature: name, [name], {name: color}), "범례 없음 → 레이어 전체 한 분류"

    expression = QgsExpression(renderer.classAttribute())
    context = QgsExpressionContext(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
    expression.prepare(context)
    by_value, order, colors = {}, [], {}
    for category in renderer.categories():
        if not category.renderState():
            continue
        label = category.label() or str(category.value())
        by_value[str(category.value())] = label
        order.append(label)
        colors[label] = symbol_display_color(category.symbol())

    def classify(feature):
        context.setFeature(feature)
        value = expression.evaluate(context)
        return by_value.get(str(value)) if value is not None else None

    return (classify, order, colors), f"범례 분류식 {renderer.classAttribute()}"


def analyze_vector(layer, classifier, zone, zone_crs, feedback=None):
    classify, order, colors = classifier
    zone_local = transformed(zone, zone_crs, layer.crs())
    engine = QgsGeometry.createGeometryEngine(zone_local.constGet())
    engine.prepareGeometry()
    measure_crs = area_crs(zone_crs)

    def measure_area(geometry):
        return planar_area(geometry, layer.crs(), measure_crs)

    request = QgsFeatureRequest().setFilterRect(zone_local.boundingBox())
    total = max(1, layer.featureCount())
    pieces, by_class = [], {}
    for index, feature in enumerate(layer.getFeatures(request)):
        if feedback and index % 500 == 0:
            feedback(index / total)
        geometry = feature.geometry()
        if geometry.isEmpty() or not engine.intersects(geometry.constGet()):
            continue
        label = classify(feature)
        if label is None:
            continue
        clipped = geometry.intersection(zone_local)
        if clipped.isEmpty():
            continue
        clipped = clipped.convertToType(QgsWkbTypes.PolygonGeometry, True)
        if clipped is None or clipped.isEmpty():
            continue
        pieces.append((clipped, label, measure_area(clipped)))
        by_class.setdefault(label, []).append(clipped)

    classes = []
    for label, geometries in by_class.items():
        area = measure_area(QgsGeometry.unaryUnion(geometries))
        classes.append((label, area, colors.get(label, "#888888")))
    rank = {name: index for index, name in enumerate(order)}
    classes.sort(key=lambda item: (rank.get(item[0], len(rank)), item[0]))
    return classes, pieces


def raster_classes(layer):
    renderer = layer.renderer()
    if not isinstance(renderer, QgsSingleBandPseudoColorRenderer):
        return None
    function = renderer.shader().rasterShaderFunction()
    items = sorted(function.colorRampItemList(), key=lambda item: item.value)
    if not items:
        return None
    return [(item.value, item.label or f"~{item.value:g}", item.color.name()) for item in items]


def analyze_raster(layer, zone, zone_crs, output_tif, keep_zero=False):
    import numpy

    if layer.crs().isGeographic():
        raise ValueError("경위도 좌표계 래스터는 픽셀 면적을 잴 수 없습니다(투영 좌표계로 만든 결과를 고르세요).")
    classes = raster_classes(layer)
    if classes is None:
        raise ValueError("구간 색표(표고경사 탭 결과)가 아닌 래스터입니다.")

    gdal.UseExceptions()
    source = layer.dataProvider().dataSourceUri().split("|")[0]
    zone_local = flat_geometry(transformed(zone, zone_crs, layer.crs()))
    options = gdal.WarpOptions(
        format="GTiff",
        cutlineWKT=zone_local.asWkt(),
        cutlineSRS=layer.crs().toWkt(),
        cropToCutline=True,
        dstNodata=RASTER_NODATA,
        creationOptions=["COMPRESS=DEFLATE"],
    )
    dataset = gdal.Warp(output_tif, source, options=options)
    if dataset is None:
        raise ValueError("래스터를 구역계로 자르지 못했습니다.")
    band = dataset.GetRasterBand(1)
    values = band.ReadAsArray().astype("float64")
    nodata = band.GetNoDataValue()
    transform = dataset.GetGeoTransform()
    pixel_area = abs(transform[1] * transform[5])
    dataset = None

    valid = values[values != nodata] if nodata is not None else values.ravel()
    valid = valid[numpy.isfinite(valid)]
    uppers = numpy.array([upper for upper, _label, _color in classes])
    indexes = numpy.clip(numpy.searchsorted(uppers, valid, side="left"), 0, len(classes) - 1)
    counts = numpy.bincount(indexes, minlength=len(classes))
    return [
        (label, float(count) * pixel_area, color)
        for (_upper, label, color), count in zip(classes, counts)
        if count or keep_zero
    ]


def save_vector_result(pieces, colors, crs, gpkg_path, layer_name, title):
    memory = QgsVectorLayer("MultiPolygon", layer_name, "memory")
    memory.setCrs(crs)
    provider = memory.dataProvider()
    provider.addAttributes([
        QgsField(CLASS_FIELD, QtCore.QMetaType.Type.QString),
        QgsField(AREA_FIELD, QtCore.QMetaType.Type.Double),
    ])
    memory.updateFields()
    features = []
    for geometry, label, area in pieces:
        feature = QgsFeature(memory.fields())
        geometry.convertToMultiType()
        feature.setGeometry(geometry)
        feature.setAttributes([label, round(area, 2)])
        features.append(feature)
    provider.addFeatures(features)

    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = layer_name
    options.fileEncoding = "UTF-8"
    options.actionOnExistingFile = (
        QgsVectorFileWriter.CreateOrOverwriteLayer if os.path.exists(gpkg_path)
        else QgsVectorFileWriter.CreateOrOverwriteFile
    )
    error = QgsVectorFileWriter.writeAsVectorFormatV3(
        memory, gpkg_path, QgsProject.instance().transformContext(), options
    )
    if error[0] != QgsVectorFileWriter.NoError:
        raise ValueError(f"결과 저장 실패({layer_name}): {error[1]}")

    layer = QgsVectorLayer(f"{gpkg_path}|layername={layer_name}", title, "ogr")
    layer.setRenderer(class_renderer(colors, sorted({label for _g, label, _a in pieces})))
    layer.setCustomProperty(RESULT_PROPERTY, layer_name)
    return layer


def class_renderer(colors, labels):
    categories = []
    for label in labels:
        symbol = QgsFillSymbol.createSimple({
            "color": colors.get(label, "#888888"),
            "outline_color": "110,110,110,255",
            "outline_width": "0.15",
            "outline_width_unit": "MM",
        })
        symbol.setOpacity(FILL_ALPHA)
        categories.append(QgsRendererCategory(label, symbol, label))
    return QgsCategorizedSymbolRenderer(CLASS_FIELD, categories)


def zone_outline_layer(zone, crs, gpkg_path, title):
    pieces = [(QgsGeometry(zone), "구역계", 0.0)]
    layer = save_vector_result(pieces, {}, crs, gpkg_path, "zone", title)
    symbol = QgsFillSymbol.createSimple({
        "color": "0,0,0,0",
        "outline_color": "255,255,255,255",
        "outline_width": "1.0",
        "outline_width_unit": "MM",
        "outline_style": "solid",
    })
    symbol.appendSymbolLayer(QgsSimpleFillSymbolLayer.create({
        "color": "0,0,0,0",
        "style": "no",
        "outline_color": "230,0,0,255",
        "outline_width": "0.5",
        "outline_width_unit": "MM",
        "outline_style": "dash dot dot",
    }))
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    layer.setCustomProperty("k_auto/legend_label", "구역계")
    return layer


def style_base_layer(layer):
    symbol = QgsFillSymbol.createSimple({
        "color": "0,0,0,0",
        "outline_color": "0,0,0,255",
        "outline_width": str(LINE_W),
        "outline_width_unit": "MM",
    })
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    return layer


def raster_stats(tif_path, zone, zone_crs, raster_crs):
    import math

    import numpy

    dataset = gdal.Open(tif_path)
    if dataset is None:
        return None
    band = dataset.GetRasterBand(1)
    values = band.ReadAsArray().astype("float64")
    nodata = band.GetNoDataValue()
    gt = dataset.GetGeoTransform()
    dataset = None
    mask = numpy.isfinite(values)
    if nodata is not None:
        mask &= values != nodata
    if not mask.any():
        return None
    masked = numpy.where(mask, values, numpy.nan)
    row, col = numpy.unravel_index(numpy.nanargmax(masked), masked.shape)
    x = gt[0] + (col + 0.5) * gt[1] + (row + 0.5) * gt[2]
    y = gt[3] + (col + 0.5) * gt[4] + (row + 0.5) * gt[5]
    center = transformed(zone, zone_crs, raster_crs).centroid().asPoint()
    dx, dy = x - center.x(), y - center.y()
    side = "중앙부"
    zone_size = max(zone.boundingBox().width(), zone.boundingBox().height()) or 1
    if math.hypot(dx, dy) > zone_size * 0.1:
        names = ("동측", "북동측", "북측", "북서측", "서측", "남서측", "남측", "남동측")
        side = names[int(((math.degrees(math.atan2(dy, dx)) + 22.5) % 360) // 45)]
    return {"max": float(numpy.nanmax(masked)), "min": float(numpy.nanmin(masked)),
            "mean": float(numpy.nanmean(masked)), "max_side": side}


def with_remainder(classes, zone_area, min_area=None):
    covered = sum(area for _label, area, _color in classes)
    remainder = zone_area - covered
    limit = zone_area * 0.01 if min_area is None else min_area
    if zone_area > 0 and remainder > limit:
        return list(classes) + [(REMAINDER_LABEL, remainder, "#FFFFFF")]
    return list(classes)


def ecology_fixed_classes(classes, zone_area):
    from .ecology_file import ECOLOGY_LEGEND

    measured = {label: 0.0 for _value, label, _rgb in ECOLOGY_LEGEND}
    for label, area, _color in classes:
        if label in measured:
            measured[label] += area
    others = sum(area for label, area in measured.items() if label != "3등급")
    measured["3등급"] = max(0.0, zone_area - others)
    return [(label, measured[label], "#{:02x}{:02x}{:02x}".format(*rgb)) for _value, label, rgb in ECOLOGY_LEGEND]


def summary_text(title, classes, zone_area):
    real = [item for item in classes if item[0] != REMAINDER_LABEL and item[1] > 0]
    if not real:
        return f"구역계 안에 {title} 자료가 없습니다."
    ranked = sorted(real, key=lambda item: item[1], reverse=True)

    def part(item):
        label, area, _color = item
        return f"{label} {area / zone_area * 100:.1f}%({area:,.0f}㎡)"

    text = f"구역계 {zone_area:,.0f}㎡ 가운데 {part(ranked[0])}가 가장 넓습니다."
    if len(ranked) > 1:
        text += " 이어서 " + ", ".join(part(item) for item in ranked[1:3]) + " 순입니다."
    remainder = [item for item in classes if item[0] == REMAINDER_LABEL]
    if remainder:
        text += f" 나머지 {remainder[0][1] / zone_area * 100:.1f}%는 {title} 자료가 없는 곳입니다."
    return text


def text_format(size, bold=False, color="#202020"):
    text = QgsTextFormat()
    font = QtGui.QFont(FONT_FAMILY)
    font.setBold(bold)
    text.setFont(font)
    text.setSize(size)
    text.setSizeUnit(Qgis.RenderUnit.Points)
    text.setColor(QtGui.QColor(color))
    return text


def bullet_text(lines, width_mm, size_pt, bullet="• "):
    font = QtGui.QFont(FONT_FAMILY)
    font.setPixelSize(1000)
    metrics = QtGui.QFontMetricsF(font)

    def width_pt(text):
        return metrics.horizontalAdvance(text) / 1000 * size_pt

    limit = width_mm / 0.352778 * 0.96 - 2
    target = width_pt(bullet)
    space, thin = width_pt("\u00a0"), width_pt("\u2009")
    count = int(target // space) if space > 0 else 1
    thins = round((target - count * space) / thin) if thin > 0 else 0
    pad = "\u00a0" * count + "\u2009" * (max(0, thins) + 1)
    out = []
    for line in lines:
        words = str(line).split(" ")
        current = words[0] if str(line).startswith("※") else bullet + words[0]
        for word in words[1:]:
            trial = f"{current} {word}"
            if width_pt(trial) <= limit:
                current = trial
            else:
                out.append(current)
                current = pad + word
        out.append(current)
    return "\n".join(out)


def add_label(layout, page, x, y, width, height, text, size, bold=False, color="#202020", align=None):
    label = QgsLayoutItemLabel(layout)
    label.setText(text)
    label.setTextFormat(text_format(size, bold, color))
    if align is not None:
        label.setHAlign(align)
    layout.addLayoutItem(label)
    label.attemptMove(QgsLayoutPoint(x, y, Qgis.LayoutUnit.Millimeters), True, False, page)
    label.attemptResize(QgsLayoutSize(width, height, Qgis.LayoutUnit.Millimeters))
    return label


def add_area_table(layout, page, x, y, width, classes, zone_area):
    table = QgsLayoutItemManualTable.create(layout)
    layout.addMultiFrame(table)
    rows = []
    for label, area, color in classes:
        swatch = QgsTableCell("")
        swatch.setBackgroundColor(QtGui.QColor(color))
        rows.append([
            swatch,
            QgsTableCell(label),
            QgsTableCell(f"{area:,.0f}"),
            QgsTableCell(f"{area / zone_area * 100:.1f}" if zone_area else "-"),
        ])
    total = sum(area for _label, area, _color in classes)
    rows.append([
        QgsTableCell(""),
        QgsTableCell("합계"),
        QgsTableCell(f"{total:,.0f}"),
        QgsTableCell(f"{total / zone_area * 100:.1f}" if zone_area else "-"),
    ])
    table.setTableContents(rows)
    table.setIncludeTableHeader(True)
    table.setHeaders([QgsLayoutTableColumn(name) for name in ("", "구분", "면적(㎡)", "비율(%)")])
    table.setColumnWidths([5, 0, 0, 0])
    table.setContentTextFormat(text_format(7.5))
    table.setHeaderTextFormat(text_format(7.5, bold=True))
    table.setCellMargin(0.8)
    table.setGridStrokeWidth(0.15)
    table.setResizeMode(QgsLayoutMultiFrame.ResizeMode.UseExistingFrames)

    frame = QgsLayoutFrame(layout, table)
    frame.attemptMove(QgsLayoutPoint(x, y, Qgis.LayoutUnit.Millimeters), True, False, page)
    height = min(MAP_SIZE, 6 + 4.6 * (len(rows) + 1))
    frame.attemptResize(QgsLayoutSize(width, height, Qgis.LayoutUnit.Millimeters))
    table.addFrame(frame)
    return table


def add_map(layout, page, x, y, size, layers, extent, crs):
    item = QgsLayoutItemMap(layout)
    layout.addLayoutItem(item)
    item.attemptMove(QgsLayoutPoint(x, y, Qgis.LayoutUnit.Millimeters), True, False, page)
    item.attemptResize(QgsLayoutSize(size, size, Qgis.LayoutUnit.Millimeters))
    item.setCrs(crs)
    item.setLayers(layers)
    item.setKeepLayerSet(True)
    item.zoomToExtent(extent)
    item.setFrameEnabled(True)
    try:
        scale_bar = QgsLayoutItemScaleBar(layout)
        scale_bar.setLinkedMap(item)
        scale_bar.setStyle("Single Box")
        scale_bar.applyDefaultSize()
        scale_bar.setTextFormat(text_format(6))
        layout.addLayoutItem(scale_bar)
        scale_bar.attemptMove(QgsLayoutPoint(x + 2, y + size - 14, Qgis.LayoutUnit.Millimeters), True, False, page)
    except Exception:
        pass
    return item


def _subject(word):
    word = legend_label(word)
    last = word[-1:] if word else ""
    if not ("가" <= last <= "힣"):
        return f"{word}이(가)"
    return f"{word}{'이' if (ord(last) - 0xAC00) % 28 else '가'}"


def summary_bullets(result):
    title, classes = result["title"], result["classes"]
    count = result.get("unit") == "count"
    total = sum(value for _label, value, _color in classes) if count else result["zone_area"]
    real = [item for item in classes if item[0] != REMAINDER_LABEL and item[1] > 0]
    if not real or not total:
        return [f"사업대상지 안에 {title} 지정(자료)이 없음"]
    ranked = sorted(real, key=lambda item: item[1], reverse=True)
    unit = "동" if count else "㎡"

    def share(item):
        return f"{item[1] / total * 100:.1f}%"

    lines = []
    top = ranked[0]
    if count:
        lines.append(f"사업대상지 건축물(건축물대장)은 총 {total:,.0f}동이며, {_subject(top[0])} "
                     f"{top[1]:,.0f}동({share(top)})으로 가장 많음")
    elif result.get("kind") == "raster":
        noun = RASTER_NOUNS.get(result["key"], result["title"])
        lines.append(f"사업대상지는 {noun} {_subject(top[0])} 전체의 {share(top)}로 가장 넓게 분포함")
    else:
        lines.append(f"사업대상지는 {_subject(top[0])} 전체의 {share(top)}({top[1]:,.0f}{unit})로 가장 넓게 분포함")
    if len(ranked) > 1:
        rest = ", ".join(f"{legend_label(label)} {value / total * 100:.1f}%" for label, value, _c in ranked[1:4])
        lines.append(f"그 밖에 {rest} 순임")
    stats = result.get("stats")
    if stats and result["key"] == "slope":
        lines.append(f"최고경사는 {stats['max']:.1f}도로 대상지 {stats['max_side']}에 위치하며, "
                     f"평균경사는 {stats['mean']:.1f}도임")
    elif stats and result["key"] == "elevation":
        lines.append(f"최고 표고는 EL.{stats['max']:.1f}m로 대상지 {stats['max_side']}에 위치하며, "
                     f"최저 EL.{stats['min']:.1f}m · 평균 EL.{stats['mean']:.1f}m임")
    prices = result.get("price_stats")
    if prices:
        from .landprice_api import format_won

        lines.append(f"개별공시지가({prices.get('year') or '최신'}년)는 최저 {format_won(prices['min'])}원/㎡ ~ "
                     f"최고 {format_won(prices['max'])}원/㎡, 필지 평균 {format_won(round(prices['mean']))}원/㎡임")
    remainder = [item for item in classes if item[0] == REMAINDER_LABEL]
    if remainder and not count and result.get("kind") != "raster":
        lines.append(f"나머지 {remainder[0][1] / total * 100:.1f}%는 {title} 지정이 없는 곳임")
    return lines


def add_report_table(layout, page, y, classes, total, unit_header, x0=0.0):
    table = QgsLayoutItemManualTable.create(layout)
    layout.addMultiFrame(table)
    rows = [[QgsTableCell("합계"), QgsTableCell(f"{total:,.0f}"), QgsTableCell("100.0" if total else "-"),
             QgsTableCell("")]]
    for label, value, _color in classes:
        rows.append([
            QgsTableCell(label),
            QgsTableCell(f"{value:,.0f}" if value else "-"),
            QgsTableCell(f"{value / total * 100:.1f}" if total and value else "-"),
            QgsTableCell(""),
        ])
    for row in rows:
        row[0].setHorizontalAlignment(QtCore.Qt.AlignmentFlag.AlignHCenter)
        row[1].setHorizontalAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
        row[2].setHorizontalAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
    table.setTableContents(rows)
    table.setIncludeTableHeader(True)
    headers = []
    for name in ("구    분", unit_header, "구 성 비 (%)", "비    고"):
        column = QgsLayoutTableColumn(name)
        column.setHAlignment(QtCore.Qt.AlignmentFlag.AlignHCenter)
        headers.append(column)
    table.setHeaders(headers)
    widths = (54, 52, 46, 36)
    table.setColumnWidths(list(widths))
    table.setContentTextFormat(text_format(8.5))
    table.setHeaderTextFormat(text_format(8.5))
    table.setCellMargin(1.0)
    table.setGridStrokeWidth(0.15)
    table.setHorizontalGrid(True)
    table.setVerticalGrid(True)
    try:
        from qgis.core import QgsLayoutTable, QgsLayoutTableStyle

        style = QgsLayoutTableStyle()
        style.enabled = True
        style.cellBackgroundColor = QtGui.QColor("#e6e6e6")
        table.setCellStyle(QgsLayoutTable.CellStyleGroup.HeaderRow, style)
    except Exception:
        pass
    table.setResizeMode(QgsLayoutMultiFrame.ResizeMode.UseExistingFrames)
    height = ROW_H * (len(rows) + 1) + 1
    frame = QgsLayoutFrame(layout, table)
    frame.attemptMove(QgsLayoutPoint(x0 + PAGE_MARGIN + (190 - sum(widths)) / 2, y, Qgis.LayoutUnit.Millimeters),
                      True, False, page)
    frame.attemptResize(QgsLayoutSize(sum(widths) + 1, height, Qgis.LayoutUnit.Millimeters))
    table.addFrame(frame)
    return height


def add_legend(layout, page, map_item, layer, x, y_bottom):
    from qgis.core import QgsLayoutItemLegend, QgsLegendRenderer, QgsLegendStyle

    legend = QgsLayoutItemLegend(layout)
    legend.setLinkedMap(map_item)
    legend.setAutoUpdateModel(False)
    root = legend.model().rootGroup()
    root.clear()
    node = root.addLayer(layer)
    QgsLegendRenderer.setNodeLegendStyle(node, QgsLegendStyle.Style.Hidden)
    legend.setTitle("")
    for style in (QgsLegendStyle.Style.SymbolLabel, QgsLegendStyle.Style.Subgroup, QgsLegendStyle.Style.Group):
        try:
            legend.rstyle(style).setTextFormat(text_format(7))
        except Exception:
            pass
    legend.setSymbolWidth(5)
    legend.setSymbolHeight(3)
    legend.setBoxSpace(1.5)
    count = layer.renderer().legendSymbolItems().__len__() if hasattr(layer, "renderer") and hasattr(
        layer.renderer(), "legendSymbolItems") else 0
    legend.setColumnCount(2 if count > 10 else 1)
    legend.setBackgroundEnabled(True)
    legend.setBackgroundColor(QtGui.QColor(255, 255, 255, 235))
    legend.setFrameEnabled(True)
    legend.setFrameStrokeWidth(QgsLayoutMeasurement(0.15, Qgis.LayoutUnit.Millimeters))
    layout.addLayoutItem(legend)
    from qgis.core import QgsLayoutItem

    legend.setReferencePoint(QgsLayoutItem.ReferencePoint.LowerLeft)
    legend.adjustBoxSize()
    legend.attemptMove(QgsLayoutPoint(x, y_bottom, Qgis.LayoutUnit.Millimeters), True, False, page)
    return legend


def add_sheet_frame(layout, page, x, y):
    from qgis.core import QgsFillSymbol, QgsLayoutItemShape

    sheet = QgsLayoutItemShape(layout)
    sheet.setShapeType(QgsLayoutItemShape.Shape.Rectangle)
    sheet.setSymbol(QgsFillSymbol.createSimple(
        {"color": "255,255,255,255", "outline_color": "120,120,120,255", "outline_width": str(LINE_W)}))
    layout.addLayoutItem(sheet)
    sheet.attemptMove(QgsLayoutPoint(x, y, Qgis.LayoutUnit.Millimeters), True, False, page)
    sheet.attemptResize(QgsLayoutSize(SHEET_W, SHEET_H, Qgis.LayoutUnit.Millimeters))
    return sheet


def add_report_map(layout, page, x, y, width, height, layers, extent, crs):
    item = QgsLayoutItemMap(layout)
    layout.addLayoutItem(item)
    item.attemptMove(QgsLayoutPoint(x, y, Qgis.LayoutUnit.Millimeters), True, False, page)
    item.attemptResize(QgsLayoutSize(width, height, Qgis.LayoutUnit.Millimeters))
    item.setCrs(crs)
    item.setLayers(layers)
    item.setKeepLayerSet(True)
    item.zoomToExtent(extent)
    item.setFrameEnabled(True)
    item.setFrameStrokeWidth(QgsLayoutMeasurement(LINE_W, Qgis.LayoutUnit.Millimeters))
    try:
        scale_bar = QgsLayoutItemScaleBar(layout)
        scale_bar.setLinkedMap(item)
        scale_bar.setStyle("Single Box")
        scale_bar.applyDefaultSize()
        scale_bar.setTextFormat(text_format(6))
        layout.addLayoutItem(scale_bar)
        bar = scale_bar.sizeWithUnits()
        scale_bar.attemptMove(QgsLayoutPoint(x + width - bar.width() - 3, y + height - bar.height() - 3,
                                             Qgis.LayoutUnit.Millimeters), True, False, page)
    except Exception:
        pass
    return item


def add_map_themes(project, prefix, results, outline_layer, base_layer=None, group_name=RESULT_GROUP):
    from qgis.core import QgsMapThemeCollection

    themes = project.mapThemeCollection()
    for name in list(themes.mapThemes()):
        if name.startswith(prefix + " · "):
            themes.removeMapTheme(name)
    made = []
    for result in results:
        layers = [outline_layer] + list(result.get("map_layers") or [])
        if result.get("base_layers"):
            layers += list(result["base_layers"])
        elif base_layer is not None and result.get("use_base", True):
            layers.append(base_layer)
        record = QgsMapThemeCollection.MapThemeRecord()
        own = list(result.get("map_layers") or [])
        records = []
        for layer in layers:
            layer_record = QgsMapThemeCollection.MapThemeLayerRecord(layer)
            layer_record.expandedLayerNode = layer in own
            records.append(layer_record)
        record.setLayerRecords(records)
        group_path = f"{group_name}/{result['title']}"
        record.setHasExpandedStateInfo(True)
        record.setExpandedGroupNodes({group_name, group_path}
                                     | {f"{group_path}/{part}" for part in (result.get("part_of") or {}).values()})
        name = f"{prefix} · {result['title']} 현황"
        themes.insert(name, record)
        made.append(name)
    return made


LAND_W, LAND_H = 297, 210
LEFT_X, LEFT_W = 10, 118
TEXT_PT = 12
PT_HEIGHT_MM = 0.47
BULLET_Y, BULLET_H = 20, 48
TABLE_TITLE_Y = 70
TABLE_Y, TABLE_BOTTOM = 78, 190
HEADER_ROW_H = 8.0
CELL_MARGIN = 1.0
MAP_X, MAP_Y, MAP_W, MAP_H = 136, 14, 151, 176
MAP_ASPECT = MAP_W / MAP_H
LINE_W = 0.15
LAYER_LINE_W = 0.15
INSIDE_WORD = "(사업대상지 내)"
PLAN_INSIDE_WORD = "(사업대상지 내 면적계산용)"
LAYOUT_PROPERTY = "k_auto/zone_report_layout"
PLAN_PARTS = (("zoning", "용도지역"), ("use_district", "용도지구"), ("facility", "도시계획시설"),
              ("unit_plan", "지구단위계획구역"))
PLAN_DRAW_ORDER = ("unit_plan", "use_district", "facility", "zoning")
_CODE_LABEL = re.compile(r"^[A-Za-z]+[0-9][A-Za-z0-9]*\s+(?=\S)")
_BAND_LABEL = re.compile(r"^(밴드|Band)\s*\d+", re.IGNORECASE)


def legend_label(text):
    return _CODE_LABEL.sub("", text or "").strip() or (text or "")


def set_stroke_width(symbol, width):
    if symbol is None:
        return symbol
    for symbol_layer in symbol.symbolLayers():
        try:
            if hasattr(symbol_layer, "strokeStyle") and hasattr(symbol_layer, "setStrokeWidth"):
                if symbol_layer.strokeStyle() != QtCore.Qt.PenStyle.NoPen:
                    symbol_layer.setStrokeWidth(width)
                    symbol_layer.setStrokeWidthUnit(Qgis.RenderUnit.Millimeters)
            elif symbol_layer.layerType() == "SimpleLine":
                symbol_layer.setWidth(width)
                symbol_layer.setWidthUnit(Qgis.RenderUnit.Millimeters)
        except Exception:
            pass
        sub = symbol_layer.subSymbol() if hasattr(symbol_layer, "subSymbol") else None
        if sub is not None and symbol_layer.layerType() in ("MarkerLine", "GeometryGenerator"):
            set_stroke_width(sub, width)
    return symbol


def thin_layer_outlines(layer, width=LAYER_LINE_W):
    renderer = layer.renderer() if isinstance(layer, QgsVectorLayer) else None
    if isinstance(renderer, QgsCategorizedSymbolRenderer):
        renderer = renderer.clone()
        for index, category in enumerate(renderer.categories()):
            renderer.updateCategorySymbol(index, set_stroke_width(category.symbol().clone(), width))
        layer.setRenderer(renderer)
    elif isinstance(renderer, QgsSingleSymbolRenderer):
        renderer = renderer.clone()
        renderer.setSymbol(set_stroke_width(renderer.symbol().clone(), width))
        layer.setRenderer(renderer)


def _topic(word):
    last = word[-1:] if word else ""
    if not ("가" <= last <= "힣"):
        return f"{word}은(는)"
    return f"{word}{'은' if (ord(last) - 0xAC00) % 28 else '는'}"


def plan_bullets(result):
    total = result["zone_area"] or 1
    lines = []
    for title, classes in result["sections"]:
        if not classes:
            lines.append(f"{_topic(title)} 사업대상지 안에 지정 없음")
            continue
        top = max(classes, key=lambda item: item[1])
        lines.append(f"{_topic(title)} {_subject(top[0])} 전체의 {top[1] / total * 100:.1f}%"
                     f"({top[1]:,.0f}㎡)로 가장 넓음")
    return lines


def _named_rows(classes):
    merged = {}
    for label, value, _color in classes:
        name = legend_label(label)
        merged[name] = merged.get(name, 0.0) + value
    return list(merged.items())


FOREST_KEPT = ("임업용산지", "공익용산지")


def report_rows(result):
    count = result.get("unit") == "count"
    if result.get("kind") == "plan":
        total = result["zone_area"]
        rows = [("합계", f"{total:,.0f}", "100.0", "total")]
        for title, classes in result["sections"]:
            part = sum(value for _l, value, _c in classes)
            rows.append((title, f"{part:,.0f}" if part else "-",
                         f"{part / total * 100:.1f}" if total and part else "-", "section"))
            if not classes:
                rows.append(("지정 없음", "-", "-", "item"))
            for label, value in _named_rows(classes):
                rows.append((label, f"{value:,.0f}", f"{value / total * 100:.1f}" if total else "-", "item"))
        return rows
    total = sum(value for _l, value, _c in result["classes"]) if count else result["zone_area"]
    rows = [("합계", f"{total:,.0f}" if total else "-", "100.0" if total else "-", "total")]

    def cells(value):
        return f"{value:,.0f}" if value else "-", f"{value / total * 100:.1f}" if total and value else "-"

    if result.get("key") == "forest":
        named = dict(_named_rows(result["classes"]))
        kept = sum(named.pop(name, 0.0) for name in FOREST_KEPT)
        rows.append(("보전산지", *cells(kept), "section"))
        for name in FOREST_KEPT:
            rows.append((name, *cells(next((v for l, v in _named_rows(result["classes"]) if l == name), 0.0)),
                         "item"))
        rows.append(("준보전산지", *cells(named.pop("준보전산지", 0.0)), "section"))
        for label, value in named.items():
            rows.append((label, *cells(value), "top"))
        return rows
    for label, value in _named_rows(result["classes"]):
        rows.append((label, f"{value:,.0f}" if value else "-",
                     f"{value / total * 100:.1f}" if total and value else "-", "item"))
    return rows


HEADER_RULE_GAP = 0.5


def add_header_double_rule(layout, table_width=None, hide_pages=()):
    from qgis.core import QgsLayoutItemPolyline, QgsLineSymbol
    from qgis.PyQt.QtGui import QPolygonF

    if table_width is None:
        table_width = sum((50, 38, 28)) + 6 * CELL_MARGIN + 4 * LINE_W
    left = LEFT_X + LINE_W / 2
    right = LEFT_X + table_width - LINE_W / 2
    y = TABLE_Y + LINE_W + HEADER_ROW_H + LINE_W / 2 + HEADER_RULE_GAP
    line = QgsLayoutItemPolyline(QPolygonF([QtCore.QPointF(left, y), QtCore.QPointF(right, y)]), layout)
    line.setSymbol(QgsLineSymbol.createSimple(
        {"line_color": "0,0,0,255", "line_width": str(LINE_W), "line_width_unit": "MM"}))
    layout.addLayoutItem(line)
    if hide_pages:
        from qgis.core import QgsLayoutObject, QgsProperty

        pages = ", ".join(str(number) for number in hide_pages)
        props = line.dataDefinedProperties()
        props.setProperty(QgsLayoutObject.DataDefinedProperty.Opacity,
                          QgsProperty.fromExpression(f"if(@atlas_featurenumber in ({pages}), 0, 100)"))
        props.setProperty(QgsLayoutObject.DataDefinedProperty.ExcludeFromExports,
                          QgsProperty.fromExpression(f"@atlas_featurenumber in ({pages})"))
        line.setDataDefinedProperties(props)
    return line


def _only_on_page(item, number):
    from qgis.core import QgsLayoutObject, QgsProperty

    props = item.dataDefinedProperties()
    props.setProperty(QgsLayoutObject.DataDefinedProperty.Opacity,
                      QgsProperty.fromExpression(f"if(@atlas_featurenumber = {number}, 100, 0)"))
    props.setProperty(QgsLayoutObject.DataDefinedProperty.ExcludeFromExports,
                      QgsProperty.fromExpression(f"@atlas_featurenumber <> {number}"))
    item.setDataDefinedProperties(props)
    item.refreshDataDefinedProperty(QgsLayoutObject.DataDefinedProperty.AllProperties)


def add_page_picture(layout, path, number, box=None, cover=False):
    from qgis.core import QgsLayoutItemPicture

    if not path or not os.path.exists(path):
        return None
    x, y, width, height = box or (LEFT_X, TABLE_Y, LEFT_W, TABLE_BOTTOM - TABLE_Y)
    picture = QgsLayoutItemPicture(layout)
    picture.setPicturePath(path)
    picture.setResizeMode(QgsLayoutItemPicture.ResizeMode.Zoom)
    layout.addLayoutItem(picture)
    picture.attemptMove(QgsLayoutPoint(x, y, Qgis.LayoutUnit.Millimeters))
    picture.attemptResize(QgsLayoutSize(width, height, Qgis.LayoutUnit.Millimeters))
    if cover:
        picture.setBackgroundEnabled(True)
        picture.setBackgroundColor(QtGui.QColor(255, 255, 255))
        picture.setFrameEnabled(True)
        picture.setFrameStrokeWidth(QgsLayoutMeasurement(LINE_W, Qgis.LayoutUnit.Millimeters))
        picture.setZValue(1000)
    _only_on_page(picture, number)
    return picture


def add_page_table(layout, result, number):
    count = result.get("unit") == "count"
    table = QgsLayoutItemManualTable.create(layout)
    layout.addMultiFrame(table)
    report = report_rows(result)
    note = table_note(result)
    height = TABLE_BOTTOM - TABLE_Y - (NOTE_H if note else 0)
    rows = len(report)
    spare = height - HEADER_ROW_H - rows * 2 * CELL_MARGIN - (rows + 2) * LINE_W - 0.05
    row_height = max(2.0, spare / max(rows, 1))
    font_size = max(7.0, min(TEXT_PT, row_height / PT_HEIGHT_MM))
    spans = hasattr(QgsTableCell, "setSpan")
    grouped = spans and any(kind == "section" for *_r, kind in report)
    center, left, right = (QtCore.Qt.AlignmentFlag.AlignHCenter, QtCore.Qt.AlignmentFlag.AlignLeft,
                           QtCore.Qt.AlignmentFlag.AlignRight)

    def make(text, align, bold, background=None):
        cell = QgsTableCell(text)
        cell.setHorizontalAlignment(align)
        cell.setVerticalAlignment(QtCore.Qt.AlignmentFlag.AlignVCenter)
        cell.setTextFormat(text_format(font_size, bold=bold))
        if background:
            cell.setBackgroundColor(QtGui.QColor(background))
        return cell

    def label_cells(text, align, bold, background=None):
        cell = make(text, align, bold, background)
        if not spans:
            return [cell]
        cell.setSpan(1, 2)
        return [cell, make("", align, bold, background)]

    header = "#e6e6e6"
    cells = [label_cells("구    분", center, True, header)
             + [make("동수(동)" if count else "면적(㎡)", center, True, header), make("구성비(%)", center, True, header)]]
    name_align = left if grouped else center
    for index, (label, value, share, kind) in enumerate(report):
        bold = kind in ("total", "section")
        background = "#f2f2f2" if kind == "section" else None
        child = grouped and kind == "item"
        if child:
            if report[index - 1][3] != "item":
                run = 1
                while index + run < len(report) and report[index + run][3] == "item":
                    run += 1
                blank = make("", left, False)
                blank.setSpan(run, 1)
            else:
                blank = make("", left, False)
            row = [blank, make(label, left, False)]
        else:
            row = label_cells(label, center if kind == "total" else name_align, bold, background)
        row += [make(value, right, bold, background), make(share, right, bold, background)]
        cells.append(row)
    table.setTableContents(cells)
    table.setIncludeTableHeader(False)
    widths = (10, 40 - 2 * CELL_MARGIN, 38, 28) if spans else (50, 38, 28)
    table.setColumnWidths(list(widths))
    table.setContentTextFormat(text_format(font_size))
    table.setCellMargin(CELL_MARGIN)
    table.setGridStrokeWidth(LINE_W)
    table.setHorizontalGrid(True)
    table.setVerticalGrid(True)
    table.setRowHeights([HEADER_ROW_H - 2 * CELL_MARGIN] + [row_height] * rows)
    table.setResizeMode(QgsLayoutMultiFrame.ResizeMode.UseExistingFrames)
    frame = QgsLayoutFrame(layout, table)
    frame.attemptMove(QgsLayoutPoint(LEFT_X, TABLE_Y, Qgis.LayoutUnit.Millimeters))
    frame.attemptResize(QgsLayoutSize(sum((50, 38, 28)) + 4 * LINE_W, height, Qgis.LayoutUnit.Millimeters))
    table.addFrame(frame)
    _only_on_page(frame, number)
    if note:
        label = add_label(layout, 0, LEFT_X, TABLE_Y + height + 1, LEFT_W, NOTE_H - 1, note, NOTE_PT)
        _only_on_page(label, number)
    return table


def add_page_legend(layout, map_item, layers, number, show_names=False):
    from qgis.core import QgsLayoutItem, QgsLayoutItemLegend, QgsLegendRenderer, QgsLegendStyle
    from qgis.core import QgsMapLayerLegendUtils, QgsSymbolLegendNode

    legend = QgsLayoutItemLegend(layout)
    layout.addLayoutItem(legend)
    legend.setLinkedMap(map_item)
    legend.setAutoUpdateModel(False)
    legend.setTitle("")
    model = legend.model()
    root = model.rootGroup()
    root.clear()
    for layer in layers:
        node = root.addLayer(layer)
        QgsLegendRenderer.setNodeLegendStyle(
            node, QgsLegendStyle.Style.Subgroup if show_names else QgsLegendStyle.Style.Hidden)
        keep = []
        for index, legend_node in enumerate(model.layerOriginalLegendNodes(node)):
            text = str(legend_node.data(QtCore.Qt.ItemDataRole.DisplayRole) or "")
            if isinstance(layer, QgsRasterLayer) and _BAND_LABEL.match(text):
                continue
            keep.append(index)
            custom = layer.customProperty("k_auto/legend_label")
            if custom:
                QgsMapLayerLegendUtils.setLegendNodeUserLabel(node, index, custom)
            elif legend_label(text) != text:
                QgsMapLayerLegendUtils.setLegendNodeUserLabel(node, index, legend_label(text))
            if isinstance(legend_node, QgsSymbolLegendNode) and legend_node.symbol() is not None:
                QgsMapLayerLegendUtils.setLegendNodeCustomSymbol(
                    node, index, set_stroke_width(legend_node.symbol().clone(), LINE_W))
        QgsMapLayerLegendUtils.setLegendNodeOrder(node, keep)
        model.refreshLayerLegend(node)
    legend.setLegendFilterByMapEnabled(True)
    for style in (QgsLegendStyle.Style.SymbolLabel, QgsLegendStyle.Style.Subgroup, QgsLegendStyle.Style.Group):
        legend.rstyle(style).setTextFormat(text_format(7, bold=style != QgsLegendStyle.Style.SymbolLabel))
    legend.rstyle(QgsLegendStyle.Style.Title).setMargin(QgsLegendStyle.Side.Bottom, 0)
    legend.rstyle(QgsLegendStyle.Style.Subgroup).setMargin(QgsLegendStyle.Side.Top, 1.0)
    legend.rstyle(QgsLegendStyle.Style.Symbol).setMargin(QgsLegendStyle.Side.Top, 1.2)
    legend.setSymbolWidth(5)
    legend.setSymbolHeight(3)
    legend.setBoxSpace(1.5)
    legend.setDrawRasterStroke(True)
    legend.setRasterStrokeWidth(LINE_W)
    legend.setBackgroundEnabled(True)
    legend.setBackgroundColor(QtGui.QColor(255, 255, 255))
    legend.setFrameEnabled(True)
    legend.setFrameStrokeWidth(QgsLayoutMeasurement(LINE_W, Qgis.LayoutUnit.Millimeters))
    legend.setReferencePoint(QgsLayoutItem.ReferencePoint.LowerLeft)
    legend.adjustBoxSize()
    legend.attemptMove(QgsLayoutPoint(MAP_X + 2, MAP_Y + MAP_H - 2, Qgis.LayoutUnit.Millimeters))
    _only_on_page(legend, number)
    return legend


def add_map_decorations(layout, map_item):
    from qgis.core import QgsLayoutItem, QgsLayoutItemPicture

    try:
        arrow = QgsLayoutItemPicture(layout)
        arrow.setPicturePath(os.path.join(os.path.dirname(__file__), "icons", "north_circle.svg"))
        arrow.setLinkedMap(map_item)
        layout.addLayoutItem(arrow)
        arrow.attemptMove(QgsLayoutPoint(MAP_X + MAP_W - 13, MAP_Y + 3, Qgis.LayoutUnit.Millimeters))
        arrow.attemptResize(QgsLayoutSize(10, 12, Qgis.LayoutUnit.Millimeters))
    except Exception as error:
        print(f"[종합분석] 방위표 실패: {error}")
    try:
        bar = QgsLayoutItemScaleBar(layout)
        layout.addLayoutItem(bar)
        bar.setLinkedMap(map_item)
        bar.setStyle("Double Box")
        bar.setUnits(Qgis.DistanceUnit.Meters)
        bar.setUnitLabel("m")
        bar.setNumberOfSegmentsLeft(0)
        bar.setNumberOfSegments(3)
        bar.setSegmentSizeMode(Qgis.ScaleBarSegmentSizeMode.FitWidth)
        bar.setMinimumBarWidth(30)
        bar.setMaximumBarWidth(42)
        bar.setHeight(3)
        bar.setTextFormat(text_format(6.5))
        try:
            line = bar.lineSymbol().clone()
            line.setWidth(LINE_W)
            bar.setLineSymbol(line)
        except Exception:
            bar.setLineWidth(LINE_W)
        bar.setBackgroundEnabled(False)
        bar.setFrameEnabled(False)
        bar.setBoxContentSpace(0)
        try:
            bar.setLabelVerticalPlacement(Qgis.ScaleBarDistanceLabelVerticalPlacement.BelowSegment)
        except AttributeError:
            pass
        bar.setLabelBarSpace(SCALE_LABEL_SPACE)
        bar.update()
        place_scale_box(layout, bar)
    except Exception as error:
        print(f"[종합분석] 축척 막대 실패: {error}")


def place_scale_box(layout, bar):
    from qgis.core import QgsFillSymbol, QgsLayoutItemShape

    bar.attemptResize(bar.minimumSize())
    bar_size = bar.sizeWithUnits()
    bar_w, bar_h = bar_size.width(), bar_size.height()
    title = QgsLayoutItemLabel(layout)
    title.setText(SCALE_TITLE)
    title.setTextFormat(text_format(6.5, bold=True))
    title.setHAlign(QtCore.Qt.AlignmentFlag.AlignLeft)
    title.setMargin(0)
    title.adjustSizeToText()
    title_size = title.sizeWithUnits()
    title_w, title_h = title_size.width(), title_size.height()
    pad, gap = SCALE_BOX_PAD, SCALE_TITLE_GAP
    box_w = max(bar_w, title_w) + 2 * pad
    box_h = pad + title_h + gap + bar_h + pad
    right, bottom = MAP_X + MAP_W - 2, MAP_Y + MAP_H - 2
    left, top = right - box_w, bottom - box_h
    box = QgsLayoutItemShape(layout)
    box.setShapeType(QgsLayoutItemShape.Shape.Rectangle)
    box.setSymbol(QgsFillSymbol.createSimple(
        {"color": "255,255,255,255", "outline_color": "0,0,0,255", "outline_width": str(LINE_W)}))
    layout.addLayoutItem(box)
    box.attemptMove(QgsLayoutPoint(left, top, Qgis.LayoutUnit.Millimeters))
    box.attemptResize(QgsLayoutSize(box_w, box_h, Qgis.LayoutUnit.Millimeters))
    bar_x = left + (box_w - bar_w) / 2
    layout.addLayoutItem(title)
    title.attemptMove(QgsLayoutPoint(min(bar_x, left + pad) if title_w > bar_w else bar_x, top + pad,
                                     Qgis.LayoutUnit.Millimeters))
    bar.attemptMove(QgsLayoutPoint(bar_x, top + pad + title_h + gap, Qgis.LayoutUnit.Millimeters))
    box.setZValue(bar.zValue() - 1)
    title.setZValue(bar.zValue())
    return box, title


def atlas_cover_layer(results, theme_names, view, crs, gpkg):
    from .zone_auto_file import save_layer

    fields = ("theme", "title", "figure", "bullets", "note")
    cover = QgsVectorLayer("Polygon", "atlas_pages", "memory")
    cover.setCrs(crs)
    cover.dataProvider().addAttributes([QgsField("page", QtCore.QMetaType.Type.Int)]
                                       + [QgsField(name, QtCore.QMetaType.Type.QString) for name in fields])
    cover.updateFields()
    features = []
    for number, result in enumerate(results, start=1):
        title = result["title"]
        kind = result.get("kind")
        bullets = (plan_bullets(result) if kind == "plan" else section_bullets(result) if kind == "section"
                   else summary_bullets(result))
        feature = QgsFeature(cover.fields())
        feature.setGeometry(QgsGeometry(view))
        feature.setAttributes([number, theme_names[number - 1], title,
                               FIGURE_TITLES.get(result["key"], f"{title} 현황도"),
                               bullet_text(bullets, LEFT_W - 1, TEXT_PT), result.get("note") or ""])
        features.append(feature)
    cover.dataProvider().addFeatures(features)
    return save_layer(cover, gpkg, "atlas_pages", "지도책 쪽")


def build_atlas_layout(project, layout_name, zone_title, results, view, crs, made_at, gpkg, theme_names):
    from qgis.core import QgsLayoutItemMap as MapItem
    from qgis.core import QgsLayoutObject, QgsProperty

    cover = atlas_cover_layer(results, theme_names, view, crs, gpkg)
    manager = project.layoutManager()
    old = manager.layoutByName(layout_name)
    if old is not None:
        manager.removeLayout(old)
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(layout_name)
    layout.setCustomProperty(LAYOUT_PROPERTY, True)
    layout.pageCollection().page(0).setPageSize("A4", QgsLayoutItemPage.Orientation.Landscape)

    def value(field, before="", after=""):
        expr = f"attribute(@atlas_feature, '{field}')"
        return f"[% if(coalesce({expr}, '') = '', '', '{before}' || {expr} || '{after}') %]"

    add_label(layout, 0, LEFT_X, 3.5, 200, 5, f"구역계 종합분석 · {zone_title}", 8, color="#707070")
    add_label(layout, 0, LAND_W - 10 - 60, 3.5, 60, 5, f"{made_at:%Y-%m-%d}", 8, color="#707070",
              align=QtCore.Qt.AlignmentFlag.AlignRight)
    add_label(layout, 0, LEFT_X, 10, LEFT_W, 9, value("title", "■ ", " 현황"), 14, bold=True)
    add_label(layout, 0, LEFT_X + 1, BULLET_Y, LEFT_W - 1, BULLET_H, value("bullets"), TEXT_PT)
    add_label(layout, 0, LEFT_X, TABLE_TITLE_Y, LEFT_W, 7, value("title", "【 ", " 현황 】"), TEXT_PT, bold=True,
              align=QtCore.Qt.AlignmentFlag.AlignHCenter)

    map_item = QgsLayoutItemMap(layout)
    layout.addLayoutItem(map_item)
    map_item.attemptMove(QgsLayoutPoint(MAP_X, MAP_Y, Qgis.LayoutUnit.Millimeters))
    map_item.attemptResize(QgsLayoutSize(MAP_W, MAP_H, Qgis.LayoutUnit.Millimeters))
    map_item.setCrs(crs)
    map_item.zoomToExtent(view.boundingBox())
    map_item.setFrameEnabled(True)
    map_item.setFrameStrokeWidth(QgsLayoutMeasurement(LINE_W, Qgis.LayoutUnit.Millimeters))
    map_item.setFollowVisibilityPreset(True)
    map_item.setFollowVisibilityPresetName(theme_names[0])
    map_item.dataDefinedProperties().setProperty(
        QgsLayoutObject.DataDefinedProperty.MapStylePreset,
        QgsProperty.fromExpression("attribute(@atlas_feature, 'theme')"))
    map_item.setAtlasDriven(True)
    map_item.setAtlasScalingMode(MapItem.AtlasScalingMode.Auto)
    map_item.setAtlasMargin(0.0)
    add_map_decorations(layout, map_item)
    add_label(layout, 0, MAP_X, MAP_Y + MAP_H + 1, MAP_W, 7, value("figure", "[그림] "), TEXT_PT, bold=True,
              align=QtCore.Qt.AlignmentFlag.AlignHCenter)
    add_label(layout, 0, LEFT_X, LAND_H - 9, LAND_W - 20, 5, value("note", "자료: "), 6.5, color="#808080")

    table_width = None
    for number, result in enumerate(results, start=1):
        if result.get("kind") == "section":
            add_page_picture(layout, result.get("chart"), number)
            table = None
        else:
            table = add_page_table(layout, result, number)
        if table_width is None and table is not None and hasattr(table, "totalWidth"):
            table_width = table.totalWidth()
        legend_layers = result.get("legend_layers") or []
        if legend_layers and result.get("kind") != "plan":
            try:
                add_page_legend(layout, map_item, legend_layers, number, show_names=False)
            except Exception as error:
                print(f"[종합분석] 범례 실패({result['title']}): {error}")
    no_table = [number for number, result in enumerate(results, start=1)
                if result.get("kind") == "section"]
    add_header_double_rule(layout, table_width, no_table)

    atlas = layout.atlas()
    atlas.setCoverageLayer(cover)
    atlas.setEnabled(True)
    atlas.setHideCoverage(True)
    atlas.setSortFeatures(True)
    atlas.setSortExpression('"page"')
    atlas.setPageNameExpression("\"title\" || ' 현황'")
    atlas.setFilenameExpression(f"'종합분석_{safe_layout_word(zone_title)}_' || \"page\" || '_' || \"title\"")
    manager.addLayout(layout)
    return layout, cover


def safe_layout_word(text):
    return re.sub(r"[\\/:*?\"<>|'\s]+", "_", text or "").strip("_") or "구역계"


def build_layout(project, layout_name, zone_title, results, outline_layer, extent, crs, made_at, base_layer=None):
    manager = project.layoutManager()
    old = manager.layoutByName(layout_name)
    if old is not None:
        manager.removeLayout(old)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(layout_name)
    count = max(1, len(results))
    columns = min(SHEET_COLUMNS, count)
    rows = -(-count // columns)
    page = layout.pageCollection().page(0)
    page.setPageSize(QgsLayoutSize(columns * SHEET_W + (columns + 1) * SHEET_GAP,
                                   rows * SHEET_H + (rows + 1) * SHEET_GAP, Qgis.LayoutUnit.Millimeters))
    page_index = 0

    for number, result in enumerate(results):
        x0 = SHEET_GAP + (number % columns) * (SHEET_W + SHEET_GAP)
        y0 = SHEET_GAP + (number // columns) * (SHEET_H + SHEET_GAP)
        add_sheet_frame(layout, page_index, x0, y0)
        add_label(layout, page_index, x0 + PAGE_MARGIN, y0 + 6, 140, 6,
                  f"구역계 종합분석 · {zone_title}", 8, color="#707070")
        add_label(layout, page_index, x0 + 150, y0 + 6, 50, 6,
                  f"{made_at:%Y-%m-%d}  ({number + 1}/{len(results)})", 8, color="#707070")
        title = result["title"]
        y = y0 + 14
        add_label(layout, page_index, x0 + PAGE_MARGIN, y, 190, 8, f"■ {title} 현황", 12, bold=True)
        y += 9
        for line in summary_bullets(result):
            lines = max(1, -(-len(line) // 52))
            add_label(layout, page_index, x0 + PAGE_MARGIN + 2, y, 4, 6, "•", 9.5)
            add_label(layout, page_index, x0 + PAGE_MARGIN + 6, y, 184, 5.6 * lines, line, 9.5)
            y += 5.6 * lines + 1
        y += 2
        add_label(layout, page_index, x0 + PAGE_MARGIN, y, 190, 6, f"【 {title} 현황 】", 9.5, bold=True,
                  align=QtCore.Qt.AlignmentFlag.AlignHCenter)
        y += 7
        count_unit = result.get("unit") == "count"
        total = (sum(value for _l, value, _c in result["classes"]) if count_unit else result["zone_area"])
        y += add_report_table(layout, page_index, y, result["classes"], total,
                              "동    수 (동)" if count_unit else "면    적 (㎡)", x0=x0) + 5
        if table_note(result):
            add_label(layout, page_index, x0 + PAGE_MARGIN, y - 4, 190, 6, table_note(result), NOTE_PT)
            y += 4
        caption_h = 7
        bottom = y0 + SHEET_H - PAGE_MARGIN - caption_h
        width = 190.0
        height = width * extent.height() / max(extent.width(), 1e-9)
        if height > bottom - y:
            height = max(60.0, bottom - y)
        x = x0 + PAGE_MARGIN + (190 - width) / 2
        layers = [outline_layer]
        if base_layer is not None and result["key"] != "jimok":
            layers.append(base_layer)
        display = result.get("display") or result.get("layer")
        if display is not None:
            layers.append(display)
        map_item = add_report_map(layout, page_index, x, y, width, height, layers, extent, crs)
        if display is not None:
            try:
                add_legend(layout, page_index, map_item, display, x + 3, y + height - 3)
            except Exception as error:
                print(f"[종합분석] 범례 실패({title}): {error}")
        figure = FIGURE_TITLES.get(result["key"], f"{title} 현황도")
        add_label(layout, page_index, x0 + PAGE_MARGIN, y + height + 1.5, 190, 6, f"[그림] {figure}", 9, bold=True,
                  align=QtCore.Qt.AlignmentFlag.AlignHCenter)
        if result.get("note"):
            add_label(layout, page_index, x0 + PAGE_MARGIN, y0 + SHEET_H - PAGE_MARGIN + 1, 190, 5,
                      f"자료: {result['note']}", 6.5, color="#808080")

    manager.addLayout(layout)
    return layout


ZONE_NOTE_INTRO = "설정 탭에서 브이월드·국토지리정보원 로그인이 필요합니다(아이디로 자동 로그인)."
ZONE_NOTE_ITEMS = (
    ("표고·경사", "국토지리정보원 수치지형도"),
    ("생태자연도", "오픈API(에코뱅크, 공공데이터포털)"),
    ("국토환경성평가", "오픈API(공식 홈페이지)"),
    ("지목·소유자·농지·임야", "VWorld 연속지적도, 토지(임야)대장 파일"),
    ("공시지가", "VWorld API"),
    ("농업진흥지역·산지", "VWorld 연속주제도"),
    ("관리계획", "이미지는 API, 면적은 VWorld 연속주제도"),
    ("도로구역·하천수변", "VWorld 연속주제도"),
    ("건축물 용도·노후도·층수", "건축물대장 API(공공데이터포털)"),
)


CHECKBOX_ROW_HEIGHT = 22
COUNT_SPIN_WIDTH = 40
ZONE_NOTE_POINT_SIZE = 9

AUTO_WORD = "자동"
INTERVAL_DEFAULTS = {"elevation_breaks": AUTO_WORD, "slope_breaks": AUTO_WORD,
                     "landprice_classes": 5, "landprice_breaks": AUTO_WORD,
                     "building_age": "10, 20, 30", "building_floor": "1, 2, 3, 5, 10"}
INTERVAL_SETTINGS = "K_Auto/zone_report/detail5_"


NOTE_LINE_HEIGHT = 90


AUTO_STEPS = (10, 50, 100, 500, 1000)
AUTO_SLOPE_STEPS = (1, 2, 3, 5, 10, 15)
AUTO_PRICE_STEPS = (10_000, 20_000, 50_000, 100_000, 200_000, 500_000, 1_000_000,
                    2_000_000, 5_000_000, 10_000_000, 20_000_000, 50_000_000)
AUTO_MAX_CLASSES = 5
AUTO_PERCENTILES = (5, 95)


def is_auto_breaks(text):
    return not str(text or "").strip() or str(text).strip() == AUTO_WORD


def auto_breaks(low, high, steps=AUTO_STEPS, max_classes=None):
    import math

    max_classes = max_classes or AUTO_MAX_CLASSES
    low, high = float(low), float(high)
    if high < low:
        low, high = high, low
    for step in steps:
        lower = math.floor(low / step) * step
        count = max(1, math.ceil((high - lower) / step))
        if count <= max_classes:
            break
    natural = count
    count = min(max(count, 3), max_classes)
    first = lower + step if lower + step > 0 else step
    breaks = [float(first + step * index) for index in range(count)]
    return tuple(value for index, value in enumerate(breaks) if index < natural or value <= high)


def auto_elevation_breaks(low, high):
    return auto_breaks(low, high, AUTO_STEPS)


def raster_percentiles(layer, zone, zone_crs, percents=AUTO_PERCENTILES):
    import numpy

    gdal.UseExceptions()
    source = layer.dataProvider().dataSourceUri().split("|")[0]
    zone_local = flat_geometry(transformed(zone, zone_crs, layer.crs()))
    options = gdal.WarpOptions(format="MEM", cutlineWKT=zone_local.asWkt(), cutlineSRS=layer.crs().toWkt(),
                               cropToCutline=True, dstNodata=-99999)
    dataset = gdal.Warp("", source, options=options)
    if dataset is None:
        return None
    band = dataset.GetRasterBand(1)
    values = band.ReadAsArray().astype("float64").ravel()
    nodata = band.GetNoDataValue()
    values = values[numpy.isfinite(values)]
    if nodata is not None:
        values = values[values != nodata]
    values = values[values > -9999]
    if not values.size:
        return None
    return [float(numpy.percentile(values, p)) for p in percents]


def zone_intro_html():
    import html

    return f'<span style="color:#2a78d6;">{html.escape(ZONE_NOTE_INTRO)}</span>'


def zone_sources_html():
    import html

    lh = f"line-height:{NOTE_LINE_HEIGHT}%;"
    parts = []
    for title, text in ZONE_NOTE_ITEMS:
        parts.append(f'<p style="margin:1px 0 0 0; {lh}"><span style="color:#202020;">•&nbsp;{html.escape(title)}</span></p>')
        parts.append(f'<p style="margin:0 0 0 22px; text-indent:-10px; {lh}">'
                     f'<span style="color:#555d6d;">-&nbsp;{html.escape(text)}</span></p>')
    return "".join(parts)


SECTION_SAMPLES = 240
SECTION_EXTEND = 0.15
SECTION_COLORS = ("#d62728", "#1f5fbf")
COMPASS = ("북", "북동", "동", "남동", "남", "남서", "서", "북서")


def _bearing_word(dx, dy):
    import math

    angle = (math.degrees(math.atan2(dx, dy)) + 360) % 360
    start = COMPASS[int(((angle + 180) % 360 + 22.5) // 45) % 8]
    end = COMPASS[int((angle + 22.5) // 45) % 8]
    return f"{start}–{end}"


def section_lines(zone_local):
    import math

    box = zone_local.orientedMinimumBoundingBox()[0]
    ring = box.asPolygon()[0] if not box.isMultipart() else box.asMultiPolygon()[0][0]
    p0, p1, p2 = ring[0], ring[1], ring[2]
    edges = [(p1.x() - p0.x(), p1.y() - p0.y()), (p2.x() - p1.x(), p2.y() - p1.y())]
    edges.sort(key=lambda edge: -math.hypot(*edge))
    center = zone_local.centroid().asPoint()
    lines = []
    for name, (dx, dy) in zip(("A", "B"), edges):
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        if (name == "A" and ux < 0) or (name == "B" and uy > 0):
            ux, uy = -ux, -uy
        half = length / 2 * (1 + 2 * SECTION_EXTEND)
        start = QgsPointXY(center.x() - ux * half, center.y() - uy * half)
        end = QgsPointXY(center.x() + ux * half, center.y() + uy * half)
        lines.append((name, QgsGeometry.fromPolylineXY([start, end]), _bearing_word(ux, uy)))
    return lines


def sample_profile(layer, line, zone_local, samples=SECTION_SAMPLES):
    provider = layer.dataProvider()
    length = line.length()
    distances, values = [], []
    for index in range(samples + 1):
        distance = length * index / samples
        point = line.interpolate(distance).asPoint()
        value, ok = provider.sample(QgsPointXY(point), 1)
        distances.append(distance)
        values.append(float(value) if ok and value == value and value > -9999 else None)
    inside = []
    clipped = line.intersection(zone_local)
    parts = clipped.asMultiPolyline() if clipped.isMultipart() else ([clipped.asPolyline()] if not clipped.isEmpty() else [])
    for part in parts:
        if len(part) >= 2:
            a = line.lineLocatePoint(QgsGeometry.fromPointXY(QgsPointXY(part[0])))
            b = line.lineLocatePoint(QgsGeometry.fromPointXY(QgsPointXY(part[-1])))
            inside.append((min(a, b), max(a, b)))
    return distances, values, inside


def profile_stats(distances, values, inside):
    points = [(d, v) for d, v in zip(distances, values)
              if v is not None and any(a <= d <= b for a, b in inside)]
    if len(points) < 2:
        return None
    heights = [v for _d, v in points]
    slopes = [abs(v2 - v1) / (d2 - d1) * 100 for (d1, v1), (d2, v2) in zip(points, points[1:]) if d2 > d1]
    return {"min": min(heights), "max": max(heights), "rise": max(heights) - min(heights),
            "mean_slope": sum(slopes) / len(slopes) if slopes else 0.0, "max_slope": max(slopes) if slopes else 0.0,
            "length": sum(b - a for a, b in inside)}


def draw_section_chart(profiles, path, width_mm, height_mm):
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    plt.rcParams["font.family"] = FONT_FAMILY
    plt.rcParams["axes.unicode_minus"] = False
    figure, axes = plt.subplots(len(profiles), 1, figsize=(width_mm / 25.4, height_mm / 25.4), dpi=220)
    if len(profiles) == 1:
        axes = [axes]
    for axis, profile in zip(axes, profiles):
        xs = [d for d, v in zip(profile["distances"], profile["values"]) if v is not None]
        ys = [v for v in profile["values"] if v is not None]
        if not ys:
            axis.text(0.5, 0.5, "표고 자료 없음", ha="center", va="center", transform=axis.transAxes)
            continue
        low, high = min(ys), max(ys)
        pad = max((high - low) * 0.15, 2.0)
        bottom = low - pad
        for a, b in profile["inside"]:
            axis.axvspan(a, b, color="#9e9e9e", alpha=0.18, lw=0)
        axis.fill_between(xs, ys, bottom, color=profile["color"], alpha=0.12, lw=0)
        axis.plot(xs, ys, color=profile["color"], lw=1.1)
        axis.set_ylim(bottom, high + pad)
        axis.set_xlim(0, profile["distances"][-1])
        name = profile["name"]
        axis.set_title(f"{name}–{name}′ 단면", fontsize=8, pad=3, loc="center")
        axis.text(0, 1.0, name, transform=axis.transAxes, ha="left", va="bottom", fontsize=8, fontweight="bold")
        axis.text(1, 1.0, f"{name}′", transform=axis.transAxes, ha="right", va="bottom", fontsize=8, fontweight="bold")
        axis.set_ylabel("EL.(m)", fontsize=6.5)
        axis.tick_params(labelsize=6, width=0.4, length=2)
        axis.grid(True, lw=0.3, color="#cccccc")
        for spine in axis.spines.values():
            spine.set_linewidth(0.4)
    axes[-1].set_xlabel("거리(m)  ※ 회색 = 사업대상지 구간 · 세로 과장", fontsize=6.5)
    figure.tight_layout(pad=0.4, h_pad=0.8)
    figure.savefig(path)
    plt.close(figure)
    return path


def section_bullets(result):
    lines = []
    for profile in result.get("profiles") or []:
        stats = profile.get("stats")
        name = profile["name"]
        if not stats:
            lines.append(f"{name}–{name}′ 단면({profile['bearing']}): 사업대상지 구간 표고 자료 없음")
            continue
        lines.append(f"{name}–{name}′ 단면({profile['bearing']} 방향, 사업대상지 구간 {stats['length']:,.0f}m)은 "
                     f"EL.{stats['min']:.1f}m ~ EL.{stats['max']:.1f}m 로 고저차 {stats['rise']:.1f}m 임")
        lines.append(f"{name}–{name}′ 평균경사 {stats['mean_slope']:.1f}% · 최대경사 {stats['max_slope']:.1f}%")
    return lines or ["표고 단면을 만들지 못함"]


def zone_note_html():
    import html

    lh = f"line-height:{NOTE_LINE_HEIGHT}%;"
    parts = [f'<p style="margin:0 0 2px 0; {lh}"><span style="color:#2a78d6;">{html.escape(ZONE_NOTE_INTRO)}</span></p>']
    for title, text in ZONE_NOTE_ITEMS:
        parts.append(f'<p style="margin:1px 0 0 0; {lh}"><span style="color:#202020;">•&nbsp;{html.escape(title)}</span></p>')
        parts.append(f'<p style="margin:0 0 0 22px; text-indent:-10px; {lh}">'
                     f'<span style="color:#555d6d;">-&nbsp;{html.escape(text)}</span></p>')
    return "".join(parts)


LARGE_ZONE_KM2 = 10.0
OTHER_TAB_LOG_TAGS = ("[표고단면]",)
LOG_LABEL_TEXT = "◀ 작업 로그"


LOG_KINDS = (
    ("오류", "#ff8080", ("실패", "오류", "못했", "못 함", "못함", "없습니다")),
    ("경고", "#ffc66d", ("대신", "제외", "생략", "받지 않음", "확인 필요", "API 자료로")),
    ("받기", "#7cc4ff", ("받는 중", "다운로드", "[받음]", "로그인", "찾는 중", "조회")),
    ("완료·추가", "#8fdc8f", ("완료", "추가", "올림", "저장", "준비됨")),
    ("QGIS 처리", "#c9a7ff", ("자르는 중", "합치는", "모으는", "분류", "조판", "만드는 중", "계산", "TIN", "경사",
                             "정리", "푸는 중", "읽는 중", "그리는 중")),
)
LOG_DEFAULT_COLOR = "#dfe6ef"


LOG_TAG_KINDS = (("[ERROR]", "오류"), ("[WARN]", "경고"), ("[OK]", "완료·추가"))


def log_kind_color(text):
    colors = {name: color for name, color, _words in LOG_KINDS}
    stripped = text.lstrip()
    for tag, name in LOG_TAG_KINDS:
        if stripped.startswith(tag):
            return colors[name]
    for _name, color, words in LOG_KINDS:
        if any(word in text for word in words):
            return color
    return LOG_DEFAULT_COLOR


class WorkLogPopup(QtWidgets.QFrame):

    FONT = "Malgun Gothic"
    SIZE = (540, 420)
    EDGE = 7
    HEAD = 34
    pin_clicked = QtCore.pyqtSignal()
    MIN_SIZE = (320, 180)
    SIZE_SETTING = "K_Auto/zone_report/work_log_size"

    def __init__(self):
        super().__init__(None, QtCore.Qt.WindowType.ToolTip | QtCore.Qt.WindowType.FramelessWindowHint)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMinimumSize(*self.MIN_SIZE)
        saved = QtCore.QSettings().value(self.SIZE_SETTING)
        try:
            width, height = (int(value) for value in str(saved).split("x")) if saved else self.SIZE
        except ValueError:
            width, height = self.SIZE
        self.resize(max(width, self.MIN_SIZE[0]), max(height, self.MIN_SIZE[1]))
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QtWidgets.QFrame(self)
        card.setObjectName("card")
        outer.addWidget(card)
        layout = QtWidgets.QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 8, 10)
        layout.setSpacing(6)
        head = QtWidgets.QHBoxLayout()
        self.title = QtWidgets.QLabel("작업 로그", card)
        self.title.setObjectName("title")
        self.state = QtWidgets.QLabel("", card)
        self.state.setObjectName("state")
        self.total = QtWidgets.QLabel("", card)
        self.total.setObjectName("total")
        self.pin = QtWidgets.QToolButton(card)
        self.pin.setObjectName("pin")
        self.pin.setText("📌")
        self.pin.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.pin.clicked.connect(self.pin_clicked.emit)
        head.addWidget(self.title)
        head.addSpacing(8)
        head.addWidget(self.total)
        head.addStretch(1)
        head.addWidget(self.state)
        head.addWidget(self.pin)
        layout.addLayout(head)
        line = QtWidgets.QFrame(card)
        line.setObjectName("rule")
        line.setFixedHeight(1)
        layout.addWidget(line)
        self.legend = legend = QtWidgets.QLabel(" ".join(
            f'<span style="color:{color};">■ {name}</span>&nbsp;' for name, color, _words in LOG_KINDS), card)
        legend.setObjectName("legend")
        legend.setTextFormat(QtCore.Qt.TextFormat.RichText)
        legend.setWordWrap(True)
        layout.addWidget(legend)
        self.view = QtWidgets.QTextBrowser(card)
        self.view.setObjectName("view")
        self.view.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.view.setOpenLinks(False)
        layout.addWidget(self.view, 1)
        self._follow = True
        self._scrolling = False
        bar = self.view.verticalScrollBar()
        bar.actionTriggered.connect(lambda _action: QtCore.QTimer.singleShot(0, self._on_user_scroll))
        bar.rangeChanged.connect(self._on_range)
        foot = QtWidgets.QHBoxLayout()
        self.current = QtWidgets.QLabel("", card)
        self.current.setObjectName("current")
        self.current.setWordWrap(True)
        foot.addWidget(self.current, 1)
        layout.addLayout(foot)
        self._drag = None
        for widget in (self, card, self.title, self.total, self.state, line, self.current):
            widget.setMouseTracking(True)
            if widget is not self:
                widget.installEventFilter(self)
        self.setStyleSheet("""
            QFrame#card { background-color: rgb(24, 31, 42); border: 1px solid rgb(58, 72, 92); border-radius: 10px; }
            QLabel#title { color: rgb(235, 241, 248); font-weight: bold; }
            QLabel#state { color: rgb(130, 150, 175); }
            QLabel#total { color: rgb(124, 196, 255); }
            QToolButton#pin { border: none; background: transparent; padding: 0 2px; color: rgb(130, 150, 175); }
            QToolButton#pin:hover { background: rgb(48, 60, 78); border-radius: 4px; }
            QFrame#rule { background-color: rgb(48, 60, 78); border: none; }
            QTextBrowser#view { background: transparent; color: rgb(220, 228, 238); border: none; }
            QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
            QScrollBar::handle:vertical { background: rgb(70, 86, 110); border-radius: 3px; min-height: 24px; }
            QScrollBar::handle:vertical:hover { background: rgb(100, 120, 150); }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
        """)
        for widget, size, bold in ((self.title, 10, True), (self.state, 8.5, False), (self.total, 9, True),
                                   (self.legend, 8, False),
                                   (self.view, 9, False),
                                   (self.current, 9, True)):
            font = QtGui.QFont(self.FONT)
            font.setPointSizeF(size)
            font.setBold(bold)
            font.setHintingPreference(QtGui.QFont.HintingPreference.PreferNoHinting)
            widget.setFont(font)
        self.set_pinned(False)

    def _zone(self, pos):
        x, y, w, h, e = pos.x(), pos.y(), self.width(), self.height(), self.EDGE
        edges = ("l" if x < e else "r" if x > w - e else "") + ("t" if y < e else "b" if y > h - e else "")
        if edges:
            return edges
        return "move" if y < self.HEAD else None

    CURSORS = {"l": QtCore.Qt.CursorShape.SizeHorCursor, "r": QtCore.Qt.CursorShape.SizeHorCursor,
               "t": QtCore.Qt.CursorShape.SizeVerCursor, "b": QtCore.Qt.CursorShape.SizeVerCursor,
               "lt": QtCore.Qt.CursorShape.SizeFDiagCursor, "rb": QtCore.Qt.CursorShape.SizeFDiagCursor,
               "rt": QtCore.Qt.CursorShape.SizeBDiagCursor, "lb": QtCore.Qt.CursorShape.SizeBDiagCursor,
               "move": QtCore.Qt.CursorShape.SizeAllCursor}

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in (QtCore.QEvent.Type.MouseButtonPress, QtCore.QEvent.Type.MouseMove,
                    QtCore.QEvent.Type.MouseButtonRelease):
            local = self.mapFromGlobal(watched.mapToGlobal(event.pos()))
            if kind == QtCore.QEvent.Type.MouseButtonPress:
                return self._press(local, event)
            if kind == QtCore.QEvent.Type.MouseMove:
                return self._move(local, event)
            return self._release()
        return False

    def mousePressEvent(self, event):
        self._press(event.pos(), event)

    def mouseMoveEvent(self, event):
        self._move(event.pos(), event)

    def mouseReleaseEvent(self, event):
        self._release()

    def _press(self, pos, event):
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            return False
        zone = self._zone(pos)
        if zone is None:
            return False
        self._drag = (zone, self.mapToGlobal(pos), self.geometry())
        return True

    def _move(self, pos, event):
        if self._drag is None:
            zone = self._zone(pos)
            self.setCursor(self.CURSORS.get(zone, QtCore.Qt.CursorShape.ArrowCursor))
            return False
        zone, start, geometry = self._drag
        delta = self.mapToGlobal(pos) - start
        if zone == "move":
            self.move(geometry.topLeft() + delta)
            return True
        left, top, right, bottom = geometry.left(), geometry.top(), geometry.right(), geometry.bottom()
        min_w, min_h = self.MIN_SIZE
        if "l" in zone:
            left = min(left + delta.x(), right - min_w)
        if "r" in zone:
            right = max(right + delta.x(), left + min_w)
        if "t" in zone:
            top = min(top + delta.y(), bottom - min_h)
        if "b" in zone:
            bottom = max(bottom + delta.y(), top + min_h)
        self.setGeometry(QtCore.QRect(QtCore.QPoint(left, top), QtCore.QPoint(right, bottom)))
        return True

    def _release(self):
        moved = self._drag is not None
        self._drag = None
        return moved

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QtCore.QSettings().setValue(self.SIZE_SETTING, f"{self.width()}x{self.height()}")

    def set_total(self, text):
        if self.total.text() != text:
            self.total.setText(text)

    def set_current(self, text, color):
        self.current.setText(f"▶ {text}" if text else "")
        self.current.setStyleSheet("color: rgb(%d, %d, %d);" % color)

    def set_pinned(self, pinned):
        self.pinned = pinned
        self.state.setText("고정됨 · 끌어서 이동·크기 조절" if pinned else "누르면 고정 · 마우스를 떼면 닫힘")
        self.pin.setToolTip("눌러서 고정 해제" if pinned else "눌러서 고정")
        self.pin.setStyleSheet("" if pinned else "QToolButton#pin { color: rgb(90, 105, 125); }")
        self.pin.setText("📌" if pinned else "📍")

    def _on_user_scroll(self):
        bar = self.view.verticalScrollBar()
        self._follow = bar.value() >= bar.maximum() - 4

    def _on_range(self, _minimum, maximum):
        if self._follow:
            self._scroll_to(maximum)

    def _scroll_to(self, value):
        self._scrolling = True
        try:
            self.view.verticalScrollBar().setValue(value)
        finally:
            self._scrolling = False

    def set_lines(self, lines):
        import html

        bar = self.view.verticalScrollBar()
        old = bar.value()
        rows = []
        color = LOG_DEFAULT_COLOR
        for line in lines:
            stamp, _sep, text = line.partition("  ")
            if not text:
                stamp, text = "", line
            color = color if text.lstrip().startswith("↳") else log_kind_color(text)
            rows.append(f'<tr><td style="color:#7f93ad; padding-right:10px; white-space:nowrap;">{html.escape(stamp)}</td>'
                        f'<td style="padding-bottom:3px; color:{color};">{html.escape(text)}</td></tr>')
        self._scrolling = True
        try:
            self.view.setHtml(f'<table cellspacing="0" cellpadding="0">{"".join(rows)}</table>')
        finally:
            self._scrolling = False
        if self._follow or not self.pinned:
            self._follow = True
            self._scroll_to(bar.maximum())
            QtCore.QTimer.singleShot(0, lambda: self._follow and self._scroll_to(bar.maximum()))
        else:
            self._scroll_to(old)


class _NoWheel(QtCore.QObject):

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.Wheel:
            event.ignore()
            return True
        return False


_NO_WHEEL = None


def block_wheel(widget):
    global _NO_WHEEL
    if _NO_WHEEL is None:
        _NO_WHEEL = _NoWheel()
    widget.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
    widget.installEventFilter(_NO_WHEEL)


class ZoneReportController(QtCore.QObject):
    def __init__(self, iface, dock_widget):
        super().__init__(dock_widget)
        self.iface = iface
        self.dock_widget = dock_widget
        self._restoring = False
        self.pipeline = None
        self._context = None
        dock = dock_widget
        self.zone_combo = dock.combo_zone_layer
        self.checkboxes = {key: getattr(dock, name) for name, key in CHECKBOXES if hasattr(dock, name)}
        for checkbox in self.checkboxes.values():
            checkbox.setFixedHeight(CHECKBOX_ROW_HEIGHT)
            policy = checkbox.sizePolicy()
            policy.setHorizontalPolicy(QtWidgets.QSizePolicy.Policy.Ignored)
            checkbox.setSizePolicy(policy)
        if hasattr(dock, "gridLayout_zone"):
            dock.gridLayout_zone.setVerticalSpacing(0)
        self.report_button = dock.btn_zone_report
        self.progress = dock.progress_zone_report
        self.status = dock.label_zone_status
        self._setup_activity()
        note = getattr(dock, "label_zone_note", None)
        if note is not None:
            note.setTextFormat(QtCore.Qt.TextFormat.RichText)
            font = note.font()
            font.setPointSizeF(ZONE_NOTE_POINT_SIZE)
            note.setFont(font)
            note.setText(zone_intro_html())
        self.interval_spins = self._add_interval_box(note)
        self._add_sources_box(note)
        self.start_text = self.report_button.text()

        self.zone_combo.setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
        try:
            self.zone_combo.setAllowEmptyLayer(True, "구역계 레이어 선택")
        except TypeError:
            self.zone_combo.setAllowEmptyLayer(True)
        self.zone_combo.setLayer(None)

        self.zone_combo.layerChanged.connect(self._remember)
        QgsProject.instance().readProject.connect(self._restore)
        QgsProject.instance().cleared.connect(self._restore)
        self._restore()

        self.report_button.clicked.connect(self._on_button)
        self.progress.setValue(0)
        if iface is not None and hasattr(iface, "layoutDesignerOpened"):
            iface.layoutDesignerOpened.connect(self._on_designer_opened)

    @staticmethod
    def _on_designer_opened(designer):
        layout = designer.layout() if designer is not None else None
        if layout is not None and layout.customProperty(LAYOUT_PROPERTY):
            QtCore.QTimer.singleShot(0, lambda: designer.setAtlasPreviewEnabled(True))

    def _add_interval_box(self, note):
        if note is None or note.parentWidget() is None or note.parentWidget().layout() is None:
            return {}
        settings = QtCore.QSettings()
        outer = QtWidgets.QWidget(note.parentWidget())
        outer_layout = QtWidgets.QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 2, 0, 2)
        outer_layout.setSpacing(3)
        toggle = QtWidgets.QToolButton(outer)
        toggle.setText("세부 설정")
        toggle.setCheckable(True)
        toggle.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setStyleSheet("QToolButton { border: none; background: transparent; color: rgb(42, 120, 214); padding: 3px; }")
        toggle.setToolTip("표고·경사 간격, 공시지가 구간, 건축물 노후도·층수 구분")
        box = QtWidgets.QWidget(outer)
        head = QtWidgets.QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(12)
        head.addWidget(toggle)
        head.addStretch(1)
        outer_layout.addLayout(head)
        outer_layout.addWidget(box)
        self._toggle_head, self._toggle_outer = head, outer

        def show_box(checked):
            toggle.setArrowType(QtCore.Qt.ArrowType.DownArrow if checked else QtCore.Qt.ArrowType.RightArrow)
            box.setVisible(checked)
            QtCore.QSettings().setValue(INTERVAL_SETTINGS + "expanded", bool(checked))
            if checked and getattr(self, "sources_toggle", None) is not None:
                self.sources_toggle.setChecked(False)
            self._refit_tabs()

        expanded = str(settings.value(INTERVAL_SETTINGS + "expanded", False)).lower() in ("true", "1")
        toggle.setChecked(expanded)
        show_box(expanded)
        toggle.toggled.connect(show_box)
        self.detail_toggle = toggle
        form = QtWidgets.QFormLayout(box)
        form.setContentsMargins(6, 0, 0, 4)
        form.setVerticalSpacing(5)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        spins = {}

        def remember(key, value):
            QtCore.QSettings().setValue(INTERVAL_SETTINGS + key, value)

        def number(key, suffix, maximum, minimum=1):
            spin = QtWidgets.QSpinBox(box) if key.endswith("_classes") else QtWidgets.QDoubleSpinBox(box)
            if isinstance(spin, QtWidgets.QDoubleSpinBox):
                spin.setDecimals(0)
            spin.setRange(minimum, maximum)
            spin.setSuffix(suffix)
            spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            spin.setValue(type(spin.value())(float(settings.value(INTERVAL_SETTINGS + key, INTERVAL_DEFAULTS[key]))))
            spin.valueChanged.connect(lambda value, key=key: remember(key, value))
            block_wheel(spin)
            spins[key] = spin
            return spin

        def text_edit(key, placeholder, tip):
            edit = QtWidgets.QLineEdit(str(settings.value(INTERVAL_SETTINGS + key, INTERVAL_DEFAULTS[key]) or ""), box)
            edit.setPlaceholderText(placeholder)
            edit.setToolTip(tip)
            edit.textChanged.connect(lambda text, key=key: remember(key, text))
            spins[key] = edit
            return edit

        def line(*widgets):
            holder = QtWidgets.QWidget(box)
            row = QtWidgets.QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            for widget in widgets:
                if isinstance(widget, str):
                    widget = QtWidgets.QLabel(widget, holder)
                row.addWidget(widget, 1 if isinstance(widget, STRETCHY) else 0)
            if not any(isinstance(widget, STRETCHY) for widget in widgets):
                row.addStretch(1)
            return holder

        STRETCHY = (QtWidgets.QDoubleSpinBox, QtWidgets.QLineEdit)

        def count(key):
            spin = number(key, "", 30, 2)
            spin.setFixedWidth(COUNT_SPIN_WIDTH)
            return spin

        def auto_count(edit, parser=None):
            from .elevation_analysis_file import parse_class_breaks

            parser = parser or parse_class_breaks

            spin = QtWidgets.QSpinBox(box)
            spin.setRange(0, 99)
            spin.setReadOnly(True)
            spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            spin.setFixedWidth(COUNT_SPIN_WIDTH)
            spin.setToolTip("범례 개수 = 경계값 수 + 1 (경계값을 고치면 저절로 바뀜, '자동'이면 대상지 표고로 정함)")
            spin.setSpecialValueText(AUTO_WORD)
            block_wheel(spin)

            def refresh(text):
                try:
                    spin.setValue(0 if is_auto_breaks(text) else len(parser(text)) + 1)
                except ValueError:
                    spin.setValue(0)

            edit.textChanged.connect(refresh)
            refresh(edit.text())
            return spin

        for key, title, unit, example in (("elevation_breaks", "표고", "m", "50, 100, 150, 200, 250"),
                                          ("slope_breaks", "경사", "°", "5, 10, 15, 20, 25")):
            edit = text_edit(key, example, f"{title} 경계값({unit}, 쉼표로 구분). 예: {example} → "
                                           f"{example.split(',')[0]}{unit} 미만 … {example.split(', ')[-1]}{unit} 이상")
            form.addRow(f"{title}({unit})", line("개수", auto_count(edit), "경계", edit))
        spins["slope_breaks"].setPlaceholderText(f"{AUTO_WORD} (대상지 경사로 정함) · 예: 5, 10, 15")
        spins["slope_breaks"].setToolTip(
            "비우거나 '자동'이면 대상지 안 경사(아래·위 5% 뺀 범위)를 5칸 이하로 나누는 깔끔한 간격"
            "(1·2·3·5·10·15° …)으로 경계를 정합니다.\n직접 적으면(예: 5, 10, 15, 20, 25) 그 값으로 나눕니다.")
        spins["elevation_breaks"].setPlaceholderText(f"{AUTO_WORD} (대상지 표고로 정함) · 예: 50, 100, 150")
        spins["elevation_breaks"].setToolTip(
            "비우거나 '자동'이면 대상지 안 표고(아래·위 5% 뺀 범위)를 5칸 이하로 나누는 깔끔한 간격"
            "(5·10·20·25·50·100m …)으로 경계를 정합니다. 예) 12~45m → 10·20·30·40·50.\n"
            "직접 적으면(예: 50, 100, 150, 200, 250) 그 값으로 나눕니다.")
        breaks = text_edit("landprice_breaks", f"{AUTO_WORD} (대상지 필지로 정함) · 예: 10만, 50만",
                           "원/㎡ 경계 금액(쉼표로 구분, 예: 10만, 50만, 100만, 1억).\n"
                           "비우거나 '자동'이면 대상지 필지 공시지가(아래·위 5% 뺀 범위)를 5칸 이하로 나누는 "
                           "깔끔한 금액 간격(1만·2만·5만·10만·20만·50만·100만 …)으로 나눕니다.\n"
                           "적으면 그 금액으로 나눕니다(범례 = 금액 수 + 1개, 맨 위는 '○ 이상').")
        from .landprice_api import parse_breaks as parse_price

        count("landprice_classes")
        spins["landprice_classes"].hide()
        form.addRow("공시지가", line("개수", auto_count(breaks, parse_price), "금액", breaks))
        breaks.setCursorPosition(0)

        spins["landprice_classes"].setToolTip("금액 칸을 비웠을 때 공시지가 범례 개수(범례마다 필지 수가 비슷하게)")
        form.addRow("노후도(년)", text_edit(
            "building_age", INTERVAL_DEFAULTS["building_age"],
            "사용승인일부터 지난 햇수 경계(예: 10, 20, 30 → 10년 미만 · 10~20년 · 20~30년 · 30년 이상)"))
        form.addRow("층수(층)", text_edit(
            "building_floor", INTERVAL_DEFAULTS["building_floor"],
            "각 구간의 맨 위 층(예: 1, 2, 3, 5, 10 → 1층 · 2층 · 3층 · 4~5층 · 6~10층 · 11층 이상)"))
        layout = note.parentWidget().layout()
        index = layout.indexOf(note)
        if isinstance(layout, QtWidgets.QBoxLayout) and index >= 0:
            layout.insertWidget(index, outer)
        else:
            layout.addWidget(outer)
        return spins

    def _add_sources_box(self, note):
        outer = getattr(self, "_toggle_outer", None)
        if outer is None:
            return
        toggle = QtWidgets.QToolButton(outer)
        toggle.setText("자료 출처")
        toggle.setCheckable(True)
        toggle.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setStyleSheet("QToolButton { border: none; background: transparent; color: rgb(42, 120, 214); padding: 3px; }")
        toggle.setToolTip("분석 항목마다 쓰는 자료")
        body = QtWidgets.QLabel(outer)
        body.setTextFormat(QtCore.Qt.TextFormat.RichText)
        body.setWordWrap(True)
        body.setText(zone_sources_html())
        body.setContentsMargins(6, 0, 0, 0)
        body.setFont(note.font())
        self._toggle_head.insertWidget(1, toggle)
        outer.layout().addWidget(body)
        key = INTERVAL_SETTINGS + "sources_expanded"
        self.sources_toggle, self.sources_label = toggle, body

        def show_body(checked):
            toggle.setArrowType(QtCore.Qt.ArrowType.DownArrow if checked else QtCore.Qt.ArrowType.RightArrow)
            body.setVisible(checked)
            QtCore.QSettings().setValue(key, bool(checked))
            if checked and self.detail_toggle.isChecked():
                self.detail_toggle.setChecked(False)
            self._refit_tabs()

        expanded = str(QtCore.QSettings().value(key, False)).lower() in ("true", "1")
        expanded = expanded and not self.detail_toggle.isChecked()
        toggle.setChecked(expanded)
        show_body(expanded)
        toggle.toggled.connect(show_body)

    def _refit_tabs(self):
        fitter = getattr(self.dock_widget, "tab_height_fitter", None)
        if fitter is not None:
            QtCore.QTimer.singleShot(0, fitter.fit_pages)
            QtCore.QTimer.singleShot(80, fitter.fit_pages)

    def intervals(self):
        from .elevation_analysis_file import parse_class_breaks

        spins = getattr(self, "interval_spins", None) or {}
        if "elevation_breaks" not in spins or "slope_breaks" not in spins:
            return None
        values = []
        for key, title in (("elevation_breaks", "표고"), ("slope_breaks", "경사")):
            if is_auto_breaks(spins[key].text()):
                values.append(AUTO_WORD)
                continue
            try:
                values.append(parse_class_breaks(spins[key].text()))
            except ValueError as error:
                raise ValueError(f"{title} 경계: {error}") from None
        return tuple(values)

    def landprice_setting(self):
        from .landprice_api import parse_breaks

        spins = getattr(self, "interval_spins", None) or {}
        classes = spins["landprice_classes"].value() if "landprice_classes" in spins else None
        text = spins["landprice_breaks"].text().strip() if "landprice_breaks" in spins else ""
        if "landprice_breaks" in spins and is_auto_breaks(text):
            return AUTO_WORD, classes
        return (parse_breaks(text) if text else None), classes

    def building_limits(self):
        from .zone_auto_file import AGE_LIMITS, FLOOR_LIMITS, parse_limits

        spins = getattr(self, "interval_spins", None) or {}
        limits = []
        for key, title, default in (("building_age", "노후도 경계", AGE_LIMITS), ("building_floor", "층수 경계", FLOOR_LIMITS)):
            text = spins[key].text().strip() if key in spins else ""
            try:
                limits.append(parse_limits(text) if text else default)
            except ValueError as error:
                raise ValueError(f"{title}: {error}") from None
        return tuple(limits)

    def _remember(self, *_args):
        if self._restoring:
            return
        layer = self.zone_combo.currentLayer()
        QgsProject.instance().writeEntry(PROJECT_SCOPE, PROJECT_KEY_PREFIX + "combo_zone_layer", layer.id() if layer else "")

    def _restore(self, *_args):
        project = QgsProject.instance()
        self._restoring = True
        try:
            layer_id, _ok = project.readEntry(PROJECT_SCOPE, PROJECT_KEY_PREFIX + "combo_zone_layer", "")
            self.zone_combo.setLayer(project.mapLayer(layer_id) if layer_id else None)
        finally:
            self._restoring = False

    STATUS_LIMIT = 600

    def _set_status(self, text, color="rgb(85, 93, 109)"):
        self.status.setStyleSheet(f"color: {color};")
        self.status.setToolTip(text if len(text) > self.STATUS_LIMIT else "")
        self.status.setText(text if len(text) <= self.STATUS_LIMIT else text[:self.STATUS_LIMIT] + "…")
        QtWidgets.QApplication.processEvents()

    def _warn(self, text):
        self._set_status(text, "rgb(200, 60, 60)")
        QtWidgets.QMessageBox.warning(self.dock_widget, "구역계 종합분석", text)

    def _report(self, percent, text):
        if percent is not None:
            self.progress.setValue(int(percent * 0.85))
        self._set_status(text)
        self._activity(text)

    ACTIVITY_MS = 100
    SHIMMER_COLORS = ((85, 93, 109), (42, 120, 214))
    SHIMMER_PERIOD = 1.6
    WORK_LOG_LINES = 200

    def _setup_activity(self):
        import time

        self._activity_base = ""
        self._activity_since = time.monotonic()
        self._activity_tick = 0
        self._run_started = None
        self._run_total = None
        self._work_log = []
        self._log_popup = None
        self._log_stream_connected = False
        self._activity_timer = QtCore.QTimer(self)
        self._activity_timer.setInterval(self.ACTIVITY_MS)
        self._activity_timer.timeout.connect(self._animate_status)
        self.log_label = QtWidgets.QLabel(LOG_LABEL_TEXT, self.status.parentWidget())
        self.log_label.setStyleSheet("color: rgb(42, 120, 214);")
        self.log_label.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        layout = self.progress.parentWidget().layout() if self.progress.parentWidget() else None
        index = layout.indexOf(self.progress) if layout is not None else -1
        if isinstance(layout, QtWidgets.QBoxLayout) and index >= 0:
            layout.insertWidget(index + 1, self.log_label)
        self.log_label.installEventFilter(self)

    def _activity(self, text):
        import time

        stage, _newline, detail = str(text or "").partition("\n")
        stage, detail = stage.strip(), detail.strip()
        self._activity_detail = detail
        if stage and stage != self._activity_base:
            self._activity_base = stage
            self._activity_since = time.monotonic()
            self._log_line(stage)
        if stage and detail:
            self._log_progress(stage, detail)

    def _log_progress(self, stage, detail):
        import datetime

        line = f"{datetime.datetime.now():%H:%M:%S}  {stage} — {detail}"
        key = ("progress", stage)
        if self._work_log and getattr(self, "_work_log_key", None) in (key, self._log_key(stage)):
            self._work_log[-1] = line
        else:
            self._work_log.append(line)
        self._work_log_key = key
        if self._log_popup is not None and self._log_popup.isVisible():
            self._show_log_popup(move=False)

    @staticmethod
    def _log_key(text):
        import re

        return re.sub(r"[\d,]+", "#", text)

    def _log_line(self, text):
        import datetime

        import re

        text = str(text).strip()
        if not text:
            return
        line = f"{datetime.datetime.now():%H:%M:%S}  {text}"
        key = self._log_key(text)
        if self._work_log and getattr(self, "_work_log_key", None) == key:
            self._work_log[-1] = line
        else:
            self._work_log.append(line)
        self._work_log_key = key
        del self._work_log[:-200]
        if self._log_popup is not None and self._log_popup.isVisible():
            self._show_log_popup(move=False)

    def _on_log_stream(self, text):
        if self.pipeline is not None:
            text = text[4:] if text.startswith(">>> ") else text
            if text.lstrip().startswith(OTHER_TAB_LOG_TAGS):
                return
            self._log_line(text)

    def _total_text(self):
        import time

        if self._run_started is not None:
            seconds, suffix = int(time.monotonic() - self._run_started), "진행 중"
        elif self._run_total is not None:
            seconds, suffix = self._run_total, "걸림"
        else:
            return ""
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        spent = (f"{hours}시간 {minutes}분 {seconds}초" if hours else f"{minutes}분 {seconds}초" if minutes
                 else f"{seconds}초")
        return f"· 총 {spent} {suffix}"

    def _animate_status(self):
        import time

        if self.pipeline is None:
            self._activity_timer.stop()
            return
        import math

        self._activity_tick = (self._activity_tick + 1) % 16
        phase = (math.sin(time.monotonic() * 2 * math.pi / self.SHIMMER_PERIOD) + 1) / 2
        (r1, g1, b1), (r2, g2, b2) = self.SHIMMER_COLORS
        color = (round(r1 + (r2 - r1) * phase), round(g1 + (g2 - g1) * phase), round(b1 + (b2 - b1) * phase))
        self.status.setStyleSheet("color: rgb(%d, %d, %d);" % color)
        base = self._activity_base.rstrip(" .…")
        log_color = tuple(round(a + (b - a) * phase) for a, b in zip((150, 170, 195), (120, 200, 255)))
        elapsed = int(time.monotonic() - self._activity_since)
        minutes, seconds = divmod(elapsed, 60)
        waited = f" ({minutes}분 {seconds}초)" if minutes else f" ({seconds}초)"
        text = f"{base} {'.' * (self._activity_tick // 4 + 1)}{waited}"
        detail = getattr(self, "_activity_detail", "")
        if detail:
            text = f"{text}\n{detail}"
        self.status.setText(text if len(text) <= self.STATUS_LIMIT else text[:self.STATUS_LIMIT] + "…")
        if self._log_popup is not None and self._log_popup.isVisible():
            self._log_popup.set_current(text, log_color)
            self._log_popup.set_total(self._total_text())

    def eventFilter(self, watched, event):
        if watched is getattr(self, "log_label", None):
            kind = event.type()
            if kind == QtCore.QEvent.Type.Enter:
                self._show_log_popup()
            elif kind == QtCore.QEvent.Type.Leave and self._log_popup is not None and not self._log_popup.pinned:
                self._log_popup.hide()
            elif kind == QtCore.QEvent.Type.MouseButtonRelease and event.button() == QtCore.Qt.MouseButton.LeftButton:
                self._toggle_log_pin()
                return True
        return False

    def _toggle_log_pin(self):
        if self._log_popup is None or not self._log_popup.isVisible():
            self._show_log_popup()
        pinned = not self._log_popup.pinned
        self._log_popup.set_pinned(pinned)
        self.log_label.setText("📌 작업 로그" if pinned else LOG_LABEL_TEXT)
        if not pinned and not self.log_label.underMouse():
            self._log_popup.hide()

    def _show_log_popup(self, move=True):
        if self._log_popup is None:
            self._log_popup = WorkLogPopup()
            self._log_popup.pin_clicked.connect(self._toggle_log_pin)
        self._log_popup.set_lines(self._work_log[-self.WORK_LOG_LINES:] or ["(아직 기록이 없습니다)"])
        self._log_popup.set_total(self._total_text())
        if not move:
            return
        if self._log_popup.isVisible():
            return
        width, height = self._log_popup.width(), self._log_popup.height()
        anchor = self.log_label.mapToGlobal(QtCore.QPoint(0, self.log_label.height()))
        x, y = anchor.x() - width - 8, anchor.y() - height
        screen = QtWidgets.QApplication.screenAt(anchor) or QtWidgets.QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            x = max(area.left(), min(x, area.right() - width))
            y = max(area.top(), min(y, area.bottom() - height))
        self._log_popup.move(x, y)
        self._log_popup.show()
        self._log_popup.raise_()

    def _set_running(self, running):
        spins = list((getattr(self, "interval_spins", None) or {}).values())
        for widget in (self.zone_combo, *self.checkboxes.values(), *spins):
            if running and widget.hasFocus():
                widget.clearFocus()
        for widget in spins:
            widget.setEnabled(not running)
        self.report_button.setText("중지" if running else self.start_text)
        self.report_button.setEnabled(True)
        if running:
            import time

            self._work_log = []
            self._run_started, self._run_total = time.monotonic(), None
            self._activity_base = self.status.text()
            log_stream = getattr(self.dock_widget, "log_stream", None)
            if log_stream is not None and not self._log_stream_connected:
                log_stream.textWritten.connect(self._on_log_stream)
                self._log_stream_connected = True
            self._activity_timer.start()
        else:
            import time

            self._activity_timer.stop()
            if self._run_started is not None:
                self._run_total = int(time.monotonic() - self._run_started)
                self._run_started = None
            if self._log_popup is not None:
                self._log_popup.set_current("", (150, 170, 195))
                self._log_popup.set_total(self._total_text())
        self.zone_combo.setEnabled(not running)
        for checkbox in self.checkboxes.values():
            checkbox.setEnabled(not running)

    def _on_button(self):
        if self.pipeline is not None:
            self.report_button.clearFocus()
            self.report_button.setEnabled(False)
            self.report_button.setText("중지하는 중...")
            self._set_status("중지하는 중... 지금 받던 자료를 멈추고 있습니다.", "rgb(180, 110, 20)")
            self.pipeline.cancel()
            return
        self.run()

    def _output_folder(self, zone_title, made_at):
        from .elevation_analysis_file import default_data_root

        base = os.path.join(default_data_root(), RESULT_FOLDER, f"{safe_name(zone_title)}({made_at:%y%m%d})")
        folder, number = base, 2
        while os.path.exists(folder):
            folder = f"{base}_{number}"
            number += 1
        os.makedirs(folder)
        return folder

    def run(self):
        from .zone_auto_file import ZoneAutoPipeline

        zone_layer = self.zone_combo.currentLayer()
        if zone_layer is None:
            self._warn("구역계 레이어를 먼저 고르세요.")
            return
        wanted = {key for key, checkbox in self.checkboxes.items() if checkbox.isChecked()}
        if not wanted:
            self._warn("분석 항목을 하나 이상 체크하세요.")
            return
        zone, zone_count = zone_geometry(zone_layer)
        if zone is None or zone.isEmpty():
            self._warn("구역계 레이어에 도형이 없습니다.")
            return
        if not zone_layer.crs().isValid():
            self._warn("구역계 레이어의 좌표계가 정해져 있지 않습니다.")
            return
        if not self._confirm_large_zone(zone, zone_layer.crs()):
            return
        if not self._vworld_credentials_ready():
            return
        try:
            price_breaks, price_classes = self.landprice_setting()
        except ValueError as error:
            self._warn(f"공시지가 금액을 읽을 수 없습니다: {error}")
            return
        try:
            self.intervals()
        except ValueError as error:
            self._warn(f"세부 설정을 읽을 수 없습니다: {error}")
            return
        try:
            age_limits, floor_limits = self.building_limits()
        except ValueError as error:
            self._warn(f"세부 설정을 읽을 수 없습니다: {error}")
            return
        elevation_source = self._choose_elevation_source(wanted)
        if elevation_source is None:
            return
        self._ensure_vworld_login(
            lambda: self._start(zone_layer, zone, zone_count, wanted, elevation_source))

    def _confirm_large_zone(self, zone, zone_crs):
        from .zone_auto_file import WORK_CRS

        area_km2 = transformed(zone, zone_crs, WORK_CRS).area() / 1e6
        if area_km2 <= LARGE_ZONE_KM2:
            return True
        answer = QtWidgets.QMessageBox.warning(
            self.dock_widget, "구역계 종합분석",
            f"구역계 면적이 너무 큽니다({area_km2 * 1e6:,.0f}㎡).\n"
            f"사업대상지가 아니라 시군 경계 같은 레이어를 고른 것은 아닌지 확인하세요"
            f"(기준 {LARGE_ZONE_KM2 * 1e6:,.0f}㎡ 이상 — 넓으면 받을 자료가 많아 오래 걸립니다).\n\n"
            "이 구역계로 분석하시겠습니까?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            self._set_status("시작하지 않았습니다. 사업대상지 구역계를 골라 다시 시작하세요.")
            return False
        return True

    def _choose_elevation_source(self, wanted):
        from .elevation_analysis_file import SOURCE_NGII, SOURCE_VWORLD

        if not wanted & {"elevation", "road", "river", "plan"}:
            return SOURCE_VWORLD
        dock = self.dock_widget
        ngii_id = dock.input_ngii_id.text().strip() if hasattr(dock, "input_ngii_id") else ""
        ngii_pw = dock.input_ngii_pw.text() if hasattr(dock, "input_ngii_pw") else ""
        if not ngii_id or not ngii_pw:
            answer = QtWidgets.QMessageBox.question(
                dock, "구역계 종합분석",
                "종합분석은 국토지리정보원 로그인이 필요합니다(표고·경사 분석, 수치지형도 백판).\n"
                "설정 탭에 국토지리정보원 아이디·비밀번호가 없습니다. 설정 탭으로 이동할까요?\n\n"
                "아이디·비밀번호를 넣고 로그인한 뒤 다시 [종합분석 시작]을 누르세요.",
            )
            if answer == QtWidgets.QMessageBox.StandardButton.Yes:
                self._go_to_ngii_login()
            else:
                self._set_status("국토지리정보원 로그인이 필요합니다(설정 탭).", "rgb(180, 110, 20)")
            return None
        agree = getattr(dock, "cb_topo_agree", None)
        if agree is not None and not agree.isChecked():
            answer = QtWidgets.QMessageBox.question(
                dock, "구역계 종합분석",
                "표고·경사 분석과 표고·경사·도로·하천수변 그림 백판은 국토지리정보원 수치지형도를 씁니다.\n"
                "국토지리정보원 신청서의 '사용자 준수사항'에 동의합니까?\n\n"
                "동의해야 종합분석을 시작합니다.",
            )
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                self._set_status("국토지리정보원 사용자 준수사항에 동의해야 시작합니다.", "rgb(180, 110, 20)")
                return None
            agree.setChecked(True)
        return SOURCE_NGII

    def _go_to_ngii_login(self):
        dock = self.dock_widget
        tabs, page = getattr(dock, "tabWidget", None), getattr(dock, "tab_settings", None)
        if tabs is not None and page is not None:
            tabs.setCurrentWidget(page)
        field = getattr(dock, "input_ngii_id", None)
        if field is not None and field.text().strip() and hasattr(dock, "input_ngii_pw"):
            field = dock.input_ngii_pw
        if field is not None:
            parent = field.parentWidget()
            while parent is not None:
                if isinstance(parent, QtWidgets.QScrollArea):
                    parent.ensureWidgetVisible(field)
                    break
                parent = parent.parentWidget()
            field.setFocus()
        self._set_status("설정 탭에서 국토지리정보원 아이디·비밀번호를 넣고 [로그인]한 뒤 다시 [종합분석 시작]을 누르세요.",
                         "rgb(180, 110, 20)")

    def _vworld_credentials_ready(self):
        dock = self.dock_widget
        if getattr(dock, "vworld_context", None):
            return True
        user_id = dock.input_id.text().strip() if hasattr(dock, "input_id") else ""
        user_pw = dock.input_pw.text().strip() if hasattr(dock, "input_pw") else ""
        missing = [name for name, value in (("아이디", user_id), ("비밀번호", user_pw)) if not value]
        if missing:
            self._warn(f"종합분석은 브이월드 로그인이 필요합니다.\n설정 탭에 브이월드 {'·'.join(missing)}를 입력한 뒤 "
                       "다시 시도하세요.")
            return False
        return True

    def _ensure_vworld_login(self, then):
        dock = self.dock_widget
        if getattr(dock, "vworld_context", None):
            then()
            return
        if not self._vworld_credentials_ready():
            return
        from .utils import check_playwright_installed
        from .vworld_login import vworld_backend_login

        if not check_playwright_installed(self.iface):
            self._set_status("브이월드 로그인에 필요한 Playwright 를 설치한 뒤 다시 시도하세요.", "rgb(200, 60, 60)")
            return
        self.report_button.clearFocus()
        self.report_button.setEnabled(False)
        self._set_status("브이월드 로그인 중... (설정 탭 아이디·비밀번호)")

        def done(ok, reason):
            self.report_button.setEnabled(True)
            if ok:
                then()
            else:
                self._warn(f"브이월드 로그인에 실패했습니다({reason}).\n설정 탭의 아이디·비밀번호를 확인한 뒤 다시 시도하세요.")

        vworld_backend_login(dock, done, quiet=True)

    def _start(self, zone_layer, zone, zone_count, wanted, elevation_source):
        from .zone_auto_file import ZoneAutoPipeline

        zone_crs = zone_layer.crs()
        zone_title = zone_layer.name()
        made_at = datetime.datetime.now()
        folder = self._output_folder(zone_title, made_at)
        from .zone_auto_file import WORK_CRS, view_rect

        view_5186, _margin = view_rect(zone, zone_crs)
        view = transformed(QgsGeometry.fromRect(view_5186), WORK_CRS, zone_crs)
        self._context = {
            "view": view,
            "zone_layer": zone_layer, "zone": zone, "zone_count": zone_count, "zone_crs": zone_crs,
            "zone_area": planar_area(zone, zone_crs, area_crs(zone_crs)), "zone_title": zone_title,
            "made_at": made_at, "folder": folder, "gpkg": os.path.join(folder, "종합분석.gpkg"),
            "wanted": set(wanted),
            "groups_before": {node.name() for node in QgsProject.instance().layerTreeRoot().findGroups(True)},
        }
        self.progress.setValue(0)
        self._set_running(True)
        self.pipeline = ZoneAutoPipeline(
            self.dock_widget, self.iface, zone, zone_crs, zone_title, folder, wanted,
            self._report, self._on_sources,
        )
        self.pipeline.elevation_source = elevation_source
        price_breaks, price_classes = self.landprice_setting()
        age_limits, floor_limits = self.building_limits()
        if price_breaks is not None or price_classes:
            self.pipeline.landprice_breaks, self.pipeline.landprice_classes = price_breaks, price_classes
        self.pipeline.building_age_limits, self.pipeline.building_floor_limits = age_limits, floor_limits
        intervals = self.intervals()
        if intervals is not None and "elevation" in wanted:
            elevation, slope = intervals
            if slope == AUTO_WORD:
                self.pipeline.slope_auto = True
                slope_text = "자동"
            else:
                self.pipeline.slope_interval = slope
                slope_text = ", ".join(f"{v:g}" for v in slope) + "°"
            self.pipeline.elevation_auto = (self._context["zone"], self._context["zone_crs"])
            if elevation == AUTO_WORD:
                self.pipeline.elevation_auto_breaks = True
                elevation_text = "자동(대상지 표고 분포)"
            else:
                self.pipeline.elevation_interval = elevation
                elevation_text = ", ".join(f"{v:g}" for v in elevation) + " m"
            print(f"[종합분석] 표고 경계 {elevation_text} · 경사 경계 {slope_text}")
        self.pipeline.start()

    def _on_sources(self, sources, notes, cancelled):
        self.pipeline = None
        try:
            if cancelled:
                self.progress.setValue(0)
                self._set_status("중지했습니다. 받은 자료는 각 탭 폴더에 남아 있어 다음에 다시 쓰입니다.",
                                 "rgb(180, 110, 20)")
                return
            try:
                self._make_report(sources, notes)
            except Exception as error:
                import traceback

                detail = traceback.format_exc()
                print(f"[종합분석] 조판 실패:\n{detail}")
                QgsMessageLog.logMessage(detail, "종합분석", Qgis.MessageLevel.Critical)
                self.progress.setValue(0)
                self._warn(f"조판을 만들다 오류가 났습니다: {short_error(error)}\n"
                           "(자세한 내용: 보기 → 패널 → 로그 메시지 → '종합분석' 탭)")
        finally:
            self._set_running(False)

    def _make_report(self, sources, notes):
        context = self._context
        self._report_sources = sources
        self._building_classes = sources.get("building_classes")
        zone, zone_crs, zone_area = context["zone"], context["zone_crs"], context["zone_area"]
        zone_title, made_at, folder, gpkg = (
            context["zone_title"], context["made_at"], context["folder"], context["gpkg"])
        results = []
        skipped = [f"{title}({short_error(reason)})" for title, reason in notes]
        plan_sources = {key: sources[key] for key, _title in PLAN_PARTS if sources.get(key)}
        if plan_sources:
            sources = dict(sources, plan=dict(plan_sources, _map=sources.get("plan_map") or {}))
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            outline = zone_outline_layer(zone, zone_crs, gpkg, "구역계 외곽선")
            wanted = context.get("wanted")
            themes = [theme for theme in THEMES
                      if (sources.get(theme[2]) or (theme[3] == "count" and sources.get(f"{theme[2]}_counts") is not None))
                      and (wanted is None or theme[0] not in THEME_CHECKBOX or THEME_CHECKBOX[theme[0]] in wanted)]
            for number, (key, title, source_key, kind) in enumerate(themes):
                layers = sources.get(source_key) or []
                if kind == "count":
                    layers = (layers, sources.get(f"{source_key}_counts"))
                if key == "owner" and layers[0].customProperty("k_auto/zone_no_owner"):
                    continue
                self.progress.setValue(85 + int(number / len(themes) * 10))
                self._set_status(f"{title}: 구역계 안으로 자르는 중...")
                try:
                    result = self._analyze(key, title, kind, layers, zone, zone_crs, zone_area, folder, gpkg)
                except Exception as error:
                    print(f"[종합분석] {title} 분석 실패: {error}")
                    skipped.append(f"{title}({short_error(error)})")
                    continue
                if isinstance(result, str):
                    skipped.append(f"{title}({result})")
                    continue
                results.append(result)

            if not results:
                self._warn("만들 수 있는 주제가 없습니다. " + " / ".join(skipped))
                return

            self.progress.setValue(96)
            self._set_status("조판 만드는 중...")
            project = QgsProject.instance()
            group_name, theme_prefix = result_names(zone_title)
            group = self._result_group(project, group_name)
            project.addMapLayer(outline, False)
            group.addLayer(outline)
            base_group = group.addGroup("백판")
            base = None
            for base in sources.get("base", [])[:1]:
                style_base_layer(base)
                base.setName("지적 백판")
                project.addMapLayer(base, False)
                base_group.addLayer(base)
            topo = list(sources.get("topo_base") or [])
            if topo:
                topo_group = base_group.addGroup("수치지형도")
                for layer in topo:
                    project.addMapLayer(layer, False)
                    topo_group.addLayer(layer)
            used_tab_ids = list(sources.get("tab_layer_ids") or [])
            for result in results:
                if topo and result["key"] in TOPO_BASE_KEYS:
                    result["base_layers"] = topo
                sub = group.addGroup(result["title"])
                inside = result.get("inside_layers") or []
                drawn = []
                for layer in result.get("map_layers") or []:
                    if sip.isdeleted(layer):
                        continue
                    if project.mapLayer(layer.id()) is not None:
                        used_tab_ids.append(layer.id())
                        layer = layer.clone()
                    drawn.append(layer)
                for layer in drawn:
                    thin_layer_outlines(layer)
                    layer.setName(result.get("names", {}).get(layer.name(), result["title"]))
                result["map_layers"] = drawn or inside
                result["legend_layers"] = drawn or inside
                if result.get("empty"):
                    result["legend_layers"] = [outline] + (
                        [] if result.get("base_layers") else ([base] if base is not None else []))
                part_of = result.get("part_of") or {}
                part_groups = {}
                for layer in inside + [layer for layer in drawn if layer not in inside]:
                    project.addMapLayer(layer, False)
                    part = part_of.get(layer.name()) if layer not in inside else None
                    if part:
                        if part not in part_groups:
                            part_groups[part] = sub.addGroup(part)
                        part_groups[part].addLayer(layer)
                    else:
                        sub.addLayer(layer)
                if topo and result["key"] == TOPO_PLAN_KEY:
                    copies = [layer.clone() for layer in topo]
                    for copy in copies:
                        copy.setName(f"{copy.name()}(관리계획 백판)")
                        project.addMapLayer(copy, False)
                    children = sub.children()
                    facility = next((index for index, node in enumerate(children)
                                     if getattr(node, "name", lambda: "")() == "도시계획시설"), None)
                    topo_sub = sub.insertGroup(0 if facility is None else facility + 1, TOPO_PLAN_GROUP)
                    for copy in copies:
                        topo_sub.addLayer(copy)
                    result["base_layers"] = copies
            data_group = group.addGroup("자료")
            for cadastral in sources.get("cadastral", []):
                cadastral.setName("연속지적도(소유자 조회)")
                project.addMapLayer(cadastral, False)
                data_group.addLayer(cadastral)
            self._drop_tab_groups(project, used_tab_ids, context.get("groups_before", set()))
            theme_names = add_map_themes(project, theme_prefix, results, outline, base, group_name=group_name)

            layout_name = f"종합분석 - {zone_title} ({made_at:%y%m%d})"
            layout, cover = build_atlas_layout(
                project, layout_name, zone_title, results, context["view"], zone_crs, made_at, gpkg, theme_names)
            project.addMapLayer(cover, False)
            data_group.addLayer(cover)
            inside_ids = {layer.id() for result in results for layer in result.get("inside_layers") or []}
            for node in group.findLayers():
                node.setItemVisibilityChecked(False)
                node.setExpanded(node.layerId() in inside_ids)
            for node in group.findGroups(True):
                node.setItemVisibilityChecked(True)
                node.setExpanded(False)
            group.setItemVisibilityChecked(True)
            group.setExpanded(True)
            self.progress.setValue(100)
            message = (
                f"조판 '{layout_name}' 완료: {len(results)}개 주제, 구역계 {zone_area:,.0f}㎡"
                + (f"(선택 도형 {context['zone_count']}개)" if context["zone_layer"].selectedFeatureCount() else "")
                + f". 결과 폴더: {folder}"
            )
            if skipped:
                message += " · 건너뜀: " + ", ".join(skipped)
            self._set_status(message, "rgb(180, 110, 20)" if skipped else "rgb(22, 125, 72)")
            designer = None
            if self.iface is not None:
                designer = self.iface.openLayoutDesigner(layout)
                if designer is not None:
                    designer.setAtlasPreviewEnabled(True)
            owner = designer.window() if designer is not None and hasattr(designer, "window") else None
            main_window = self.iface.mainWindow() if self.iface is not None else None
            other = self._other_screen(main_window)
            if owner is not None and other is not None:
                self._move_to_screen(owner, other)
                self._show_summary(zone_title, zone_area, results, notes, folder, main_window, main_window)
            else:
                self._show_summary(zone_title, zone_area, results, notes, folder, owner, owner)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

    @staticmethod
    def _window_screen(window):
        screen = None
        if window is not None:
            screen = QtWidgets.QApplication.screenAt(window.frameGeometry().center())
        return screen or QtWidgets.QApplication.primaryScreen()

    def _other_screen(self, main_window):
        screens = QtWidgets.QApplication.screens()
        if len(screens) < 2 or main_window is None:
            return None
        here = self._window_screen(main_window)
        primary = QtWidgets.QApplication.primaryScreen()
        for screen in sorted(screens, key=lambda item: item is not primary):
            if screen is not here:
                return screen
        return None

    @staticmethod
    def _move_to_screen(window, screen):
        try:
            if window.isMaximized() or window.isFullScreen():
                window.showNormal()
            area = screen.availableGeometry()
            window.move(area.topLeft())
            window.resize(min(window.width(), area.width()), min(window.height(), area.height()))
            window.showMaximized()
            window.raise_()
        except Exception as error:
            print(f"[종합분석] 조판 창 옮기기 실패: {error}")

    def _show_summary(self, zone_title, zone_area, results, notes, folder, owner=None, center_on=None):
        import html

        done = [result["title"] + (" (자료 없음 — 빈 쪽)" if result.get("empty") else "") for result in results]
        skipped = {}
        for title, reason in notes:
            skipped.setdefault(title, []).append(short_error(reason))
        parts = [f"<b>{html.escape(zone_title)}</b> · 구역계 {zone_area:,.0f}㎡<br>"]
        parts.append(f"<p style='margin:6px 0 2px 0;'><b style='color:#167d48;'>만든 주제 {len(done)}개</b></p>")
        parts.append("<br>".join(f"&nbsp;✓ {html.escape(name)}" for name in done) or "&nbsp;없음")
        if skipped:
            parts.append(f"<p style='margin:8px 0 2px 0;'><b style='color:#b46e14;'>건너뜀·일부만 {len(skipped)}개</b></p>")
            parts.append("<br>".join(
                f"&nbsp;• <b>{html.escape(title)}</b>: {html.escape(' / '.join(dict.fromkeys(reasons)))}"
                for title, reasons in skipped.items()))
        parts.append(f"<p style='margin:8px 0 0 0; color:#555d6d;'>결과 폴더: {html.escape(folder)}</p>")
        box = QtWidgets.QMessageBox(owner or self.dock_widget)
        box.setWindowTitle("구역계 종합분석 결과")
        box.setIcon(QtWidgets.QMessageBox.Icon.Warning if skipped else QtWidgets.QMessageBox.Icon.Information)
        box.setTextFormat(QtCore.Qt.TextFormat.RichText)
        box.setText("".join(parts))
        box.setWindowModality(QtCore.Qt.WindowModality.NonModal)
        box.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        self._summary_box = box
        box.show()
        box.adjustSize()
        anchor = center_on if center_on is not None and center_on.isVisible() else None
        screen = self._window_screen(anchor) if anchor is not None else (
            QtWidgets.QApplication.screenAt(QtGui.QCursor.pos()) or QtWidgets.QApplication.primaryScreen())
        area = screen.availableGeometry()
        if anchor is not None and len(QtWidgets.QApplication.screens()) < 2:
            inside = anchor.frameGeometry().intersected(area)
            if not inside.isEmpty():
                area = inside
        frame = box.frameGeometry()
        frame.moveCenter(area.center())
        box.move(frame.topLeft())
        box.raise_()
        box.activateWindow()

    @staticmethod
    def _drop_tab_groups(project, layer_ids, groups_before):
        root = project.layerTreeRoot()
        for layer_id in layer_ids:
            node = root.findLayer(layer_id)
            if node is None:
                continue
            while node.parent() is not None and node.parent() is not root:
                node = node.parent()
            if node.parent() is not root or not hasattr(node, "addGroup") or node.name() in groups_before:
                continue
            for tree_layer in node.findLayers():
                project.removeMapLayer(tree_layer.layerId())
            root.removeChildNode(node)

    def _analyze(self, key, title, kind, sources, zone, zone_crs, zone_area, folder, gpkg):
        if kind == "section":
            return self._analyze_section(title, sources, zone, zone_crs, zone_area, folder, gpkg)
        if kind == "count":
            from .zone_auto_file import BUILDING_AGE_CLASSES, BUILDING_FLOOR_CLASSES, building_use_color

            layers, counts = sources
            if counts is None:
                return "건축물대장 조회 결과 없음"
            fixed = (self.__dict__.get("_building_classes") or {}).get(key) or {
                "building_age": BUILDING_AGE_CLASSES, "building_floor": BUILDING_FLOOR_CLASSES}.get(key)
            if fixed:
                from .zone_auto_file import UNKNOWN_CLASS

                classes = [(name, float(counts.get(name, 0)), color) for name, color in fixed
                           if name != UNKNOWN_CLASS or counts.get(name)]
                basis = "사용승인일부터 지난 햇수" if key == "building_age" else "지상층수"
            else:
                from .zone_auto_file import building_use_rank

                classes = sorted(((use, float(number), building_use_color(use)) for use, number in counts.items()),
                                 key=lambda item: (building_use_rank(item[0]), -item[1], item[0]))
                basis = "주용도"
            return {
                "key": key, "title": title, "kind": kind, "unit": "count", "inside_layers": [],
                "map_layers": list(layers[:1]), "use_base": True, "classes": classes, "zone_area": zone_area,
                "note": f"건축물대장(공공데이터포털) {basis} · 구역계에 걸친 필지 · 그림: VWorld 건축물정보",
            }
        if kind == "plan":
            map_parts = sources.get("_map") or {}
            sections, inside, names, part_of = [], [], {}, {}
            for part_key, part_title in PLAN_PARTS:
                part_sources = sources.get(part_key) or []
                if not part_sources:
                    sections.append((part_title, []))
                    continue
                part = self._analyze(part_key, part_title, "categorized", part_sources, zone, zone_crs, zone_area,
                                     folder, gpkg)
                if isinstance(part, str):
                    sections.append((part_title, []))
                    continue
                sections.append((part_title, [item for item in part["classes"] if item[0] != REMAINDER_LABEL]))
                for layer in part["inside_layers"]:
                    layer.setName(f"{part_title}{PLAN_INSIDE_WORD}")
                inside += part["inside_layers"]
            drawn = []
            titles = dict(PLAN_PARTS)
            for part_key in PLAN_DRAW_ORDER:
                for layer in map_parts.get(part_key) or sources.get(part_key) or []:
                    drawn.append(layer)
                    names[layer.name()] = layer.name()
                    part_of[layer.name()] = titles[part_key]
            return {
                "key": key, "title": title, "kind": kind, "unit": "area", "inside_layers": inside,
                "map_layers": drawn, "names": names, "part_of": part_of, "use_base": True, "sections": sections,
                "classes": [], "zone_area": zone_area,
                "note": "그림: VWorld API · 면적: VWorld 연속주제도 파일 · 분류: 6자리 코드 한글명(API 탭 색표)"
                        " · 그림 위부터 구역·지구·시설·용도지역",
            }
        names = " + ".join(source.name() for source in sources)
        stats = None
        empty = False
        if kind == "raster":
            source = sources[0]
            tif = os.path.join(folder, f"{key}.tif")
            classes = analyze_raster(source, zone, zone_crs, tif, keep_zero=key == "ecvam")
            layer = QgsRasterLayer(tif, f"{title}{INSIDE_WORD}")
            if not layer.isValid():
                return "잘린 래스터를 열지 못함"
            layer.setRenderer(source.renderer().clone())
            layer.setCustomProperty(RESULT_PROPERTY, key)
            note = RASTER_NOTES.get(key, "표고경사 탭 색 구간")
            stats = raster_stats(tif, zone, zone_crs, source.crs()) if key in ("elevation", "slope") else None
            map_layers = [source]
        else:
            maker = {"jimok": jimok_classifier, "owner": owner_classifier, "agri": agri_classifier,
                     "imya": imya_classifier}.get(kind, categorized_classifier)
            out_crs = sources[0].crs()
            areas, colors, order, pieces, note = {}, {}, [], [], ""
            for source in sources:
                classifier, note = maker(source)
                if classifier is None:
                    return note
                order += [label for label in classifier[1] if label not in order]
                palette = classifier[2]
                classes, layer_pieces = analyze_vector(
                    source, classifier, zone, zone_crs,
                    feedback=lambda ratio: QtWidgets.QApplication.processEvents(),
                )
                for label, area, color in classes:
                    areas[label] = areas.get(label, 0.0) + area
                    colors.setdefault(label, color)
                pieces += [(transformed(geometry, source.crs(), out_crs), label, area)
                           for geometry, label, area in layer_pieces]
            if not pieces and kind in ("jimok", "owner"):
                return "구역계 안에 자료 없음"
            if key == "owner":
                for label in OWNER_ALWAYS:
                    areas.setdefault(label, 0.0)
                    colors.setdefault(label, palette.get(label, "#888888"))
            if key in ("agri", "imya"):
                for label, color in (AGRI_ROWS if key == "agri" else IMYA_ROWS):
                    areas.setdefault(label, 0.0)
                    colors.setdefault(label, color)
            if key in ("farmland", "forest", "road", "river"):
                from .farm_forest_file import FARMLAND_LEGEND, FOREST_LEGEND
                from .river_road_file import RIVER_LEGEND, ROAD_LEGEND

                legend = {"farmland": FARMLAND_LEGEND[:2], "forest": FOREST_LEGEND[:3], "road": ROAD_LEGEND[:2],
                          "river": RIVER_LEGEND[:1]}[key]
                for code, name, rgb in legend:
                    areas.setdefault(f"{code} {name}", 0.0)
                    colors.setdefault(f"{code} {name}", "#{:02x}{:02x}{:02x}".format(*rgb))
                    if f"{code} {name}" not in order:
                        order.append(f"{code} {name}")
            if key == "landprice":
                from .zone_auto_file import LANDPRICE_UNKNOWN

                for label in order:
                    if label != LANDPRICE_UNKNOWN:
                        areas.setdefault(label, 0.0)
                        colors.setdefault(label, palette.get(label, "#888888"))
            rank = {name: index for index, name in enumerate(order)}
            classes = sorted(((label, area, colors[label]) for label, area in areas.items()),
                             key=lambda item: (rank.get(item[0], len(rank)), item[0]))
            layer = save_vector_result(pieces, colors, out_crs, gpkg, key, f"{title}{INSIDE_WORD}")
            map_layers = [] if kind in ("jimok", "owner", "agri", "imya") or key == "landprice" else list(sources)
            empty = all(source.customProperty("k_auto/zone_empty") for source in sources)
            if empty:
                map_layers = []
                note = "범위 안에 자료 없음"
        return {
            "key": key,
            "title": title,
            "kind": kind,
            "unit": "area",
            "stats": stats,
            "inside_layers": [layer],
            "map_layers": map_layers,
            "use_base": kind != "raster",
            "empty": empty,
            "price_stats": json.loads(sources[0].customProperty("k_auto/landprice_stats") or "null")
            if key == "landprice" else None,
            "classes": ecology_fixed_classes(classes, zone_area) if key == "ecology"
            else with_remainder(classes, zone_area, None if kind == "raster" else 1.0),
            "zone_area": zone_area,
            "note": f"{names} · {note}",
        }

    def _analyze_section(self, title, sources, zone, zone_crs, zone_area, folder, gpkg):
        from qgis.core import (QgsLineSymbol, QgsPalLayerSettings, QgsRuleBasedRenderer,
                               QgsVectorLayerSimpleLabeling)

        raster = sources[0]
        zone_local = flat_geometry(transformed(zone, zone_crs, raster.crs()))
        profiles = []
        line_layer = QgsVectorLayer(f"LineString?crs={raster.crs().authid()}&field=name:string", "단면선", "memory")
        features = []
        for (name, line, bearing), color in zip(section_lines(zone_local), SECTION_COLORS):
            distances, values, inside = sample_profile(raster, line, zone_local)
            profiles.append({"name": name, "bearing": bearing, "distances": distances, "values": values,
                             "inside": inside, "color": color, "stats": profile_stats(distances, values, inside)})
            feature = QgsFeature(line_layer.fields())
            feature.setGeometry(line)
            feature.setAttributes([name])
            features.append(feature)
        line_layer.dataProvider().addFeatures(features)
        if not any(profile["stats"] for profile in profiles):
            return "구역계 안 표고 자료가 없어 단면을 만들 수 없음"
        chart = draw_section_chart(profiles, os.path.join(folder, "표고단면.png"), LEFT_W, TABLE_BOTTOM - TABLE_Y)
        from .zone_auto_file import save_layer

        saved = save_layer(line_layer, gpkg, "section_lines", "단면선")
        root = QgsRuleBasedRenderer.Rule(None)
        for name, color in zip(("A", "B"), SECTION_COLORS):
            symbol = QgsLineSymbol.createSimple({"line_color": color, "line_width": "0.6", "line_width_unit": "MM"})
            rule = QgsRuleBasedRenderer.Rule(symbol, filterExp=f"\"name\" = '{name}'", label=f"{name}–{name}′ 단면선")
            root.appendChild(rule)
        saved.setRenderer(QgsRuleBasedRenderer(root))
        settings = QgsPalLayerSettings()
        settings.isExpression = True
        settings.fieldName = "\"name\""
        settings.placement = Qgis.LabelPlacement.Line
        settings.setFormat(text_format(9, bold=True))
        saved.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        saved.setLabelsEnabled(True)
        raster_copy = raster
        return {
            "key": "section", "title": title, "kind": "section", "unit": "area", "inside_layers": [],
            "map_layers": [saved, raster_copy], "names": {saved.name(): "단면선", raster.name(): "표고"},
            "use_base": False, "classes": [], "zone_area": zone_area, "chart": chart, "profiles": profiles,
            "note": "표고(TIN) 래스터를 단면선을 따라 읽음 · 단면선 = 구역계를 감싸는 최소 사각형의 긴·짧은 방향",
        }

    @staticmethod
    def _result_group(project, name):
        root = project.layerTreeRoot()
        old = root.findGroup(name)
        if old is not None:
            for tree_layer in old.findLayers():
                project.removeMapLayer(tree_layer.layerId())
            root.removeChildNode(old)
        return root.insertGroup(0, name)


def setup_zone_report(iface, dock_widget):
    return ZoneReportController(iface, dock_widget)
