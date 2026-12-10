
from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsExpression,
    QgsFeature,
    QgsField,
    QgsProject,
    QgsRendererCategory,
    QgsSymbol,
    QgsVectorLayer,
    QgsVectorLayerJoinInfo,
)
from qgis.PyQt import QtCore, QtGui, QtWidgets

from . import landprice_api as api
from .owner_classification_file import normalize_pnu

PREFIX = "지가_"
PRICE_FIELD = PREFIX + "공시지가"
JOIN_PROP = "k_auto/landprice_join_layer_id"
REQUEST_PROP = "k_auto/landprice_request"
MODE_LATEST, MODE_FIELD = "latest", "field"
EMPTY_LABEL = "조회없음"
EMPTY_COLOR = (215, 215, 215)
FIRST_YEAR = 1990
YEAR_COUNT = 10
METHOD_AUTO, METHOD_MANUAL = 0, 1


class LandPriceController:

    def __init__(self, tools):
        self.tools = tools
        self.iface = tools.iface
        dock = tools.dock_widget
        self.dock = dock
        self.pnu_combo = dock.combo_landprice_pnu_field
        self.detect_button = dock.btn_detect_landprice_pnu
        self.year_combo = dock.combo_landprice_year
        self.advanced_toggle = dock.btn_landprice_advanced
        self.advanced_widget = dock.widget_landprice_advanced
        self.method_combo = dock.combo_landprice_method
        self.classes_spin = dock.spin_landprice_classes
        self.breaks_edit = dock.input_landprice_breaks
        self.run_button = dock.btn_landprice_categorize

        self.pnu_combo.setAllowEmptyFieldName(True)
        self.detect_button.setIcon(tools.detect_layer_button.icon())
        self.advanced_widget.setVisible(False)
        self._fill_year_items(None)
        self._sync_method()

        self.detect_button.clicked.connect(self.detect_pnu_field)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        self.method_combo.currentIndexChanged.connect(self._sync_method)
        self.run_button.clicked.connect(self.run)

    def _toggle_advanced(self, checked):
        self.advanced_toggle.setArrowType(QtCore.Qt.ArrowType.DownArrow if checked else QtCore.Qt.ArrowType.RightArrow)
        self.advanced_widget.setVisible(checked)

    def _sync_method(self, *_args):
        manual = self.method_combo.currentIndex() == METHOD_MANUAL
        self.classes_spin.setEnabled(not manual)
        self.breaks_edit.setEnabled(manual)

    def _fill_year_items(self, layer):
        previous = self.year_combo.currentData()
        self.year_combo.blockSignals(True)
        self.year_combo.clear()
        self.year_combo.addItem("최신 (VWorld API)", MODE_LATEST)
        this_year = QtCore.QDate.currentDate().year()
        for year in range(this_year, max(FIRST_YEAR, this_year - YEAR_COUNT + 1) - 1, -1):
            self.year_combo.addItem(f"{year}년", str(year))
        field = self._jiga_field(layer)
        if field:
            year = self._sample_value(layer, self._field_like(layer, ("gosi_year",)))
            label = f"{year}년 " if year else ""
            self.year_combo.addItem(f"지적도 {field} 필드 ({label}호출 없음)", MODE_FIELD)
        index = self.year_combo.findData(previous)
        self.year_combo.setCurrentIndex(index if index >= 0 else 0)
        self.year_combo.blockSignals(False)

    def on_layer_changed(self, layer, detected_pnu):
        self.pnu_combo.setLayer(layer)
        self.pnu_combo.setField(detected_pnu or "")
        self._fill_year_items(layer)

    def detect_pnu_field(self):
        layer = self.tools.layer_combo.currentLayer()
        if layer is None:
            self.tools._warn("먼저 지적도 레이어를 선택하세요.")
            return None
        field = self.tools._find_field_name(layer, self.tools.PNU_FIELD_CANDIDATES)
        if field is None:
            samples = self.tools._sample_field_values(layer, set())
            field = self.tools._best_field_by_values("pnu", samples, set())
        self.pnu_combo.setField(field or "")
        self._status(f"PNU 필드 자동감지: {field}" if field else "PNU 필드를 못 찾았습니다. 직접 선택하세요.",
                     ok=bool(field))
        return field

    @staticmethod
    def _field_like(layer, names):
        if layer is None:
            return None
        wanted = {name.casefold() for name in names}
        for field in layer.fields():
            if field.name().casefold() in wanted:
                return field.name()
        return None

    def _jiga_field(self, layer):
        return self._field_like(layer, ("jiga",))

    @staticmethod
    def _sample_value(layer, field):
        if layer is None or not field:
            return ""
        for feature in layer.getFeatures():
            value = feature[field]
            if value not in (None, "") and str(value) != "NULL":
                return str(value).strip()
        return ""

    def _status(self, text, ok=None):
        color = "rgb(85, 93, 109)" if ok is None else ("rgb(22, 125, 72)" if ok else "rgb(180, 45, 45)")
        self.tools.status.setStyleSheet(f"color: {color};")
        self.tools.status.setText(text)
        QtWidgets.QApplication.processEvents()

    def _class_breaks(self, values):
        if self.method_combo.currentIndex() == METHOD_MANUAL:
            breaks = api.parse_breaks(self.breaks_edit.text())
            if not breaks:
                raise ValueError("세부 설정의 '금액 경계' 를 적어 주세요. 예: 10만, 50만, 100만, 500만")
            return breaks
        return api.quantile_breaks(values, self.classes_spin.value())

    def run(self):
        layer = self.tools.layer_combo.currentLayer()
        if layer is None:
            self.tools._warn("공시지가로 나눌 지적도 폴리곤 레이어를 선택하세요.")
            return None
        mode = self.year_combo.currentData() or MODE_LATEST
        if self.method_combo.currentIndex() == METHOD_MANUAL:
            try:
                self._class_breaks([])
            except ValueError as error:
                self.tools._warn(str(error))
                return None

        if mode == MODE_FIELD:
            field = self._jiga_field(layer)
            year = self._sample_value(layer, self._field_like(layer, ("gosi_year",)))
            note = f"지적도 {field} 필드" + (f" · {year}년" if year else "") + " · API 호출 안 함"
            return self._classify(layer, field, note)

        pnu_field = self.pnu_combo.currentField()
        if not pnu_field:
            self.tools._warn("PNU 필드를 선택해야 VWorld 공시지가를 조회할 수 있습니다.")
            return None
        key_widget = getattr(self.dock, "input_API", None)
        api_key = key_widget.text().strip() if key_widget is not None else ""
        if not api_key:
            self.tools._warn("설정 탭에 VWorld API 인증키를 입력해 주세요.")
            return None

        targets, invalid = set(), 0
        for feature in layer.getFeatures():
            pnu = normalize_pnu(feature[pnu_field])
            if pnu:
                targets.add(pnu)
            else:
                invalid += 1
        if not targets:
            self.tools._warn(f"'{pnu_field}' 필드에서 19자리 PNU를 찾지 못했습니다.")
            return None

        year = None if mode == MODE_LATEST else mode
        cached = self._cached_rows(layer, mode)
        missing = sorted(targets - set(cached))
        rows, calls = dict(cached), 0
        self.run_button.setEnabled(False)
        self.tools.progress.setValue(0)
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            if missing:
                calls = self._fetch(api_key, missing, year, rows)
            join = self._write_join(layer, pnu_field, rows, mode)
        except Exception as error:
            self.tools._show_error(str(error))
            return None
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            self.run_button.setEnabled(True)

        found = sum(1 for pnu in targets if pnu in rows)
        years = {}
        for pnu in targets:
            if pnu in rows:
                years[rows[pnu]["기준연도"]] = years.get(rows[pnu]["기준연도"], 0) + 1
        year_text = " · ".join(f"{y}년 {n:,}필지" for y, n in sorted(years.items(), reverse=True)) or "자료 없음"
        parts = [f"{found:,}/{len(targets):,}필지", year_text,
                 f"호출 {calls:,}번" if missing else "이미 받은 값 사용 · 호출 안 함"]
        if len(cached) and missing:
            parts.append(f"이미 받은 {len(targets) - len(missing):,}필지 건너뜀")
        if invalid:
            parts.append(f"잘못된 PNU {invalid:,}건 제외")
        self._classify(layer, PRICE_FIELD, " · ".join(parts))
        return join

    def _fetch(self, api_key, pnus, year, rows):
        this_year = QtCore.QDate.currentDate().year()

        def plan_progress(index, total):
            self.tools.progress.setValue(1)
            self._status(f"공시지가 조회 방식 고르는 중... {index}/{total}개 법정동")

        def fetch_progress(index, total, page, pages, received):
            ratio = ((index - 1) + page / max(pages, 1)) / max(total, 1)
            self.tools.progress.setValue(min(90, max(2, int(ratio * 90))))
            self._status(f"공시지가 받는 중... {index}/{total}묶음 · {page}/{pages}쪽 · {received:,}건")

        self._status(f"공시지가 조회 준비 중... {len(pnus):,}필지")
        queries, checks = api.plan_queries(api_key, pnus, year, this_year, progress=plan_progress)
        records, calls = api.fetch_records(api_key, queries, progress=fetch_progress)
        rows.update(api.pick_prices(records, pnus, year))
        print(f"[공시지가] {len(pnus):,}필지 · 확인 {checks}번 + 받기 {calls}번 · 응답 {len(records):,}건")
        return checks + calls

    def _cached_rows(self, layer, mode):
        project = QgsProject.instance()
        join = project.mapLayer(str(layer.customProperty(JOIN_PROP, "") or ""))
        if join is None or str(layer.customProperty(REQUEST_PROP, "") or "") != mode:
            return {}
        rows = {}
        for feature in join.getFeatures():
            if feature["공시지가"] in (None, "") or str(feature["공시지가"]) == "NULL":
                continue
            rows[feature["PNU"]] = {name: feature[name] for name in ("PNU", "공시지가", "기준연도", "공시일자", "표준지")}
        return rows

    def _write_join(self, layer, pnu_field, rows, mode):
        project = QgsProject.instance()
        combos = [self.pnu_combo, self.tools.pnu_field_combo, self.tools.owner_field_combo,
                  self.tools.jimok_field_combo, self.tools.field_combo]
        chosen = [(combo, combo.currentField()) for combo in combos]
        old_id = str(layer.customProperty(JOIN_PROP, "") or "")
        if old_id:
            layer.removeJoin(old_id)
            if project.mapLayer(old_id) is not None:
                project.removeMapLayer(old_id)

        table = QgsVectorLayer("None", f"{layer.name()}_공시지가 조회", "memory")
        table.setCustomProperty("skipMemoryLayersCheck", 1)
        provider = table.dataProvider()
        provider.addAttributes([
            QgsField("PNU", QtCore.QMetaType.Type.QString),
            QgsField("공시지가", QtCore.QMetaType.Type.LongLong),
            QgsField("기준연도", QtCore.QMetaType.Type.QString),
            QgsField("공시일자", QtCore.QMetaType.Type.QString),
            QgsField("표준지", QtCore.QMetaType.Type.QString),
        ])
        table.updateFields()
        features = []
        for pnu in sorted(rows):
            row = rows[pnu]
            feature = QgsFeature(table.fields())
            feature.setAttributes([pnu, int(row["공시지가"]), str(row["기준연도"]), row["공시일자"], row["표준지"]])
            features.append(feature)
        provider.addFeatures(features)
        project.addMapLayer(table, False)

        info = QgsVectorLayerJoinInfo()
        info.setJoinLayer(table)
        info.setJoinFieldName("PNU")
        info.setTargetFieldName(pnu_field)
        info.setPrefix(PREFIX)
        info.setUsingMemoryCache(True)
        if not layer.addJoin(info):
            project.removeMapLayer(table.id())
            self._restore_fields(chosen)
            raise RuntimeError("공시지가 결과를 지적도에 붙이지 못했습니다.")
        layer.updateFields()
        self._restore_fields(chosen)
        layer.setCustomProperty(JOIN_PROP, table.id())
        layer.setCustomProperty(REQUEST_PROP, mode)
        return table

    @staticmethod
    def _restore_fields(chosen):
        for combo, field in chosen:
            if field:
                combo.setField(field)

    def _classify(self, layer, field, note):
        expression = f"to_real({QgsExpression.quotedColumnRef(field)})"
        values = []
        for feature in layer.getFeatures():
            try:
                number = float(str(feature[field]).replace(",", ""))
            except (TypeError, ValueError):
                continue
            if number > 0:
                values.append(number)
        if not values:
            self._status(f"공시지가 값이 있는 필지가 없습니다. ({note})", ok=False)
            return None
        try:
            breaks = self._class_breaks(values)
        except ValueError as error:
            self.tools._warn(str(error))
            return None

        labels = api.class_labels(breaks)
        colors = api.ramp_colors(len(labels))
        counts = [0] * len(labels)
        for number in values:
            counts[sum(1 for cut in breaks if number >= cut)] += 1
        whens = [f"WHEN {expression} IS NULL OR {expression} <= 0 THEN '{EMPTY_LABEL}'"]
        for index, cut in enumerate(breaks):
            whens.append(f"WHEN {expression} < {cut} THEN '{index + 1}'")
        class_expression = "CASE " + " ".join(whens) + f" ELSE '{len(labels)}' END"

        categories = []
        for index, (label, color) in enumerate(zip(labels, colors), start=1):
            symbol = QgsSymbol.defaultSymbol(layer.geometryType())
            symbol.setColor(QtGui.QColor(*color))
            symbol.setOpacity(1.0)
            categories.append(QgsRendererCategory(str(index), symbol, f"{label} ({counts[index - 1]:,})"))
        symbol = QgsSymbol.defaultSymbol(layer.geometryType())
        symbol.setColor(QtGui.QColor(*EMPTY_COLOR))
        categories.append(QgsRendererCategory(EMPTY_LABEL, symbol, EMPTY_LABEL))
        layer.setRenderer(QgsCategorizedSymbolRenderer(class_expression, categories))
        layer.triggerRepaint()
        if self.iface is not None:
            self.iface.layerTreeView().refreshLayerSymbology(layer.id())
            self.iface.mapCanvas().refresh()

        self.tools.progress.setValue(100)
        method = "직접 구간" if self.method_combo.currentIndex() == METHOD_MANUAL else "자동"
        self._status(f"공시지가 분류 완료({method} {len(labels)}단계, 원/㎡): {note}", ok=True)
        print(f"[공시지가] '{layer.name()}' · {note} · 구간 {labels}")
        return categories
