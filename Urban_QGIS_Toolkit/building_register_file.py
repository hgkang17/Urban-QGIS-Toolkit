
import json
import os
import threading

from osgeo import ogr
from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsGeometry,
    QgsMapLayerProxyModel,
    QgsProject,
    QgsRectangle,
    QgsSettings,
    QgsSpatialIndex,
    QgsVectorLayer,
    QgsVectorLayerJoinInfo,
    QgsWkbTypes,
)
from qgis.PyQt import QtCore, QtWidgets

from . import building_register_api as api
from . import vworld_building_api as vapi
from .download_toggle import DownloadToggle, lock_widgets
from .jibun_export_file import JibunExportTabController

API_LAYER_ITEM = JibunExportTabController.API_LAYER_ITEM
from .owner_classification_file import normalize_pnu

GROUP_NAME = "●건축물대장"
SETTINGS_SOURCE = "khg_plugin/building_source"
CONFIRM_OVER = 500
PNU_SAMPLE = 50

SOURCE_REGISTER = "register"
SOURCE_VWORLD = "vworld"

COLOR_HINT = "rgb(85, 93, 109)"
COLOR_OK = "rgb(30, 120, 60)"
COLOR_WARN = "rgb(200, 90, 20)"

FIELD_TYPES = {
    "str": QtCore.QMetaType.Type.QString,
    "date": QtCore.QMetaType.Type.QString,
    "int": QtCore.QMetaType.Type.Int,
    "float": QtCore.QMetaType.Type.Double,
}

PROFILES = {
    SOURCE_REGISTER: {
        "table_spec": tuple((name, kind) for name, _source, kind in api.TABLE_FIELDS),
        "geometry": False,
        "prefix": "대장_",
        "table_prop": "k_auto/building_table_layer_id",
        "join_prop": "k_auto/building_join_layer_id",
        "table_title": "건축물대장({})",
        "join_title": "{}_건축물대장 요약",
    },
    SOURCE_VWORLD: {
        "table_spec": tuple((name, kind) for name, _source, kind in vapi.TABLE_FIELDS),
        "geometry": True,
        "prefix": "통합_",
        "table_prop": "k_auto/building_vw_table_layer_id",
        "join_prop": "k_auto/building_vw_join_layer_id",
        "table_title": "VWorld 건축물정보({})",
        "join_title": "{}_VWorld 건축물정보 요약",
    },
}


class _Bridge(QtCore.QObject):

    progress = QtCore.pyqtSignal(str, int, int, int)
    finished = QtCore.pyqtSignal(object)


def _make_fields(spec):
    return [QgsField(name, FIELD_TYPES[kind]) for name, kind in spec]


def _new_layer(title, spec, crs=None):
    source = f"MultiPolygon?crs={crs.authid()}" if crs is not None else "None"
    layer = QgsVectorLayer(source, title, "memory")
    if crs is not None and not crs.authid():
        layer.setCrs(crs)
    layer.setCustomProperty("skipMemoryLayersCheck", 1)
    layer.dataProvider().addAttributes(_make_fields(spec))
    layer.updateFields()
    return layer


def _read_rows(layer, key_field="PNU"):
    if layer is None or not layer.isValid():
        return []
    names = layer.fields().names()
    with_geometry = layer.isSpatial()
    rows = []
    for feature in layer.getFeatures():
        row = {}
        for name in names:
            value = feature[name]
            row[name] = None if value is None or str(value) == "NULL" else value
        if with_geometry:
            row["_geom"] = QgsGeometry(feature.geometry())
        if row.get(key_field):
            rows.append(row)
    return rows


def _write_rows(layer, spec, rows):
    provider = layer.dataProvider()
    provider.truncate()
    features = []
    for row in rows:
        feature = QgsFeature(layer.fields())
        feature.setAttributes([row.get(name) for name, _kind in spec])
        if row.get("_geom") is not None:
            feature.setGeometry(row["_geom"])
        features.append(feature)
    if features and not provider.addFeatures(features):
        raise RuntimeError(f"'{layer.name()}' 에 결과를 쓰지 못했습니다.")
    layer.updateExtents()
    layer.triggerRepaint()


def geojson_to_geometry(geometry):
    if not geometry:
        return None
    ogr_geometry = ogr.CreateGeometryFromJson(json.dumps(geometry))
    if ogr_geometry is None:
        return None
    result = QgsGeometry.fromWkt(ogr_geometry.ExportToWkt())
    if result.isNull():
        return None
    result.convertToMultiType()
    return result


def assign_to_parcels(buildings, parcels):
    index = QgsSpatialIndex()
    parcel_by_id = {}
    for number, (pnu, geometry) in enumerate(parcels, start=1):
        feature = QgsFeature(number)
        feature.setGeometry(geometry)
        index.addFeature(feature)
        parcel_by_id[number] = (pnu, geometry)
    assigned = []
    for geometry, source in buildings:
        point = geometry.pointOnSurface()
        if point.isNull():
            continue
        for number in index.intersects(point.boundingBox()):
            pnu, parcel = parcel_by_id[number]
            if parcel.contains(point):
                assigned.append((pnu, geometry, source))
                break
    return assigned


class BuildingRegisterController:
    def __init__(self, iface, dock):
        self.iface = iface
        self.dock = dock
        self.source_combo = dock.combo_building_source
        self.layer_combo = dock.combo_building_layer
        self.detect_layer_button = dock.btn_building_detect_layer
        self.load_cadastral_button = getattr(dock, "btn_building_load_cadastral", None)
        self.pnu_combo = dock.combo_building_pnu_field
        self.detect_pnu_button = dock.btn_building_detect_pnu
        self.radio_selected = dock.radio_building_selected
        self.radio_extent = dock.radio_building_extent
        self.radio_zone = getattr(dock, "rb_building_range_zone", None)
        self.zone_combo = getattr(dock, "combo_building_zone_layer", None)
        self.run_button = dock.btn_building_run
        self.progress = dock.progress_building
        self.status = dock.label_building_status

        self._cancel = threading.Event()
        self._running = None
        self._bridge = _Bridge()
        self._bridge.progress.connect(self._on_progress)
        self._bridge.finished.connect(self._on_finished)

        self._setup_widgets()
        self.toggle = DownloadToggle(self.run_button, self.start, self.cancel, cancel_word="조회")
        self.detect_layer_button.clicked.connect(self.detect_layer)
        self.detect_pnu_button.clicked.connect(lambda: self.detect_pnu_field(silent=False))
        if self.load_cadastral_button is not None:
            self.load_cadastral_button.clicked.connect(self._ask_load_cadastral)
        self.layer_combo.layerChanged.connect(self._on_layer_changed)
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        if self.radio_zone is not None:
            self.radio_zone.toggled.connect(lambda _checked: self._apply_range_ui())
        self._apply_range_ui()

        layers = self._cadastral_layers()
        if layers:
            if self.layer_combo.currentLayer() not in layers:
                self.layer_combo.setLayer(layers[0])
        else:
            self.layer_combo.setCurrentIndex(self.layer_combo.findText(API_LAYER_ITEM))
        self._on_layer_changed(self.layer_combo.currentLayer())

    def _setup_widgets(self):
        for index, value in enumerate((SOURCE_REGISTER, SOURCE_VWORLD)):
            self.source_combo.setItemData(index, value)
        saved = QgsSettings().value(SETTINGS_SOURCE, SOURCE_REGISTER)
        self.source_combo.setCurrentIndex(max(0, self.source_combo.findData(saved)))
        self.layer_combo.setFilters(QgsMapLayerProxyModel.PolygonLayer)
        self.layer_combo.setShowCrs(True)
        self.pnu_combo.setAllowEmptyFieldName(True)
        refresh_icon = QgsApplication.getThemeIcon("mActionRefresh.svg")
        self.detect_layer_button.setIcon(refresh_icon)
        self.detect_pnu_button.setIcon(refresh_icon)
        self.layer_combo.setAdditionalItems([API_LAYER_ITEM])
        if self.zone_combo is not None:
            self.zone_combo.setFilters(QgsMapLayerProxyModel.PolygonLayer)
            try:
                self.zone_combo.setAllowEmptyLayer(True, "구역계 레이어 선택")
            except TypeError:
                self.zone_combo.setAllowEmptyLayer(True)
            self.zone_combo.setLayer(None)
        if self.load_cadastral_button is None:
            self.progress.setValue(0)
            return
        self.load_cadastral_button.setText("API")
        self.load_cadastral_button.setFixedWidth(34)
        self.load_cadastral_button.setFixedHeight(self.detect_layer_button.sizeHint().height())
        self.load_cadastral_button.setStyleSheet(
            "QPushButton { font-weight: 700; font-size: 8pt; color: rgb(42, 120, 214); padding: 0px;"
            " background-color: rgb(253, 253, 253); border: 1px solid rgb(173, 173, 173); border-radius: 2px; }"
            "QPushButton:hover { background-color: rgb(229, 241, 251); border-color: rgb(0, 120, 215); }"
            "QPushButton:pressed { background-color: rgb(204, 228, 247); }"
            "QPushButton:disabled { color: rgb(160, 160, 160); }"
        )
        self.progress.setValue(0)

    def source(self):
        return self.source_combo.currentData() or SOURCE_REGISTER

    def _on_source_changed(self, *_args):
        QgsSettings().setValue(SETTINGS_SOURCE, self.source())

    def _input_widgets(self):
        widgets = [
            self.source_combo, self.layer_combo, self.detect_layer_button, self.load_cadastral_button,
            self.pnu_combo, self.detect_pnu_button, self.radio_selected, self.radio_extent,
            self.radio_zone, self.zone_combo,
        ]
        return [widget for widget in widgets if widget is not None]

    def zone_range(self):
        return self.radio_zone is not None and self.radio_zone.isChecked()

    def _apply_range_ui(self):
        if self.zone_combo is not None and not self._running:
            self.zone_combo.setEnabled(self.zone_range())

    def _zone(self):
        from .zone_report_file import zone_geometry

        layer = self.zone_combo.currentLayer() if self.zone_combo is not None else None
        if layer is None:
            return None, "조회할 구역계(면) 레이어를 골라 주세요."
        if not layer.crs().isValid():
            return None, f"'{layer.name()}' 레이어의 좌표계가 정해져 있지 않습니다."
        zone, _count = zone_geometry(layer)
        if zone is None or zone.isEmpty():
            return None, f"'{layer.name()}' 레이어에 도형이 없습니다."
        return (zone, layer.crs(), layer.name()), None

    def _set_status(self, text, color=None):
        from .error_text import humanize_status

        self.status.setText(humanize_status(text))
        self.status.setStyleSheet(f"color: {color or COLOR_HINT};")

    @staticmethod
    def _cadastral_layers():
        keywords = JibunExportTabController.CADASTRAL_LAYER_KEYWORDS
        layers = []
        for tree_layer in QgsProject.instance().layerTreeRoot().findLayers():
            layer = tree_layer.layer()
            if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
                continue
            if layer.geometryType() != QgsWkbTypes.PolygonGeometry:
                continue
            if any(keyword in layer.name().casefold() for keyword in keywords):
                layers.append(layer)
        return layers

    def detect_layer(self):
        layers = self._cadastral_layers()
        if not layers:
            self._set_status("이름에 지적도·지적·연속지적도·CONT_LDREG가 들어간 폴리곤 레이어가 없습니다. "
                             "레이어 칸에서 '현재화면 VWorld API 지적 불러오기'를 고르고 조회하세요.", COLOR_WARN)
            return None
        current = self.layer_combo.currentLayer()
        chosen = layers[(layers.index(current) + 1) % len(layers)] if current in layers else layers[0]
        if chosen is current:
            self._on_layer_changed(chosen)
        else:
            self.layer_combo.setLayer(chosen)
        self._set_status(f"지적도 레이어 자동감지 {layers.index(chosen) + 1}/{len(layers)}: '{chosen.name()}'", COLOR_OK)
        return chosen

    def _on_layer_changed(self, layer):
        self.pnu_combo.setLayer(layer)
        if layer is not None:
            self.detect_pnu_field(silent=True)

    def detect_pnu_field(self, silent=False):
        layer = self.layer_combo.currentLayer()
        if layer is None:
            return None
        candidates = {name.casefold() for name in JibunExportTabController.PNU_FIELD_CANDIDATES}
        found = next((field.name() for field in layer.fields() if field.name().casefold() in candidates), None)
        if found is None:
            request = QgsFeatureRequest()
            request.setLimit(PNU_SAMPLE)
            features = list(layer.getFeatures(request))
            best_ratio = 0.0
            for field in layer.fields():
                values = [feature[field.name()] for feature in features]
                values = [value for value in values if value is not None and str(value) not in ("", "NULL")]
                if not values:
                    continue
                ratio = sum(1 for value in values if normalize_pnu(value)) / len(values)
                if ratio >= 0.8 and ratio > best_ratio:
                    found, best_ratio = field.name(), ratio
        if found:
            self.pnu_combo.setField(found)
            if not silent:
                self._set_status(f"PNU 필드 자동감지: '{found}'", COLOR_OK)
        elif not silent:
            self._set_status("PNU(19자리 필지고유번호) 필드를 찾지 못했습니다. 직접 골라 주세요.", COLOR_WARN)
        return found

    def _ask_load_cadastral(self):
        answer = QtWidgets.QMessageBox.question(
            self.dock, "연속지적도 불러오기", "현재화면의 지적도를 Vworld api로 불러오시겠습니까?")
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        layer = self._load_cadastral()
        if layer is not None:
            self._set_status(f"연속지적도 {layer.featureCount():,}필지를 불러와 선택했습니다. "
                             "조회할 필지를 선택하거나 '현재화면 필지'를 고르세요.", COLOR_OK)

    def _load_cadastral(self):
        spatial = getattr(self.dock, "spatial_tools_controller", None)
        if spatial is None:
            self._set_status("지적도 도구 탭을 찾지 못했습니다.", COLOR_WARN)
            return None
        layer = spatial.load_vworld_cadastral()
        if layer is None:
            self._set_status("연속지적도를 불러오지 않았습니다. (지적도 도구 탭 상태 글 참고)", COLOR_WARN)
            return None
        self.layer_combo.setLayer(layer)
        return layer

    def _load_zone_cadastral(self):
        picked, reason = self._zone()
        if picked is None:
            self._set_status(reason, COLOR_WARN)
            return None
        spatial = getattr(self.dock, "spatial_tools_controller", None)
        if spatial is None:
            self._set_status("지적도 도구 탭을 찾지 못했습니다.", COLOR_WARN)
            return None
        layer = spatial.load_zone_cadastral(*picked)
        if layer is None:
            self._set_status("연속지적도를 불러오지 않았습니다. (지적도 도구 탭 상태 글 참고)", COLOR_WARN)
            return None
        self.layer_combo.setLayer(layer)
        return layer

    def _layer_or_api(self):
        layer = self.layer_combo.currentLayer()
        if layer is None and self.layer_combo.currentText() == API_LAYER_ITEM:
            if self.zone_range():
                layer = self._load_zone_cadastral()
                return layer, True
            layer = self._load_cadastral()
            if layer is None:
                return None, True
            if self.radio_selected.isChecked():
                self.radio_extent.setChecked(True)
        return layer, False

    def _target_parcels(self, layer, pnu_field, with_geometry=False):
        zone_engine = None
        if self.radio_selected.isChecked():
            features = layer.getSelectedFeatures()
        elif self.zone_range():
            picked, _reason = self._zone()
            zone = QgsGeometry(picked[0])
            zone.transform(QgsCoordinateTransform(picked[1], layer.crs(), QgsProject.instance()))
            zone_engine = QgsGeometry.createGeometryEngine(zone.constGet())
            zone_engine.prepareGeometry()
            features = layer.getFeatures(QgsFeatureRequest().setFilterRect(zone.boundingBox()))
        else:
            canvas = self.iface.mapCanvas()
            transform = QgsCoordinateTransform(
                canvas.mapSettings().destinationCrs(), layer.crs(), QgsProject.instance())
            rect = transform.transformBoundingBox(canvas.extent())
            features = layer.getFeatures(QgsFeatureRequest().setFilterRect(rect))
        parcels, invalid, count = {}, 0, 0
        for feature in features:
            if zone_engine is not None and not zone_engine.intersects(feature.geometry().constGet()):
                continue
            count += 1
            pnu = normalize_pnu(feature[pnu_field])
            if not pnu or not api.split_pnu(pnu):
                invalid += 1
                continue
            if not with_geometry:
                parcels[pnu] = None
                continue
            geometry = QgsGeometry(feature.geometry())
            if pnu in parcels and parcels[pnu] is not None:
                geometry = parcels[pnu].combine(geometry)
            parcels[pnu] = geometry
        return parcels, invalid, count

    def _previous_layers(self, layer, source):
        profile = PROFILES[source]
        project = QgsProject.instance()
        table = project.mapLayer(str(layer.customProperty(profile["table_prop"], "") or ""))
        join = project.mapLayer(str(layer.customProperty(profile["join_prop"], "") or ""))
        return table, join

    def _cached_pnus(self, layer):
        _table, join = self._previous_layers(layer, SOURCE_REGISTER)
        return {row["PNU"] for row in _read_rows(join) if row.get("조회결과") != api.RESULT_ERROR}

    def start(self):
        if self._running:
            return
        if self.zone_range():
            _picked, reason = self._zone()
            if reason:
                self._set_status(reason, COLOR_WARN)
                return
        layer, tried_api = self._layer_or_api()
        if layer is None:
            if not tried_api:
                self._set_status("지적도 레이어를 고르세요(없으면 목록 맨 아래 'VWorld API 지적 불러오기').",
                                 COLOR_WARN)
            return
        pnu_field = self.pnu_combo.currentField()
        if not pnu_field:
            self._set_status("PNU 필드를 고르세요.", COLOR_WARN)
            return
        source = self.source()
        key = self._key(source)
        if not key:
            if source == SOURCE_REGISTER:
                self._set_status("설정 탭에 공공데이터포털 인증키를 넣어 주세요"
                                 "(data.go.kr '국토교통부_건축HUB_건축물대장정보 서비스' 활용신청).", COLOR_WARN)
            else:
                self._set_status("설정 탭에 VWorld API 인증키를 넣어 주세요.", COLOR_WARN)
            return
        parcels, invalid, count = self._target_parcels(layer, pnu_field, with_geometry=source == SOURCE_VWORLD)
        if count == 0:
            if self.radio_selected.isChecked():
                self._set_status(f"'{layer.name()}' 에서 선택한 필지가 없습니다. 필지를 선택하거나 '현재화면 필지'를 고르세요.",
                                 COLOR_WARN)
            elif self.zone_range():
                self._set_status(f"'{layer.name()}' 에서 구역계에 걸친 필지가 없습니다.", COLOR_WARN)
            else:
                self._set_status("지금 화면 안에 필지가 없습니다.", COLOR_WARN)
            return
        if not parcels:
            self._set_status(f"'{pnu_field}' 에서 19자리 PNU를 찾지 못했습니다.", COLOR_WARN)
            return
        if source == SOURCE_REGISTER:
            self._start_register(layer, pnu_field, key, set(parcels), invalid)
        else:
            self._start_vworld(layer, pnu_field, key, parcels, invalid)

    def _key(self, source):
        if source == SOURCE_REGISTER:
            edit = getattr(self.dock, "input_datagokr_key", None)
            return api.normalize_key(edit.text() if edit is not None else "")
        edit = getattr(self.dock, "input_API", None)
        return edit.text().strip() if edit is not None else ""

    def _begin(self, running, text, target, args):
        self._running = running
        self._cancel.clear()
        lock_widgets(self._input_widgets(), True, keep=self.run_button)
        self.toggle.set_running(True)
        self.progress.setValue(0)
        self._set_status(text)
        threading.Thread(target=target, args=args, daemon=True).start()

    def _start_register(self, layer, pnu_field, key, pnus, invalid):
        cached = self._cached_pnus(layer) & pnus
        to_query = sorted(pnus - cached)
        if not to_query:
            self._apply_register(layer, pnu_field, {}, {}, set())
            self._set_status(f"{len(pnus):,}필지 모두 이미 조회했습니다(호출 안 함). ●건축물대장 표를 확인하세요.", COLOR_OK)
            return
        if len(to_query) > CONFIRM_OVER:
            dongs = len({pnu[:10] for pnu in to_query})
            answer = QtWidgets.QMessageBox.question(
                self.dock, "건축물대장 조회",
                f"{len(to_query):,}필지(법정동 {dongs:,}개)를 조회합니다.\n"
                + (f"이미 조회한 {len(cached):,}필지는 건너뜁니다.\n" if cached else "")
                + "법정동마다 '동 전체 받기'와 '필지별' 중 호출이 적은 쪽을 고르지만, "
                "공공데이터포털 하루 호출 한도를 함께 씁니다. 계속할까요?")
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        running = {"source": SOURCE_REGISTER, "layer": layer, "pnu_field": pnu_field,
                   "skipped": len(cached), "invalid": invalid}
        self._begin(running, f"건축물대장 조회 준비 중... {len(to_query):,}필지",
                    self._register_worker, (key, to_query))

    def _start_vworld(self, layer, pnu_field, key, parcels, invalid):
        extent = QgsRectangle()
        extent.setNull()
        for geometry in parcels.values():
            extent.combineExtentWith(geometry.boundingBox())
        to_wgs = QgsCoordinateTransform(layer.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
        box = to_wgs.transformBoundingBox(extent)
        running = {"source": SOURCE_VWORLD, "layer": layer, "pnu_field": pnu_field,
                   "parcels": parcels, "invalid": invalid}
        self._begin(running, f"VWorld 건축물정보 받는 중... 대상 {len(parcels):,}필지",
                    self._vworld_worker,
                    (key, (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum())))

    def cancel(self):
        if self._running:
            self._cancel.set()
            self._set_status("취소 중... 보내 둔 요청이 끝나면 멈춥니다.", COLOR_WARN)

    def _register_worker(self, key, pnus):
        def progress(stage, done, total, received):
            self._bridge.progress.emit(stage, done, total, received)

        try:
            from .elevation_analysis_file import default_data_root

            cache_dir = os.path.join(default_data_root(), api.CACHE_FOLDER_NAME)
            results, errors, stats = api.fetch_many_cached(key, pnus, cache_dir, self._cancel, progress)
            outcome = {"results": results, "errors": errors, "stats": stats}
        except api.BuildingRegisterCancelled as stop:
            results, errors = stop.partial
            outcome = {"results": results, "errors": errors, "stats": stop.stats, "cancelled": True}
        except api.BuildingRegisterError as error:
            results, errors = error.partial
            outcome = {"results": results, "errors": errors, "stats": error.stats, "fatal": str(error)}
        except Exception as error:
            outcome = {"results": {}, "errors": {}, "stats": {}, "fatal": f"건축물대장 조회 오류: {error}"}
        self._bridge.finished.emit(outcome)

    def _vworld_worker(self, key, box):
        def progress(done, total, received):
            self._bridge.progress.emit("vworld", done, total, received)

        try:
            outcome = {"features": vapi.fetch_buildings(key, box, self._cancel, progress)}
        except vapi.VworldBuildingCancelled:
            outcome = {"cancelled": True}
        except vapi.VworldBuildingError as error:
            outcome = {"fatal": str(error)}
        except Exception as error:
            outcome = {"fatal": f"VWorld 건축물정보 받기 오류: {error}"}
        self._bridge.finished.emit(outcome)

    def _on_progress(self, stage, done, total, received):
        if not self._running or self._cancel.is_set():
            return
        self.progress.setValue(int(done * 100 / max(1, total)))
        if stage == "count":
            self._set_status(f"법정동 건물 수 확인 중... {done:,}/{total:,}동")
        elif stage == "fetch":
            self._set_status(f"건축물대장 받는 중... {done:,}/{total:,}번 호출 · 받은 대장 {received:,}건")
        else:
            self._set_status(f"VWorld 건축물정보 받는 중... {done:,}/{total:,}쪽 · {received:,}동")

    def _on_finished(self, outcome):
        running = self._running
        self._running = None
        lock_widgets(self._input_widgets(), False)
        self._apply_range_ui()
        self.toggle.set_running(False)
        if running is None:
            return
        if running["source"] == SOURCE_REGISTER:
            self._finish_register(running, outcome)
        else:
            self._finish_vworld(running, outcome)

    def _finish_register(self, running, outcome):
        layer = running["layer"]
        results, errors = outcome["results"], outcome["errors"]
        answered = set(results) | set(errors)
        counts = None
        try:
            if answered:
                counts = self._apply_register(layer, running["pnu_field"], results, errors, answered)
        except Exception as error:
            self._set_status(f"결과를 레이어로 만들지 못했습니다: {error}", COLOR_WARN)
            return
        if not (outcome.get("cancelled") or outcome.get("fatal")):
            self.progress.setValue(100)

        parts = []
        if counts:
            found, empty, buildings = counts
            parts.append(f"{len(answered):,}필지 조회 · 건물 {buildings:,}동(건물 있는 필지 {found:,} · 없는 필지 {empty:,})")
        stats = outcome.get("stats") or {}
        if stats.get("calls"):
            parts.append(f"호출 {stats['calls']:,}번(동 전체 {stats.get('bulk_dongs', 0):,}동 · "
                         f"필지별 {stats.get('single_parcels', 0):,}필지)")
        if errors:
            parts.append(f"오류 {len(errors):,}필지(다음에 다시 조회)")
        if running["skipped"]:
            parts.append(f"이미 조회한 {running['skipped']:,}필지 건너뜀")
        if running["invalid"]:
            parts.append(f"PNU 없는 {running['invalid']:,}필지 제외")
        summary = " · ".join(parts)
        if outcome.get("fatal"):
            self._set_status(outcome["fatal"] + (f" (멈추기 전 결과는 저장: {summary})" if summary else ""), COLOR_WARN)
        elif outcome.get("cancelled"):
            self._set_status("취소했습니다." + (f" 받은 결과는 저장: {summary}" if summary else ""), COLOR_WARN)
        else:
            self._set_status(summary + " → ●건축물대장 표 · 지적도 '대장_' 필드", COLOR_OK)
        if errors:
            sample = next(iter(errors.values()))
            print(f"[건축물대장] 오류 {len(errors)}필지 예: {sample}")

    def _finish_vworld(self, running, outcome):
        if outcome.get("fatal"):
            self._set_status(outcome["fatal"], COLOR_WARN)
            return
        if outcome.get("cancelled"):
            self._set_status("취소했습니다(범위가 덜 채워진 결과는 쓰지 않음).", COLOR_WARN)
            return
        layer = running["layer"]
        parcels = running["parcels"]
        try:
            to_layer = QgsCoordinateTransform(
                QgsCoordinateReferenceSystem("EPSG:4326"), layer.crs(), QgsProject.instance())
            buildings = []
            for feature in outcome["features"]:
                geometry = geojson_to_geometry(feature.get("geometry"))
                if geometry is None:
                    continue
                geometry.transform(to_layer)
                buildings.append((geometry, feature))
            assigned = assign_to_parcels(buildings, list(parcels.items()))
            counts = self._apply_vworld(layer, running["pnu_field"], parcels, assigned)
        except Exception as error:
            self._set_status(f"결과를 레이어로 만들지 못했습니다: {error}", COLOR_WARN)
            return
        self.progress.setValue(100)
        found, empty, count = counts
        parts = [f"{len(parcels):,}필지 · 건물 {count:,}동(건물 있는 필지 {found:,} · 없는 필지 {empty:,})",
                 f"받은 건물 {len(outcome['features']):,}동 중 대상 필지 밖 {len(outcome['features']) - count:,}동 제외"]
        if running["invalid"]:
            parts.append(f"PNU 없는 {running['invalid']:,}필지 제외")
        self._set_status(" · ".join(parts) + " → ●건축물대장 VWorld 건축물정보 · 지적도 '통합_' 필드", COLOR_OK)

    def _apply_register(self, layer, pnu_field, results, errors, answered):
        rows_by_pnu, summaries = {}, {}
        found = empty = buildings = 0
        for pnu in answered:
            if pnu in errors:
                rows_by_pnu[pnu] = []
                summaries[pnu] = api.summarize(pnu, [], error=errors[pnu])
                continue
            rows = [api.building_row(pnu, item) for item in results.get(pnu, [])]
            rows_by_pnu[pnu] = rows
            summaries[pnu] = api.summarize(pnu, rows)
            buildings += len(rows)
            if rows:
                found += 1
            else:
                empty += 1
        self._apply(layer, pnu_field, SOURCE_REGISTER, answered, rows_by_pnu, summaries)
        return found, empty, buildings

    def _apply_vworld(self, layer, pnu_field, parcels, assigned):
        rows_by_pnu = {pnu: [] for pnu in parcels}
        for pnu, geometry, feature in assigned:
            row = vapi.building_row(feature, pnu)
            row["_geom"] = geometry
            rows_by_pnu[pnu].append(row)
        summaries = {pnu: api.summarize(pnu, rows) for pnu, rows in rows_by_pnu.items()}
        found = sum(1 for rows in rows_by_pnu.values() if rows)
        self._apply(layer, pnu_field, SOURCE_VWORLD, set(parcels), rows_by_pnu, summaries)
        return found, len(parcels) - found, len(assigned)

    def _apply(self, layer, pnu_field, source, answered, rows_by_pnu, summaries):
        profile = PROFILES[source]
        project = QgsProject.instance()
        old_table, old_join = self._previous_layers(layer, source)

        table_rows = [row for row in _read_rows(old_table) if row["PNU"] not in answered]
        summary_rows = [row for row in _read_rows(old_join) if row["PNU"] not in answered]
        for pnu in answered:
            table_rows.extend(rows_by_pnu.get(pnu, []))
            summary_rows.append(summaries[pnu])
        table_rows.sort(key=lambda row: (row["PNU"], str(row.get("대장종류") or ""), str(row.get("동명") or "")))
        summary_rows.sort(key=lambda row: row["PNU"])

        table = old_table
        if table is None:
            crs = layer.crs() if profile["geometry"] else None
            table = _new_layer(profile["table_title"].format(layer.name()), profile["table_spec"], crs)
            project.addMapLayer(table, False)
            root = project.layerTreeRoot()
            group = root.findGroup(GROUP_NAME) or root.insertGroup(0, GROUP_NAME)
            group.insertLayer(0, table)
            layer.setCustomProperty(profile["table_prop"], table.id())
        _write_rows(table, profile["table_spec"], table_rows)

        join = old_join
        if join is None:
            join = _new_layer(profile["join_title"].format(layer.name()), api.SUMMARY_FIELDS)
            join.setCustomProperty("k_auto/building_join_for", layer.id())
            project.addMapLayer(join, False)
            layer.setCustomProperty(profile["join_prop"], join.id())
        _write_rows(join, api.SUMMARY_FIELDS, summary_rows)
        self._attach_join(layer, pnu_field, join, profile["prefix"])

    def _attach_join(self, layer, pnu_field, join, prefix):
        layer.removeJoin(join.id())
        info = QgsVectorLayerJoinInfo()
        info.setJoinLayer(join)
        info.setJoinFieldName("PNU")
        info.setTargetFieldName(pnu_field)
        info.setPrefix(prefix)
        info.setJoinFieldNamesSubset([name for name, _kind in api.SUMMARY_FIELDS if name != "PNU"])
        info.setUsingMemoryCache(True)
        if not layer.addJoin(info):
            raise RuntimeError("요약 결과를 지적도 레이어에 조인하지 못했습니다.")
        layer.updateFields()
        layer.triggerRepaint()
        if self.layer_combo.currentLayer() is layer:
            self.pnu_combo.setField(pnu_field)
        classify = getattr(self.dock, "building_classify_controller", None)
        if classify is not None:
            classify.refresh_fields()


def setup_building_register_tab(iface, dock_widget):
    if getattr(dock_widget, "btn_building_run", None) is None:
        return None
    return BuildingRegisterController(iface, dock_widget)
