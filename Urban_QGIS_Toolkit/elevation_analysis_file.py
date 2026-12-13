
import json
import math
import os
import re
import threading
import zipfile

from osgeo import gdal, ogr, osr
from qgis.PyQt import QtCore, QtGui, QtWidgets
from qgis.analysis import QgsGridFileWriter, QgsInterpolator, QgsTinInterpolator
from qgis.core import (
    QgsApplication,
    QgsColorRampShader,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsFeature,
    QgsFeatureRequest,
    QgsFieldProxyModel,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsMapLayerProxyModel,
    QgsProject,
    QgsRasterBandStats,
    QgsRasterLayer,
    QgsRasterShader,
    QgsRectangle,
    QgsSettings,
    QgsSingleBandPseudoColorRenderer,
    QgsSingleSymbolRenderer,
    QgsStyle,
    QgsVectorLayer,
)
from qgis.gui import QgsProjectionSelectionDialog

from .utils import check_playwright_installed
from qgis.PyQt.QtWidgets import QMessageBox
from .download_toggle import DownloadToggle
from .download_progress_file import DownloadWatcher
from .vworld_login import cancel_download_task, vworld_download_named_file


gdal.UseExceptions()

DEFAULT_OUTPUT_FOLDER_NAME = "●표고경사"
LEGACY_OUTPUT_FOLDER_NAME = "표고분석"

DEFAULT_DATA_FOLDER_NAME = "qgis_shp"


def default_data_root():
    from . import download_registry as registry

    return registry.last_root() or os.path.join(project_home_or_desktop(), DEFAULT_DATA_FOLDER_NAME)


def project_home_or_desktop():
    home = QgsProject.instance().homePath()
    if not home:
        from .utils import data_desktop_folder

        return data_desktop_folder()
    return os.path.normpath(home)


def _project_location_signals():
    project = QgsProject.instance()
    return (project.fileNameChanged, project.homePathChanged)


def browse_start_folder(text):
    path = os.path.normpath((text or "").strip() or default_data_root())
    while path and not os.path.isdir(path):
        parent = os.path.dirname(path)
        if parent == path:
            return ""
        path = parent
    return path


def connect_project_location_changed(slot):
    for signal in _project_location_signals():
        signal.connect(slot)


def disconnect_project_location_changed(slot):
    for signal in _project_location_signals():
        try:
            signal.disconnect(slot)
        except TypeError:
            pass


def connect_home_path_placeholder(line_edit, make_text):
    def update(*_args):
        try:
            line_edit.setPlaceholderText(make_text())
        except RuntimeError:
            disconnect_project_location_changed(update)

    update()
    connect_project_location_changed(update)
    from . import download_registry as registry

    registry.add_root_listener(update)


PROVINCES = (
    ("서울특별시", "서울"),
    ("부산광역시", "부산"),
    ("대구광역시", "대구"),
    ("인천광역시", "인천"),
    ("광주광역시", "광주"),
    ("대전광역시", "대전"),
    ("울산광역시", "울산"),
    ("세종특별자치시", "세종"),
    ("경기도", "경기"),
    ("강원특별자치도", "강원"),
    ("충청북도", "충북"),
    ("충청남도", "충남"),
    ("전북특별자치도", "전북"),
    ("전라남도", "전남"),
    ("경상북도", "경북"),
    ("경상남도", "경남"),
    ("제주특별자치도", "제주"),
)

PROVINCE_ALIASES = {
    "서울특별시": "서울",
    "부산광역시": "부산",
    "대구광역시": "대구",
    "인천광역시": "인천",
    "광주광역시": "광주",
    "대전광역시": "대전",
    "울산광역시": "울산",
    "세종특별자치시": "세종",
    "세종시": "세종",
    "경기도": "경기",
    "강원도": "강원",
    "강원특별자치도": "강원",
    "충청북도": "충북",
    "충청남도": "충남",
    "전라북도": "전북",
    "전북특별자치도": "전북",
    "전라남도": "전남",
    "경상북도": "경북",
    "경상남도": "경남",
    "제주도": "제주",
    "제주특별자치도": "제주",
}

DISTRICTS = {
    "서울": "강남구,강동구,강북구,강서구,관악구,광진구,구로구,금천구,노원구,도봉구,동대문구,동작구,마포구,서대문구,서초구,성동구,성북구,송파구,양천구,영등포구,용산구,은평구,종로구,중구,중랑구".split(","),
    "부산": "강서구,금정구,기장군,남구,동구,동래구,부산진구,북구,사상구,사하구,서구,수영구,연제구,영도구,중구,해운대구".split(","),
    "대구": "남구,달서구,달성군,동구,북구,서구,수성구,중구,군위군".split(","),
    "인천": "강화군,계양구,남동구,동구,미추홀구,부평구,서구,연수구,옹진군,중구".split(","),
    "광주": "광산구,남구,동구,북구,서구".split(","),
    "대전": "대덕구,동구,서구,유성구,중구".split(","),
    "울산": "남구,동구,북구,울주군,중구".split(","),
    "세종": ["세종시"],
    "경기": "가평군,고양시 덕양구,고양시 일산동구,고양시 일산서구,과천시,광명시,광주시,구리시,군포시,김포시,남양주시,동두천시,부천시 소사구,부천시 오정구,부천시 원미구,성남시 분당구,성남시 수정구,성남시 중원구,수원시 권선구,수원시 영통구,수원시 장안구,수원시 팔달구,시흥시,안산시 단원구,안산시 상록구,안성시,안양시 동안구,안양시 만안구,양주시,양평군,여주시,연천군,오산시,용인시 기흥구,용인시 수지구,용인시 처인구,의왕시,의정부시,이천시,파주시,평택시,포천시,하남시,화성시".split(","),
    "강원": "강릉시,고성군,동해시,삼척시,속초시,양구군,양양군,영월군,원주시,인제군,정선군,철원군,춘천시,태백시,평창군,홍천군,화천군,횡성군".split(","),
    "충북": "괴산군,단양군,보은군,영동군,옥천군,음성군,제천시,증평군,진천군,청주시 상당구,청주시 서원구,청주시 청원구,청주시 흥덕구,충주시".split(","),
    "충남": "계룡시,공주시,금산군,논산시,당진시,보령시,부여군,서산시,서천군,아산시,예산군,천안시 동남구,천안시 서북구,청양군,태안군,홍성군".split(","),
    "전북": "고창군,군산시,김제시,남원시,무주군,부안군,순창군,완주군,익산시,임실군,장수군,전주시 덕진구,전주시 완산구,정읍시,진안군".split(","),
    "전남": "강진군,고흥군,곡성군,광양시,구례군,나주시,담양군,목포시,무안군,보성군,순천시,신안군,여수시,영광군,영암군,완도군,장성군,장흥군,진도군,함평군,해남군,화순군".split(","),
    "경북": "경산시,경주시,고령군,구미시,김천시,문경시,봉화군,상주시,성주군,안동시,영덕군,영양군,영주시,영천시,예천군,울릉군,울진군,의성군,청도군,청송군,칠곡군,포항시 남구,포항시 북구".split(","),
    "경남": "거제시,거창군,고성군,김해시,남해군,밀양시,사천시,산청군,양산시,의령군,진주시,창녕군,창원시 마산합포구,창원시 마산회원구,창원시 성산구,창원시 의창구,창원시 진해구,통영시,하동군,함안군,함양군,합천군".split(","),
    "제주": ["서귀포시", "제주시"],
}

ELEVATION_FIELD_NAMES = (
    "등고수치",
    "cont",
    "contour",
    "elev",
    "elevation",
    "height",
    "z_value",
    "zvalue",
    "altitude",
    "value",
    "표고",
    "수치",
)


SOURCE_VWORLD = "vworld"
SOURCE_NGII = "ngii"
SOURCE_LAYER = "layer"
SOURCES = (
    (SOURCE_VWORLD, "VWorld 공간정보 다운로드"),
    (SOURCE_NGII, "국토지리정보원 수치지형도"),
    (SOURCE_LAYER, "SHP 파일 선택"),
)
GROUP_TITLES = {
    SOURCE_VWORLD: "표고경사도 (VWorld 공간정보 다운로드)",
    SOURCE_NGII: "표고경사도 (국토지리정보원 수치지형도)",
    SOURCE_LAYER: "표고경사도 (등고선 레이어)",
}
NGII_CONTOUR_FILTER = "Layer LIKE 'F00171%'"
NGII_SCALE = 5000
RANGE_ZONE = "zone"
RANGE_DISTRICT = "district"
RANGE_CANVAS = "canvas"
CANVAS_PROPERTY = "khg/canvas_zone"
ZONE_CONTOUR_MARGIN = 200.0
SETTINGS = "khg_plugin/"

DEFAULT_ELEVATION_BREAKS = "50, 100, 150, 200, 250"
DEFAULT_SLOPE_BREAKS = "5, 10, 15, 20, 25"


def parse_class_breaks(text):
    values = set()
    for part in re.split(r"[,\s]+", str(text or "").strip()):
        if not part:
            continue
        try:
            value = float(part)
        except ValueError:
            raise ValueError(f"'{part}' 는 숫자가 아닙니다(예: 50, 100, 150)") from None
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"'{part}' 는 0 보다 큰 수여야 합니다")
        values.add(value)
    if not values:
        raise ValueError("경계값을 하나 이상 적어 주세요(예: 50, 100, 150)")
    return tuple(sorted(values))


def break_labels(breaks, unit):
    labels = [f"{breaks[0]:g}{unit} 미만"]
    labels += [f"{low:g}–{high:g}{unit}" for low, high in zip(breaks, breaks[1:])]
    return labels + [f"{breaks[-1]:g}{unit} 이상"]


def describe_classes(value, unit):
    if isinstance(value, (tuple, list)):
        return f"범례 {len(value) + 1}개"
    return f"{value:g}{unit} 구간"


def ramp_position_colors(stops, count):
    colors = []
    for index in range(count):
        position = index / max(count - 1, 1) * (len(stops) - 1)
        left = int(math.floor(position))
        right = min(left + 1, len(stops) - 1)
        ratio = position - left
        colors.append(QtGui.QColor(
            round(stops[left].red() + (stops[right].red() - stops[left].red()) * ratio),
            round(stops[left].green() + (stops[right].green() - stops[left].green()) * ratio),
            round(stops[left].blue() + (stops[right].blue() - stops[left].blue()) * ratio),
        ))
    return colors


class BreaksEdit(QtWidgets.QLineEdit):

    def __init__(self, settings_key, default, parent=None):
        super().__init__(parent)
        self.settings_key = settings_key
        self.setText(str(QtCore.QSettings().value(settings_key, default) or default))
        self.setPlaceholderText(default)
        self.textChanged.connect(lambda text: QtCore.QSettings().setValue(self.settings_key, text))

    def value(self):
        return parse_class_breaks(self.text())


def replace_with_breaks_edit(spin, settings_key, default, tooltip):
    parent = spin.parentWidget()
    edit = BreaksEdit(settings_key, default, parent)
    edit.setObjectName(spin.objectName().replace("spin_", "edit_") + "_breaks")
    edit.setToolTip(tooltip)
    layout = parent.layout() if parent is not None else None
    index = layout.indexOf(spin) if layout is not None else -1
    if isinstance(layout, QtWidgets.QGridLayout) and index >= 0:
        row, column, row_span, column_span = layout.getItemPosition(index)
        layout.addWidget(edit, row, column, row_span, column_span)
    elif isinstance(layout, QtWidgets.QBoxLayout) and index >= 0:
        layout.insertWidget(index, edit)
    spin.hide()
    spin.setEnabled(False)
    return edit


class ElevationAnalysisController(QtCore.QObject):

    def __init__(self, iface, dock_widget):
        super().__init__(dock_widget)
        self.iface = iface
        self.dock_widget = dock_widget
        self._bind_group()

    def _bind_group(self):
        dock = self.dock_widget
        self.province_combo = dock.combo_elevation_province
        self.district_combo = dock.combo_elevation_district
        self.output_crs_combo = dock.combo_elevation_output_crs
        self.output_crs_button = dock.btn_elevation_select_crs
        self.clip_boundary_checkbox = dock.cb_elevation_clip_boundary
        self.pixel_size = dock.spin_elevation_pixel_size
        self.contour_interval = replace_with_breaks_edit(
            dock.spin_elevation_contour_interval, SETTINGS + "elevation_breaks", DEFAULT_ELEVATION_BREAKS,
            "표고 경계값(m, 쉼표로 구분). 예: 50, 100, 150, 200, 250 → 50 m 미만 · 50–100 … · 250 m 이상")
        if hasattr(dock, "label_elevation_contour_interval"):
            dock.label_elevation_contour_interval.setText("표고 경계(m)")
        self.progress = dock.progress_elevation_analysis
        self.status = dock.label_elevation_status
        self._watcher = DownloadWatcher(None, self.status.setText, self.progress.setValue)
        self.run_button = dock.btn_elevation_analysis
        self.existing_button = getattr(dock, "btn_elevation_analysis_existing", None)
        self._use_existing = False
        self.contour_layer_combo = dock.combo_elevation_contour_layer
        self.contour_field_combo = dock.combo_elevation_contour_field
        self.elevation_checkbox = dock.cb_elevation_tin
        self.slope_checkbox = dock.cb_elevation_slope
        self.slope_interval = replace_with_breaks_edit(
            dock.spin_elevation_slope_interval, SETTINGS + "slope_breaks", DEFAULT_SLOPE_BREAKS,
            "경사 경계값(°, 쉼표로 구분). 예: 5, 10, 15, 20, 25 → 5° 미만 · 5–10 … · 25° 이상")
        if hasattr(dock, "label_elevation_slope_interval"):
            dock.label_elevation_slope_interval.setText("경사 경계(°)")
        self.elevation_checkbox.toggled.connect(self.contour_interval.setEnabled)
        self.slope_checkbox.toggled.connect(self.slope_interval.setEnabled)
        self.contour_interval.setEnabled(self.elevation_checkbox.isChecked())
        self.slope_interval.setEnabled(self.slope_checkbox.isChecked())

        self.source_combo = dock.combo_elevation_source
        self.source_crs_combo = dock.combo_elevation_crs
        self.source_combo.clear()
        for value, label in SOURCES:
            self.source_combo.addItem(label, value)
        saved_source = QgsSettings().value(SETTINGS + "elevation_source", SOURCE_VWORLD)
        self.source_combo.setCurrentIndex(max(0, self.source_combo.findData(saved_source)))

        self.contour_layer_combo.setFilters(QgsMapLayerProxyModel.LineLayer)
        self.contour_field_combo.setFilters(QgsFieldProxyModel.Numeric)
        self.contour_layer_combo.layerChanged.connect(self._on_contour_layer_changed)
        self._on_contour_layer_changed(self.contour_layer_combo.currentLayer())

        self.zone_layer_combo = getattr(dock, "combo_elevation_zone_layer", None)
        self.range_zone_radio = getattr(dock, "rb_elevation_range_zone", None)
        self.range_district_radio = getattr(dock, "rb_elevation_range_district", None)
        self.range_canvas_radio = getattr(dock, "rb_elevation_range_canvas", None)
        if self.zone_layer_combo is not None:
            self.zone_layer_combo.setFilters(QgsMapLayerProxyModel.PolygonLayer)
            try:
                self.zone_layer_combo.setAllowEmptyLayer(True, "구역계 레이어 선택")
            except TypeError:
                self.zone_layer_combo.setAllowEmptyLayer(True)
            self.zone_layer_combo.setLayer(None)
            self._range_group = QtWidgets.QButtonGroup(self)
            self._range_group.addButton(self.range_zone_radio)
            self._range_group.addButton(self.range_district_radio)
            if self.range_canvas_radio is not None:
                self._range_group.addButton(self.range_canvas_radio)
            saved_range = QgsSettings().value(SETTINGS + "elevation_ngii_range", RANGE_ZONE)
            if saved_range == RANGE_CANVAS and self.range_canvas_radio is not None:
                self.range_canvas_radio.setChecked(True)
            else:
                (self.range_district_radio if saved_range == RANGE_DISTRICT else self.range_zone_radio).setChecked(True)
            self.range_zone_radio.toggled.connect(self._on_range_changed)
            self.range_district_radio.toggled.connect(self._on_range_changed)
            if self.range_canvas_radio is not None:
                self.range_canvas_radio.toggled.connect(self._on_range_changed)

        self.province_combo.clear()
        for display_name, file_token in PROVINCES:
            self.province_combo.addItem(display_name, file_token)
        self.source_crs_combo.setEnabled(False)
        self.output_crs_combo.clear()
        for short_text, full_text, authid in (
            ("EPSG:5186 GRS80", "GRS80 중부원점 (EPSG:5186)", "EPSG:5186"),
            ("EPSG:5174 Bessel", "Bessel 수정 중부원점 (EPSG:5174)", "EPSG:5174"),
        ):
            self.output_crs_combo.addItem(short_text, authid)
            self.output_crs_combo.setItemData(
                self.output_crs_combo.count() - 1, full_text, QtCore.Qt.ItemDataRole.ToolTipRole
            )
        self.district_combo.lineEdit().setPlaceholderText("예: 안동시 / 청주시 흥덕구")

        self.output_crs_button.setIcon(
            QgsApplication.getThemeIcon("mActionSetProjection.svg")
        )
        self.output_crs_button.clicked.connect(self._choose_output_crs)
        self.province_combo.currentIndexChanged.connect(self._populate_districts)
        self._populate_districts()

        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        self.clip_boundary_checkbox.toggled.connect(self._apply_source_ui)
        self._apply_source_ui()

        self.output_dir_edit = dock.input_elevation_output_dir
        self.output_dir_browse = dock.btn_elevation_output_browse
        self.output_dir_browse.setIcon(QgsApplication.getThemeIcon("mActionFileOpen.svg"))
        self.output_dir_browse.clicked.connect(self._choose_output_root)
        connect_home_path_placeholder(self.output_dir_edit, default_data_root)

        self._download_task = None
        self._zone_job = None
        self._zone_fetch = None
        self.run_toggle = DownloadToggle(self.run_button, self.primary_run, self.cancel_download)
        if self.existing_button is not None:
            self.existing_button.clicked.connect(lambda _checked=False: self.run(use_existing=True))
        self._idle = True
        self.province_combo.currentIndexChanged.connect(self._sync_run_buttons)
        self.district_combo.currentTextChanged.connect(self._sync_run_buttons)
        self.output_dir_edit.textChanged.connect(self._sync_run_buttons)
        connect_project_location_changed(self._on_project_location_changed)
        self._sync_run_buttons()

        self.dock_widget.elevation_status = self.status
        self.dock_widget.elevation_run_button = self.run_button

    def _set_running(self, running):
        self.run_toggle.set_running(running)
        self._sync_run_buttons()

    def _set_idle(self, idle):
        self._idle = idle
        self._sync_run_buttons()

    RUN_TEXTS = {
        "layer": ("선택 레이어로 분석", "위 [등고선 레이어]에서 고른 레이어로 분석합니다(다운로드 없음)."),
        "ngii": ("수치지형도로 분석", "[수치지형도] 탭에서 받아 둔 1:5,000 도엽(DXF) 중 분석 범위(구역계 또는 시군구)에\n"
                                    "걸치는 도엽의 등고선으로 분석합니다(다운로드 없음). 모자라면 [수치지형도] 탭을 열어 드립니다."),
        "existing": ("기존 파일로 분석", "받아 둔 수치지형도로 분석합니다(다운로드 없음).\n"
                                       "받아 둔 폴더가 여럿이면 고르는 창이 뜹니다."),
        "new": ("신규 다운로드 후 분석", "VWorld 에서 이 시군구 수치지형도를 받아 분석합니다."),
        "vworld_zone": ("VWorld 등고선으로 분석", "구역계가 걸친 시군구를 자동으로 찾아, 그 VWorld 수치지형도 중\n"
                                       "구역계 근처 도엽만 골라 분석합니다. 받아 둔 ZIP 이 없으면 받습니다(로그인 필요)."),
    }

    def run_state(self):
        if self.source() == SOURCE_LAYER:
            return "layer"
        if self.source() == SOURCE_NGII:
            return "ngii"
        if self._zone_range_active():
            return "vworld_zone"
        try:
            district_text = self.district_combo.currentText().strip()
            province_token = self.province_combo.currentData()
            if province_token == "세종":
                district_text = "세종시"
            if not province_token or not district_text:
                return "new"
            filename = self._vworld_filename(province_token, district_text)
            analysis_name = os.path.splitext(filename)[0].replace("2MAP5000_SHP_", "")
            return "existing" if self._existing_zip_folders(filename, analysis_name) else "new"
        except Exception:
            return "new"

    def primary_run(self):
        self.run(use_existing=(self.run_state() == "existing"))

    def _on_project_location_changed(self, *_args):
        try:
            if not self.output_dir_edit.text().strip():
                self._sync_run_buttons()
        except RuntimeError:
            disconnect_project_location_changed(self._on_project_location_changed)

    def _sync_run_buttons(self, *_args):
        if not hasattr(self, "run_toggle"):
            return
        text, tooltip = self.RUN_TEXTS[self.run_state()]
        self.run_toggle.start_text = text
        self.run_toggle.start_tooltip = tooltip
        if self.run_toggle.running:
            return
        self.run_button.setText(text)
        self.run_button.setToolTip(tooltip)
        for button in (self.run_button, self.existing_button):
            if button is not None and not self._idle and button.hasFocus():
                button.clearFocus()
        self.run_button.setEnabled(self._idle)
        if self.existing_button is not None:
            self.existing_button.setEnabled(self._idle)

    def _choose_output_crs(self):
        current_crs = QgsCoordinateReferenceSystem(
            self.output_crs_combo.currentData() or "EPSG:5186"
        )
        dialog = QgsProjectionSelectionDialog(self.dock_widget)
        dialog.setWindowTitle("결과 좌표계 선택")
        dialog.setCrs(current_crs)
        if dialog.exec():
            self._set_output_crs(dialog.crs())

    def _set_output_crs(self, crs):
        if not crs.isValid():
            return

        while self.output_crs_combo.count() > 2:
            self.output_crs_combo.removeItem(2)

        authid = crs.authid()
        if not authid:
            return
        for index in range(self.output_crs_combo.count()):
            if self.output_crs_combo.itemData(index) == authid:
                self.output_crs_combo.setCurrentIndex(index)
                return

        description = crs.description()
        display_text = f"{authid} {description}" if description else authid
        self.output_crs_combo.addItem(display_text, authid)
        self.output_crs_combo.setItemData(
            2,
            f"{description} ({authid})" if description else authid,
            QtCore.Qt.ItemDataRole.ToolTipRole,
        )
        self.output_crs_combo.setCurrentIndex(2)

    def _choose_output_root(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self.dock_widget, "저장 폴더 (결과는 그 아래 ●표고경사)", browse_start_folder(self.output_dir_edit.text())
        )
        if path:
            self.output_dir_edit.setText(os.path.normpath(path))

    def _data_root(self):
        return self.output_dir_edit.text().strip() or default_data_root()

    def _output_directory(self, analysis_name, create=True):
        output_directory = os.path.join(self._data_root(), DEFAULT_OUTPUT_FOLDER_NAME, analysis_name)
        if create:
            os.makedirs(output_directory, exist_ok=True)
        return output_directory

    def _legacy_zip_folder(self, analysis_name):
        return os.path.join(project_home_or_desktop(), LEGACY_OUTPUT_FOLDER_NAME, analysis_name)

    def _choose_existing_zip(self, filename, analysis_name):
        from . import download_registry as registry
        from datetime import datetime

        candidates = self._existing_zip_folders(filename, analysis_name)
        if not candidates:
            self.status.setText(f"받아 둔 수치지형도가 없습니다({filename}). [신규 다운로드 후 분석]을 누르세요.")
            self.status.setStyleSheet("color: rgb(180, 45, 45);")
            return None
        if len(candidates) == 1:
            return os.path.join(candidates[0], filename)
        current = self._output_directory(analysis_name, create=False)
        rows = []
        for folder in candidates:
            modified = datetime.fromtimestamp(os.path.getmtime(os.path.join(folder, filename)))
            rows.append((folder, f"{filename} · 받은 날 {modified:%Y-%m-%d}"
                                 + (" · 지금 결과 폴더" if folder == current else "")))
        answer = registry.ask_reuse(
            self.dock_widget, "받아 둔 수치지형도 고르기",
            f"{analysis_name} 수치지형도를 받아 둔 폴더가 여럿입니다. 어느 것으로 분석할까요?\n"
            "(결과는 지금 결과 폴더에 만듭니다)",
            rows, allow_update=False, new_text=None,
        )
        if answer is None:
            return None
        return os.path.join(answer[1], filename)

    def _existing_zip_folders(self, filename, analysis_name):
        from . import download_registry as registry

        def has_zip(folder):
            return os.path.isfile(os.path.join(folder, filename))

        current = self._output_directory(analysis_name, create=False)
        candidates = [current] if has_zip(current) else []
        candidates += registry.other_locations(
            "수치지형도", filename, current, has_zip, extra=[self._legacy_zip_folder(analysis_name)]
        )
        return candidates

    def _offer_existing_zip(self, filename, analysis_name):
        from . import download_registry as registry
        from datetime import datetime

        def has_zip(folder):
            return os.path.isfile(os.path.join(folder, filename))

        current = self._output_directory(analysis_name, create=False)
        candidates = [current] if has_zip(current) else []
        candidates += registry.other_locations(
            "수치지형도", filename, current, has_zip, extra=[self._legacy_zip_folder(analysis_name)]
        )
        if not candidates:
            return "new"
        rows = []
        for folder in candidates:
            modified = datetime.fromtimestamp(os.path.getmtime(os.path.join(folder, filename)))
            rows.append((folder, f"{filename} · 받은 날 {modified:%Y-%m-%d}"
                                 + (" · 지금 결과 폴더" if folder == current else "")))
        answer = registry.ask_reuse(
            self.dock_widget,
            "받아 둔 수치지형도가 있습니다",
            f"{analysis_name} 수치지형도를 이미 받은 폴더가 있습니다.\n"
            "받아 둔 자료로 분석할까요, VWorld 에서 새로 받을까요?\n"
            "(수치지형도는 기준일을 비교할 수 없어 받은 날을 보여 줍니다. 결과는 지금 결과 폴더에 만듭니다)",
            rows,
            allow_update=False,
            new_text="새로 받기 (최신본)",
        )
        if answer is None:
            return None
        action, folder = answer
        if action == registry.NEW:
            return "new"
        return os.path.join(folder, filename)

    def source(self):
        return self.source_combo.currentData() or SOURCE_VWORLD

    def ngii_range(self):
        radio = getattr(self, "range_zone_radio", None)
        if radio is None or getattr(self, "zone_layer_combo", None) is None:
            return RANGE_DISTRICT
        canvas = getattr(self, "range_canvas_radio", None)
        if canvas is not None and canvas.isChecked():
            return RANGE_CANVAS
        return RANGE_ZONE if radio.isChecked() else RANGE_DISTRICT

    def _zone_range_active(self):
        return self.source() in (SOURCE_VWORLD, SOURCE_NGII) and self.ngii_range() in (RANGE_ZONE, RANGE_CANVAS)

    def _on_range_changed(self, checked=True):
        if not checked:
            return
        QgsSettings().setValue(SETTINGS + "elevation_ngii_range", self.ngii_range())
        self._on_source_changed()

    def _on_source_changed(self, *_args):
        QgsSettings().setValue(SETTINGS + "elevation_source", self.source())
        self._apply_source_ui()
        source = self.source()
        if source == SOURCE_LAYER:
            layer = self.contour_layer_combo.currentLayer()
            text = (f"'{layer.name()}' 등고선으로 분석합니다. (다운로드·로그인 불필요)" if layer is not None
                    else "프로젝트에 등고선(선) 레이어가 없습니다. 먼저 불러오세요.")
        elif source == SOURCE_NGII and self.ngii_range() in (RANGE_ZONE, RANGE_CANVAS):
            text = "[수치지형도] 탭에서 받아 둔 도엽 중 구역계에 걸치는 1:5,000 도엽(DXF) 등고선으로 분석합니다."
        elif source == SOURCE_NGII:
            text = "[수치지형도] 탭에서 받아 둔 이 시군구의 1:5,000 도엽(DXF) 등고선으로 분석합니다."
        elif self.ngii_range() in (RANGE_ZONE, RANGE_CANVAS):
            text = ("구역계(현재 화면)가 걸친 시군구를 자동으로 찾아 그 VWorld 수치지형도 중 "
                    "구역계 근처 도엽만으로 분석합니다.")
        else:
            text = "시도·시군구의 VWorld 수치지형도를 내려받아 분석합니다."
        self.status.setText(text)
        self.status.setStyleSheet("color: rgb(85, 93, 109);")

    def _apply_source_ui(self, *_args):
        source = self.source()
        using_layer = source == SOURCE_LAYER
        layer = self.contour_layer_combo.currentLayer()
        self.contour_layer_combo.setEnabled(using_layer)
        self.contour_field_combo.setEnabled(using_layer and layer is not None)
        ngii = source in (SOURCE_VWORLD, SOURCE_NGII)
        zone_range = self._zone_range_active()
        dock = self.dock_widget
        for name in ("label_elevation_range", "rb_elevation_range_zone", "rb_elevation_range_canvas",
                     "rb_elevation_range_district"):
            widget = getattr(dock, name, None)
            if widget is not None:
                widget.setVisible(ngii)
        if getattr(self, "zone_layer_combo", None) is not None:
            self.zone_layer_combo.setVisible(zone_range)
            self.zone_layer_combo.setEnabled(self.ngii_range() == RANGE_ZONE)
            for widget in (getattr(dock, "label_elevation_contour_layer", None), self.contour_layer_combo,
                           getattr(dock, "label_elevation_contour_field", None), self.contour_field_combo):
                if widget is not None:
                    widget.setVisible(not ngii)
            if self.ngii_range() == RANGE_ZONE and self.zone_layer_combo.currentLayer() is None:
                topo_layer_combo = getattr(dock, "combo_topo_layer", None)
                if topo_layer_combo is not None and topo_layer_combo.currentLayer() is not None:
                    self.zone_layer_combo.setLayer(topo_layer_combo.currentLayer())
        self.clip_boundary_checkbox.setText("시군구 경계로 자르기")
        self.clip_boundary_checkbox.setEnabled(not zone_range)
        region = (not using_layer or self.clip_boundary_checkbox.isChecked()) and not zone_range
        self.province_combo.setEnabled(region)
        self.district_combo.setEnabled(region)
        group = getattr(self.dock_widget, "group_elevation_analysis", None)
        if group is not None:
            group.setTitle(GROUP_TITLES[source])
        if source == SOURCE_VWORLD:
            text, tooltip = "5186", "VWorld 수치지형도 등고선 좌표계: GRS80 중부원점 (EPSG:5186)"
        elif source == SOURCE_NGII:
            text, tooltip = "자동", ("수치지형도 도엽은 위치에 따라 서부·중부·동부·동해 원점(EPSG:5185~5188)으로 "
                                   "그려져 있어 도엽마다 맞는 좌표계를 씁니다.")
        elif layer is not None and layer.crs().isValid():
            authid = layer.crs().authid() or "사용자 정의"
            text = authid.replace("EPSG:", "")
            tooltip = f"등고선 레이어 좌표계: {layer.crs().description()} ({authid})"
        else:
            text, tooltip = "-", "등고선 레이어의 좌표계가 여기 보입니다."
        self.source_crs_combo.clear()
        self.source_crs_combo.addItem(text)
        self.source_crs_combo.setToolTip(tooltip)
        self._sync_run_buttons()

    def _on_contour_layer_changed(self, layer):
        self.contour_field_combo.setLayer(layer)
        if layer is not None:
            field_name = self._elevation_field_name_from_qgis(layer)
            if field_name:
                self.contour_field_combo.setField(field_name)
        self._apply_source_ui()

    @staticmethod
    def _elevation_field_name_from_qgis(layer):
        numeric_fields = [field.name() for field in layer.fields() if field.isNumeric()]
        normalized_fields = {
            re.sub(r"[^0-9a-z가-힣]", "", name.lower()): name for name in numeric_fields
        }
        for candidate in ELEVATION_FIELD_NAMES:
            key = re.sub(r"[^0-9a-z가-힣]", "", candidate.lower())
            if key in normalized_fields:
                return normalized_fields[key]
        if len(numeric_fields) == 1:
            return numeric_fields[0]
        return None

    def _populate_districts(self):
        province_token = self.province_combo.currentData()
        current_text = self.district_combo.currentText().strip()
        self.district_combo.blockSignals(True)
        self.district_combo.clear()
        self.district_combo.addItems(DISTRICTS.get(province_token, []))
        if current_text in DISTRICTS.get(province_token, []):
            self.district_combo.setCurrentText(current_text)
        self.district_combo.blockSignals(False)

    def _boundary_root(self):
        return self._data_root()

    @staticmethod
    def _boundary_codes(province_token, district_text):
        from .continuous_theme_file import district_codes

        if province_token == "세종":
            return {"36110"}
        sido_names = {name for name, token in PROVINCE_ALIASES.items() if token == province_token}
        return district_codes(district_text, sido_names | {province_token}) if district_text else set()

    def _prepare_boundary(self, province_token, district_text):
        from .boundary_file import boundary_folder, boundary_geojson_4326, build_city_boundary, find_boundary_zip
        from .continuous_theme_file import run_without_freezing

        codes = self._boundary_codes(province_token, district_text)
        if not codes:
            QtWidgets.QMessageBox.warning(
                self.dock_widget,
                "시군구 확인",
                "시군 경계로 자르려면 시도·시군구를 골라 주세요. (위치 버튼으로 화면 중심을 고를 수도 있습니다)",
            )
            return None
        root = self._boundary_root()
        boundary_path = os.path.join(
            boundary_folder(root), "시군구 경계", f"{province_token} {district_text or '세종시'} 경계.gpkg"
        )
        try:
            if not os.path.isfile(boundary_path):
                zip_path = find_boundary_zip(root)
                if zip_path is None:
                    self._download_boundary(root)
                    return None
                self.status.setText(f"{district_text} 경계 만드는 중(법정구역정보)...")
                self.status.setStyleSheet("color: rgb(85, 93, 109);")
                run_without_freezing(build_city_boundary, zip_path, codes, boundary_path)
            return boundary_geojson_4326(boundary_path)
        except Exception as error:
            self._show_failure(RuntimeError(f"시군구 경계를 만들지 못했습니다: {error}"))
            return None

    def _download_boundary(self, root):
        from .boundary_file import boundary_job
        from .continuous_theme_file import vworld_ready
        from .vworld_login import vworld_download_matching_file

        os.makedirs(root, exist_ok=True)
        if not vworld_ready(self.iface, self.dock_widget, root):
            return
        job = boundary_job(root)
        self._set_running(True)
        self.status.setText("시군구 경계 자료(법정구역정보, 전국 약 120MB) 받는 중...")
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        started = self._download_task = vworld_download_matching_file(
            self.dock_widget,
            job["dataset_id"],
            job["regex"],
            job["folder"],
            save_name_builder=job["save_name_builder"],
            result_callback=self._on_boundary_downloaded,
            detail_url=job["detail_url"],
            row_name=job["row_name"],
        )
        if not started:
            self._set_running(False)
        self._watcher.watch(started, self.status.text(), bar_range=(0, 100))

    def cancel_download(self):
        self.status.setText("취소 중... 받던 파일을 멈추고 있습니다.")
        self.status.setStyleSheet("color: rgb(180, 45, 45);")
        cancel_download_task(self._download_task)

    def _on_download_stopped(self, _error_text, cancelled):
        self._set_running(False)
        if cancelled:
            self.progress.setValue(0)
            self.status.setText("다운로드를 취소했습니다.")
            self.status.setStyleSheet("color: rgb(180, 45, 45);")

    def _on_boundary_downloaded(self, result):
        self._set_running(False)
        if result.get("status") == "cancelled":
            self.progress.setValue(0)
            self.status.setText("시군구 경계 자료 다운로드를 취소했습니다.")
            self.status.setStyleSheet("color: rgb(180, 45, 45);")
            return
        if result.get("status") in ("downloaded", "skipped"):
            from .boundary_file import remember_boundary_zip
            remember_boundary_zip(result.get("path"))
            QtCore.QTimer.singleShot(0, lambda: self.run(use_existing=self._use_existing))
        else:
            self._show_failure(RuntimeError(
                f"시군구 경계(법정구역정보) 받기 실패: {result.get('error') or result.get('status')}"
            ))

    def run(self, use_existing=False):
        self._use_existing = use_existing
        source = self.source()
        province_token = self.province_combo.currentData()
        district_text = self.district_combo.currentText().strip()
        using_layer = source == SOURCE_LAYER
        contour_layer = self.contour_layer_combo.currentLayer() if using_layer else None
        if using_layer and contour_layer is None:
            QtWidgets.QMessageBox.warning(
                self.dock_widget, "등고선 레이어 확인", "분석할 등고선(선) 레이어를 골라 주세요."
            )
            return
        make_elevation = self.elevation_checkbox.isChecked()
        make_slope = self.slope_checkbox.isChecked()
        if not make_elevation and not make_slope:
            QtWidgets.QMessageBox.warning(
                self.dock_widget,
                "분석 항목 확인",
                "표고 또는 경사 중 하나 이상을 선택해 주세요.",
            )
            return
        if self._zone_range_active():
            if source == SOURCE_NGII:
                self._run_ngii_zone(make_elevation, make_slope)
            else:
                self._run_vworld_zone(make_elevation, make_slope)
            return
        if province_token == "세종" and not using_layer:
            district_text = "세종시"
            self.district_combo.setCurrentText(district_text)
        if not using_layer:
            if not district_text:
                QtWidgets.QMessageBox.warning(
                    self.dock_widget,
                    "시군구 확인",
                    "분석할 시군구를 입력해 주세요. 구가 있는 도시는 '청주시 흥덕구'처럼 입력합니다.",
                )
                return
            if source == SOURCE_VWORLD and not check_playwright_installed(self.iface):
                return

        target_crs_authid = self.output_crs_combo.currentData() or "EPSG:5186"
        try:
            slope_interval = self.slope_interval.value()
            self.contour_interval.value()
        except ValueError as error:
            QMessageBox.warning(self.dock_widget, "표고·경사 분석", f"표고·경사 경계값을 읽을 수 없습니다: {error}")
            return
        boundary_geometry_json = None
        district_boundary_json = None
        if self.clip_boundary_checkbox.isChecked() or source == SOURCE_NGII:
            district_boundary_json = self._prepare_boundary(province_token, district_text)
            if district_boundary_json is None:
                return
            if self.clip_boundary_checkbox.isChecked():
                boundary_geometry_json = district_boundary_json

        if source == SOURCE_NGII:
            self._run_with_ngii_sheets(
                province_token,
                district_text,
                district_boundary_json,
                target_crs_authid,
                boundary_geometry_json,
                make_elevation,
                make_slope,
                slope_interval,
            )
            return

        if using_layer:
            self._run_with_contour_layer(
                contour_layer,
                target_crs_authid,
                boundary_geometry_json,
                make_elevation,
                make_slope,
                slope_interval,
            )
            return

        filename = self._vworld_filename(province_token, district_text)
        analysis_name = os.path.splitext(filename)[0].replace("2MAP5000_SHP_", "")
        if use_existing:
            existing_zip = self._choose_existing_zip(filename, analysis_name)
            if existing_zip is None:
                return
        else:
            existing_zip = "new"
        try:
            output_directory = self._output_directory(analysis_name)
        except OSError as error:
            self._show_failure(RuntimeError(f"저장 폴더를 만들 수 없습니다: {error}"))
            return
        analysis_args = (
            analysis_name,
            float(self.pixel_size.value()),
            self.contour_interval.value(),
            target_crs_authid,
            boundary_geometry_json,
            make_elevation,
            make_slope,
            slope_interval,
        )
        if existing_zip != "new":
            from . import download_registry as registry
            registry.remember("수치지형도", filename, os.path.dirname(existing_zip))
            self._set_idle(False)
            self.progress.setValue(5)
            self._process_download(existing_zip, *analysis_args, output_directory=output_directory)
            return

        if not self._agree_download([filename]):
            return
        self._set_running(True)
        self.progress.setValue(5)
        self.status.setText(f"백그라운드에서 {filename} 찾는 중...")
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        QtWidgets.QApplication.processEvents()

        started = self._download_task = vworld_download_named_file(
            self.dock_widget,
            filename,
            output_directory,
            lambda zip_path: self._on_named_zip_downloaded(zip_path, filename, analysis_args),
            failed_callback=self._on_download_stopped,
        )
        if not started:
            self._set_running(False)
        self._watcher.watch(started, f"{filename} 받는 중...", bar_range=(5, 35))

    def _on_named_zip_downloaded(self, zip_path, filename, analysis_args):
        from . import download_registry as registry
        self._set_running(False)
        self._set_idle(False)
        registry.remember("수치지형도", filename, os.path.dirname(zip_path))
        return self._process_download(zip_path, *analysis_args)

    def _run_with_contour_layer(
        self,
        contour_layer,
        target_crs_authid,
        boundary_geometry_json,
        make_elevation,
        make_slope,
        slope_interval=5.0,
    ):
        field_name = self.contour_field_combo.currentField()
        if not field_name:
            QtWidgets.QMessageBox.warning(
                self.dock_widget,
                "등고 필드 확인",
                "등고선의 표고(높이) 숫자 필드를 '등고 필드'에서 선택해 주세요.",
            )
            return
        if not contour_layer.crs().isValid():
            QtWidgets.QMessageBox.warning(
                self.dock_widget,
                "좌표계 확인",
                "등고선 레이어의 좌표계가 정해져 있지 않습니다. 레이어 좌표계를 먼저 지정해 주세요.",
            )
            return

        analysis_name = re.sub(r'[\\/:*?"<>|\s]+', "_", contour_layer.name()).strip("_")
        analysis_name = analysis_name or "등고선"
        try:
            output_directory = self._output_directory(analysis_name)
        except OSError as error:
            self._show_failure(RuntimeError(f"저장 폴더를 만들 수 없습니다: {error}"))
            return
        self._set_idle(False)
        try:
            self._remove_result_group(analysis_name)
            boundary_geometry = None
            boundary_path = None
            if boundary_geometry_json is not None:
                boundary_path = os.path.join(
                    output_directory, f"{analysis_name}_시군구경계.gpkg"
                )
                self._set_status(15, "시군구 행정경계를 결과 좌표계로 변환 중...")
                boundary_geometry = self._write_boundary_geometry(
                    boundary_geometry_json,
                    target_crs_authid,
                    boundary_path,
                )
            source_gpkg = os.path.join(output_directory, f"{analysis_name}_원본등고선.gpkg")
            self._set_status(
                30, f"'{contour_layer.name()}' 등고선을 {target_crs_authid}로 정리 중..."
            )
            self._export_layer_contours(
                contour_layer,
                field_name,
                source_gpkg,
                target_crs_authid,
                boundary_geometry,
            )
        except Exception as error:
            self._show_failure(error)
            self._set_idle(True)
            return

        self._build_elevation_outputs(
            output_directory,
            analysis_name,
            source_gpkg,
            boundary_path,
            float(self.pixel_size.value()),
            self.contour_interval.value(),
            target_crs_authid,
            make_elevation,
            make_slope,
            slope_interval,
        )

    def _ngii_sheet_folders(self):
        from .topo_map_file import TOP_FOLDER, scale_folder_name

        roots = [self._data_root()]
        topo_root_edit = getattr(self.dock_widget, "input_topo_root", None)
        if topo_root_edit is not None and topo_root_edit.text().strip():
            roots.append(topo_root_edit.text().strip())
        roots.append(default_data_root())
        folders = []
        for root in roots:
            folder = os.path.normpath(os.path.join(root, TOP_FOLDER, scale_folder_name(NGII_SCALE)))
            if folder not in folders and os.path.isdir(folder):
                folders.append(folder)
        return folders

    def _find_ngii_sheets(self, boundary_json):
        from .topo_map_file import CRS_5179, read_index

        boundary = ogr.CreateGeometryFromJson(json.dumps(boundary_json))
        if boundary is None or boundary.IsEmpty():
            raise RuntimeError("시군구 경계 도형을 읽지 못했습니다.")
        district = QgsGeometry.fromWkt(boundary.ExportToWkt())
        district.transform(QgsCoordinateTransform(
            QgsCoordinateReferenceSystem("EPSG:4326"), QgsCoordinateReferenceSystem(CRS_5179), QgsProject.instance()
        ))
        found = {}
        rectangles = []
        for folder in self._ngii_sheet_folders():
            for number, entry in read_index(folder).items():
                bbox = entry.get("bbox")
                path = os.path.join(folder, entry.get("file", ""))
                if number in found or not bbox or not os.path.isfile(path):
                    continue
                rectangle = QgsGeometry.fromRect(QgsRectangle(*[float(value) for value in bbox]))
                if not rectangle.intersects(district):
                    continue
                found[number] = (path, entry.get("crs") or "EPSG:5186")
                rectangles.append(rectangle)
        if not found:
            return [], 0.0
        area = district.area()
        covered = QgsGeometry.unaryUnion(rectangles).intersection(district).area()
        return [found[number] for number in sorted(found)], (covered / area if area > 0 else 1.0)

    def _open_topo_tab(self, zone_layer=None):
        dock = self.dock_widget
        page = getattr(dock, "tab_topo_map", None)
        tabs = getattr(dock, "tabWidget", None)
        if page is not None and tabs is not None:
            tabs.setCurrentWidget(page)
        if zone_layer is not None and zone_layer.customProperty(CANVAS_PROPERTY):
            canvas_radio = getattr(dock, "rb_topo_canvas", None)
            if canvas_radio is not None:
                canvas_radio.setChecked(True)
            return
        if zone_layer is not None:
            layer_radio = getattr(dock, "rb_topo_layer", None)
            layer_combo = getattr(dock, "combo_topo_layer", None)
            if layer_radio is not None:
                layer_radio.setChecked(True)
            if layer_combo is not None:
                layer_combo.setLayer(zone_layer)
            return
        district_radio = getattr(dock, "rb_topo_district", None)
        if district_radio is not None:
            district_radio.setChecked(True)

    def _run_ngii_zone(self, make_elevation, make_slope):
        picked = self._zone_input("([수치지형도] 탭에서 도곽을 받을 때 쓴 구역계)")
        if picked is None:
            return
        layer, _zone_4326, zone_json = picked
        self._run_with_ngii_sheets(
            None,
            layer.name(),
            zone_json,
            self.output_crs_combo.currentData() or "EPSG:5186",
            None,
            make_elevation,
            make_slope,
            self.slope_interval.value(),
            zone_layer=layer,
        )

    def _zone_input(self, hint):
        from .zone_report_file import transformed, zone_geometry

        if self.ngii_range() == RANGE_CANVAS:
            return self._canvas_zone_input()
        layer = self.zone_layer_combo.currentLayer()
        if layer is None:
            QtWidgets.QMessageBox.warning(
                self.dock_widget, "구역계 레이어 확인", f"분석할 구역계(면) 레이어를 골라 주세요.\n{hint}"
            )
            return None
        if not layer.crs().isValid():
            QtWidgets.QMessageBox.warning(
                self.dock_widget, "좌표계 확인", f"'{layer.name()}' 레이어의 좌표계가 정해져 있지 않습니다."
            )
            return None
        zone, _count = zone_geometry(layer)
        if zone is None or zone.isEmpty():
            QtWidgets.QMessageBox.warning(self.dock_widget, "구역계 확인", f"'{layer.name()}' 레이어에 도형이 없습니다.")
            return None
        zone_4326 = transformed(zone, layer.crs(), QgsCoordinateReferenceSystem("EPSG:4326"))
        return layer, zone_4326, json.loads(zone_4326.asJson())

    def _canvas_zone_input(self):
        from .range_select import canvas_area
        from .zone_report_file import transformed

        picked, reason = canvas_area(self.iface)
        if picked is None:
            QtWidgets.QMessageBox.warning(self.dock_widget, "현재 화면 확인", reason)
            return None
        geometry, crs, name = picked
        layer = QgsVectorLayer(f"Polygon?crs={crs.authid() or 'EPSG:5186'}", name, "memory")
        feature = QgsFeature()
        feature.setGeometry(geometry)
        layer.dataProvider().addFeatures([feature])
        layer.setCustomProperty(CANVAS_PROPERTY, True)
        self._canvas_zone_layer = layer
        zone_4326 = transformed(geometry, crs, QgsCoordinateReferenceSystem("EPSG:4326"))
        return layer, zone_4326, json.loads(zone_4326.asJson())

    def _agree_download(self, filenames):
        from .error_text import humanize
        from .vworld_login import ensure_vworld_login

        logged_in = bool(getattr(self.dock_widget, "vworld_context", None))
        login_line = ("이미 브이월드에 로그인돼 있습니다." if logged_in
                      else "설정 탭에 저장된 아이디로 브이월드에 자동 로그인합니다.")
        files = "\n".join(f"  · {name}" for name in filenames)
        answer = QMessageBox.question(
            self.dock_widget,
            "표고·경사 분석 시작",
            f"VWorld 에서 수치지형도를 받아 표고·경사를 분석합니다.\n\n받을 파일:\n{files}\n\n{login_line}\n시작할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self.status.setText("시작하지 않았습니다.")
            self.status.setStyleSheet("color: rgb(85, 93, 109);")
            return False
        if logged_in:
            return True
        self.status.setText("브이월드 자동 로그인 중...")
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        QtWidgets.QApplication.processEvents()
        ok, reason = ensure_vworld_login(self.dock_widget)
        if not ok:
            self.status.setText("브이월드 로그인을 하지 못해 시작하지 않았습니다.")
            self.status.setStyleSheet("color: rgb(180, 45, 45);")
            QMessageBox.warning(self.dock_widget, "브이월드 로그인 필요",
                                f"브이월드 로그인을 하지 못했습니다.\n{humanize(reason)}\n\n"
                                "설정 탭에서 아이디·비밀번호를 확인해 주세요.")
            return False
        return True

    def _run_vworld_zone(self, make_elevation, make_slope):
        from .zone_auto_file import regions_from_codes, zone_region_codes

        picked = self._zone_input("(구역계가 걸친 시군구의 VWorld 수치지형도를 자동으로 씁니다)")
        if picked is None:
            return
        layer, zone_4326, zone_json = picked
        self._set_status(3, "구역계가 걸친 시군구 찾는 중...")
        api_edit = getattr(self.dock_widget, "input_API", None)
        api_key = api_edit.text().strip() if api_edit is not None else ""
        fetch = self._zone_fetch
        if fetch is None:
            from .Kras_api_file import _fetch_vworld_2d_pages

            def fetch(params):
                return _fetch_vworld_2d_pages(params)
        codes, basis = zone_region_codes(zone_4326, api_key, fetch)
        regions = regions_from_codes(codes)
        if not regions:
            self.progress.setValue(0)
            self.status.setText(f"'{layer.name()}' 구역계가 걸친 시군구를 찾지 못했습니다(구역계 위치·좌표계 확인).")
            self.status.setStyleSheet("color: rgb(180, 45, 45);")
            return

        zips, missing = [], []
        for region in regions:
            district = "세종시" if region["token"] == "세종" else region["name"]
            filename = self._vworld_filename(region["token"], district)
            analysis = os.path.splitext(filename)[0].replace("2MAP5000_SHP_", "")
            folders = self._existing_zip_folders(filename, analysis)
            if folders:
                zips.append(os.path.join(folders[0], filename))
            else:
                missing.append((filename, analysis))
        names = ", ".join(f"{region['sido']} {region['name']}" for region in regions)
        print(f"[표고경사] 구역계 '{layer.name()}' → 시군구 {names} ({basis} 기준)")
        if missing and not check_playwright_installed(self.iface):
            return
        if missing and not self._agree_download([filename for filename, _analysis in missing]):
            self.progress.setValue(0)
            return
        self._zone_job = {
            "layer_name": layer.name(),
            "zone_json": zone_json,
            "regions": names,
            "zips": zips,
            "missing": missing,
            "make_elevation": make_elevation,
            "make_slope": make_slope,
        }
        self._download_zone_next()

    def _download_zone_next(self):
        from . import download_registry as registry

        job = self._zone_job
        if not job["missing"]:
            self._set_running(False)
            self._set_idle(False)
            self._process_zone(job)
            return
        filename, analysis = job["missing"][0]
        try:
            output_directory = self._output_directory(analysis)
        except OSError as error:
            self._set_running(False)
            self._show_failure(RuntimeError(f"저장 폴더를 만들 수 없습니다: {error}"))
            return
        self._set_running(True)
        self.progress.setValue(5)
        left = len(job["missing"])
        self.status.setText(f"백그라운드에서 {filename} 찾는 중..." + (f" (남은 시군구 {left}곳)" if left > 1 else ""))
        self.status.setStyleSheet("color: rgb(85, 93, 109);")
        QtWidgets.QApplication.processEvents()

        def completed(zip_path):
            registry.remember("수치지형도", filename, os.path.dirname(zip_path))
            job["missing"].pop(0)
            job["zips"].append(zip_path)
            self._download_zone_next()

        started = self._download_task = vworld_download_named_file(
            self.dock_widget, filename, output_directory, completed, failed_callback=self._on_download_stopped
        )
        if not started:
            self._set_running(False)
        count = len(job["zips"]) + len(job["missing"])
        self._watcher.watch(started, f"{len(job['zips']) + 1}/{count} · {filename} 받는 중...",
                            len(job["zips"]) + 1, count, bar_range=(5, 35))

    def _process_zone(self, job):
        clip = False
        target_crs_authid = self.output_crs_combo.currentData() or "EPSG:5186"
        analysis_name = "VWorld_" + (re.sub(r'[\\/:*?"<>|\s]+', "_", job["layer_name"]).strip("_") or "구역계")
        try:
            output_directory = self._output_directory(analysis_name)
            self._remove_result_group(analysis_name)
            contours = []
            for zip_path in job["zips"]:
                contours += self._zone_zip_contours(zip_path, output_directory)
            if not contours:
                raise RuntimeError("수치지형도 압축 파일에서 등고선 F0010000 SHP를 찾지 못했습니다.")

            boundary_path = os.path.join(output_directory, f"{analysis_name}_구역계.gpkg")
            self._set_status(38, "구역계를 결과 좌표계로 변환 중...")
            boundary = self._write_boundary_geometry(job["zone_json"], target_crs_authid, boundary_path)
            margin = boundary.Buffer(ZONE_CONTOUR_MARGIN)
            self._set_status(40, f"도엽 {len(contours)}장 중 구역계 근처 도엽 고르는 중...")
            near = self._background(self._contours_near, contours, margin, target_crs_authid)
            if not near:
                raise RuntimeError(
                    f"'{job['layer_name']}' 구역계 근처의 등고선 도엽이 없습니다"
                    f"({job['regions']} 수치지형도와 겹치지 않음 — 구역계 위치·좌표계 확인)."
                )
            print(f"[표고경사] 구역계 근처 도엽 {len(near)}/{len(contours)}장만 사용")
            source_gpkg = os.path.join(output_directory, f"{analysis_name}_원본등고선.gpkg")
            self._set_status(45, f"구역계 근처 등고선 {len(near)}개 도엽 병합 중... (전체 {len(contours)}장)")
            self._background(
                self._merge_contours, near, source_gpkg, target_crs_authid, margin if clip else None
            )
        except Exception as error:
            self._show_failure(error)
            self._set_idle(True)
            return

        self._build_elevation_outputs(
            output_directory,
            analysis_name,
            source_gpkg,
            boundary_path if clip else None,
            float(self.pixel_size.value()),
            self.contour_interval.value(),
            target_crs_authid,
            job["make_elevation"],
            job["make_slope"],
            self.slope_interval.value(),
            boundary_label="구역계",
        )

    def _zone_zip_contours(self, zip_path, output_directory):
        extracted = os.path.join(os.path.dirname(zip_path), "수치지형도_SHP")
        found = self._find_contour_shapefiles(extracted) if self._extracted_complete(extracted) else []
        if found:
            return found
        self._set_status(20, f"압축 해제 중... {os.path.basename(zip_path)}")
        try:
            self._background(self._extract_zip_safely, zip_path, extracted)
        except OSError:
            extracted = os.path.join(output_directory, "수치지형도_SHP", os.path.splitext(os.path.basename(zip_path))[0])
            self._background(self._extract_zip_safely, zip_path, extracted)
        return self._find_contour_shapefiles(extracted)

    def _run_with_ngii_sheets(
        self,
        province_token,
        district_text,
        district_boundary_json,
        target_crs_authid,
        boundary_geometry_json,
        make_elevation,
        make_slope,
        slope_interval=5.0,
        zone_layer=None,
    ):
        name = district_text or "세종시"
        try:
            sheets, coverage = self._find_ngii_sheets(district_boundary_json)
        except Exception as error:
            self._show_failure(RuntimeError(f"받아 둔 수치지형도 도엽을 찾지 못했습니다: {error}"))
            return
        if not sheets and zone_layer is not None:
            QtWidgets.QMessageBox.information(
                self.dock_widget,
                "수치지형도 도엽 없음",
                f"'{name}' 구역계에 걸치는 수치지형도(1:5,000)를 받아 두지 않았습니다.\n\n"
                f"[수치지형도] 탭에서 범위 '구역계 레이어'로 '{name}' 레이어를 골라 받아 주세요.\n"
                "받은 뒤 여기서 다시 누르면 그 도엽으로 분석합니다.",
            )
            self.status.setText(f"'{name}' 구역계 도엽이 없습니다. [수치지형도] 탭에서 구역계 레이어로 받아 주세요.")
            self.status.setStyleSheet("color: rgb(200, 90, 20);")
            self._open_topo_tab(zone_layer)
            return
        if not sheets:
            last = name[-1:]
            final = (ord(last) - 0xAC00) % 28 if "가" <= last <= "힣" else 0
            to = f"{name}{'으로' if final and final != 8 else '로'}"
            QtWidgets.QMessageBox.information(
                self.dock_widget,
                "수치지형도 도엽 없음",
                f"{name} 수치지형도(1:5,000)를 받아 두지 않았습니다.\n\n"
                f"[수치지형도] 탭에서 범위 '시군구'를 {to} 골라 받아 주세요.\n"
                "받은 뒤 여기서 다시 누르면 그 도엽으로 분석합니다.",
            )
            self.status.setText(f"{name} 수치지형도가 없습니다. [수치지형도] 탭에서 {to} 받아 주세요.")
            self.status.setStyleSheet("color: rgb(200, 90, 20);")
            return
        if coverage < 0.99:
            answer = QtWidgets.QMessageBox.question(
                self.dock_widget,
                "수치지형도 도엽 일부만 있음",
                f"받아 둔 도엽 {len(sheets)}장이 {name} 범위의 {coverage * 100:.0f}%만 덮습니다.\n"
                "있는 도엽만으로 분석할까요?\n\n"
                "아니요: [수치지형도] 탭을 열어 나머지 도엽을 받습니다.",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No,
            )
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                self._open_topo_tab(zone_layer)
                return

        label = name if zone_layer is not None else f"{province_token}_{name}"
        analysis_name = "수치지형도_" + (re.sub(r'[\\/:*?"<>|\s]+', "_", label).strip("_") or "구역계")
        boundary_label = "구역계" if zone_layer is not None else "시군구 경계"
        try:
            output_directory = self._output_directory(analysis_name)
        except OSError as error:
            self._show_failure(RuntimeError(f"저장 폴더를 만들 수 없습니다: {error}"))
            return
        self._set_idle(False)
        try:
            self._remove_result_group(analysis_name)
            boundary_geometry = None
            boundary_path = None
            if boundary_geometry_json is not None:
                boundary_path = os.path.join(
                    output_directory, f"{analysis_name}_{boundary_label.replace(' ', '')}.gpkg"
                )
                self._set_status(15, f"{boundary_label}를 결과 좌표계로 변환 중...")
                boundary_geometry = self._write_boundary_geometry(
                    boundary_geometry_json, target_crs_authid, boundary_path
                )
                if zone_layer is not None:
                    boundary_geometry = boundary_geometry.Buffer(ZONE_CONTOUR_MARGIN)
            source_gpkg = os.path.join(output_directory, f"{analysis_name}_원본등고선.gpkg")
            self._background(
                self._merge_dxf_contours, sheets, source_gpkg, target_crs_authid, boundary_geometry,
                with_report=True,
            )
        except Exception as error:
            self._show_failure(error)
            self._set_idle(True)
            return

        self._build_elevation_outputs(
            output_directory,
            analysis_name,
            source_gpkg,
            boundary_path,
            float(self.pixel_size.value()),
            self.contour_interval.value(),
            target_crs_authid,
            make_elevation,
            make_slope,
            slope_interval,
            boundary_label=boundary_label,
        )

    def _merge_dxf_contours(self, sheets, output_path, target_crs_authid="EPSG:5186", boundary_geometry=None,
                            report=None):
        report = report or self._set_status
        if os.path.exists(output_path):
            ogr.GetDriverByName("GPKG").DeleteDataSource(output_path)
        output_srs = self._spatial_reference(target_crs_authid)
        data_source = ogr.GetDriverByName("GPKG").CreateDataSource(output_path)
        if data_source is None:
            raise RuntimeError("원본 등고선 GeoPackage를 만들지 못했습니다.")
        feature_count = 0
        line_types = (ogr.wkbLineString, ogr.wkbMultiLineString)
        try:
            output_layer = data_source.CreateLayer("source_contours", srs=output_srs, geom_type=ogr.wkbUnknown)
            output_layer.CreateField(ogr.FieldDefn("ELEV", ogr.OFTReal))
            output_layer.StartTransaction()
            for sheet_index, (path, crs_authid) in enumerate(sheets, start=1):
                report(
                    25 + int(20 * sheet_index / len(sheets)),
                    f"수치지형도 도엽 {sheet_index}/{len(sheets)}장에서 등고선 모으는 중...",
                )
                source = ogr.Open(path)
                if source is None or source.GetLayerCount() == 0:
                    continue
                source_layer = source.GetLayer(0)
                source_layer.SetAttributeFilter(NGII_CONTOUR_FILTER)
                source_srs = self._spatial_reference(crs_authid)
                transform = None
                if not source_srs.IsSame(output_srs):
                    transform = osr.CoordinateTransformation(source_srs, output_srs)
                for source_feature in source_layer:
                    geometry = source_feature.GetGeometryRef()
                    if geometry is None or geometry.IsEmpty() or geometry.GetCoordinateDimension() < 3:
                        continue
                    if ogr.GT_Flatten(geometry.GetGeometryType()) not in line_types:
                        continue
                    first_line = geometry if geometry.GetGeometryCount() == 0 else geometry.GetGeometryRef(0)
                    elevation = first_line.GetZ(0)
                    if not math.isfinite(elevation) or elevation == 0:
                        continue
                    output_geometry = geometry.Clone()
                    output_geometry.FlattenTo2D()
                    if transform is not None and output_geometry.Transform(transform) != ogr.OGRERR_NONE:
                        raise RuntimeError(f"등고선 좌표를 {target_crs_authid}로 변환하지 못했습니다: {os.path.basename(path)}")
                    if boundary_geometry is not None:
                        output_geometry = output_geometry.Intersection(boundary_geometry)
                        if output_geometry is None or output_geometry.IsEmpty():
                            continue
                    output_feature = ogr.Feature(output_layer.GetLayerDefn())
                    output_feature.SetGeometry(output_geometry)
                    output_feature.SetField("ELEV", float(elevation))
                    if output_layer.CreateFeature(output_feature) != ogr.OGRERR_NONE:
                        raise RuntimeError("등고선 피처를 GeoPackage에 쓰지 못했습니다.")
                    feature_count += 1
                source = None
            output_layer.CommitTransaction()
        finally:
            data_source = None
        if feature_count == 0:
            raise RuntimeError("받아 둔 수치지형도 도엽에서 높이가 있는 등고선(F00171…)을 찾지 못했습니다.")
        return feature_count

    @staticmethod
    def _export_layer_contours(
        layer,
        field_name,
        output_path,
        target_crs_authid="EPSG:5186",
        boundary_geometry=None,
    ):
        if os.path.exists(output_path):
            ogr.GetDriverByName("GPKG").DeleteDataSource(output_path)
        output_srs = ElevationAnalysisController._spatial_reference(target_crs_authid)
        data_source = ogr.GetDriverByName("GPKG").CreateDataSource(output_path)
        if data_source is None:
            raise RuntimeError("등고선 GeoPackage를 만들지 못했습니다.")
        feature_count = 0
        try:
            output_layer = data_source.CreateLayer(
                "source_contours",
                srs=output_srs,
                geom_type=ogr.wkbUnknown,
            )
            output_layer.CreateField(ogr.FieldDefn("ELEV", ogr.OFTReal))
            target_crs = QgsCoordinateReferenceSystem(target_crs_authid)
            transform = None
            if layer.crs() != target_crs:
                transform = QgsCoordinateTransform(
                    layer.crs(), target_crs, QgsProject.instance()
                )
            request = QgsFeatureRequest()
            request.setSubsetOfAttributes([field_name], layer.fields())
            for feature in layer.getFeatures(request):
                try:
                    elevation = float(feature[field_name])
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(elevation):
                    continue
                geometry = QgsGeometry(feature.geometry())
                if geometry.isEmpty():
                    continue
                if transform is not None:
                    geometry.transform(transform)
                ogr_geometry = ogr.CreateGeometryFromWkb(bytes(geometry.asWkb()))
                if ogr_geometry is None:
                    continue
                if boundary_geometry is not None:
                    ogr_geometry = ogr_geometry.Intersection(boundary_geometry)
                    if ogr_geometry is None or ogr_geometry.IsEmpty():
                        continue
                output_feature = ogr.Feature(output_layer.GetLayerDefn())
                output_feature.SetGeometry(ogr_geometry)
                output_feature.SetField("ELEV", elevation)
                if output_layer.CreateFeature(output_feature) != ogr.OGRERR_NONE:
                    raise RuntimeError("등고선 피처를 GeoPackage에 쓰지 못했습니다.")
                feature_count += 1
        finally:
            data_source = None
        if feature_count == 0:
            raise RuntimeError(
                "분석할 등고선이 없습니다. 등고 필드 값과 (자르기 사용 시) 행정경계 범위를 확인하세요."
            )
        return feature_count

    @staticmethod
    def _vworld_filename(province_token, district_text):
        if province_token == "세종":
            return "2MAP5000_SHP_세종시.zip"
        normalized = re.sub(r"[\s_/\\]+", "_", district_text.strip())
        normalized = normalized.strip("_")
        return f"2MAP5000_SHP_{province_token}_{normalized}.zip"

    def _process_download(
        self,
        zip_path,
        analysis_name,
        requested_pixel_size,
        interval,
        target_crs_authid,
        boundary_geometry_json,
        make_elevation=True,
        make_slope=True,
        slope_interval=5.0,
        output_directory=None,
    ):
        try:
            self._set_status(20, "ZIP 안전 검사 및 압축 해제 중...")
            output_directory = output_directory or os.path.dirname(zip_path)
            extracted_directory = os.path.join(output_directory, "수치지형도_SHP")
            self._background(self._extract_zip_safely, zip_path, extracted_directory)

            self._set_status(35, "등고선(F0010000) 레이어 찾는 중...")
            contour_paths = self._find_contour_shapefiles(extracted_directory)
            if not contour_paths:
                raise RuntimeError("압축 파일에서 등고선 F0010000 SHP를 찾지 못했습니다.")

            self._remove_result_group(analysis_name)
            boundary_path = None
            boundary_geometry = None
            if boundary_geometry_json is not None:
                boundary_path = os.path.join(
                    output_directory, f"{analysis_name}_시군구경계.gpkg"
                )
                self._set_status(40, "시군구 행정경계를 결과 좌표계로 변환 중...")
                boundary_geometry = self._write_boundary_geometry(
                    boundary_geometry_json,
                    target_crs_authid,
                    boundary_path,
                )

            source_gpkg = os.path.join(output_directory, f"{analysis_name}_원본등고선.gpkg")
            self._set_status(45, f"등고선 {len(contour_paths)}개 도엽 병합 중...")
            self._background(
                self._merge_contours,
                contour_paths,
                source_gpkg,
                target_crs_authid,
                boundary_geometry,
            )

        except Exception as error:
            self._show_failure(error)
            self._set_idle(True)
            return

        self._build_elevation_outputs(
            output_directory,
            analysis_name,
            source_gpkg,
            boundary_path,
            requested_pixel_size,
            interval,
            target_crs_authid,
            make_elevation,
            make_slope,
            slope_interval,
        )

    def _build_elevation_outputs(
        self,
        output_directory,
        analysis_name,
        source_gpkg,
        boundary_path,
        requested_pixel_size,
        interval,
        target_crs_authid,
        make_elevation,
        make_slope,
        slope_interval=5.0,
        boundary_label="시군구 경계",
        elevation_classes=None,
        slope_classes=None,
    ):
        try:
            if not make_elevation and not make_slope:
                raise RuntimeError("표고 또는 경사 중 하나 이상을 선택해 주세요.")
            contour_layer = QgsVectorLayer(source_gpkg, f"{analysis_name}_원본 등고선", "ogr")
            if not contour_layer.isValid():
                raise RuntimeError("병합된 원본 등고선 레이어를 열지 못했습니다.")
            boundary_layer = None
            if boundary_path is not None:
                boundary_layer = QgsVectorLayer(
                    boundary_path,
                    f"{analysis_name}_{boundary_label}",
                    "ogr",
                )
                if not boundary_layer.isValid():
                    raise RuntimeError("시군구 행정경계 레이어를 열지 못했습니다.")

            extent = (
                boundary_layer.extent()
                if boundary_layer is not None
                else contour_layer.extent()
            )
            auto_pixel_size = math.sqrt(
                max(extent.width() * extent.height(), 1.0) / 40000000.0
            )
            pixel_size = max(requested_pixel_size, auto_pixel_size)
            columns = max(1, int(math.ceil(extent.width() / pixel_size)))
            rows = max(1, int(math.ceil(extent.height() / pixel_size)))

            tin_path = os.path.join(output_directory, f"{analysis_name}_TIN표고.tif")
            tin_interpolation_path = (
                os.path.join(output_directory, f"{analysis_name}_TIN표고_경계자르기전.tif")
                if boundary_path is not None
                else tin_path
            )
            self._set_status(
                55,
                f"TIN 보간 중... (픽셀 {pixel_size:.1f}m, {columns:,}×{rows:,})",
            )
            self._background(
                self._create_tin_from_file,
                source_gpkg,
                tin_interpolation_path,
                QgsRectangle(extent),
                columns,
                rows,
            )
            if boundary_path is not None:
                self._set_status(70, f"TIN 표고를 {boundary_label}(으)로 자르는 중...")
                self._background(
                    self._clip_raster_to_boundary,
                    tin_interpolation_path,
                    boundary_path,
                    tin_path,
                )
                try:
                    os.remove(tin_interpolation_path)
                except OSError:
                    pass

            slope_path = os.path.join(output_directory, f"{analysis_name}_경사도.tif")
            slope_layer = None
            if make_slope:
                self._set_status(86, "TIN 표고로 경사도(°) 계산 중...")
                self._background(self._create_slope, tin_path, slope_path)
                slope_layer = QgsRasterLayer(slope_path, f"{analysis_name}_경사도(°)")
                if not slope_layer.isValid():
                    raise RuntimeError("생성된 경사도 래스터를 열지 못했습니다.")
            elif os.path.exists(slope_path):
                try:
                    os.remove(slope_path)
                except OSError as error:
                    raise RuntimeError("이전 경사도 결과 파일을 정리하지 못했습니다.") from error

            tin_layer = None
            if make_elevation:
                tin_layer = QgsRasterLayer(tin_path, f"{analysis_name}_TIN 표고")
                if not tin_layer.isValid():
                    raise RuntimeError("생성된 TIN 표고 레이어를 열지 못했습니다.")
                self._style_tin(tin_layer, interval, elevation_classes)
            elif os.path.exists(tin_path):
                try:
                    os.remove(tin_path)
                except OSError as error:
                    raise RuntimeError("경사 계산용 TIN 파일을 정리하지 못했습니다.") from error

            self._style_source_contours(contour_layer)
            if slope_layer is not None:
                self._style_slope(slope_layer, slope_interval, slope_classes)
            if boundary_layer is not None:
                self._style_boundary(boundary_layer)
            self._add_result_group(
                analysis_name,
                tin_layer,
                contour_layer,
                boundary_layer,
                slope_layer,
            )

            self.progress.setValue(100)
            boundary_text = f" · {boundary_label} 적용" if boundary_layer is not None else ""
            result_texts = []
            if tin_layer is not None:
                result_texts.append(f"TIN 표고({describe_classes(interval, 'm')})")
            if slope_layer is not None:
                result_texts.append(f"경사도({describe_classes(slope_interval, '°')})")
            self.status.setText(
                f"완료: {target_crs_authid} · {' · '.join(result_texts)}{boundary_text}"
            )
            self.status.setStyleSheet("color: rgb(22, 125, 72);")
            if self.iface is not None:
                self.iface.mapCanvas().refresh()
                self.iface.messageBar().pushSuccess(
                    "K_Auto", f"{analysis_name} {'·'.join(result_texts)} 분석을 완료했습니다."
                )
        except Exception as error:
            self._show_failure(error)
        finally:
            self._set_idle(True)

    def _show_failure(self, error):
        from .error_text import humanize

        print(f"[ERROR] 표고·경사 분석 실패: {error}")
        self.status.setText(f"실패: {humanize(error, 400)}")
        self.status.setStyleSheet("color: rgb(180, 45, 45);")
        QtWidgets.QMessageBox.critical(
            self.dock_widget,
            "표고·경사 분석 실패",
            humanize(error, 1000),
        )

    def _set_status(self, progress, text):
        self.progress.setValue(progress)
        self.status.setText(text)
        QtWidgets.QApplication.processEvents()

    def _background(self, function, *args, with_report=False, **kwargs):
        outcome, latest = {}, {}
        if with_report:
            kwargs["report"] = lambda progress, text: latest.update(value=(progress, text))

        def work():
            try:
                outcome["value"] = function(*args, **kwargs)
            except Exception as error:
                outcome["error"] = error

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        shown = None
        while thread.is_alive():
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
            thread.join(0.03)
            value = latest.get("value")
            if value is not None and value != shown:
                shown = value
                self.progress.setValue(value[0])
                self.status.setText(value[1])
        if "error" in outcome:
            raise outcome["error"]
        return outcome.get("value")

    EXTRACT_DONE_MARKER = "_압축풀기완료.txt"

    @classmethod
    def _extracted_complete(cls, folder):
        return os.path.isfile(os.path.join(folder, cls.EXTRACT_DONE_MARKER))

    @classmethod
    def _extract_skipped(cls, folder):
        try:
            with open(os.path.join(folder, cls.EXTRACT_DONE_MARKER), encoding="utf-8") as marker:
                return [line.strip() for line in marker if line.strip()]
        except OSError:
            return []

    @classmethod
    def _extract_zip_safely(cls, zip_path, output_directory):
        os.makedirs(output_directory, exist_ok=True)
        output_root = os.path.abspath(output_directory)
        top_archive = os.path.abspath(zip_path)
        pending_archives = [(top_archive, output_root)]
        extracted_archives = set()
        skipped = []

        while pending_archives:
            archive_path, target_directory = pending_archives.pop(0)
            if archive_path in extracted_archives:
                continue
            extracted_archives.add(archive_path)
            if len(extracted_archives) > 5000:
                raise RuntimeError("중첩 ZIP 개수가 비정상적으로 많아 압축 해제를 중단했습니다.")

            try:
                try:
                    archive = zipfile.ZipFile(archive_path, metadata_encoding="cp949")
                except TypeError:
                    archive = zipfile.ZipFile(archive_path)
            except zipfile.BadZipFile:
                if archive_path == top_archive:
                    raise
                skipped.append(os.path.basename(archive_path))
                try:
                    os.rmdir(target_directory)
                except OSError:
                    pass
                continue
            with archive:
                for member in archive.infolist():
                    member_path = os.path.abspath(
                        os.path.join(
                            target_directory,
                            member.filename.replace("/", os.sep),
                        )
                    )
                    if os.path.commonpath([output_root, member_path]) != output_root:
                        raise RuntimeError(
                            f"안전하지 않은 ZIP 경로가 포함되어 있습니다: {member.filename}"
                        )
                archive.extractall(target_directory)

            for current_root, _, filenames in os.walk(target_directory):
                for filename in filenames:
                    if not filename.lower().endswith(".zip"):
                        continue
                    nested_path = os.path.abspath(os.path.join(current_root, filename))
                    if nested_path in extracted_archives:
                        continue
                    nested_directory = os.path.join(
                        current_root,
                        os.path.splitext(filename)[0],
                    )
                    os.makedirs(nested_directory, exist_ok=True)
                    pending_archives.append((nested_path, nested_directory))

        if skipped:
            print(f"[수치지형도] 깨진 도엽 ZIP {len(skipped)}장은 건너뜀({os.path.basename(zip_path)}): "
                  + ", ".join(skipped))
        with open(os.path.join(output_root, cls.EXTRACT_DONE_MARKER), "w", encoding="utf-8") as marker:
            marker.write("".join(f"{name}\n" for name in skipped))
        return skipped

    @staticmethod
    def _find_contour_shapefiles(root_directory):
        primary = []
        fallback = []
        for current_root, _, filenames in os.walk(root_directory):
            for filename in filenames:
                if not filename.lower().endswith(".shp"):
                    continue
                path = os.path.join(current_root, filename)
                normalized_name = re.sub(r"[^a-z0-9]", "", filename.lower())
                if "f0010000" in normalized_name:
                    primary.append(path)
                elif "contour" in normalized_name or "ctour" in normalized_name:
                    fallback.append(path)
        return sorted(primary or fallback)

    @staticmethod
    def _elevation_field_name(ogr_layer):
        definition = ogr_layer.GetLayerDefn()
        numeric_fields = []
        for index in range(definition.GetFieldCount()):
            field = definition.GetFieldDefn(index)
            if field.GetType() not in (ogr.OFTInteger, ogr.OFTInteger64, ogr.OFTReal):
                continue
            numeric_fields.append(field.GetName())
        normalized_fields = {
            re.sub(r"[^0-9a-z가-힣]", "", name.lower()): name
            for name in numeric_fields
        }
        for candidate in ELEVATION_FIELD_NAMES:
            key = re.sub(r"[^0-9a-z가-힣]", "", candidate.lower())
            if key in normalized_fields:
                return normalized_fields[key]
        if len(numeric_fields) == 1:
            return numeric_fields[0]
        raise RuntimeError(
            "등고수치 필드를 찾지 못했습니다. 확인된 숫자 필드: "
            + ", ".join(numeric_fields)
        )

    @staticmethod
    def _spatial_reference(authid):
        qgis_crs = QgsCoordinateReferenceSystem(str(authid))
        if not qgis_crs.isValid():
            raise RuntimeError(f"지원하지 않는 좌표계입니다: {authid}")
        spatial_reference = osr.SpatialReference()
        authority, separator, code = str(authid).partition(":")
        if authority.upper() == "EPSG" and separator and code.isdigit():
            import_result = spatial_reference.ImportFromEPSG(int(code))
        else:
            import_result = spatial_reference.ImportFromWkt(qgis_crs.toWkt())
        if import_result != 0:
            raise RuntimeError(f"좌표계를 불러오지 못했습니다: {authid}")
        if hasattr(spatial_reference, "SetAxisMappingStrategy"):
            spatial_reference.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        return spatial_reference

    @staticmethod
    def _write_boundary_geometry(geometry_json, target_crs_authid, output_path):
        geometry = ogr.CreateGeometryFromJson(json.dumps(geometry_json))
        if geometry is None or geometry.IsEmpty():
            raise RuntimeError("VWorld 시군구 경계 도형을 읽지 못했습니다.")

        source_srs = ElevationAnalysisController._spatial_reference("EPSG:4326")
        target_srs = ElevationAnalysisController._spatial_reference(target_crs_authid)
        geometry.AssignSpatialReference(source_srs)
        if not source_srs.IsSame(target_srs):
            transform = osr.CoordinateTransformation(source_srs, target_srs)
            if geometry.Transform(transform) != ogr.OGRERR_NONE:
                raise RuntimeError("시군구 경계 좌표 변환에 실패했습니다.")
        geometry.AssignSpatialReference(target_srs)

        if os.path.exists(output_path):
            ogr.GetDriverByName("GPKG").DeleteDataSource(output_path)
        data_source = ogr.GetDriverByName("GPKG").CreateDataSource(output_path)
        if data_source is None:
            raise RuntimeError("시군구 경계 GeoPackage를 만들지 못했습니다.")
        layer = data_source.CreateLayer(
            "boundary",
            srs=target_srs,
            geom_type=geometry.GetGeometryType(),
        )
        layer.CreateField(ogr.FieldDefn("NAME", ogr.OFTString))
        feature = ogr.Feature(layer.GetLayerDefn())
        feature.SetField("NAME", "시군구 경계")
        feature.SetGeometry(geometry)
        if layer.CreateFeature(feature) != ogr.OGRERR_NONE:
            data_source = None
            raise RuntimeError("시군구 경계 피처를 저장하지 못했습니다.")
        result_geometry = geometry.Clone()
        data_source = None
        return result_geometry

    @staticmethod
    def _merge_contours(
        contour_paths,
        output_path,
        target_crs_authid="EPSG:5186",
        boundary_geometry=None,
    ):
        if os.path.exists(output_path):
            ogr.GetDriverByName("GPKG").DeleteDataSource(output_path)

        output_data_source = ogr.GetDriverByName("GPKG").CreateDataSource(output_path)
        if output_data_source is None:
            raise RuntimeError("원본 등고선 GeoPackage를 만들지 못했습니다.")

        output_layer = None
        output_srs = ElevationAnalysisController._spatial_reference(
            target_crs_authid
        )
        output_field = None
        feature_count = 0
        fallback_srs = ElevationAnalysisController._common_contour_srs(contour_paths)
        skipped_sheets = []
        try:
            for contour_path in contour_paths:
                source_data_source = ogr.Open(contour_path)
                if source_data_source is None:
                    continue
                source_layer = source_data_source.GetLayer(0)
                field_name = ElevationAnalysisController._elevation_field_name(
                    source_layer
                )
                source_srs = source_layer.GetSpatialRef()
                if source_srs is None:
                    sheet = os.path.basename(os.path.dirname(contour_path))
                    if fallback_srs is None:
                        skipped_sheets.append(sheet)
                        print(f"[표고경사] 좌표계(.prj) 없는 도엽 제외: {sheet} ({contour_path})")
                        source_data_source = None
                        continue
                    print(f"[표고경사] 좌표계(.prj) 없는 도엽 {sheet}: 같은 묶음 다른 도엽의 좌표계로 읽음")
                    source_srs = fallback_srs.Clone()
                if hasattr(source_srs, "SetAxisMappingStrategy"):
                    source_srs.SetAxisMappingStrategy(
                        osr.OAMS_TRADITIONAL_GIS_ORDER
                    )

                if output_layer is None:
                    output_layer = output_data_source.CreateLayer(
                        "source_contours",
                        srs=output_srs,
                        geom_type=ogr.wkbUnknown,
                    )
                    output_layer.CreateField(ogr.FieldDefn("ELEV", ogr.OFTReal))
                    output_field = output_layer.GetLayerDefn().GetFieldIndex("ELEV")
                    output_layer.StartTransaction()

                coordinate_transform = None
                if source_srs and output_srs and not source_srs.IsSame(output_srs):
                    coordinate_transform = osr.CoordinateTransformation(
                        source_srs, output_srs
                    )

                source_layer.ResetReading()
                for source_feature in source_layer:
                    geometry = source_feature.GetGeometryRef()
                    elevation = source_feature.GetField(field_name)
                    if geometry is None or elevation is None:
                        continue
                    output_feature = ogr.Feature(output_layer.GetLayerDefn())
                    output_geometry = geometry.Clone()
                    if coordinate_transform is not None:
                        if output_geometry.Transform(coordinate_transform) != ogr.OGRERR_NONE:
                            raise RuntimeError(
                                "등고선 좌표를 "
                                f"{target_crs_authid}로 변환하지 못했습니다: "
                                f"{os.path.basename(contour_path)}"
                            )
                    if boundary_geometry is not None:
                        output_geometry = output_geometry.Intersection(
                            boundary_geometry
                        )
                        if output_geometry is None or output_geometry.IsEmpty():
                            continue
                    output_feature.SetGeometry(output_geometry)
                    output_feature.SetField(output_field, float(elevation))
                    if output_layer.CreateFeature(output_feature) != ogr.OGRERR_NONE:
                        raise RuntimeError("등고선 피처를 병합 파일에 쓰지 못했습니다.")
                    feature_count += 1
                source_data_source = None
            if output_layer is not None:
                output_layer.CommitTransaction()
        finally:
            output_data_source = None

        if feature_count == 0:
            if skipped_sheets:
                raise RuntimeError(
                    "원본 등고선의 좌표계를 확인할 수 없습니다(.prj 없음): " + ", ".join(skipped_sheets)
                )
            raise RuntimeError("등고선 피처가 한 건도 병합되지 않았습니다.")

    @staticmethod
    def _common_contour_srs(contour_paths):
        common = None
        for contour_path in contour_paths:
            data_source = ogr.Open(contour_path)
            if data_source is None:
                continue
            srs = data_source.GetLayer(0).GetSpatialRef()
            if srs is None:
                continue
            if common is None:
                common = srs.Clone()
            elif not common.IsSame(srs):
                return None
        return common

    @staticmethod
    def _contours_near(contour_paths, area_geometry, target_crs_authid="EPSG:5186"):
        import struct

        target_srs = ElevationAnalysisController._spatial_reference(target_crs_authid)
        parsed = {}

        def read_srs(prj_text):
            if prj_text not in parsed:
                srs = osr.SpatialReference()
                if srs.SetFromUserInput(prj_text) != 0:
                    srs = None
                elif hasattr(srs, "SetAxisMappingStrategy"):
                    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
                parsed[prj_text] = srs
            return parsed[prj_text]

        sheets = []
        for contour_path in contour_paths:
            try:
                with open(contour_path, "rb") as shp_file:
                    header = shp_file.read(100)
                xmin, ymin, xmax, ymax = struct.unpack("<4d", header[36:68])
            except (OSError, struct.error):
                continue
            prj_text = None
            for extension in (".prj", ".PRJ"):
                prj_path = os.path.splitext(contour_path)[0] + extension
                if os.path.isfile(prj_path):
                    with open(prj_path, "rb") as prj_file:
                        prj_text = prj_file.read().decode("latin-1").strip() or None
                    break
            sheets.append((contour_path, (xmin, ymin, xmax, ymax), prj_text))

        known = [read_srs(text) for text in {prj for _p, _e, prj in sheets if prj}]
        fallback_srs = known[0] if known and all(s is not None and s.IsSame(known[0]) for s in known) else None
        transforms = {}
        near = []
        for contour_path, (xmin, ymin, xmax, ymax), prj_text in sheets:
            srs = read_srs(prj_text) if prj_text else fallback_srs
            if srs is None:
                continue
            ring = ogr.Geometry(ogr.wkbLinearRing)
            for x, y in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax), (xmin, ymin)):
                ring.AddPoint_2D(x, y)
            box = ogr.Geometry(ogr.wkbPolygon)
            box.AddGeometry(ring)
            box.Segmentize(max(xmax - xmin, ymax - ymin, 1.0) / 10.0)
            box.AssignSpatialReference(srs)
            key = id(srs)
            if key not in transforms:
                transforms[key] = None if srs.IsSame(target_srs) else osr.CoordinateTransformation(srs, target_srs)
            if transforms[key] is not None:
                if box.Transform(transforms[key]) != ogr.OGRERR_NONE:
                    continue
            if box.Intersects(area_geometry):
                near.append(contour_path)
        return near

    @staticmethod
    def _create_tin_from_file(source_gpkg, output_path, extent, columns, rows):
        layer = QgsVectorLayer(source_gpkg, "tin_source", "ogr")
        if not layer.isValid():
            raise RuntimeError("병합된 원본 등고선 레이어를 열지 못했습니다.")
        ElevationAnalysisController._create_tin(layer, output_path, extent, columns, rows)

    @staticmethod
    def _create_tin(contour_layer, output_path, extent, columns, rows):
        if os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError as error:
                raise RuntimeError(
                    f"기존 TIN 파일을 교체하지 못했습니다: {output_path}"
                ) from error
        layer_data = QgsInterpolator.LayerData()
        layer_data.source = contour_layer
        layer_data.valueSource = QgsInterpolator.ValueAttribute
        layer_data.interpolationAttribute = contour_layer.fields().indexFromName("ELEV")
        layer_data.sourceType = QgsInterpolator.SourceStructureLines
        interpolator = QgsTinInterpolator(
            [layer_data],
            QgsTinInterpolator.Linear,
        )
        writer = QgsGridFileWriter(interpolator, output_path, extent, columns, rows)
        result = writer.writeFile()
        if result != 0 or not os.path.isfile(output_path):
            raise RuntimeError(f"TIN 보간 래스터 생성에 실패했습니다. 오류 코드: {result}")

    @staticmethod
    def _clip_raster_to_boundary(input_path, boundary_path, output_path):
        if os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError as error:
                raise RuntimeError(
                    f"기존 경계 적용 TIN 파일을 교체하지 못했습니다: {output_path}"
                ) from error
        result = gdal.Warp(
            output_path,
            input_path,
            format="GTiff",
            cutlineDSName=boundary_path,
            cutlineLayer="boundary",
            cropToCutline=True,
            dstNodata=-9999.0,
            creationOptions=["COMPRESS=LZW", "TILED=YES"],
        )
        if result is None:
            raise RuntimeError("TIN 래스터를 시군구 경계로 자르지 못했습니다.")
        result = None


    @staticmethod
    def _create_slope(dem_path, output_path):
        if os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError as error:
                raise RuntimeError(
                    f"기존 경사도 파일을 교체하지 못했습니다: {output_path}"
                ) from error
        result = gdal.DEMProcessing(
            output_path,
            dem_path,
            "slope",
            format="GTiff",
            computeEdges=True,
            slopeFormat="degree",
            scale=1.0,
            creationOptions=["COMPRESS=LZW", "TILED=YES"],
        )
        if result is None or not os.path.isfile(output_path):
            raise RuntimeError("경사도 래스터 생성에 실패했습니다.")
        result = None

    SLOPE_COLOR_STOPS = ("#1A9641", "#A6D96A", "#FFFFBF", "#FDAE61", "#F46D43", "#D7191C")
    SLOPE_STEEP_COLOR = "#7B0C0C"
    SLOPE_CLASS_LIMIT = 30.0

    @staticmethod
    def _slope_classes(interval, max_classes=None):
        controller = ElevationAnalysisController
        if isinstance(interval, (tuple, list)):
            breaks = tuple(interval)
            colors = ramp_position_colors([QtGui.QColor(color) for color in controller.SLOPE_COLOR_STOPS], len(breaks))
            labels = break_labels(breaks, "°")
            classes = [(upper, color, label) for upper, color, label in zip(breaks, colors, labels)]
            classes.append((90.0, QtGui.QColor(controller.SLOPE_STEEP_COLOR), labels[-1]))
            return classes
        interval = max(float(interval), 0.1)
        count = max(1, math.ceil(controller.SLOPE_CLASS_LIMIT / interval - 1e-9))
        if max_classes and max_classes >= 2:
            count = int(max_classes) - 1
        stops = [QtGui.QColor(color) for color in controller.SLOPE_COLOR_STOPS]
        classes = []
        for index in range(count):
            lower = index * interval
            upper = lower + interval
            position = index / max(count - 1, 1) * (len(stops) - 1)
            left = int(math.floor(position))
            right = min(left + 1, len(stops) - 1)
            ratio = position - left
            color = QtGui.QColor(
                round(stops[left].red() + (stops[right].red() - stops[left].red()) * ratio),
                round(stops[left].green() + (stops[right].green() - stops[left].green()) * ratio),
                round(stops[left].blue() + (stops[right].blue() - stops[left].blue()) * ratio),
            )
            classes.append((upper, color, f"{lower:g}–{upper:g}°"))
        classes.append((90.0, QtGui.QColor(controller.SLOPE_STEEP_COLOR), f"{count * interval:g}° 이상"))
        return classes

    @staticmethod
    def _style_slope(layer, interval=5.0, max_classes=None):
        items = [
            QgsColorRampShader.ColorRampItem(upper, color, label)
            for upper, color, label in ElevationAnalysisController._slope_classes(interval, max_classes)
        ]
        color_shader = QgsColorRampShader()
        color_shader.setColorRampType(QgsColorRampShader.Discrete)
        color_shader.setColorRampItemList(items)
        color_shader.setMinimumValue(0.0)
        color_shader.setMaximumValue(90.0)
        color_shader.setClassificationMode(QgsColorRampShader.Continuous)
        raster_shader = QgsRasterShader()
        raster_shader.setMinimumValue(0.0)
        raster_shader.setMaximumValue(90.0)
        raster_shader.setRasterShaderFunction(color_shader)
        renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, raster_shader)
        renderer.setClassificationMin(0.0)
        renderer.setClassificationMax(90.0)
        layer.setRenderer(renderer)
        layer.triggerRepaint()

    @staticmethod
    def _style_tin(layer, interval, max_classes=None):
        provider = layer.dataProvider()
        statistics = provider.bandStatistics(
            1,
            QgsRasterBandStats.Min | QgsRasterBandStats.Max,
        )
        minimum = statistics.minimumValue
        maximum = statistics.maximumValue
        if not math.isfinite(minimum) or not math.isfinite(maximum):
            return

        color_ramp = QgsStyle.defaultStyle().colorRamp("Spectral")
        if color_ramp is None:
            color_ramp = QgsStyle.defaultStyle().colorRamp("Viridis")
        if isinstance(interval, (tuple, list)):
            ElevationAnalysisController._style_tin_breaks(layer, tuple(interval), minimum, maximum, color_ramp)
            return

        lower = math.floor(minimum / interval) * interval
        upper = math.ceil(maximum / interval) * interval
        class_count = max(1, int(round((upper - lower) / interval)))

        capped = bool(max_classes and max_classes >= 2)
        if capped:
            shown = int(max_classes)
            top = (shown - 1) * interval
            lower = min(0.0, math.floor(minimum / interval) * interval)
            upper = max(top + interval, math.ceil(maximum / interval) * interval)
        else:
            shown = class_count
        items = []
        for index in range(shown):
            class_min = (0.0 if capped else lower) + index * interval
            class_max = class_min + interval
            position = index / max(shown - 1, 1)
            color = color_ramp.color(position)
            if capped and index == 0:
                items.append(QgsColorRampShader.ColorRampItem(class_max, color, f"{class_max:g} m 미만"))
                continue
            if capped and index == shown - 1:
                items.append(QgsColorRampShader.ColorRampItem(upper, color, f"{class_min:g} m 이상"))
                continue
            items.append(
                QgsColorRampShader.ColorRampItem(
                    class_max,
                    color,
                    f"{class_min:g}–{class_max:g} m",
                )
            )
        color_shader = QgsColorRampShader()
        color_shader.setColorRampType(QgsColorRampShader.Discrete)
        color_shader.setColorRampItemList(items)
        color_shader.setMinimumValue(lower)
        color_shader.setMaximumValue(upper)
        color_shader.setClassificationMode(
            QgsColorRampShader.Continuous if capped else QgsColorRampShader.EqualInterval)
        color_shader.setSourceColorRamp(color_ramp.clone())
        raster_shader = QgsRasterShader()
        raster_shader.setMinimumValue(lower)
        raster_shader.setMaximumValue(upper)
        raster_shader.setRasterShaderFunction(color_shader)
        renderer = QgsSingleBandPseudoColorRenderer(provider, 1, raster_shader)
        renderer.setClassificationMin(lower)
        renderer.setClassificationMax(upper)
        layer.setRenderer(renderer)
        layer.triggerRepaint()

    @staticmethod
    def _style_tin_breaks(layer, breaks, minimum, maximum, color_ramp):
        labels = break_labels(breaks, " m")
        lower = min(0.0, math.floor(minimum))
        upper = max(breaks[-1] + 1.0, math.ceil(maximum))
        uppers = list(breaks) + [upper]
        count = len(labels)
        items = [
            QgsColorRampShader.ColorRampItem(value, color_ramp.color(index / max(count - 1, 1)), label)
            for index, (value, label) in enumerate(zip(uppers, labels))
        ]
        color_shader = QgsColorRampShader()
        color_shader.setColorRampType(QgsColorRampShader.Discrete)
        color_shader.setColorRampItemList(items)
        color_shader.setMinimumValue(lower)
        color_shader.setMaximumValue(upper)
        color_shader.setClassificationMode(QgsColorRampShader.Continuous)
        color_shader.setSourceColorRamp(color_ramp.clone())
        raster_shader = QgsRasterShader()
        raster_shader.setMinimumValue(lower)
        raster_shader.setMaximumValue(upper)
        raster_shader.setRasterShaderFunction(color_shader)
        renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, raster_shader)
        renderer.setClassificationMin(lower)
        renderer.setClassificationMax(upper)
        layer.setRenderer(renderer)
        layer.triggerRepaint()

    @staticmethod
    def _style_source_contours(layer):
        symbol = QgsLineSymbol.createSimple(
            {"color": "120,120,120,130", "width": "0.18"}
        )
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
        layer.triggerRepaint()

    @staticmethod
    def _style_boundary(layer):
        symbol = QgsFillSymbol.createSimple(
            {
                "color": "255,255,255,0",
                "outline_color": "220,45,45,255",
                "outline_width": "0.7",
                "outline_style": "dash",
            }
        )
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
        layer.triggerRepaint()

    @staticmethod
    def _remove_result_group(analysis_name):
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        for group_name in (f"{analysis_name}_표고경사분석", f"{analysis_name}_표고분석"):
            old_group = root.findGroup(group_name)
            if old_group is None:
                continue
            old_layer_ids = [node.layerId() for node in old_group.findLayers()]
            if old_layer_ids:
                project.removeMapLayers(old_layer_ids)
            old_group = root.findGroup(group_name)
            if old_group is not None and old_group.parent() is not None:
                old_group.parent().removeChildNode(old_group)

    @staticmethod
    def _add_result_group(
        analysis_name,
        tin_layer,
        source_layer,
        boundary_layer=None,
        slope_layer=None,
    ):
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        group_name = f"{analysis_name}_표고경사분석"
        ElevationAnalysisController._remove_result_group(analysis_name)
        group = root.insertGroup(0, group_name)

        result_layers = [source_layer]
        if slope_layer is not None:
            result_layers.append(slope_layer)
        if tin_layer is not None:
            result_layers.append(tin_layer)
        if boundary_layer is not None:
            result_layers.insert(0, boundary_layer)
        for layer in result_layers:
            project.addMapLayer(layer, False)
            group.addLayer(layer)
        if slope_layer is not None and tin_layer is not None:
            tin_node = group.findLayer(tin_layer.id())
            if tin_node is not None:
                tin_node.setItemVisibilityChecked(False)


def setup_elevation_analysis(iface, dock_widget):
    return ElevationAnalysisController(iface, dock_widget)
