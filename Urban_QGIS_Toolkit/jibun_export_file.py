
import os
import re
import tempfile

from qgis.PyQt import QtCore, QtGui, QtWidgets
from qgis.core import (
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsExpression,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFieldProxyModel,
    QgsMapLayerProxyModel,
    QgsProcessing,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProcessingFeedback,
    QgsProject,
    QgsRendererCategory,
    QgsSymbol,
    QgsVectorLayer,
    QgsVectorLayerJoinInfo,
    QgsWkbTypes,
)

from .elevation_analysis_file import (
    browse_start_folder,
    connect_home_path_placeholder,
    connect_project_location_changed,
    default_data_root,
    disconnect_project_location_changed,
    setup_elevation_analysis,
)
from . import download_registry as registry
from . import download_toggle
from .download_toggle import DownloadToggle, lock_widgets
from .vworld_login import cancel_download_task
from .download_progress_file import DownloadWatcher
from .range_select import RANGE_CANVAS, RangeSelector

CADASTRAL_REGISTRY_KIND = "연속지적도"
AREA_MARGIN = 200
AREA_ACTION_TEXT = "다운로드·불러오기"
AREA_CONFIRM_DISTRICTS = 3
from . import continuous_theme_file as theme_module
from .jibun_export_algorithm import JibunLabelDxfAlgorithm
from .Kras_api_file import show_map_Vworld_2Dapi
from .Kras_api_file import api_save_folder, unique_shp_path
from .wheel_guard import block_wheel
from .landprice_file import LandPriceController
from .owner_classification_file import (
    aggregate_possession_records,
    classify_owner_value,
    fetch_possession_records,
    normalize_pnu,
    plan_pnu_queries,
)


def merge_shapefiles(paths, output_path):
    from osgeo import gdal

    if os.path.isfile(output_path):
        return output_path
    work_path = output_path + ".작업중.gpkg"
    if os.path.exists(work_path):
        os.remove(work_path)
    for number, path in enumerate(paths):
        options = gdal.VectorTranslateOptions(
            format="GPKG",
            layerName="cadastral",
            accessMode=None if number == 0 else "append",
            geometryType="PROMOTE_TO_MULTI",
        )
        result = gdal.VectorTranslate(work_path, path, options=options)
        if result is None:
            raise RuntimeError(gdal.GetLastErrorMsg() or f"합치기 실패: {os.path.basename(path)}")
        result = None
    os.replace(work_path, output_path)
    return output_path


class DockProcessingFeedback(QgsProcessingFeedback):

    def __init__(self, progress_bar, status_label):
        super().__init__()
        self.progress_bar = progress_bar
        self.status_label = status_label

    def setProgress(self, progress):
        super().setProgress(progress)
        value = int(progress)
        self.progress_bar.setValue(value)
        self.status_label.setText(f"필지 계산 중... {value}%")
        QtWidgets.QApplication.processEvents()

    def pushInfo(self, info):
        super().pushInfo(info)
        print(f"[지번 내보내기] {info}")

    def reportError(self, error, fatalError=False):
        super().reportError(error, fatalError)
        print(f"[지번 내보내기 오류] {error}")


class JibunExportTabController(QtCore.QObject):

    JIMOK_ORDER = (
        "전", "답", "과", "목", "임", "광", "염", "대", "장", "학",
        "차", "주", "창", "도", "철", "제", "천", "구", "유", "양",
        "수", "공", "체", "원", "종", "사", "묘", "잡",
    )
    JIMOK_COLORS = (
        "#FFFB7B",
        "#C9FF53",
        "#FF8888",
        "#666600",
        "#0A9600",
        "#CC55AA",
        "#FF0044",
        "#FFBBF0",
        "#A500FF",
        "#00BAFF",
        "#646464",
        "#FF7C35",
        "#EA50FF",
        "#B1B1B1",
        "#553399",
        "#773300",
        "#00FFFA",
        "#5BAAFF",
        "#FFDC7D",
        "#0055FF",
        "#005588",
        "#6EE65A",
        "#B7DBEA",
        "#FF0088",
        "#FF00D2",
        "#990044",
        "#55AA77",
        "#FFFF7D",
    )
    JIMOK_COLOR_BY_VALUE = dict(zip(JIMOK_ORDER, JIMOK_COLORS))
    JIMOK_FULL_NAMES = (
        "전", "답", "과수원", "목장용지", "임야", "광천지", "염전", "대",
        "공장용지", "학교용지", "주차장", "주유소용지", "창고용지", "도로",
        "철도용지", "제방", "하천", "구거", "유지", "양어장", "수도용지",
        "공원", "체육용지", "유원지", "종교용지", "사적지", "묘지", "잡종지",
    )
    JIMOK_FULL_NAME_BY_CODE = dict(zip(JIMOK_ORDER, JIMOK_FULL_NAMES))
    JIMOK_CODE_BY_FULL_NAME = dict(zip(JIMOK_FULL_NAMES, JIMOK_ORDER))
    JIMOK_NAME_FIELD = "지목"
    JIBUN_FIELD_CANDIDATES = ("jibun", "지번")
    JIMOK_FIELD_CANDIDATES = ("jimok", "지목", "jimok_nm", "지목명")
    PNU_FIELD_CANDIDATES = ("pnu", "고유번호", "필지고유번호")
    OWNER_FIELD_CANDIDATES = (
        "소유_소유대분류",
        "소유_소유구분",
        "소유대분류",
        "소유자",
        "소유자구분",
        "소유자구분명",
        "소유구분",
        "소유구분명",
        "소유",
        "posesn_se_code_nm",
        "posesnSeCodeNm",
    )
    OWNER_COLORS = {
        "사유지": "#FF8000",
        "국유지": "#7DFFFF",
        "공유지": "#00FF00",
        "혼합": "#B07CFF",
        "미분류": "#A5A5A5",
        "조회없음": "#E6E6E6",
    }

    def __init__(self, iface, dock_widget, plugin_dir):
        super().__init__(dock_widget)
        self.iface = iface
        self.dock_widget = dock_widget
        self.plugin_dir = plugin_dir
        self._bind_ui()
        self.landprice_controller = LandPriceController(self)
        self._connect_signals()
        self._on_layer_changed(self.layer_combo.currentLayer())

    def _bind_ui(self):
        dock = self.dock_widget
        self.tab = dock.tab_spatial_tools
        self.load_cadastral_button = getattr(dock, "btn_jibun_load_cadastral", None)
        self.layer_combo = dock.combo_jibun_layer
        self.detect_layer_button = dock.btn_jibun_detect_layer
        self.jibun_tool_tabs = dock.tabs_jibun_tools
        self._tab_wheel_guard = block_wheel(self, [self.jibun_tool_tabs.tabBar()])

        self.field_combo = dock.combo_jibun_field
        self.dxf_path = dock.input_jibun_dxf_path
        self.dxf_browse = dock.btn_jibun_dxf_browse
        self.save_points = dock.cb_jibun_save_points
        self.point_path = dock.input_jibun_point_path
        self.point_browse = dock.btn_jibun_point_browse
        self.point_path_row = dock.widget_jibun_point_row
        self.advanced_toggle = dock.btn_jibun_advanced
        self.advanced_widget = dock.widget_jibun_advanced
        self.width_pad = dock.spin_jibun_width_pad
        self.floor_height = dock.spin_jibun_floor_height
        self.pole_tolerance_min = dock.spin_jibun_pole_tolerance_min
        self.pole_tolerance_ratio = dock.spin_jibun_pole_tolerance_ratio
        self.binary_steps = dock.spin_jibun_binary_steps
        self.dxf_height_factor = dock.spin_jibun_dxf_height_factor
        self.fallback_height = dock.spin_jibun_fallback_height
        self.run_button = dock.btn_jibun_export
        self.source_label_button = dock.btn_jibun_label_source

        self.jimok_field_combo = dock.combo_jimok_field
        self.jimok_source_label = dock.label_jimok_source
        self.jimok_style_button = dock.btn_jimok_categorize

        self.owner_field_combo = dock.combo_owner_field
        self.pnu_field_combo = dock.combo_owner_pnu_field
        self.owner_source_label = dock.label_owner_source
        self.owner_style_button = dock.btn_owner_categorize

        self.download_province_combo = dock.combo_jibun_province
        self.download_district_combo = dock.combo_jibun_district
        self.download_crs_combo = dock.combo_jibun_crs
        self.download_root_edit = dock.input_jibun_download_root
        self.download_root_browse = dock.btn_jibun_download_root_browse
        self.download_button = dock.btn_jibun_download_cadastral
        self.check_button = dock.btn_jibun_check_update
        self.load_local_button = getattr(dock, "btn_jibun_load_local", None)
        self.load_checkbox = dock.cb_jibun_load_qgis
        self._download_mode = None

        self.progress = dock.progress_jibun_export
        self.status = dock.label_jibun_status
        self.download_progress = dock.progress_jibun_download
        self.download_status = dock.label_jibun_download_status
        self._watcher = DownloadWatcher(None, self.download_status.setText, self.download_progress.setValue)
        self.range_selector = RangeSelector(self, dock, "jibun", "khg_plugin/jibun_range", iface=self.iface)

        self.layer_combo.setFilters(QgsMapLayerProxyModel.PolygonLayer)
        self.layer_combo.setShowCrs(True)
        self.field_combo.setFilters(QgsFieldProxyModel.String)
        for combo in (
            self.jimok_field_combo,
            self.owner_field_combo,
            self.pnu_field_combo,
        ):
            combo.setAllowEmptyFieldName(True)

        folder_icon = QgsApplication.getThemeIcon("mActionFileOpen.svg")
        for browse_button in (self.dxf_browse, self.point_browse, self.download_root_browse):
            browse_button.setIcon(folder_icon)

        self.field_detect_buttons = {
            "jibun": dock.btn_detect_jibun_field,
            "jimok": dock.btn_detect_jimok_field,
            "pnu": dock.btn_detect_pnu_field,
            "owner": dock.btn_detect_owner_field,
        }
        refresh_icon = QgsApplication.getThemeIcon("mActionRefresh.svg")
        self.detect_layer_button.setIcon(refresh_icon)
        self.layer_combo.setAdditionalItems([self.API_LAYER_ITEM])
        for detect_button in self.field_detect_buttons.values():
            detect_button.setIcon(refresh_icon)

        self.download_province_combo.clear()
        for province in theme_module.PROVINCES:
            self.download_province_combo.addItem(province[0], province)
        self.download_province_combo.setCurrentIndex(
            max(0, self.download_province_combo.findText("경기도"))
        )
        self.download_crs_combo.clear()
        for code, full_name in (
            ("5174", "Bessel 중부원점 (EPSG:5174)"),
            ("5186", "GRS80 중부원점 (EPSG:5186)"),
        ):
            self.download_crs_combo.addItem(code, code)
            self.download_crs_combo.setItemData(
                self.download_crs_combo.count() - 1, full_name, QtCore.Qt.ItemDataRole.ToolTipRole
            )
        self._populate_download_districts()
        connect_home_path_placeholder(self.download_root_edit, default_data_root)

        self.advanced_widget.setVisible(False)

        self.elevation_controller = setup_elevation_analysis(self.iface, dock)

    def _connect_signals(self):
        if self.load_cadastral_button is not None:
            self.load_cadastral_button.clicked.connect(self._ask_load_vworld_cadastral)
        self.download_province_combo.currentIndexChanged.connect(self._populate_download_districts)
        self._download_task = None
        self._area = None
        self.download_toggle = DownloadToggle(
            self.download_button, self.primary_cadastral_action, self.cancel_cadastral_download
        )
        self.check_toggle = DownloadToggle(
            self.check_button, self.check_cadastral_update, self.cancel_cadastral_download, "확인"
        )
        if self.load_local_button is not None:
            self.load_local_button.clicked.connect(self.load_local_cadastral)
        self.download_province_combo.currentIndexChanged.connect(self.refresh_cadastral_action)
        self.download_district_combo.currentTextChanged.connect(self.refresh_cadastral_action)
        self.download_crs_combo.currentIndexChanged.connect(self.refresh_cadastral_action)
        self.download_root_edit.textChanged.connect(self.refresh_cadastral_action)
        self.range_selector.changed.connect(self.refresh_cadastral_action)
        self._district_timer = QtCore.QTimer(self)
        self._district_timer.setSingleShot(True)
        self._district_timer.setInterval(500)
        self._district_timer.timeout.connect(self._detect_area_district)
        self.range_selector.changed.connect(self._district_timer.start)
        if self.range_selector.available:
            self.range_selector.layer_combo.layerChanged.connect(lambda _layer: self._district_timer.start())
        if self.iface is not None:
            self.iface.mapCanvas().extentsChanged.connect(self._on_canvas_moved)
        connect_project_location_changed(self._on_project_location_changed)
        self.refresh_cadastral_action()
        self.download_root_browse.clicked.connect(self._choose_download_root)
        self.detect_layer_button.clicked.connect(self.detect_cadastral_layer)
        for role, detect_button in self.field_detect_buttons.items():
            detect_button.clicked.connect(
                lambda _checked=False, role=role: self.detect_single_field(role)
            )
        self.layer_combo.layerChanged.connect(self._on_layer_changed)
        self.dxf_browse.clicked.connect(self._choose_dxf_path)
        self.point_browse.clicked.connect(self._choose_point_path)
        self.save_points.toggled.connect(self.point_path_row.setEnabled)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        self.run_button.clicked.connect(self.run_export)
        self.source_label_button.clicked.connect(self.apply_labels_to_source)
        self.jimok_style_button.clicked.connect(self.apply_jimok_categorization)
        self.owner_style_button.clicked.connect(self.apply_owner_categorization)
        for combo in (
            self.field_combo,
            self.jimok_field_combo,
            self.owner_field_combo,
            self.pnu_field_combo,
        ):
            combo.fieldChanged.connect(self._refresh_classification_source_labels)

    CADASTRAL_2D_NAME = "연속지적도"
    API_LAYER_ITEM = "현재화면 VWorld API 지적 불러오기"
    CADASTRAL_GROUP_NAME = "토지이용"
    API_SAVE_FOLDER = "연속지적도API"
    LABEL_SAVE_FOLDER = "지번라벨"

    def _layer_or_api(self):
        layer = self.layer_combo.currentLayer()
        if layer is None and self.layer_combo.currentText() == self.API_LAYER_ITEM:
            layer = self.load_vworld_cadastral()
        return layer

    def _ask_load_vworld_cadastral(self):
        answer = QtWidgets.QMessageBox.question(
            self.dock_widget,
            "연속지적도 불러오기",
            "현재화면의 지적도를 Vworld api로 불러오시겠습니까?",
            QtWidgets.QMessageBox.StandardButton.Yes
            | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.Yes,
        )
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.load_vworld_cadastral()

    def load_vworld_cadastral(self):
        if self.load_cadastral_button is not None:
            self.load_cadastral_button.clearFocus()
            self.load_cadastral_button.setEnabled(False)
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        self.status.setText("VWorld 연속지적도를 불러오는 중...")
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        QtWidgets.QApplication.processEvents()
        try:
            layer = show_map_Vworld_2Dapi(
                self.iface,
                self.CADASTRAL_2D_NAME,
                self.dock_widget,
                add_to_API=False,
                save_folder=self.API_SAVE_FOLDER,
            )
        except Exception as error:
            self._show_error(f"연속지적도를 불러오지 못했습니다: {error}")
            return None
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            if self.load_cadastral_button is not None:
                self.load_cadastral_button.setEnabled(True)

        if layer is None:
            self.status.setText("연속지적도를 불러오지 않았습니다.")
            return None

        root = QgsProject.instance().layerTreeRoot()
        if root.findLayer(layer.id()) is None:
            group = root.findGroup(self.CADASTRAL_GROUP_NAME)
            if group is None:
                group = root.insertGroup(0, self.CADASTRAL_GROUP_NAME)
            group.addLayer(layer)

        self.layer_combo.setLayer(layer)
        self.status.setStyleSheet("color: rgb(22, 125, 72);")
        self.status.setText(
            f"연속지적도 {layer.featureCount():,}필지를 불러와 지적도 레이어로 선택했습니다."
        )
        return layer

    def _populate_download_districts(self, *_args):
        province = self.download_province_combo.currentData()
        current = self.download_district_combo.currentText()
        self.download_district_combo.blockSignals(True)
        self.download_district_combo.clear()
        if province:
            self.download_district_combo.addItems(theme_module.cadastral_district_names(province[4]))
        index = self.download_district_combo.findText(current)
        self.download_district_combo.setCurrentIndex(max(index, 0))
        self.download_district_combo.blockSignals(False)

    def _download_root(self):
        return (getattr(self, "_root_override", None) or self.download_root_edit.text().strip()
                or default_data_root())

    def _cadastral_jobs_at(self, root):
        saved, self._root_override = getattr(self, "_root_override", None), root
        try:
            job = self.cadastral_download_job(create=False)
        finally:
            self._root_override = saved
        return [job] if job else []

    def _choose_download_root(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self.dock_widget, "연속지적도 저장 폴더", browse_start_folder(self._download_root())
        )
        if path:
            self.download_root_edit.setText(os.path.normpath(path))

    def cadastral_download_job(self, create=False, province=None, district=None):
        if province is None:
            province = self.download_province_combo.currentData()
            district = self.download_district_combo.currentText().strip()
        crs = self.download_crs_combo.currentData() or "5174"
        if not province or not district:
            return None
        _display, folder_names, _theme_tokens, cadastral_tokens, _key = province
        folder = theme_module.resolve_cadastral_folder(
            self._download_root(), folder_names, district, create=create,
        )
        regex = theme_module.cadastral_filename_regex(crs, cadastral_tokens, district)
        return {
            "district": district,
            "dataset_id": theme_module.CADASTRAL_DATASETS[crs],
            "regex": regex,
            "folder": folder,
            "version_regex": theme_module.local_version_regex(regex, "연속지적도"),
            "root": self._download_root(),
            "province_key": province[0],
            "province": province,
        }

    def _set_download_busy(self, busy, mode="download"):
        self._download_mode = mode if busy else None
        started = None
        if busy:
            started = self.check_button if mode == "check" else self.download_button
        lock_widgets(
            (self.download_province_combo, self.download_district_combo,
             self.download_crs_combo, self.download_root_edit, self.download_root_browse,
             self.download_button, self.check_button, self.load_local_button, self.load_checkbox),
            busy, keep=started,
        )
        self.range_selector.apply_ui(busy)
        self.download_toggle.set_running(busy and mode == "download")
        self.check_toggle.set_running(busy and mode == "check")
        if busy:
            (self.download_button if mode == "check" else self.check_button).setEnabled(False)
        else:
            self.refresh_cadastral_action()

    def cadastral_local_state(self):
        job = self.cadastral_download_job(create=False)
        if job is None:
            return "none"
        return "all" if theme_module.local_versions(job["folder"], job["version_regex"]) else "none"

    def refresh_cadastral_action(self, *_args):
        busy = self._download_mode is not None
        area = self.range_selector.is_area()
        self.range_selector.apply_ui(busy)
        if not busy:
            for widget in (self.download_province_combo, self.download_district_combo, self.check_button,
                           self.load_checkbox):
                widget.setEnabled(not area)
            for widget in (self.download_crs_combo, self.download_root_edit, self.download_root_browse):
                widget.setEnabled(True)
        if area:
            self.download_toggle.start_text = AREA_ACTION_TEXT
            self.download_toggle.start_tooltip = ("고른 범위가 걸친 시군구 연속지적도 파일을 VWorld 에서 받아(받아 둔 파일은 그대로)\n"
                                                  "범위만 잘라 불러오고 지적도 레이어로 고릅니다.")
            if not self.download_toggle.running:
                self.download_button.setText(AREA_ACTION_TEXT)
                self.download_button.setToolTip(self.download_toggle.start_tooltip)
            return
        download_toggle.set_action_state(self.download_toggle, self.cadastral_local_state())

    def _on_canvas_moved(self):
        try:
            if self.range_selector.value() == RANGE_CANVAS:
                self._district_timer.start()
        except RuntimeError:
            try:
                self.iface.mapCanvas().extentsChanged.disconnect(self._on_canvas_moved)
            except (TypeError, RuntimeError):
                pass

    def _detect_area_district(self):
        if not self.range_selector.is_area() or self._download_mode is not None:
            return
        picked, _reason = self.range_selector.area()
        if picked is None:
            return
        try:
            region = self._district_at(*picked)
        except Exception as error:
            print(f"[지적도 도구] 시군구 감지 실패: {error}")
            return
        if region is None:
            return
        district = "세종시" if region["token"] == "세종" else region["name"]
        province_index = self.download_province_combo.findText(region["province"][0])
        if province_index < 0:
            return
        self.download_province_combo.setCurrentIndex(province_index)
        district_index = self.download_district_combo.findText(district)
        if district_index >= 0:
            self.download_district_combo.setCurrentIndex(district_index)

    def _district_at(self, geometry, crs, _name):
        from qgis.core import QgsGeometry, QgsRectangle

        from .Kras_api_file import _fetch_vworld_2d_pages
        from .zone_auto_file import (SIGG_CODE, WGS84, fetch_features, geometry_from_geojson,
                                     regions_from_codes, run_blocking)
        from .zone_report_file import transformed
        from .city_bbox_data import CITY_BBOX

        center = transformed(geometry.centroid(), crs, WGS84).asPoint()
        point = QgsGeometry.fromPointXY(center)
        edit = getattr(self.dock_widget, "input_API", None)
        key = edit.text().strip() if edit is not None else ""
        codes = []
        if key:
            box = QgsRectangle(center.x() - 1e-5, center.y() - 1e-5, center.x() + 1e-5, center.y() + 1e-5)
            try:
                features, _total = run_blocking(fetch_features, key, SIGG_CODE, box, _fetch_vworld_2d_pages)
            except Exception as error:
                print(f"[지적도 도구] 시군구 경계 조회 실패, 경계 사각형으로 대신함: {error}")
                features = []
            for feature in features:
                props = {str(k).lower(): v for k, v in (feature.get("properties") or {}).items()}
                if geometry_from_geojson(feature.get("geometry")).contains(point):
                    codes.append(str(props.get("sig_cd") or "").strip())
        if not codes:
            candidates = [code for code, (_sido, _name, xmin, ymin, xmax, ymax) in CITY_BBOX.items()
                          if xmin <= center.x() <= xmax and ymin <= center.y() <= ymax]

            def size(code):
                _sido, _name, xmin, ymin, xmax, ymax = CITY_BBOX[code]
                return (xmax - xmin) * (ymax - ymin)

            codes = sorted(candidates, key=size)[:1]
        regions = regions_from_codes(codes[:1])
        return regions[0] if regions else None

    def _on_project_location_changed(self, *_args):
        try:
            if not self.download_root_edit.text().strip():
                self.refresh_cadastral_action()
        except RuntimeError:
            disconnect_project_location_changed(self._on_project_location_changed)

    def primary_cadastral_action(self):
        if self.range_selector.is_area():
            self.load_area_cadastral()
        elif self.cadastral_local_state() == "all":
            self.load_local_cadastral()
        else:
            self.download_cadastral_shp()

    def load_area_cadastral(self):
        from qgis.core import QgsGeometry

        from .Kras_api_file import _fetch_vworld_2d_pages
        from .range_select import RANGE_ZONE, range_rect, range_text
        from .zone_auto_file import WGS84, WORK_CRS, regions_from_codes, run_blocking, zone_region_codes
        from .zone_report_file import transformed

        picked, reason = self.range_selector.area()
        if picked is None:
            self._warn(reason)
            return
        geometry, crs, name = picked
        zone = self.range_selector.value() == RANGE_ZONE
        rect = range_rect(geometry, crs, zone=zone)
        area_4326 = transformed(QgsGeometry.fromRect(rect), WORK_CRS, WGS84)
        label = f"{name} {range_text(zone)}" if zone else range_text(zone)
        self.download_status.setStyleSheet("color: rgb(85, 93, 109);")
        self.download_status.setText(f"{label}이(가) 걸친 시군구 찾는 중...")
        QtWidgets.QApplication.processEvents()
        edit = getattr(self.dock_widget, "input_API", None)
        key = edit.text().strip() if edit is not None else ""
        try:
            codes, _basis = run_blocking(zone_region_codes, area_4326, key, _fetch_vworld_2d_pages)
        except Exception as error:
            print(f"[지적도 도구] 시군구 찾기 실패: {error}")
            codes = []
        jobs = []
        for region in regions_from_codes(codes):
            district = "세종시" if region["token"] == "세종" else region["name"]
            job = self.cadastral_download_job(create=False, province=region["province"], district=district)
            if job is not None and all(other["district"] != district for other in jobs):
                jobs.append(job)
        if not jobs:
            self._show_download_error(f"{label}이(가) 걸친 시군구를 찾지 못했습니다(구역계 위치·좌표계 확인).")
            return
        names = ", ".join(job["district"] for job in jobs)
        if len(jobs) > AREA_CONFIRM_DISTRICTS:
            answer = QtWidgets.QMessageBox.question(
                self.dock_widget, "연속지적도 받기",
                f"범위가 시군구 {len(jobs)}곳에 걸칩니다({names}).\n"
                "받아 두지 않은 시군구 파일은 하나에 수십 MB 입니다. 계속할까요?",
            )
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                self.download_status.setText("받기를 그만두었습니다.")
                return
        self._area = {"name": name, "label": label, "rect": rect, "pending": list(jobs), "total": len(jobs),
                      "zips": [], "ready": False}
        self._set_download_busy(True)
        self.download_progress.setValue(0)
        print(f"[지적도 도구] {label} · 걸친 시군구: {names}")
        self._area_next()

    def _area_next(self):
        area = self._area
        try:
            while area["pending"]:
                job = area["pending"][0]
                versions = theme_module.local_versions(job["folder"], job["version_regex"])
                if not versions:
                    break
                area["pending"].pop(0)
                area["zips"].append((job, versions[0][2], "local"))
            if not area["pending"]:
                self._area_finish()
                return
            if not area["ready"]:
                if not theme_module.vworld_ready(self.iface, self.dock_widget, self._download_root()):
                    self._area_end("받기를 시작하지 못했습니다(브이월드 로그인 등 확인).", "rgb(180, 45, 45)")
                    return
                area["ready"] = True
            pending = area["pending"].pop(0)
            job = self.cadastral_download_job(create=True, province=pending["province"], district=pending["district"])
            count = area["total"] - len(area["pending"])
            self.download_status.setStyleSheet("color: rgb(85, 93, 109);")
            self.download_status.setText(f"연속지적도 {job['district']} 받는 중... ({count}/{area['total']} 시군구)")
            self._download_task = theme_module.vworld_download_matching_file(
                self.dock_widget, job["dataset_id"], job["regex"], job["folder"],
                save_name_builder=lambda filename, base_date: theme_module.labeled_filename(
                    filename, base_date, "연속지적도"),
                result_callback=lambda result, job=job: self._on_area_downloaded(result, job),
            )
            self._watcher.watch(self._download_task, self.download_status.text())
        except Exception as error:
            self._show_download_error(f"연속지적도를 받지 못했습니다: {error}")
            self._area_end()

    def _on_area_downloaded(self, result, job):
        status = result.get("status")
        if status == "cancelled":
            self._area_end(f"연속지적도 {job['district']} 다운로드를 취소했습니다.", "rgb(180, 45, 45)")
            return
        if status not in ("downloaded", "skipped"):
            reason = "VWorld 에 파일이 없습니다" if status == "not_found" else result.get("error", status)
            self._show_download_error(f"연속지적도 {job['district']}를 받지 못했습니다: {reason}")
            self._area_end()
            return
        registry.remember(CADASTRAL_REGISTRY_KIND, job["province_key"], job["root"])
        self._area["zips"].append((job, result["path"], status))
        self._area_next()

    def _area_finish(self):
        import hashlib

        from .farm_forest_file import clip_files_to_rect
        from .range_select import safe_name

        area = self._area
        try:
            self.download_toggle.set_running(False)
            self.download_button.clearFocus()
            self.download_button.setEnabled(False)
            rect = area["rect"]
            box = (round(rect.xMinimum()), round(rect.yMinimum()), round(rect.xMaximum()), round(rect.yMaximum()))
            tag = hashlib.md5(repr(box).encode()).hexdigest()[:6]
            clipped = []
            for job, zip_path, _status in area["zips"]:
                self.download_status.setText(f"연속지적도 {job['district']} 압축 푸는 중...")
                shp_paths = theme_module.run_without_freezing(theme_module.prepare_shapefiles, zip_path)
                self.download_status.setText(f"연속지적도 {job['district']} 범위로 자르는 중...")
                folder = os.path.join(job["folder"], f"범위_{safe_name(area['name'])}")
                clipped += theme_module.run_without_freezing(clip_files_to_rect, shp_paths, folder, box, tag)
            if not clipped:
                self._show_download_error(f"{area['label']} 안에 연속지적도 필지가 없습니다.")
                return
            path = clipped[0]
            if len(clipped) > 1:
                self.download_status.setText(f"시군구 {len(clipped)}곳 연속지적도를 합치는 중...")
                names = "|".join(sorted(os.path.basename(p) for p in clipped))
                merged = os.path.join(os.path.dirname(clipped[0]),
                                      f"연속지적도_합침_{hashlib.md5(names.encode()).hexdigest()[:6]}.gpkg")
                path = theme_module.run_without_freezing(merge_shapefiles, clipped, merged)
            layer = self._open_area_layer(path, f"연속지적도 ({area['label']})", area["zips"][0][0])
            if layer is None:
                self._show_download_error(f"잘라 낸 연속지적도를 열지 못했습니다: {path}")
                return
            self.layer_combo.setLayer(layer)
            notes = ", ".join(f"{job['district']}({'새로 받음' if status == 'downloaded' else '받아 둔 파일'})"
                              for job, _path, status in area["zips"])
            self._area_end(f"연속지적도 {layer.featureCount():,}필지({area['label']}) · {notes} · 지적도 레이어로 선택했습니다.",
                           "rgb(22, 125, 72)", progress=100)
        except Exception as error:
            self._show_download_error(f"연속지적도를 불러오지 못했습니다: {error}")
        finally:
            if self._area is not None:
                self._area_end()

    def _open_area_layer(self, path, name, job):
        project = QgsProject.instance()
        wanted = os.path.normcase(os.path.abspath(path))
        for layer in project.mapLayers().values():
            if os.path.normcase(os.path.abspath(layer.source().split("|")[0])) == wanted:
                return layer
        layer = QgsVectorLayer(path, name, "ogr")
        if not layer.isValid():
            return None
        root = project.layerTreeRoot()
        group_name = os.path.basename(job["folder"])
        group = root.findGroup(group_name) or root.insertGroup(0, group_name)
        project.addMapLayer(layer, False)
        group.addLayer(layer)
        return layer

    def _area_end(self, text=None, color=None, progress=0):
        self._area = None
        self._download_task = None
        if text:
            self.download_status.setStyleSheet(f"color: {color or 'rgb(85, 93, 109)'};")
            self.download_status.setText(text)
            self.download_progress.setValue(progress)
        self._set_download_busy(False)

    def load_zone_cadastral(self, zone, zone_crs, zone_name):
        edit = getattr(self.dock_widget, "input_API", None)
        key = edit.text().strip() if edit is not None else ""
        if not key:
            self._warn("설정 탭에 VWorld API 인증키를 넣어 주세요.")
            return None
        from qgis.core import QgsGeometry

        from .Kras_api_file import _fetch_vworld_2d_pages
        from .zone_auto_file import (OWNER_FIELD, WGS84, WORK_CRS, cadastral_layer, fetch_cadastral_features,
                                     run_blocking)
        from .zone_report_file import transformed

        from .range_select import range_rect, range_text

        rect = range_rect(zone, zone_crs, zone=True)
        area_4326 = transformed(QgsGeometry.fromRect(rect), WORK_CRS, WGS84)
        self._set_download_busy(True)
        self.download_toggle.set_running(False)
        self.download_button.clearFocus()
        self.download_button.setEnabled(False)
        self.download_progress.setValue(0)
        self.download_status.setStyleSheet("color: rgb(85, 93, 109);")
        self.download_status.setText(f"'{zone_name}' {range_text(True)} 연속지적도를 VWorld API 로 불러오는 중...")
        try:
            features = run_blocking(fetch_cadastral_features, key, area_4326, _fetch_vworld_2d_pages)
            if not features:
                self._show_download_error(f"'{zone_name}' 범위에 연속지적도가 없습니다.")
                return None
            layer = cadastral_layer(features, area_4326, name=f"연속지적도 ({zone_name} {range_text(True)})")
            index = layer.fields().indexOf(OWNER_FIELD)
            if index >= 0:
                layer.dataProvider().deleteAttributes([index])
                layer.updateFields()
            project = QgsProject.instance()
            project.addMapLayer(layer, False)
            root = project.layerTreeRoot()
            group = root.findGroup(self.CADASTRAL_GROUP_NAME) or root.insertGroup(0, self.CADASTRAL_GROUP_NAME)
            group.addLayer(layer)
            self.layer_combo.setLayer(layer)
            self.download_progress.setValue(100)
            self.download_status.setStyleSheet("color: rgb(22, 125, 72);")
            self.download_status.setText(
                f"연속지적도 {layer.featureCount():,}필지('{zone_name}' {range_text(True)}) · 지적도 레이어로 선택했습니다.")
            return layer
        except Exception as error:
            self._show_download_error(f"연속지적도를 불러오지 못했습니다: {error}")
            return None
        finally:
            self._set_download_busy(False)

    def cancel_cadastral_download(self):
        self.download_status.setStyleSheet("color: rgb(180, 45, 45);")
        self.download_status.setText("취소 중... 받던 파일을 멈추고 있습니다.")
        cancel_download_task(self._download_task)

    def download_cadastral_shp(self):
        if self.cadastral_download_job(create=False) is None:
            self._warn("시군구를 골라 주세요.")
            return
        choice = theme_module.offer_existing_data(
            self.dock_widget, CADASTRAL_REGISTRY_KIND, self.download_province_combo.currentData()[0],
            self._download_root(), self._cadastral_jobs_at,
            f"{self.download_district_combo.currentText().strip()} 연속지적도",
        )
        if choice is None:
            return
        action, other_root = choice
        if action == registry.LOAD:
            job = self._cadastral_jobs_at(other_root)[0]
            version = theme_module.choose_version(
                theme_module.local_versions(job["folder"], job["version_regex"])
            )
            self._set_download_busy(True)
            self._on_cadastral_downloaded({"status": "reused", "path": version[2]}, job)
            return
        self._root_override = other_root if action == registry.UPDATE else None
        self._start_cadastral_vworld()

    def _start_cadastral_vworld(self):
        if not theme_module.vworld_ready(self.iface, self.dock_widget, self._download_root()):
            self._root_override = None
            return
        job = self.cadastral_download_job(create=True)
        self._set_download_busy(True)
        self.download_progress.setValue(0)
        self.download_status.setStyleSheet("color: rgb(85, 93, 109);")
        self.download_status.setText(f"연속지적도 {job['district']} 받는 중...")
        self._download_task = theme_module.vworld_download_matching_file(
            self.dock_widget,
            job["dataset_id"],
            job["regex"],
            job["folder"],
            save_name_builder=lambda filename, base_date: theme_module.labeled_filename(
                filename, base_date, "연속지적도"
            ),
            result_callback=lambda result: self._on_cadastral_downloaded(result, job),
        )
        self._watcher.watch(self._download_task, self.download_status.text())

    def check_cadastral_update(self):
        job = self.cadastral_download_job(create=False)
        if job is None:
            self._warn("시군구를 골라 주세요.")
            return
        if not theme_module.vworld_ready(self.iface, self.dock_widget, self._download_root()):
            return
        self._set_download_busy(True, mode="check")
        self.download_progress.setValue(0)
        self.download_status.setStyleSheet("color: rgb(85, 93, 109);")
        self.download_status.setText(f"연속지적도 {job['district']} 갱신 확인 중...")
        self._download_task = theme_module.vworld_download_matching_file(
            self.dock_widget, job["dataset_id"], job["regex"], job["folder"],
            result_callback=lambda result: self._on_cadastral_checked(result, job),
            check_only=True,
        )

    def _on_cadastral_checked(self, result, job):
        try:
            versions = theme_module.local_versions(job["folder"], job["version_regex"])
            local = versions[0][1] if versions else None
            status = result.get("status")
            self.download_progress.setValue(100)
            if status == "available":
                remote = theme_module.short_date(result.get("base_date"))
                if theme_module.is_newer(remote, local):
                    self.download_status.setStyleSheet("color: rgb(180, 45, 45);")
                    self.download_status.setText(
                        f"연속지적도 {job['district']}: 폴더 {local or '없음'} → VWorld {remote} 갱신 있음"
                    )
                    QtCore.QTimer.singleShot(0, lambda: self._offer_cadastral_update(job))
                else:
                    self.download_status.setStyleSheet("color: rgb(22, 125, 72);")
                    self.download_status.setText(f"연속지적도 {job['district']}: 최신 {remote} (갱신 없음)")
            elif status == "cancelled":
                self.download_progress.setValue(0)
                self.download_status.setStyleSheet("color: rgb(180, 45, 45);")
                self.download_status.setText("갱신 확인을 취소했습니다.")
            elif status == "not_found":
                self._warn(f"VWorld에 '{job['district']}' 연속지적도 파일이 없습니다.")
            else:
                self._show_download_error(f"갱신 확인 실패: {result.get('error', status)}")
        finally:
            self._set_download_busy(False)

    def _offer_cadastral_update(self, job):
        if self._download_mode is not None:
            return
        if download_toggle.ask_download_updates(self.dock_widget, 1, f"연속지적도 {job['district']}"):
            self._root_override = None
            self._start_cadastral_vworld()

    def load_local_cadastral(self):
        job = self.cadastral_download_job(create=False)
        if job is None:
            self._warn("시군구를 골라 주세요.")
            return
        versions = theme_module.local_versions(job["folder"], job["version_regex"])
        if not versions:
            choice = theme_module.offer_existing_data(
                self.dock_widget, CADASTRAL_REGISTRY_KIND, self.download_province_combo.currentData()[0],
                self._download_root(), self._cadastral_jobs_at,
                f"{job['district']} 연속지적도", allow_update=False, new_text=None,
            )
            if choice is None or choice[0] != registry.LOAD:
                if choice is not None:
                    self.download_status.setStyleSheet("color: rgb(180, 45, 45);")
                    self.download_status.setText(
                        f"받아 둔 '{job['district']}' 연속지적도가 없습니다. [다운로드·불러오기]로 받아 주세요."
                    )
                self.refresh_cadastral_action()
                return
            job = self._cadastral_jobs_at(choice[1])[0]
            versions = theme_module.local_versions(job["folder"], job["version_regex"])
            if not versions:
                return
        self._set_download_busy(True)
        newest = versions[0]
        self._on_cadastral_downloaded({"status": "local", "path": newest[2], "date": newest[1]}, job)

    def _on_cadastral_downloaded(self, result, job):
        try:
            self.download_toggle.set_running(False)
            self.download_button.clearFocus()
            self.download_button.setEnabled(False)
            self.check_button.clearFocus()
            self.check_button.setEnabled(False)
            status = result.get("status")
            if status == "cancelled":
                self.download_progress.setValue(0)
                self.download_status.setStyleSheet("color: rgb(180, 45, 45);")
                self.download_status.setText(f"연속지적도 {job['district']} 다운로드를 취소했습니다.")
                return None
            if status == "not_found":
                self._warn(f"VWorld에 '{job['district']}' 연속지적도 파일이 없습니다.")
                return None
            if status not in ("downloaded", "skipped", "reused", "local"):
                self._show_download_error(f"연속지적도를 받지 못했습니다: {result.get('error', status)}")
                return None
            registry.remember(CADASTRAL_REGISTRY_KIND, job["province_key"], job["root"])
            if status in ("downloaded", "skipped") and not self.load_checkbox.isChecked():
                self.download_progress.setValue(100)
                self.download_status.setStyleSheet("color: rgb(22, 125, 72);")
                note = "새로 받음" if status == "downloaded" else "이미 최신"
                self.download_status.setText(f"연속지적도 {job['district']} {note} · 불러오기 안 함: {result['path']}")
                return None
            self.download_status.setText(f"연속지적도 {job['district']} 압축 푸는 중...")
            shp_paths = theme_module.run_without_freezing(
                theme_module.prepare_shapefiles, result["path"]
            )
            layer = self._add_cadastral_shapefiles(shp_paths, job)
            if layer is None:
                self._show_download_error(f"받은 파일에서 지적도 SHP를 열지 못했습니다: {result['path']}")
                return None
            self.layer_combo.setLayer(layer)
            self.download_progress.setValue(100)
            note = {
                "downloaded": "새로 받음",
                "skipped": "이미 최신이라 폴더 파일 사용",
                "reused": f"받아 둔 폴더 파일 사용: {job['root']}",
                "local": f"폴더에 받아 둔 {result.get('date', '')} 자료",
            }[status]
            self.download_status.setStyleSheet("color: rgb(22, 125, 72);")
            self.download_status.setText(
                f"연속지적도 {job['district']} {layer.featureCount():,}필지 ({note}) · 지적도 레이어로 선택했습니다."
            )
            return layer
        except Exception as error:
            self._show_download_error(f"연속지적도를 불러오지 못했습니다: {error}")
            return None
        finally:
            self._root_override = None
            self._set_download_busy(False)

    def _add_cadastral_shapefiles(self, shp_paths, job):
        project = QgsProject.instance()
        group_name = os.path.basename(job["folder"])
        group = None
        opened = {
            os.path.normcase(os.path.abspath(layer.source().split("|")[0])): layer
            for layer in project.mapLayers().values()
        }
        first = None
        for shp_path in shp_paths:
            layer = opened.get(os.path.normcase(os.path.abspath(shp_path)))
            if layer is None:
                layer = QgsVectorLayer(shp_path, os.path.splitext(os.path.basename(shp_path))[0], "ogr")
                if not layer.isValid():
                    continue
                if group is None:
                    root = project.layerTreeRoot()
                    group = root.findGroup(group_name) or root.insertGroup(0, group_name)
                project.addMapLayer(layer, False)
                group.addLayer(layer)
            first = first or layer
        return first

    FIELD_SAMPLE_SIZE = 100
    JIBUN_VALUE_PATTERN = re.compile(r"^(산\s*)?\d+(-\d+)?\s*[가-힣]$")
    HANGUL_PATTERN = re.compile(r"[가-힣]")

    def _detect_fields(self, layer):
        detected = {
            "jibun": self._find_field_name(layer, self.JIBUN_FIELD_CANDIDATES),
            "jimok": self._find_field_name(layer, self.JIMOK_FIELD_CANDIDATES),
            "pnu": self._find_field_name(layer, self.PNU_FIELD_CANDIDATES),
            "owner": self._find_field_name(layer, self.OWNER_FIELD_CANDIDATES),
        }
        if all(detected.values()):
            return detected

        used = {name for name in detected.values() if name}
        samples = self._sample_field_values(layer, used)
        for role in ("pnu", "jibun", "jimok", "owner"):
            if detected[role]:
                continue
            field_name = self._best_field_by_values(role, samples, used)
            if field_name:
                detected[role] = field_name
                used.add(field_name)
        return detected

    def _sample_field_values(self, layer, exclude_names):
        fields = [
            field for field in layer.fields() if field.name() not in exclude_names
        ]
        samples = {field.name(): [] for field in fields}
        if not fields:
            return {}
        request = QgsFeatureRequest()
        request.setLimit(self.FIELD_SAMPLE_SIZE)
        for feature in layer.getFeatures(request):
            for field in fields:
                raw_value = feature[field.name()]
                if raw_value is None:
                    continue
                text = str(raw_value).strip()
                if text and text != "NULL":
                    samples[field.name()].append(text)
        return {
            field.name(): (field.isNumeric(), samples[field.name()])
            for field in fields
            if samples[field.name()]
        }

    def _best_field_by_values(self, role, samples, used):
        thresholds = {"pnu": 0.8, "jibun": 0.7, "jimok": 0.8, "owner": 0.6}
        best_name, best_ratio = None, 0.0
        for field_name, (is_numeric, values) in samples.items():
            if field_name in used:
                continue
            if role != "pnu" and is_numeric:
                continue
            matched = sum(1 for value in values if self._value_fits_role(role, value))
            ratio = matched / len(values)
            if ratio >= thresholds[role] and ratio > best_ratio:
                best_name, best_ratio = field_name, ratio
        return best_name

    def _value_fits_role(self, role, value):
        if role == "pnu":
            return bool(normalize_pnu(value))
        if role == "jibun":
            return bool(self.JIBUN_VALUE_PATTERN.match(value))
        if role == "jimok":
            return value in self.JIMOK_FULL_NAME_BY_CODE or value in self.JIMOK_CODE_BY_FULL_NAME
        if role == "owner":
            return bool(self.HANGUL_PATTERN.search(value)) and classify_owner_value(value) != "미분류"
        return False

    CADASTRAL_LAYER_KEYWORDS = ("지적도", "지적", "연속지적도", "cont_ldreg")
    FIELD_ROLE_LABELS = {"jibun": "지번", "jimok": "지목", "pnu": "PNU", "owner": "소유자"}

    def _cadastral_layers(self):
        layers = []
        for tree_layer in QgsProject.instance().layerTreeRoot().findLayers():
            layer = tree_layer.layer()
            if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
                continue
            if layer.geometryType() != QgsWkbTypes.PolygonGeometry:
                continue
            name = layer.name().casefold()
            if any(keyword in name for keyword in self.CADASTRAL_LAYER_KEYWORDS):
                layers.append(layer)
        return layers

    def detect_cadastral_layer(self):
        layers = self._cadastral_layers()
        if not layers:
            self._warn(
                "이름에 지적도·지적·연속지적도·CONT_LDREG가 들어간 폴리곤 레이어가 없습니다. "
                "위 버튼으로 VWorld 연속지적도를 불러오세요."
            )
            return None

        current = self.layer_combo.currentLayer()
        if current in layers:
            chosen = layers[(layers.index(current) + 1) % len(layers)]
        else:
            chosen = layers[0]
        if chosen is current:
            self._on_layer_changed(chosen)
        else:
            self.layer_combo.setLayer(chosen)

        position = layers.index(chosen) + 1
        self.status.setStyleSheet("color: rgb(22, 125, 72);")
        breakable_name = re.sub(r"([_)\]])", "\\1\u200b", chosen.name())
        self.status.setText(
            f"지적도 레이어 자동감지 {position}/{len(layers)}: '{breakable_name}'"
        )
        return chosen

    def _field_role_combos(self):
        return {
            "jibun": self.field_combo,
            "jimok": self.jimok_field_combo,
            "pnu": self.pnu_field_combo,
            "owner": self.owner_field_combo,
        }

    def _field_role_candidates(self, role):
        return {
            "jibun": self.JIBUN_FIELD_CANDIDATES,
            "jimok": self.JIMOK_FIELD_CANDIDATES,
            "pnu": self.PNU_FIELD_CANDIDATES,
            "owner": self.OWNER_FIELD_CANDIDATES,
        }[role]

    def detect_single_field(self, role):
        label = self.FIELD_ROLE_LABELS[role]
        layer = self.layer_combo.currentLayer()
        if layer is None:
            self._warn("먼저 지적도 레이어를 선택하세요.")
            return None

        combos = self._field_role_combos()
        used = {
            combo.currentField()
            for other_role, combo in combos.items()
            if other_role != role and combo.currentField()
        }
        field_name = self._find_field_name(layer, self._field_role_candidates(role))
        if field_name in used:
            field_name = None
        if field_name is None:
            samples = self._sample_field_values(layer, used)
            field_name = self._best_field_by_values(role, samples, used)

        combo = combos[role]
        if field_name:
            combo.setField(field_name)
            self.status.setStyleSheet("color: rgb(22, 125, 72);")
            self.status.setText(f"{label} 필드 자동감지: {field_name}")
        else:
            if role != "jibun":
                combo.setField("")
            self.status.setStyleSheet("color: rgb(85, 93, 109);")
            self.status.setText(f"{label} 필드를 못 찾았습니다. 직접 선택하세요.")
        return field_name

    def _on_layer_changed(self, layer):
        self.field_combo.setLayer(layer)
        self.jimok_field_combo.setLayer(layer)
        self.owner_field_combo.setLayer(layer)
        self.pnu_field_combo.setLayer(layer)
        if layer is None:
            self.landprice_controller.on_layer_changed(None, None)
            self._update_classification_source_labels(layer)
            return
        detected = self._detect_fields(layer)
        if detected["jibun"]:
            self.field_combo.setField(detected["jibun"])
        self.jimok_field_combo.setField(detected["jimok"] or "")
        self.owner_field_combo.setField(detected["owner"] or "")
        self.pnu_field_combo.setField(detected["pnu"] or "")
        self.landprice_controller.on_layer_changed(layer, detected["pnu"])
        self._update_classification_source_labels(layer)
        self._suggest_output_paths(layer)

    def _refresh_classification_source_labels(self, *_args):
        self._update_classification_source_labels(self.layer_combo.currentLayer())

    def _update_classification_source_labels(self, layer):
        if layer is None:
            self.jimok_source_label.setText("사용할 레이어를 선택하세요.")
            self.owner_source_label.setText("사용할 레이어를 선택하세요.")
            return

        jimok_field = self.jimok_field_combo.currentField()
        jibun_field = self.field_combo.currentField()
        if jimok_field:
            self.jimok_source_label.setText(f"사용 필드: {jimok_field}")
        elif jibun_field:
            self.jimok_source_label.setText(
                f"{self._missing_text('지목 필드 없음')} · {jibun_field} 한글자 자동추출"
            )
        else:
            self.jimok_source_label.setText("지목 필드 또는 지번 필드를 선택하세요.")

        owner_field = self.owner_field_combo.currentField()
        pnu_field = self.pnu_field_combo.currentField()
        if owner_field:
            self.owner_source_label.setText(
                f"사용 필드: {owner_field} · API 호출 안 함"
            )
        elif pnu_field:
            self.owner_source_label.setText(
                f"{self._missing_text('소유자 필드 없음')} · {pnu_field}로 VWorld API 조회"
            )
        else:
            self.owner_source_label.setText("소유자 필드 또는 PNU 필드를 선택하세요.")

    MISSING_COLOR = "rgb(204, 72, 72)"

    @classmethod
    def _missing_text(cls, text):
        return f'<span style="color: {cls.MISSING_COLOR};">{text}</span>'

    @staticmethod
    def _find_field_name(layer, preferred_names):
        fields_by_lower_name = {
            field.name().casefold(): field.name() for field in layer.fields()
        }
        for preferred_name in preferred_names:
            matched_name = fields_by_lower_name.get(preferred_name.casefold())
            if matched_name:
                return matched_name
        return None

    def _suggest_output_paths(self, layer):
        source_path = layer.source().split("|")[0]
        if os.path.isfile(source_path):
            folder = os.path.dirname(source_path)
        else:
            folder = QgsProject.instance().homePath()
            if not folder:
                from .utils import desktop_folder

                folder = desktop_folder()

        base_name = self._safe_filename(layer.name())
        self.dxf_path.setText(os.path.join(folder, f"{base_name}_지번.dxf"))
        self.point_path.setText(os.path.join(folder, f"{base_name}_지번.shp"))

    @staticmethod
    def _safe_filename(name):
        invalid_characters = '<>:"/\\|?*'
        safe_name = "".join(
            "_" if character in invalid_characters else character
            for character in name.strip()
        )
        return safe_name.rstrip(". ") or "지적도"

    def _choose_dxf_path(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self.dock_widget,
            "DXF 저장 위치",
            self.dxf_path.text().strip(),
            "DXF 파일 (*.dxf)",
        )
        if path:
            self.dxf_path.setText(self._with_extension(path, ".dxf"))

    def _choose_point_path(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self.dock_widget,
            "포인트 SHP 저장 위치",
            self.point_path.text().strip(),
            "ESRI Shapefile (*.shp)",
        )
        if path:
            self.point_path.setText(self._with_extension(path, ".shp"))

    def _toggle_advanced(self, checked):
        self.advanced_toggle.setArrowType(
            QtCore.Qt.ArrowType.DownArrow
            if checked
            else QtCore.Qt.ArrowType.RightArrow
        )
        self.advanced_widget.setVisible(checked)

    @staticmethod
    def _with_extension(path, extension):
        return path if path.lower().endswith(extension) else path + extension

    def _confirm_overwrite(self, paths):
        existing = [path for path in paths if path and os.path.exists(path)]
        if not existing:
            return True
        answer = QtWidgets.QMessageBox.question(
            self.dock_widget,
            "기존 파일 확인",
            "다음 파일이 이미 있습니다. 덮어쓸까요?\n\n" + "\n".join(existing),
            QtWidgets.QMessageBox.StandardButton.Yes
            | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        return answer == QtWidgets.QMessageBox.StandardButton.Yes

    def run_export(self):
        layer = self._layer_or_api()
        field_name = self.field_combo.currentField()
        raw_dxf_path = self.dxf_path.text().strip()
        raw_point_path = self.point_path.text().strip()

        if layer is None:
            self._warn("지적도 폴리곤 레이어를 선택하세요.")
            return
        if not field_name:
            self._warn("지번이 들어 있는 문자 필드를 선택하세요.")
            return
        if not raw_dxf_path:
            self._warn("DXF 저장 경로를 선택하세요.")
            return
        if self.save_points.isChecked() and not raw_point_path:
            self._warn("포인트 SHP 저장 경로를 선택하세요.")
            return

        dxf_path = self._with_extension(raw_dxf_path, ".dxf")
        point_path = (
            self._with_extension(raw_point_path, ".shp")
            if self.save_points.isChecked()
            else ""
        )
        if not self._confirm_overwrite([dxf_path, point_path]):
            return

        self.dxf_path.setText(dxf_path)
        if point_path:
            self.point_path.setText(point_path)
        self.run_button.clearFocus()
        self.run_button.setEnabled(False)
        self.progress.setValue(0)
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        self.status.setText("필지 계산을 시작합니다...")
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)

        feedback = DockProcessingFeedback(self.progress, self.status)
        context = QgsProcessingContext()
        context.setProject(QgsProject.instance())
        parameters = {
            JibunLabelDxfAlgorithm.INPUT: layer,
            JibunLabelDxfAlgorithm.FIELD: field_name,
            JibunLabelDxfAlgorithm.WIDTH_PAD: self.width_pad.value(),
            JibunLabelDxfAlgorithm.FLOOR_HEIGHT: self.floor_height.value(),
            JibunLabelDxfAlgorithm.POLE_TOLERANCE_MIN: self.pole_tolerance_min.value(),
            JibunLabelDxfAlgorithm.POLE_TOLERANCE_RATIO: self.pole_tolerance_ratio.value(),
            JibunLabelDxfAlgorithm.BINARY_STEPS: self.binary_steps.value(),
            JibunLabelDxfAlgorithm.DXF_HEIGHT_FACTOR: self.dxf_height_factor.value(),
            JibunLabelDxfAlgorithm.FALLBACK_HEIGHT: self.fallback_height.value(),
            JibunLabelDxfAlgorithm.OUTPUT_DXF: dxf_path,
            JibunLabelDxfAlgorithm.OUTPUT_POINTS: point_path or None,
        }

        try:
            algorithm = JibunLabelDxfAlgorithm()
            results, success = algorithm.run(
                parameters,
                context,
                feedback,
                {},
                False,
            )
            if not success or results is None:
                raise QgsProcessingException("처리 결과를 받지 못했습니다.")
            if point_path:
                self._write_utf8_cpg(point_path)
                self._load_point_layer(point_path)

            self.progress.setValue(100)
            self.status.setStyleSheet("color: rgb(22, 125, 72);")
            self.status.setText(
                f"완료: DXF{'와 포인트 SHP' if point_path else ''} 저장"
            )
            point_message = f"\n포인트 SHP: {point_path}" if point_path else ""
            QtWidgets.QMessageBox.information(
                self.dock_widget,
                "완료",
                f"지번 내보내기가 완료되었습니다.\n\nDXF: {dxf_path}{point_message}",
            )
        except QgsProcessingException as error:
            self._show_error(str(error))
        except Exception as error:
            self._show_error(f"예상하지 못한 오류: {error}")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            self.run_button.setEnabled(True)

    def apply_jimok_categorization(self):
        layer = self._layer_or_api()
        if layer is None:
            self._warn("지목별로 분류할 지적도 폴리곤 레이어를 선택하세요.")
            return None

        source_field = self.jimok_field_combo.currentField() or None
        derived_from_jibun = source_field is None
        if derived_from_jibun:
            source_field = self.field_combo.currentField() or None
        if source_field is None:
            self._warn(
                "지목 필드를 선택하거나, 내보내기 탭에서 지번 필드를 선택하세요."
            )
            return None

        fallback_note = ""
        if not derived_from_jibun:
            if self._looks_like_jibun_field(layer, source_field):
                derived_from_jibun = True
                fallback_note = f"지목 칸에 지번 필드({source_field})를 골라 끝 글자로 분류"
            else:
                fill_ratio = self._jimok_fill_ratio(layer, source_field)
                jibun_field = self._jibun_field_for_fallback(layer, exclude=source_field)
                if fill_ratio < self.JIMOK_MIN_FILL_RATIO and jibun_field:
                    fallback_note = (
                        f"'{source_field}' 지목 값이 {fill_ratio:.0%}만 채워져 있어 "
                        f"지번 필드({jibun_field})에서 다시 따옴"
                    )
                    source_field = jibun_field
                    derived_from_jibun = True

        written_from_jibun = False
        unknown_count = 0
        if derived_from_jibun:
            write_result = self._write_jimok_name_field(layer, source_field)
            if write_result is not None:
                jibun_field = source_field
                source_field, unknown_count = write_result
                derived_from_jibun = False
                written_from_jibun = True
                self.jimok_field_combo.setField(source_field)

        unique_values = set()
        for feature in layer.getFeatures():
            raw_value = feature[source_field]
            normalized_value = "" if raw_value is None else str(raw_value).strip()
            if derived_from_jibun:
                normalized_value = normalized_value[-1:] if normalized_value else ""
            unique_values.add(normalized_value)

        non_empty_values = {value for value in unique_values if value}
        if not non_empty_values:
            self._warn(f"'{source_field}' 필드에서 분류할 지목 값을 찾지 못했습니다.")
            return None

        order_index = {
            value: index for index, value in enumerate(self.JIMOK_ORDER)
        }

        def jimok_code(value):
            if value in order_index:
                return value
            return self.JIMOK_CODE_BY_FULL_NAME.get(value)

        def category_sort_key(value):
            code = jimok_code(value)
            if code is not None:
                return (0, order_index[code], value)
            if value:
                return (1, 0, value)
            return (2, 0, value)

        categories = []
        for value in sorted(unique_values, key=category_sort_key):
            symbol = QgsSymbol.defaultSymbol(layer.geometryType())
            if symbol is None:
                self._warn("선택 레이어의 도형 유형에 맞는 기본 심볼을 만들지 못했습니다.")
                return None

            code = jimok_code(value)
            color_text = self.JIMOK_COLOR_BY_VALUE.get(code) if code else None
            if color_text:
                color = QtGui.QColor(color_text)
            elif value:
                hue = sum(
                    (index + 1) * ord(character)
                    for index, character in enumerate(value)
                ) % 360
                color = QtGui.QColor.fromHsv(hue, 135, 230)
            else:
                color = QtGui.QColor("#E6E6E6")
            symbol.setColor(color)
            symbol.setOpacity(1.0)
            legend_label = self.JIMOK_FULL_NAME_BY_CODE.get(value, value)
            categories.append(
                QgsRendererCategory(value, symbol, legend_label or "빈칸/미확인")
            )

        quoted_field = QgsExpression.quotedColumnRef(source_field)
        trimmed_expression = f"coalesce(trim({quoted_field}), '')"
        class_expression = (
            f"right({trimmed_expression}, 1)"
            if derived_from_jibun
            else trimmed_expression
        )
        renderer = QgsCategorizedSymbolRenderer(class_expression, categories)
        layer.setRenderer(renderer)
        layer.setCustomProperty("k_auto/jimok_source_field", source_field)
        if written_from_jibun:
            source_mode = "jibun_full_name_field"
        elif derived_from_jibun:
            source_mode = "jibun_right_1"
        else:
            source_mode = "jimok_field"
        layer.setCustomProperty("k_auto/jimok_source_mode", source_mode)
        layer.triggerRepaint()

        if written_from_jibun:
            source_description = (
                f"{jibun_field} 끝 글자 → '{source_field}' 필드 생성"
            )
            if unknown_count:
                source_description += f" (지목 부호 아님 {unknown_count:,}건은 빈칸)"
        elif derived_from_jibun:
            source_description = f"{source_field} 양쪽 공백 제거 후 오른쪽 한 글자"
        else:
            source_description = f"{source_field} 양쪽 공백 제거"
        if fallback_note:
            source_description = f"{fallback_note} · {source_description}"

        if self.iface is not None:
            self.iface.layerTreeView().refreshLayerSymbology(layer.id())
            self.iface.mapCanvas().refresh()
            self.iface.messageBar().pushSuccess(
                "K_Auto",
                f"'{layer.name()}'을 지목별로 분류했습니다. ({source_description})",
            )

        self.status.setStyleSheet("color: rgb(22, 125, 72);")
        self.status.setText(
            f"지목 분류 완료: {source_description} · {len(non_empty_values)}종"
        )
        print(
            f"[지목 분류] '{layer.name()}' · {source_description} · "
            f"{len(non_empty_values)}종"
        )
        return renderer

    JIMOK_MIN_FILL_RATIO = 0.5

    def _looks_like_jibun_field(self, layer, field_name):
        if field_name.casefold() in {name.casefold() for name in self.JIBUN_FIELD_CANDIDATES}:
            return True
        if field_name == self.field_combo.currentField():
            return True
        samples = self._sample_field_values(layer, set())
        is_numeric, values = samples.get(field_name, (True, []))
        if is_numeric or not values:
            return False
        matched = sum(1 for value in values if self._value_fits_role("jibun", value))
        return matched / len(values) >= 0.7

    def _jimok_fill_ratio(self, layer, field_name):
        total = matched = 0
        request = QgsFeatureRequest()
        request.setSubsetOfAttributes([layer.fields().indexFromName(field_name)])
        for feature in layer.getFeatures(request):
            total += 1
            raw_value = feature[field_name]
            text = "" if raw_value is None else str(raw_value).strip()
            if self._value_fits_role("jimok", text):
                matched += 1
        return matched / total if total else 1.0

    def _jibun_field_for_fallback(self, layer, exclude=None):
        candidates = (
            self.field_combo.currentField() or None,
            self._find_field_name(layer, self.JIBUN_FIELD_CANDIDATES),
        )
        for name in candidates:
            if name and name != exclude and layer.fields().indexFromName(name) >= 0:
                return name
        exclude_names = {exclude} if exclude else set()
        return self._best_field_by_values(
            "jibun", self._sample_field_values(layer, exclude_names), exclude_names
        )

    def _write_jimok_name_field(self, layer, jibun_field):
        field_name = self.JIMOK_NAME_FIELD
        was_editing = layer.isEditable()
        if not was_editing and not layer.startEditing():
            self.status.setStyleSheet("color: rgb(85, 93, 109);")
            self.status.setText(
                "이 레이어는 편집할 수 없어 지목 필드 없이 지번 끝 글자로만 분류합니다."
            )
            return None

        field_index = layer.fields().indexFromName(field_name)
        if field_index < 0:
            if not layer.addAttribute(
                QgsField(field_name, QtCore.QMetaType.Type.QString, len=20)
            ):
                if not was_editing:
                    layer.rollBack()
                self.status.setStyleSheet("color: rgb(85, 93, 109);")
                self.status.setText(
                    "지목 필드를 추가할 수 없어 지번 끝 글자로만 분류합니다."
                )
                return None
            field_index = layer.fields().indexFromName(field_name)

        jibun_index = layer.fields().indexFromName(jibun_field)
        request = QgsFeatureRequest()
        request.setSubsetOfAttributes([jibun_index])
        unknown_count = 0
        for feature in layer.getFeatures(request):
            raw_value = feature[jibun_index]
            text = "" if raw_value is None else str(raw_value).strip()
            full_name = self.JIMOK_FULL_NAME_BY_CODE.get(text[-1:])
            if full_name is None:
                unknown_count += 1
            layer.changeAttributeValue(feature.id(), field_index, full_name)

        if not was_editing and not layer.commitChanges():
            errors = " / ".join(layer.commitErrors())
            layer.rollBack()
            self.status.setStyleSheet("color: rgb(85, 93, 109);")
            self.status.setText(
                f"지목 필드를 저장하지 못해 지번 끝 글자로만 분류합니다. {errors}"
            )
            return None
        return field_name, unknown_count

    def apply_owner_categorization(self):
        layer = self._layer_or_api()
        if layer is None:
            self._warn("소유자 구분을 조회할 지적도 폴리곤 레이어를 선택하세요.")
            return None

        owner_field = self.owner_field_combo.currentField()
        if owner_field:
            renderer = self._apply_existing_owner_field_categorization(
                layer,
                owner_field,
            )
            if renderer is not None:
                return renderer
            self.status.setStyleSheet("color: rgb(85, 93, 109);")
            self.status.setText(
                f"'{owner_field}' 값에서 소유 유형을 찾지 못해 VWorld API를 조회합니다."
            )
            QtWidgets.QApplication.processEvents()

        pnu_field = self.pnu_field_combo.currentField() or None
        if pnu_field is None:
            self._warn("소유자 필드가 없으면 PNU 필드를 선택해야 소유자를 찾을 수 있습니다.")
            return None

        api_key_widget = getattr(self.dock_widget, "input_API", None)
        api_key = api_key_widget.text().strip() if api_key_widget is not None else ""

        target_pnus = set()
        invalid_count = 0
        for feature in layer.getFeatures():
            pnu = normalize_pnu(feature[pnu_field])
            if pnu:
                target_pnus.add(pnu)
            else:
                invalid_count += 1
        if not target_pnus:
            self._warn(f"'{pnu_field}' 필드에서 유효한 19자리 PNU를 찾지 못했습니다.")
            return None

        self._owner_from_ledger(layer, pnu_field, target_pnus, invalid_count, api_key)
        return None

    def _owner_from_ledger(self, layer, pnu_field, target_pnus, invalid_count, api_key):
        from .elevation_analysis_file import default_data_root
        from .zone_auto_file import ledger_job, regions_from_codes

        provinces = []
        for region in regions_from_codes({pnu[:5] for pnu in target_pnus}):
            if region["province"] not in provinces:
                provinces.append(region["province"])
        if not provinces:
            self._owner_lookup_api(layer, pnu_field, target_pnus, invalid_count, api_key, {}, "")
            return
        self._owner_job = {
            "layer": layer, "pnu_field": pnu_field, "pnus": target_pnus, "invalid": invalid_count,
            "api_key": api_key, "jobs": [ledger_job(default_data_root(), province) for province in provinces],
            "zips": [], "ready": False,
        }
        self.owner_style_button.clearFocus()
        self.owner_style_button.setEnabled(False)
        self.progress.setValue(0)
        self._owner_ledger_next()

    def _owner_ledger_next(self):
        from .zone_auto_file import LEDGER_DATASET_ID, LEDGER_LABEL, LEDGER_LIST_URL

        job = self._owner_job
        while job["jobs"]:
            ledger = job["jobs"][0]
            versions = theme_module.local_versions(ledger["folder"], ledger["version_regex"])
            if not versions:
                break
            job["jobs"].pop(0)
            job["zips"].append(versions[0][2])
        if not job["jobs"]:
            self._owner_ledger_read()
            return
        if not job["ready"]:
            from .vworld_login import ensure_vworld_login

            if not ensure_vworld_login(self.dock_widget)[0]:
                answer = QtWidgets.QMessageBox.question(
                    self.dock_widget, "소유자 분류",
                    "토지(임야)대장 파일을 처음 받으려면 브이월드 로그인이 필요합니다(설정 탭).\n\n"
                    "예: 이번에는 VWorld 토지소유정보 API 로 조회\n아니요: 그만두기(로그인한 뒤 다시 누르기)",
                )
                if answer == QtWidgets.QMessageBox.StandardButton.Yes:
                    self._owner_lookup_api(job["layer"], job["pnu_field"], job["pnus"], job["invalid"],
                                           job["api_key"], {}, "")
                else:
                    self._owner_end("브이월드 로그인한 뒤 다시 눌러 주세요(토지(임야)대장 파일을 받음).",
                                    "rgb(180, 110, 20)")
                return
            job["ready"] = True
        ledger = job["jobs"].pop(0)
        os.makedirs(ledger["folder"], exist_ok=True)
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        self.status.setText(f"토지(임야)대장 {ledger['label']} 받는 중... (시도 파일이라 오래 걸릴 수 있음)")
        state = {}

        def done(result):
            state["result"] = result
            QtCore.QTimer.singleShot(0, lambda: self._owner_ledger_downloaded(ledger, result))

        self._owner_task = theme_module.vworld_download_matching_file(
            self.dock_widget, LEDGER_DATASET_ID, ledger["regex"], ledger["folder"],
            save_name_builder=lambda filename, base_date: theme_module.labeled_filename(filename, base_date,
                                                                                       LEDGER_LABEL),
            result_callback=done, detail_url=LEDGER_LIST_URL,
        )
        if self._owner_task:
            self._owner_watcher = DownloadWatcher(None, self.status.setText, self.progress.setValue)
            self._owner_watcher.watch(self._owner_task, self.status.text())
        elif "result" not in state:
            self._owner_lookup_api(job["layer"], job["pnu_field"], job["pnus"], job["invalid"], job["api_key"], {},
                                   f"토지(임야)대장 {ledger['label']} 받기를 시작하지 못해 API 로 조회")

    def _owner_ledger_downloaded(self, ledger, result):
        job = self._owner_job
        status = result.get("status")
        if status == "cancelled":
            self._owner_end("토지(임야)대장 받기를 취소했습니다.", "rgb(180, 45, 45)")
            return
        if status not in ("downloaded", "skipped"):
            reason = "VWorld 에 파일 없음" if status == "not_found" else result.get("error", status)
            self._owner_lookup_api(job["layer"], job["pnu_field"], job["pnus"], job["invalid"], job["api_key"], {},
                                   f"토지(임야)대장 {ledger['label']} 받기 실패({reason}) · API 로 조회")
            return
        job["zips"].append(result["path"])
        self._owner_ledger_next()

    def _owner_ledger_read(self):
        from .owner_classification_file import ledger_owner_rows
        from .zone_auto_file import ledger_owner_codes

        job = self._owner_job
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        self.status.setText(f"토지(임야)대장에서 소유구분 찾는 중... PNU {len(job['pnus']):,}개")
        try:
            found = theme_module.run_without_freezing(ledger_owner_codes, job["zips"], job["pnus"])
        except Exception as error:
            self._owner_lookup_api(job["layer"], job["pnu_field"], job["pnus"], job["invalid"], job["api_key"], {},
                                   f"토지(임야)대장 읽기 실패({error}) · API 로 조회")
            return
        base_date = re.search(r"\((\d{6})\)\.zip$", os.path.basename(job["zips"][0]))
        base_text = f"20{base_date.group(1)[:2]}-{base_date.group(1)[2:4]}-{base_date.group(1)[4:]}" if base_date else ""
        rows = ledger_owner_rows(found, base_text)
        source = "토지(임야)대장 " + ", ".join(os.path.basename(path) for path in job["zips"])
        self._owner_lookup_api(job["layer"], job["pnu_field"], job["pnus"], job["invalid"], job["api_key"], rows,
                               source)

    def _owner_lookup_api(self, layer, pnu_field, target_pnus, invalid_count, api_key, rows, source):
        aggregated = dict(rows)
        missing = {pnu for pnu in target_pnus if pnu not in aggregated}
        if missing and not api_key:
            if not aggregated:
                self._owner_end("설정 탭에 VWorld API 인증키를 넣어 주세요(대장 파일도 쓸 수 없음).", "rgb(180, 45, 45)")
                return
            missing = set()
        self.owner_style_button.clearFocus()
        self.owner_style_button.setEnabled(False)
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            records = []
            if missing:
                self.status.setStyleSheet("color: rgb(85, 93, 109);")
                self.status.setText(f"VWorld 소유정보 조회 준비 중... PNU {len(missing):,}개")
                aggregated.update(self._owner_api_records(api_key, missing, records))
            self._owner_join(layer, pnu_field, target_pnus, aggregated, invalid_count, source, len(missing))
        except Exception as error:
            self._owner_end(f"실패: {error}", "rgb(180, 45, 45)")
            print(f"[소유자 분류 오류] {error}")
            QtWidgets.QMessageBox.critical(self.dock_widget, "소유자 분류 실패", str(error))
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            self.owner_style_button.setEnabled(True)

    def _owner_api_records(self, api_key, pnus, records):
        def update_progress(query_index, query_total, page_number, page_total, record_count):
            completed_ratio = (
                (query_index - 1) + page_number / max(page_total, 1)
            ) / max(query_total, 1)
            self.progress.setValue(min(90, max(1, int(completed_ratio * 90))))
            self.status.setText(
                f"소유정보 조회 중... {query_index}/{query_total}묶음 · "
                f"{page_number}/{page_total}페이지 · 응답 {record_count:,}건"
            )
            QtWidgets.QApplication.processEvents()

        def update_plan_progress(group_index, group_total):
            self.progress.setValue(1)
            self.status.setText(f"조회 방식 고르는 중... {group_index}/{group_total}묶음")
            QtWidgets.QApplication.processEvents()

        pnu_queries = plan_pnu_queries(api_key, pnus, progress_callback=update_plan_progress)
        records.extend(fetch_possession_records(api_key, pnu_queries, progress_callback=update_progress))
        return aggregate_possession_records(records, pnus)

    def _owner_end(self, text, color):
        self.status.setStyleSheet(f"color: {color};")
        self.status.setText(text)
        self.owner_style_button.setEnabled(True)

    def _owner_join(self, layer, pnu_field, target_pnus, aggregated, invalid_count, source, api_count):
        join_layer = self._create_owner_join_layer(layer, pnu_field, target_pnus, aggregated)
        matched_count = sum(1 for pnu in target_pnus if pnu in aggregated)
        self.owner_field_combo.setField("소유_소유대분류")
        self.progress.setValue(100)
        self.status.setStyleSheet("color: rgb(22, 125, 72);")
        where = source or "VWorld 토지소유정보 API"
        if source and api_count:
            where += f" + API {api_count:,}필지"
        self.status.setText(
            f"소유자 분류 완료: {matched_count:,}/{len(target_pnus):,}필지 ({where})"
        )
        if invalid_count:
            self.status.setText(
                self.status.text() + f" · 잘못된 PNU {invalid_count:,}건 제외"
            )
        if self.iface is not None:
            self.iface.mapCanvas().refresh()
            self.iface.messageBar().pushSuccess(
                "K_Auto",
                f"'{layer.name()}' 소유자 구분 {matched_count:,}필지를 적용했습니다.",
            )
        print(f"[소유자 분류] '{layer.name()}' · PNU {len(target_pnus):,}개 · 찾음 {matched_count:,}개 · {where}")
        return join_layer

    def _apply_existing_owner_field_categorization(self, layer, owner_field):
        values_to_categories = {}
        for feature in layer.getFeatures():
            raw_value = feature[owner_field]
            value = "" if raw_value is None else str(raw_value).strip()
            values_to_categories[value] = classify_owner_value(value)

        recognized_categories = {
            category
            for category in values_to_categories.values()
            if category != "미분류"
        }
        if not recognized_categories:
            return None

        category_values = set(values_to_categories.values())
        categories = []
        category_order = {
            "사유지": 0,
            "국유지": 1,
            "공유지": 2,
            "미분류": 3,
        }
        for category_value in sorted(
            category_values,
            key=lambda value: (category_order.get(value, 9), value),
        ):
            symbol = QgsSymbol.defaultSymbol(layer.geometryType())
            if symbol is None:
                raise QgsProcessingException("소유자 구분 심볼을 만들지 못했습니다.")
            symbol.setColor(QtGui.QColor(self.OWNER_COLORS[category_value]))
            symbol.setOpacity(1.0)
            categories.append(
                QgsRendererCategory(category_value, symbol, category_value)
            )

        quoted_field = QgsExpression.quotedColumnRef(owner_field)
        when_parts = []
        for source_value, category_value in sorted(values_to_categories.items()):
            when_parts.append(
                "WHEN trim(to_string({field})) = {source} THEN {category}".format(
                    field=quoted_field,
                    source=QgsExpression.quotedValue(source_value),
                    category=QgsExpression.quotedValue(category_value),
                )
            )
        class_expression = (
            "CASE " + " ".join(when_parts) + " ELSE '미분류' END"
        )
        renderer = QgsCategorizedSymbolRenderer(class_expression, categories)
        layer.setRenderer(renderer)
        layer.setCustomProperty("k_auto/owner_source_field", owner_field)
        layer.setCustomProperty("k_auto/owner_source_mode", "existing_field")
        layer.triggerRepaint()

        if self.iface is not None:
            self.iface.layerTreeView().refreshLayerSymbology(layer.id())
            self.iface.mapCanvas().refresh()
            self.iface.messageBar().pushSuccess(
                "K_Auto",
                f"'{layer.name()}'을 {owner_field} 필드 기준으로 분류했습니다.",
            )

        self.progress.setValue(100)
        self.status.setStyleSheet("color: rgb(22, 125, 72);")
        self.status.setText(
            f"소유자 분류 완료: {owner_field} 필드 사용 · API 호출 안 함"
        )
        print(
            f"[소유자 분류] '{layer.name()}' · {owner_field} 필드 · API 호출 없음"
        )
        return renderer

    def _create_owner_join_layer(
        self,
        source_layer,
        pnu_field,
        target_pnus,
        aggregated,
    ):
        project = QgsProject.instance()
        previous_join_id = str(
            source_layer.customProperty("k_auto/owner_join_layer_id", "") or ""
        )
        if previous_join_id:
            source_layer.removeJoin(previous_join_id)
            if project.mapLayer(previous_join_id) is not None:
                project.removeMapLayer(previous_join_id)

        join_layer = QgsVectorLayer(
            "None",
            f"{source_layer.name()}_소유자구분 조회",
            "memory",
        )
        if not join_layer.isValid():
            raise QgsProcessingException("소유자 구분 메모리 테이블을 만들지 못했습니다.")
        join_layer.setCustomProperty("skipMemoryLayersCheck", 1)
        join_layer.setCustomProperty("k_auto/owner_join_for", source_layer.id())
        provider = join_layer.dataProvider()
        provider.addAttributes(
            [
                QgsField("PNU", QtCore.QMetaType.Type.QString),
                QgsField("소유구분코드", QtCore.QMetaType.Type.QString),
                QgsField("소유구분", QtCore.QMetaType.Type.QString),
                QgsField("소유대분류", QtCore.QMetaType.Type.QString),
                QgsField("기준연월", QtCore.QMetaType.Type.QString),
                QgsField("자료기준일", QtCore.QMetaType.Type.QString),
                QgsField("조회건수", QtCore.QMetaType.Type.Int),
            ]
        )
        join_layer.updateFields()

        owner_values = set()
        join_features = []
        for pnu in sorted(target_pnus):
            row = aggregated.get(pnu)
            if row is None:
                row = {
                    "PNU": pnu,
                    "소유구분코드": "",
                    "소유구분": "조회없음",
                    "소유대분류": "조회없음",
                    "기준연월": "",
                    "자료기준일": "",
                    "조회건수": 0,
                }
            owner_value = row.get("소유대분류") or "조회없음"
            owner_values.add(owner_value)
            feature = QgsFeature(join_layer.fields())
            feature.setAttributes(
                [
                    row["PNU"],
                    row["소유구분코드"],
                    row["소유구분"],
                    owner_value,
                    row["기준연월"],
                    row["자료기준일"],
                    row["조회건수"],
                ]
            )
            join_features.append(feature)
        if not provider.addFeatures(join_features):
            raise QgsProcessingException("소유자 구분 조회 결과를 메모리 테이블에 쓰지 못했습니다.")

        project.addMapLayer(join_layer, False)
        join_info = QgsVectorLayerJoinInfo()
        join_info.setJoinLayer(join_layer)
        join_info.setJoinFieldName("PNU")
        join_info.setTargetFieldName(pnu_field)
        join_info.setPrefix("소유_")
        join_info.setUsingMemoryCache(True)
        if not source_layer.addJoin(join_info):
            project.removeMapLayer(join_layer.id())
            raise QgsProcessingException("소유자 구분 결과를 원본 레이어에 조인하지 못했습니다.")
        source_layer.updateFields()

        categories = []
        for owner_value in sorted(owner_values, key=lambda value: (value == "조회없음", value)):
            symbol = QgsSymbol.defaultSymbol(source_layer.geometryType())
            if symbol is None:
                raise QgsProcessingException("소유자 구분 심볼을 만들지 못했습니다.")
            if owner_value in self.OWNER_COLORS:
                color = QtGui.QColor(self.OWNER_COLORS[owner_value])
            else:
                hue = sum(
                    (index + 1) * ord(character)
                    for index, character in enumerate(owner_value)
                ) % 360
                color = QtGui.QColor.fromHsv(hue, 145, 225)
            symbol.setColor(color)
            symbol.setOpacity(1.0)
            categories.append(
                QgsRendererCategory(owner_value, symbol, owner_value)
            )

        owner_field_name = "소유_소유대분류"
        class_expression = (
            f"coalesce({QgsExpression.quotedColumnRef(owner_field_name)}, '조회없음')"
        )
        source_layer.setRenderer(
            QgsCategorizedSymbolRenderer(class_expression, categories)
        )
        source_layer.setCustomProperty("k_auto/owner_join_layer_id", join_layer.id())
        source_layer.setCustomProperty("k_auto/owner_pnu_field", pnu_field)
        source_layer.triggerRepaint()
        if self.iface is not None:
            self.iface.layerTreeView().refreshLayerSymbology(source_layer.id())
        return join_layer

    def apply_labels_to_source(self):
        layer = self._layer_or_api()
        field_name = self.field_combo.currentField()
        if layer is None:
            self._warn("지적도 폴리곤 레이어를 선택하세요.")
            return
        if not field_name:
            self._warn("지번이 들어 있는 문자 필드를 선택하세요.")
            return
        if layer.crs().isGeographic():
            self._warn(
                "라벨 크기 계산에는 미터 등 지도 단위를 쓰는 투영좌표계가 필요합니다."
            )
            return

        point_path = unique_shp_path(
            api_save_folder(self.LABEL_SAVE_FOLDER), f"{self._safe_filename(layer.name())}_지번라벨"
        )

        temporary_dxf = tempfile.NamedTemporaryFile(
            prefix="k_auto_jibun_", suffix=".dxf", delete=False
        )
        temporary_dxf_path = temporary_dxf.name
        temporary_dxf.close()

        self.source_label_button.clearFocus()
        self.source_label_button.setEnabled(False)
        self.progress.setValue(0)
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        self.status.setText("원본 알고리즘으로 라벨 위치를 계산합니다...")
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)

        feedback = DockProcessingFeedback(self.progress, self.status)
        context = QgsProcessingContext()
        context.setProject(QgsProject.instance())
        algorithm = JibunLabelDxfAlgorithm()
        parameters = {
            algorithm.INPUT: layer,
            algorithm.FIELD: field_name,
            algorithm.WIDTH_PAD: self.width_pad.value(),
            algorithm.FLOOR_HEIGHT: self.floor_height.value(),
            algorithm.POLE_TOLERANCE_MIN: self.pole_tolerance_min.value(),
            algorithm.POLE_TOLERANCE_RATIO: self.pole_tolerance_ratio.value(),
            algorithm.BINARY_STEPS: self.binary_steps.value(),
            algorithm.DXF_HEIGHT_FACTOR: self.dxf_height_factor.value(),
            algorithm.FALLBACK_HEIGHT: self.fallback_height.value(),
            algorithm.OUTPUT_DXF: temporary_dxf_path,
            algorithm.OUTPUT_POINTS: point_path,
        }

        try:
            results, success = algorithm.run(
                parameters,
                context,
                feedback,
                {},
                False,
            )
            if not success or results is None:
                raise QgsProcessingException("라벨 위치 계산 결과를 받지 못했습니다.")

            self._write_utf8_cpg(point_path)
            label_layer = QgsVectorLayer(point_path, os.path.splitext(os.path.basename(point_path))[0], "ogr")
            if not label_layer.isValid():
                raise QgsProcessingException(f"지번 라벨 SHP를 불러오지 못했습니다: {point_path}")
            label_layer.setProviderEncoding("UTF-8")

            self._apply_point_label_overlay(layer, label_layer)
            self.progress.setValue(100)
            self.status.setStyleSheet("color: rgb(22, 125, 72);")
            self.status.setText(f"원본 지적도 위에 지번 포인트 라벨을 표시했습니다 · {point_path}")
            if self.iface is not None:
                self.iface.mapCanvas().refresh()
                self.iface.messageBar().pushSuccess(
                    "K_Auto",
                    f"'{layer.name()}' 위에 지번 포인트 라벨을 표시했습니다.",
                )
            print(
                f"[지번 라벨] '{layer.name()}' 위에 포인트 라벨 레이어 적용"
            )
            return label_layer
        except QgsProcessingException as error:
            self._show_error(str(error))
        except Exception as error:
            self._show_error(f"예상하지 못한 오류: {error}")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            self.source_label_button.setEnabled(True)
            if os.path.exists(temporary_dxf_path):
                os.remove(temporary_dxf_path)
        return None

    def _apply_point_label_overlay(self, source_layer, label_layer):
        project = QgsProject.instance()
        source_layer_id = source_layer.id()
        for existing_layer in list(project.mapLayers().values()):
            if existing_layer.customProperty("k_auto/jibun_source_layer_id") == source_layer_id:
                project.removeMapLayer(existing_layer.id())

        source_layer.setLabelsEnabled(False)
        source_layer.triggerRepaint()

        label_layer.setName(f"{source_layer.name()}_지번 라벨")
        label_layer.setCustomProperty("k_auto/jibun_source_layer_id", source_layer_id)
        label_layer.setCustomProperty("skipMemoryLayersCheck", 1)
        style_path = os.path.join(self.plugin_dir, "jibun_label_style.qml")
        if not os.path.exists(style_path):
            raise QgsProcessingException("지번 포인트 라벨 스타일 파일을 찾지 못했습니다.")
        style_message, style_ok = label_layer.loadNamedStyle(style_path)
        if not style_ok:
            raise QgsProcessingException(
                f"지번 포인트 라벨 스타일을 적용하지 못했습니다: {style_message}"
            )
        label_layer.setLabelsEnabled(True)
        project.addMapLayer(label_layer, True)
        label_layer.triggerRepaint()

    def _load_point_layer(self, point_path):
        layer_name = os.path.splitext(os.path.basename(point_path))[0]
        point_layer = QgsVectorLayer(point_path, layer_name, "ogr")
        if not point_layer.isValid():
            raise QgsProcessingException(
                "포인트 SHP는 저장했지만 QGIS에서 다시 불러오지 못했습니다."
            )

        point_layer.setProviderEncoding("UTF-8")

        style_path = os.path.join(self.plugin_dir, "jibun_label_style.qml")
        if os.path.exists(style_path):
            style_message, style_ok = point_layer.loadNamedStyle(style_path)
            if style_ok:
                point_layer.triggerRepaint()
            else:
                print(f"[지번 내보내기] 스타일 적용 실패: {style_message}")
        else:
            print("[지번 내보내기] 스타일 파일이 없어 기본 스타일로 불러왔습니다.")
        QgsProject.instance().addMapLayer(point_layer)

    @staticmethod
    def _write_utf8_cpg(point_path):
        cpg_path = os.path.splitext(point_path)[0] + ".cpg"
        with open(cpg_path, "w", encoding="ascii", newline="") as cpg_file:
            cpg_file.write("UTF-8")

    def _warn(self, message):
        QtWidgets.QMessageBox.warning(self.dock_widget, "입력 확인", message)

    def _show_download_error(self, message):
        from .error_text import humanize

        message = humanize(message, 1000)
        self.download_status.setStyleSheet("color: rgb(180, 45, 45);")
        self.download_status.setText(f"실패: {message}")
        QtWidgets.QMessageBox.critical(self.dock_widget, "연속지적도 받기", message)

    def _show_error(self, message):
        from .error_text import humanize

        message = humanize(message, 1000)
        self.status.setStyleSheet("color: rgb(180, 45, 45);")
        self.status.setText(f"실패: {message}")
        print(f"[지번 내보내기 오류] {message}")
        QtWidgets.QMessageBox.critical(
            self.dock_widget,
            "지번 내보내기 실패",
            f"{message}\n\n입력 레이어의 좌표계와 저장 경로를 확인하세요.",
        )


def setup_spatial_tools_tab(iface, dock_widget, plugin_dir):
    return JibunExportTabController(iface, dock_widget, plugin_dir)
