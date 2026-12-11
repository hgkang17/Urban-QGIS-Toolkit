
import datetime
import os
import re

from osgeo import gdal

from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsExpression,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFillSymbol,
    QgsGeometry,
    QgsLayoutFrame,
    QgsLayoutItemLabel,
    QgsLayoutItemManualTable,
    QgsLayoutItemMap,
    QgsLayoutItemPage,
    QgsLayoutItemScaleBar,
    QgsLayoutMultiFrame,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsLayoutTableColumn,
    QgsMapLayerProxyModel,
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
from qgis.PyQt import QtCore, QtGui, QtWidgets


PROJECT_SCOPE = "k_auto"
PROJECT_KEY_PREFIX = "zone_report/"

THEMES = (
    ("jimok", "지목", "cadastral", "jimok"),
    ("owner", "소유자", "cadastral", "owner"),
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
)

RESULT_FOLDER = "●종합분석"
RESULT_PROPERTY = "k_auto/zone_report"
CLASS_FIELD = "분류"
AREA_FIELD = "면적_m2"
REMAINDER_LABEL = "해당 없음"
RASTER_NODATA = -9999.0
FILL_ALPHA = 1.0

PAGE_MARGIN = 10
HEADER_H = 10
BLOCK_TOP = 22
BLOCK_H = 136
MAP_SIZE = 104
TABLE_X = PAGE_MARGIN + MAP_SIZE + 6
TABLE_W = 210 - PAGE_MARGIN - TABLE_X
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
    measure = distance_area(layer.crs())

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
        pieces.append((clipped, label, measure.measureArea(clipped)))
        by_class.setdefault(label, []).append(clipped)

    classes = []
    for label, geometries in by_class.items():
        area = measure.measureArea(QgsGeometry.unaryUnion(geometries))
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
            "outline_color": "110,110,110,180",
            "outline_width": "0.05",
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
        "outline_color": "230,0,0,255",
        "outline_width": "0.6",
        "outline_width_unit": "MM",
    })
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    return layer


def with_remainder(classes, zone_area):
    covered = sum(area for _label, area, _color in classes)
    remainder = zone_area - covered
    if zone_area > 0 and remainder / zone_area > 0.01:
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


def add_label(layout, page, x, y, width, height, text, size, bold=False, color="#202020"):
    label = QgsLayoutItemLabel(layout)
    label.setText(text)
    label.setTextFormat(text_format(size, bold, color))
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


def build_layout(project, layout_name, zone_title, results, outline_layer, extent, crs, made_at):
    manager = project.layoutManager()
    old = manager.layoutByName(layout_name)
    if old is not None:
        manager.removeLayout(old)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(layout_name)
    pages = layout.pageCollection()
    page_count = (len(results) + 1) // 2
    for index in range(page_count):
        if index == 0:
            page = pages.page(0)
        else:
            page = QgsLayoutItemPage(layout)
            pages.addPage(page)
        page.setPageSize("A4", QgsLayoutItemPage.Orientation.Portrait)

    margin = max(extent.width(), extent.height()) * 0.08
    view = extent.buffered(margin)

    for page_index in range(page_count):
        add_label(layout, page_index, PAGE_MARGIN, 8, 140, HEADER_H,
                  f"구역계 종합분석 · {zone_title}", 12, bold=True)
        add_label(layout, page_index, 150, 9, 50, HEADER_H,
                  f"{made_at:%Y-%m-%d}  ({page_index + 1}/{page_count})", 8, color="#606060")
        for slot in range(2):
            index = page_index * 2 + slot
            if index >= len(results):
                break
            result = results[index]
            top = BLOCK_TOP + slot * BLOCK_H
            add_label(layout, page_index, PAGE_MARGIN, top, 190, 7, result["title"], 11, bold=True)
            add_map(layout, page_index, PAGE_MARGIN, top + 8, MAP_SIZE,
                    [outline_layer, result["layer"]], view, crs)
            add_area_table(layout, page_index, TABLE_X, top + 8, TABLE_W,
                           result["classes"], result["zone_area"])
            note = summary_text(result["title"], result["classes"], result["zone_area"])
            if result.get("note"):
                note += f"\n(기준: {result['note']})"
            add_label(layout, page_index, PAGE_MARGIN, top + 8 + MAP_SIZE + 2, 190, 16, note, 8.5)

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
        self.checkboxes = {key: getattr(dock, name) for name, key in CHECKBOXES}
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
        self._context = {
            "zone_layer": zone_layer, "zone": zone, "zone_count": zone_count, "zone_crs": zone_crs,
            "zone_area": distance_area(zone_crs).measureArea(zone), "zone_title": zone_title,
            "made_at": made_at, "folder": folder, "gpkg": os.path.join(folder, "종합분석.gpkg"),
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
            self._make_report(sources, notes)
        finally:
            self._set_running(False)

    def _make_report(self, sources, notes):
        context = self._context
        zone, zone_crs, zone_area = context["zone"], context["zone_crs"], context["zone_area"]
        zone_title, made_at, folder, gpkg = (
            context["zone_title"], context["made_at"], context["folder"], context["gpkg"])
        results = []
        skipped = [f"{title}({short_error(reason)})" for title, reason in notes]
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            outline = zone_outline_layer(zone, zone_crs, gpkg, f"구역계 외곽선 ({zone_title})")
            themes = [theme for theme in THEMES if sources.get(theme[2])]
            for number, (key, title, source_key, kind) in enumerate(themes):
                layers = sources[source_key]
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
            group = self._result_group(project, f"●종합분석 {zone_title} ({made_at:%y%m%d})")
            project.addMapLayer(outline, False)
            group.addLayer(outline)
            for result in results:
                project.addMapLayer(result["layer"], False)
                group.addLayer(result["layer"])
            for cadastral in sources.get("cadastral", []):
                project.addMapLayer(cadastral, False)
                group.addLayer(cadastral)
            group.setItemVisibilityChecked(False)

            extent = zone.boundingBox()
            layout_name = f"종합분석 - {zone_title} ({made_at:%y%m%d})"
            layout = build_layout(project, layout_name, zone_title, results, outline, extent, zone_crs, made_at)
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
                self.iface.openLayoutDesigner(layout)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

    def _analyze(self, key, title, kind, sources, zone, zone_crs, zone_area, folder, gpkg):
        names = " + ".join(source.name() for source in sources)
        if kind == "raster":
            source = sources[0]
            tif = os.path.join(folder, f"{key}.tif")
            classes = analyze_raster(source, zone, zone_crs, tif)
            layer = QgsRasterLayer(tif, f"{title} ({source.name()})")
            if not layer.isValid():
                return "잘린 래스터를 열지 못함"
            layer.setRenderer(source.renderer().clone())
            layer.setCustomProperty(RESULT_PROPERTY, key)
            note = "표고경사 탭 색 구간"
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
            layer = save_vector_result(pieces, colors, out_crs, gpkg, key, f"{title} ({names})")
        return {
            "key": key,
            "title": title,
            "layer": layer,
            "classes": with_remainder(classes, zone_area),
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
