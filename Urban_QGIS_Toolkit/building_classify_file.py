
from qgis.core import (
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsExpression,
    QgsFeatureRequest,
    QgsFillSymbol,
    QgsMapLayerProxyModel,
    QgsRendererCategory,
)
from qgis.PyQt import QtCore
from qgis.PyQt.QtGui import QColor

COLOR_OK = "rgb(30, 120, 60)"

NO_DATA = "자료 없음"
NO_DATA_LABEL = "건물 없음 · 자료 없음"

FIELD_CANDIDATES = {
    "age": ("사용승인일", "대장_사용승인일", "통합_사용승인일"),
    "floor": ("지상층수", "대장_최고층수", "통합_최고층수"),
    "use": ("주용도", "대장_주용도", "통합_주용도"),
}
BASIS_NAMES = {"age": "경과연도", "floor": "층수", "use": "용도"}
BASIS_FIELD_NAMES = {"age": "사용승인일", "floor": "층수", "use": "용도"}

AGE_BINS = (
    (0, "10년 미만", (120, 190, 110)),
    (10, "10~20년", (195, 222, 120)),
    (20, "20~30년", (250, 210, 100)),
    (30, "30~40년", (240, 140, 70)),
    (40, "40년 이상", (205, 55, 50)),
)
FLOOR_BINS = (
    (1, "1층", (222, 235, 250)),
    (2, "2층", (182, 210, 240)),
    (3, "3~5층", (125, 172, 226)),
    (6, "6~10층", (70, 130, 200)),
    (11, "11~20층", (40, 88, 168)),
    (21, "21층 이상", (25, 48, 118)),
)
USE_COLORS = (
    ("단독주택", (255, 236, 130)),
    ("공동주택", (245, 180, 50)),
    ("제1종근린생활시설", (250, 165, 155)),
    ("제2종근린생활시설", (235, 110, 100)),
    ("문화및집회시설", (175, 125, 215)),
    ("종교시설", (200, 170, 225)),
    ("판매시설", (215, 40, 60)),
    ("운수시설", (130, 130, 130)),
    ("의료시설", (95, 175, 225)),
    ("교육연구시설", (65, 125, 200)),
    ("노유자시설", (140, 205, 235)),
    ("수련시설", (110, 190, 170)),
    ("운동시설", (85, 180, 115)),
    ("업무시설", (200, 70, 140)),
    ("숙박시설", (235, 125, 190)),
    ("위락시설", (245, 90, 210)),
    ("공장", (140, 90, 195)),
    ("창고시설", (175, 155, 205)),
    ("위험물저장및처리시설", (110, 55, 130)),
    ("자동차관련시설", (155, 155, 155)),
    ("동물및식물관련시설", (165, 205, 100)),
    ("자원순환관련시설", (130, 140, 90)),
    ("교정및군사시설", (100, 110, 85)),
    ("방송통신시설", (100, 150, 200)),
    ("발전시설", (80, 80, 160)),
    ("묘지관련시설", (140, 130, 110)),
    ("관광휴게시설", (120, 210, 150)),
    ("장례시설", (110, 100, 100)),
    ("야영장시설", (100, 200, 120)),
)
OTHER_USE_COLORS = ((95, 160, 160), (190, 150, 110), (150, 120, 90), (120, 160, 200))
NO_DATA_STROKE = (175, 175, 175)


def base_year():
    return QtCore.QDate.currentDate().year()


def _null(value):
    return value is None or str(value) in ("", "NULL")


def approval_year(value):
    if _null(value):
        return None
    if hasattr(value, "year") and callable(value.year):
        return value.year() or None
    text = str(value).strip()
    if len(text) >= 4 and text[:4].isdigit():
        year = int(text[:4])
        return year if 1800 <= year <= 2200 else None
    return None


def bin_label(bins, number):
    if number is None:
        return None
    found = None
    for threshold, label, _color in bins:
        if number >= threshold:
            found = label
    return found


def classify_value(basis, value, year=None):
    if basis == "age":
        built = approval_year(value)
        if built is None:
            return NO_DATA
        return bin_label(AGE_BINS, (year or base_year()) - built) or NO_DATA
    if basis == "floor":
        if _null(value):
            return NO_DATA
        try:
            floors = int(float(value))
        except (TypeError, ValueError):
            return NO_DATA
        return bin_label(FLOOR_BINS, floors) or NO_DATA
    return NO_DATA if _null(value) else (normalize_use(value) or NO_DATA)


def normalize_use(value):
    return "".join(str(value).split())


def _quote(name):
    return QgsExpression.quotedColumnRef(name)


def _bins_expression(number_expr, bins):
    parts = ["CASE"]
    for threshold, label, _color in reversed(bins):
        parts.append(f"WHEN {number_expr} >= {threshold} THEN '{label}'")
    parts.append(f"ELSE '{NO_DATA}' END")
    return " ".join(parts)


def class_expression(basis, field, year=None):
    column = _quote(field)
    if basis == "age":
        built = f"to_int(left(to_string({column}), 4))"
        valid = f"({built} >= 1800)"
        return f"CASE WHEN {column} IS NULL OR NOT {valid} THEN '{NO_DATA}' ELSE " \
               f"{_bins_expression(f'({year or base_year()} - {built})', AGE_BINS)} END"
    if basis == "floor":
        return f"CASE WHEN {column} IS NULL THEN '{NO_DATA}' ELSE " \
               f"{_bins_expression(f'to_int({column})', FLOOR_BINS)} END"
    return f"CASE WHEN {column} IS NULL OR trim(to_string({column})) = '' THEN '{NO_DATA}' " \
           f"ELSE replace(to_string({column}), ' ', '') END"


def _symbol(color, empty=False):
    if empty:
        return QgsFillSymbol.createSimple({
            "color": "0,0,0,0", "outline_color": ",".join(map(str, NO_DATA_STROKE)), "outline_width": "0.1"})
    return QgsFillSymbol.createSimple({
        "color": ",".join(map(str, color)) + ",230", "outline_color": "110,110,110,200", "outline_width": "0.1"})


def age_label(label, year):
    for index, (threshold, name, _color) in enumerate(AGE_BINS):
        if name != label:
            continue
        newest = year - threshold
        if index + 1 < len(AGE_BINS):
            oldest = year - AGE_BINS[index + 1][0] + 1
            return f"{name} ({oldest}~{newest}년 승인)"
        return f"{name} ({newest}년 이전 승인)"
    return label


def categories_for(basis, present, year):
    categories = []
    if basis in ("age", "floor"):
        bins = AGE_BINS if basis == "age" else FLOOR_BINS
        for _threshold, label, color in bins:
            shown = age_label(label, year) if basis == "age" else label
            categories.append(QgsRendererCategory(label, _symbol(color), shown))
    else:
        known = dict(USE_COLORS)
        order = [name for name, _color in USE_COLORS if name in present]
        others = sorted(name for name in present if name not in known and name != NO_DATA)
        for name in order:
            categories.append(QgsRendererCategory(name, _symbol(known[name]), name))
        for index, name in enumerate(others):
            color = OTHER_USE_COLORS[index % len(OTHER_USE_COLORS)]
            categories.append(QgsRendererCategory(name, _symbol(color), name))
    categories.append(QgsRendererCategory(NO_DATA, _symbol(None, empty=True), NO_DATA_LABEL))
    return categories


def find_field(layer, basis, prefer_prefix=None):
    names = layer.fields().names()
    candidates = [name for name in FIELD_CANDIDATES[basis] if name in names]
    if len(candidates) <= 1:
        return candidates[0] if candidates else None
    filled = {name: 0 for name in candidates}
    request = QgsFeatureRequest().setFlags(QgsFeatureRequest.Flag.NoGeometry)
    request.setSubsetOfAttributes(candidates, layer.fields())
    for feature in layer.getFeatures(request):
        for name in candidates:
            if not _null(feature[name]):
                filled[name] += 1
    return max(candidates, key=lambda name: (filled[name], bool(prefer_prefix and name.startswith(prefer_prefix))))


def count_classes(layer, basis, field, year):
    counts = {}
    request = QgsFeatureRequest().setFlags(QgsFeatureRequest.Flag.NoGeometry)
    request.setSubsetOfAttributes([field], layer.fields())
    for feature in layer.getFeatures(request):
        label = classify_value(basis, feature[field], year)
        counts[label] = counts.get(label, 0) + 1
    return counts


def apply_classification(layer, basis, prefer_prefix=None, year=None, field=None):
    year = year or base_year()
    field = field or find_field(layer, basis, prefer_prefix)
    if field is None:
        return None, {}
    counts = count_classes(layer, basis, field, year)
    renderer = QgsCategorizedSymbolRenderer(class_expression(basis, field, year),
                                            categories_for(basis, set(counts), year))
    style_name = f"건축물 분류: {BASIS_NAMES[basis]}"
    manager = layer.styleManager()
    if style_name not in manager.styles():
        manager.addStyleFromLayer(style_name)
    manager.setCurrentStyle(style_name)
    layer.setRenderer(renderer)
    layer.triggerRepaint()
    return field, counts


def result_text(basis, field, counts, year):
    if basis == "use":
        top = sorted(((count, label) for label, count in counts.items() if label != NO_DATA), reverse=True)[:3]
        detail = ", ".join(f"{label} {count:,}" for count, label in top)
    else:
        bins = AGE_BINS if basis == "age" else FLOOR_BINS
        detail = ", ".join(f"{label} {counts[label]:,}" for _t, label, _c in bins if counts.get(label))
    parts = [f"사용 필드: {field}"]
    if basis == "age":
        parts.append(f"기준 {year}년")
    if detail:
        parts.append(detail)
    if counts.get(NO_DATA):
        parts.append(f"자료 없음 {counts[NO_DATA]:,}")
    return " · ".join(parts)


class BuildingClassifyController:

    MISSING_COLOR = "rgb(204, 72, 72)"
    BASES = ("age", "floor", "use")

    def __init__(self, iface, dock):
        self.iface = iface
        self.dock = dock
        self.layer_combo = dock.combo_building_classify_layer
        self.detect_layer_button = dock.btn_building_classify_detect_layer
        self.field_combos = {key: getattr(dock, f"combo_building_{key}_field") for key in self.BASES}
        self.detect_buttons = {key: getattr(dock, f"btn_building_detect_{key}_field") for key in self.BASES}
        self.source_labels = {key: getattr(dock, f"label_building_{key}_source") for key in self.BASES}
        self.buttons = {key: getattr(dock, f"btn_building_{key}_categorize") for key in self.BASES}

        self.layer_combo.setFilters(QgsMapLayerProxyModel.PolygonLayer)
        self.layer_combo.setShowCrs(False)
        refresh_icon = QgsApplication.getThemeIcon("mActionRefresh.svg")
        self.detect_layer_button.setIcon(refresh_icon)
        self.detect_layer_button.clicked.connect(self.detect_layer)
        for key in self.BASES:
            combo = self.field_combos[key]
            combo.setAllowEmptyFieldName(True)
            combo.fieldChanged.connect(lambda _name, value=key: self._update_source(value))
            self.detect_buttons[key].setIcon(refresh_icon)
            self.detect_buttons[key].clicked.connect(lambda _checked=False, value=key: self.detect_field(value))
            self.buttons[key].clicked.connect(lambda _checked=False, value=key: self.run(value))
        self.layer_combo.layerChanged.connect(self._on_layer_changed)
        dock.combo_building_layer.layerChanged.connect(self._follow_layer)
        self._follow_layer(dock.combo_building_layer.currentLayer())
        self._on_layer_changed(self.layer_combo.currentLayer())

    def _follow_layer(self, layer):
        if layer is not None:
            self.layer_combo.setLayer(layer)

    def _on_layer_changed(self, layer):
        for key in self.BASES:
            self.field_combos[key].setLayer(layer)
            self.detect_field(key)

    def refresh_fields(self):
        self._on_layer_changed(self.layer_combo.currentLayer())

    @staticmethod
    def _building_layers():
        from qgis.core import QgsProject, QgsVectorLayer, QgsWkbTypes

        wanted = {name for names in FIELD_CANDIDATES.values() for name in names}
        layers = []
        for node in QgsProject.instance().layerTreeRoot().findLayers():
            layer = node.layer()
            if (isinstance(layer, QgsVectorLayer) and layer.isValid()
                    and layer.geometryType() == QgsWkbTypes.PolygonGeometry
                    and wanted & set(layer.fields().names())):
                layers.append(layer)
        return layers

    def detect_layer(self):
        layers = self._building_layers()
        if not layers:
            for key in self.BASES:
                self.source_labels[key].setText(
                    f"{self._missing('건축물 정보가 붙은 레이어 없음')} · 위에서 [건축물 정보 조회]를 먼저 하세요.")
            return None
        current = self.layer_combo.currentLayer()
        chosen = layers[(layers.index(current) + 1) % len(layers)] if current in layers else layers[0]
        if chosen is current:
            self._on_layer_changed(chosen)
        else:
            self.layer_combo.setLayer(chosen)
        return chosen

    def detect_field(self, key):
        layer = self.layer_combo.currentLayer()
        field = find_field(layer, key, self._prefer_prefix()) if layer is not None else None
        self.field_combos[key].setField(field or "")
        self._update_source(key)
        return field

    def _missing(self, text):
        return f'<span style="color: {self.MISSING_COLOR};">{text}</span>'

    def _update_source(self, key):
        label = self.source_labels[key]
        if self.layer_combo.currentLayer() is None:
            label.setText("사용할 레이어를 선택하세요.")
            return
        field = self.field_combos[key].currentField()
        if field:
            label.setText(f"사용 필드: {field}" + (f" · 기준 {base_year()}년" if key == "age" else ""))
        else:
            label.setText(f"{self._missing(f'{BASIS_FIELD_NAMES[key]} 필드 없음')} · 위에서 [건축물 정보 조회]를 먼저 하세요.")

    def _prefer_prefix(self):
        combo = getattr(self.dock, "combo_building_source", None)
        return "통합_" if combo is not None and combo.currentData() == "vworld" else "대장_"

    def run(self, key):
        layer = self.layer_combo.currentLayer()
        label = self.source_labels[key]
        if layer is None:
            label.setText(self._missing("분류할 레이어를 고르세요."))
            return None
        field = self.field_combos[key].currentField()
        if not field:
            self._update_source(key)
            return None
        year = base_year()
        field, counts = apply_classification(layer, key, year=year, field=field)
        label.setText(f'<span style="color: {COLOR_OK};">{result_text(key, field, counts, year)}</span>')
        return field, counts


def setup_building_classify(iface, dock_widget):
    if getattr(dock_widget, "btn_building_age_categorize", None) is None:
        return None
    return BuildingClassifyController(iface, dock_widget)
