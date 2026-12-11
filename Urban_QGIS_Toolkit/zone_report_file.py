
import datetime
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
    ("jimok", "지목", "cadastral", "jimok"),
    ("owner", "소유자", "cadastral", "owner"),
    ("plan", "도시관리계획", "plan", "plan"),
    ("building", "건축물 용도", "building", "count"),
    ("elevation", "표고", "elevation", "raster"),
    ("slope", "경사", "slope", "raster"),
    ("farmland", "농지", "farmland", "categorized"),
    ("forest", "산지", "forest", "categorized"),
    ("ecology", "생태자연도", "ecology", "categorized"),
)
CHECKBOXES = (
    ("cb_zone_cadastral", "cadastral"),
    ("cb_zone_elevation", "elevation"),
    ("cb_zone_farm", "farm"),
    ("cb_zone_ecology", "ecology"),
    ("cb_zone_plan", "plan"),
    ("cb_zone_building", "building"),
)
FIGURE_TITLES = {"elevation": "표고분석도", "slope": "경사분석도", "ecology": "생태자연도", "plan": "도시관리계획 총괄도"}

RESULT_FOLDER = "●종합분석"
RESULT_GROUP = "●종합분석"
THEME_PREFIX = "종합분석"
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

OWNER_ORDER = ("사유지", "국유지", "공유지", "미분류", "조회없음")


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
    text = " ".join(str(error).split())
    return text if len(text) <= limit else text[:limit] + "…"


def distance_area(crs):
    measure = QgsDistanceArea()
    measure.setSourceCrs(crs, QgsProject.instance().transformContext())
    measure.setEllipsoid(crs.ellipsoidAcronym() or "EPSG:7019")
    return measure


def area_crs(crs):
    return crs if crs.isValid() and not crs.isGeographic() else QgsCoordinateReferenceSystem("EPSG:5186")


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
    order = list(jibun.JIMOK_FULL_NAMES) + ["미분류"]
    return (classify, order, colors), f"'{jimok_field or jibun_field}' 필드 기준"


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
        colors[label] = category.symbol().color().name() if category.symbol() else "#888888"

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


def analyze_raster(layer, zone, zone_crs, output_tif):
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
        if count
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
        "outline_color": "150,150,150,255",
        "outline_width": "0.08",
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


def summary_text(title, classes, zone_area):
    real = [item for item in classes if item[0] != REMAINDER_LABEL]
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
    last = word[-1:] if word else ""
    if not ("가" <= last <= "힣"):
        return f"{word}이(가)"
    return f"{word}{'이' if (ord(last) - 0xAC00) % 28 else '가'}"


def summary_bullets(result):
    title, classes = result["title"], result["classes"]
    count = result.get("unit") == "count"
    total = sum(value for _label, value, _color in classes) if count else result["zone_area"]
    real = [item for item in classes if item[0] != REMAINDER_LABEL]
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
        noun = "경사도" if result["key"] == "slope" else "표고"
        lines.append(f"사업대상지는 {noun} {_subject(top[0])} 전체의 {share(top)}로 가장 넓게 분포함")
    else:
        lines.append(f"사업대상지는 {_subject(top[0])} 전체의 {share(top)}({top[1]:,.0f}{unit})로 가장 넓게 분포함")
    if len(ranked) > 1:
        rest = ", ".join(f"{label} {value / total * 100:.1f}%" for label, value, _c in ranked[1:4])
        lines.append(f"그 밖에 {rest} 순임")
    stats = result.get("stats")
    if stats and result["key"] == "slope":
        lines.append(f"최고경사는 {stats['max']:.1f}도로 대상지 {stats['max_side']}에 위치하며, "
                     f"평균경사는 {stats['mean']:.1f}도임")
    elif stats and result["key"] == "elevation":
        lines.append(f"최고 표고는 EL.{stats['max']:.1f}m로 대상지 {stats['max_side']}에 위치하며, "
                     f"최저 EL.{stats['min']:.1f}m · 평균 EL.{stats['mean']:.1f}m임")
    remainder = [item for item in classes if item[0] == REMAINDER_LABEL]
    if remainder and not count and result.get("kind") != "raster":
        lines.append(f"나머지 {remainder[0][1] / total * 100:.1f}%는 {title} 지정이 없는 곳임")
    return lines


def add_report_table(layout, page, y, classes, total, unit_header, x0=0.0):
    table = QgsLayoutItemManualTable.create(layout)
    layout.addMultiFrame(table)
    rows = [[QgsTableCell("계"), QgsTableCell(f"{total:,.0f}"), QgsTableCell("100.0" if total else "-"),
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
        {"color": "255,255,255,255", "outline_color": "120,120,120,255", "outline_width": "0.3"}))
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
    item.setFrameStrokeWidth(QgsLayoutMeasurement(0.2, Qgis.LayoutUnit.Millimeters))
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


def add_map_themes(project, prefix, results, outline_layer, base_layer=None):
    from qgis.core import QgsMapThemeCollection

    themes = project.mapThemeCollection()
    for name in list(themes.mapThemes()):
        if name.startswith(prefix + " · "):
            themes.removeMapTheme(name)
    made = []
    for result in results:
        layers = [outline_layer] + list(result.get("map_layers") or [])
        if base_layer is not None and result.get("use_base", True):
            layers.append(base_layer)
        record = QgsMapThemeCollection.MapThemeRecord()
        record.setLayerRecords([QgsMapThemeCollection.MapThemeLayerRecord(layer) for layer in layers])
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
LINE_W = 0.26
LAYER_LINE_W = 0.15
INSIDE_WORD = "(사업대상지 내)"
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


def report_rows(result):
    count = result.get("unit") == "count"
    if result.get("kind") == "plan":
        total = result["zone_area"]
        rows = [("계(사업대상지)", f"{total:,.0f}", "100.0", "total")]
        for title, classes in result["sections"]:
            part = sum(value for _l, value, _c in classes)
            rows.append((title, f"{part:,.0f}" if part else "-",
                         f"{part / total * 100:.1f}" if total and part else "-", "section"))
            if not classes:
                rows.append(("지정 없음", "-", "-", "item"))
            for label, value, _color in classes:
                rows.append((label, f"{value:,.0f}", f"{value / total * 100:.1f}" if total else "-", "item"))
        return rows
    total = sum(value for _l, value, _c in result["classes"]) if count else result["zone_area"]
    rows = [("계", f"{total:,.0f}" if total else "-", "100.0" if total else "-", "total")]
    for label, value, _color in result["classes"]:
        rows.append((label, f"{value:,.0f}" if value else "-",
                     f"{value / total * 100:.1f}" if total and value else "-", "item"))
    return rows


def _only_on_page(item, number):
    from qgis.core import QgsLayoutObject, QgsProperty

    props = item.dataDefinedProperties()
    props.setProperty(QgsLayoutObject.DataDefinedProperty.Opacity,
                      QgsProperty.fromExpression(f"if(@atlas_featurenumber = {number}, 100, 0)"))
    props.setProperty(QgsLayoutObject.DataDefinedProperty.ExcludeFromExports,
                      QgsProperty.fromExpression(f"@atlas_featurenumber <> {number}"))
    item.setDataDefinedProperties(props)
    item.refreshDataDefinedProperty(QgsLayoutObject.DataDefinedProperty.AllProperties)


def add_page_table(layout, result, number):
    count = result.get("unit") == "count"
    table = QgsLayoutItemManualTable.create(layout)
    layout.addMultiFrame(table)
    report = report_rows(result)
    height = TABLE_BOTTOM - TABLE_Y
    rows = len(report)
    spare = height - HEADER_ROW_H - rows * 2 * CELL_MARGIN - (rows + 2) * LINE_W - 0.05
    row_height = max(2.0, spare / max(rows, 1))
    font_size = max(7.0, min(TEXT_PT, row_height / PT_HEIGHT_MM))
    cells = [[QgsTableCell(name) for name in ("구    분", "동수(동)" if count else "면적(㎡)", "구성비(%)")]]
    for cell in cells[0]:
        cell.setHorizontalAlignment(QtCore.Qt.AlignmentFlag.AlignHCenter)
        cell.setVerticalAlignment(QtCore.Qt.AlignmentFlag.AlignVCenter)
        cell.setTextFormat(text_format(font_size, bold=True))
        cell.setBackgroundColor(QtGui.QColor("#e6e6e6"))
    for label, value, share, kind in report:
        row = [QgsTableCell(label), QgsTableCell(value), QgsTableCell(share)]
        for cell, align in zip(row, (QtCore.Qt.AlignmentFlag.AlignHCenter, QtCore.Qt.AlignmentFlag.AlignRight,
                                     QtCore.Qt.AlignmentFlag.AlignRight)):
            cell.setHorizontalAlignment(align)
            cell.setVerticalAlignment(QtCore.Qt.AlignmentFlag.AlignVCenter)
            cell.setTextFormat(text_format(font_size, bold=kind != "item"))
            if kind == "section":
                cell.setBackgroundColor(QtGui.QColor("#f2f2f2"))
        cells.append(row)
    table.setTableContents(cells)
    table.setIncludeTableHeader(False)
    widths = (50, 38, 28)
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
    frame.attemptResize(QgsLayoutSize(sum(widths) + 4 * LINE_W, height, Qgis.LayoutUnit.Millimeters))
    table.addFrame(frame)
    _only_on_page(frame, number)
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
        bar.setBackgroundEnabled(True)
        bar.setBackgroundColor(QtGui.QColor(255, 255, 255))
        bar.setBoxContentSpace(1.2)
        bar.update()
        bar.setReferencePoint(QgsLayoutItem.ReferencePoint.LowerRight)
        bar.attemptMove(QgsLayoutPoint(MAP_X + MAP_W - 2, MAP_Y + MAP_H - 2, Qgis.LayoutUnit.Millimeters))
    except Exception as error:
        print(f"[종합분석] 축척 막대 실패: {error}")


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
        bullets = plan_bullets(result) if result.get("kind") == "plan" else summary_bullets(result)
        feature = QgsFeature(cover.fields())
        feature.setGeometry(QgsGeometry(view))
        feature.setAttributes([number, theme_names[number - 1], title,
                               FIGURE_TITLES.get(result["key"], f"{title} 현황도"),
                               "\n".join(f"• {line}" for line in bullets), result.get("note") or ""])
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

    for number, result in enumerate(results, start=1):
        add_page_table(layout, result, number)
        legend_layers = result.get("legend_layers") or []
        if legend_layers and result.get("kind") != "plan":
            try:
                add_page_legend(layout, map_item, legend_layers, number, show_names=False)
            except Exception as error:
                print(f"[종합분석] 범례 실패({result['title']}): {error}")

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
        self.report_button = dock.btn_zone_report
        self.progress = dock.progress_zone_report
        self.status = dock.label_zone_status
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

    def _set_running(self, running):
        for widget in (self.zone_combo, *self.checkboxes.values()):
            if running and widget.hasFocus():
                widget.clearFocus()
        self.report_button.setText("중지" if running else self.start_text)
        self.report_button.setEnabled(True)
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
            "groups_before": {node.name() for node in QgsProject.instance().layerTreeRoot().findGroups(True)},
        }
        self.progress.setValue(0)
        self._set_running(True)
        self.pipeline = ZoneAutoPipeline(
            self.dock_widget, self.iface, zone, zone_crs, zone_title, folder, wanted,
            self._report, self._on_sources,
        )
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
        zone, zone_crs, zone_area = context["zone"], context["zone_crs"], context["zone_area"]
        zone_title, made_at, folder, gpkg = (
            context["zone_title"], context["made_at"], context["folder"], context["gpkg"])
        results = []
        skipped = [f"{title}({short_error(reason)})" for title, reason in notes]
        plan_sources = {key: sources[key] for key, _title in PLAN_PARTS if sources.get(key)}
        if plan_sources:
            sources = dict(sources, plan=plan_sources)
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            outline = zone_outline_layer(zone, zone_crs, gpkg, "구역계 외곽선")
            themes = [theme for theme in THEMES
                      if sources.get(theme[2]) or (theme[3] == "count" and sources.get("building_counts") is not None)]
            for number, (key, title, source_key, kind) in enumerate(themes):
                layers = sources.get(source_key) or []
                if kind == "count":
                    layers = (layers, sources.get("building_counts"))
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
            group = self._result_group(project, RESULT_GROUP)
            project.addMapLayer(outline, False)
            group.addLayer(outline)
            base_group = group.addGroup("백판")
            base = None
            for base in sources.get("base", [])[:1]:
                style_base_layer(base)
                base.setName("지적 백판")
                project.addMapLayer(base, False)
                base_group.addLayer(base)
            used_tab_ids = list(sources.get("tab_layer_ids") or [])
            for result in results:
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
                    result["legend_layers"] = [outline] + ([base] if base is not None else [])
                for layer in inside + [layer for layer in drawn if layer not in inside]:
                    project.addMapLayer(layer, False)
                    sub.addLayer(layer)
            data_group = group.addGroup("자료")
            for cadastral in sources.get("cadastral", []):
                cadastral.setName("연속지적도(소유자 조회)")
                project.addMapLayer(cadastral, False)
                data_group.addLayer(cadastral)
            self._drop_tab_groups(project, used_tab_ids, context.get("groups_before", set()))
            theme_names = add_map_themes(project, THEME_PREFIX, results, outline, base)

            layout_name = f"종합분석 - {zone_title} ({made_at:%y%m%d})"
            layout, cover = build_atlas_layout(
                project, layout_name, zone_title, results, context["view"], zone_crs, made_at, gpkg, theme_names)
            project.addMapLayer(cover, False)
            data_group.addLayer(cover)
            for node in group.findLayers():
                node.setItemVisibilityChecked(False)
            for node in group.findGroups(True):
                node.setItemVisibilityChecked(True)
                node.setExpanded(False)
            group.setItemVisibilityChecked(True)
            self.progress.setValue(100)
            message = (
                f"조판 '{layout_name}' 완료: {len(results)}개 주제, 구역계 {zone_area:,.0f}㎡"
                + (f"(선택 도형 {context['zone_count']}개)" if context["zone_layer"].selectedFeatureCount() else "")
                + f". 결과 폴더: {folder}"
            )
            if skipped:
                message += " · 건너뜀: " + ", ".join(skipped)
            self._set_status(message, "rgb(180, 110, 20)" if skipped else "rgb(22, 125, 72)")
            if self.iface is not None:
                designer = self.iface.openLayoutDesigner(layout)
                if designer is not None:
                    designer.setAtlasPreviewEnabled(True)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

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
        if kind == "count":
            from .zone_auto_file import building_use_color

            layers, counts = sources
            if counts is None:
                return "건축물대장 조회 결과 없음"
            classes = sorted(((use, float(number), building_use_color(use)) for use, number in counts.items()),
                             key=lambda item: -item[1])
            return {
                "key": key, "title": title, "kind": kind, "unit": "count", "inside_layers": [],
                "map_layers": list(layers[:1]), "use_base": True, "classes": classes, "zone_area": zone_area,
                "note": "건축물대장(공공데이터포털) 주용도 · 구역계에 걸친 필지 · 그림: VWorld 건축물정보",
            }
        if kind == "plan":
            sections, inside, names = [], [], {}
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
                inside += part["inside_layers"]
                for layer in part_sources:
                    names[layer.name()] = part_title
            drawn = [layer for part_key in PLAN_DRAW_ORDER for layer in (sources.get(part_key) or [])]
            return {
                "key": key, "title": title, "kind": kind, "unit": "area", "inside_layers": inside,
                "map_layers": drawn, "names": names, "use_base": True, "sections": sections, "classes": [],
                "zone_area": zone_area,
                "note": "VWorld 관리계획(걸친 시군구 전체) · 심볼: 연속주제도 색표 · 그림 위부터 구역·지구·시설·용도지역",
            }
        names = " + ".join(source.name() for source in sources)
        stats = None
        empty = False
        if kind == "raster":
            source = sources[0]
            tif = os.path.join(folder, f"{key}.tif")
            classes = analyze_raster(source, zone, zone_crs, tif)
            layer = QgsRasterLayer(tif, f"{title}{INSIDE_WORD}")
            if not layer.isValid():
                return "잘린 래스터를 열지 못함"
            layer.setRenderer(source.renderer().clone())
            layer.setCustomProperty(RESULT_PROPERTY, key)
            note = "표고경사 탭 색 구간"
            stats = raster_stats(tif, zone, zone_crs, source.crs())
            map_layers = [source]
        else:
            maker = {"jimok": jimok_classifier, "owner": owner_classifier}.get(kind, categorized_classifier)
            out_crs = sources[0].crs()
            areas, colors, order, pieces, note = {}, {}, [], [], ""
            for source in sources:
                classifier, note = maker(source)
                if classifier is None:
                    return note
                order += [label for label in classifier[1] if label not in order]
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
            rank = {name: index for index, name in enumerate(order)}
            classes = sorted(((label, area, colors[label]) for label, area in areas.items()),
                             key=lambda item: (rank.get(item[0], len(rank)), item[0]))
            layer = save_vector_result(pieces, colors, out_crs, gpkg, key, f"{title}{INSIDE_WORD}")
            map_layers = [] if kind in ("jimok", "owner") else list(sources)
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
            "classes": with_remainder(classes, zone_area, None if kind == "raster" else 1.0),
            "zone_area": zone_area,
            "note": f"{names} · {note}",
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
