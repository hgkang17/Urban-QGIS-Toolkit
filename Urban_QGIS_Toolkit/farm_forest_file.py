
import hashlib
import os
import re

from qgis.core import (
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsFeatureRequest,
    QgsFillSymbol,
    QgsProject,
    QgsRendererCategory,
    QgsVectorLayer,
)
from qgis.PyQt import QtCore, QtWidgets

from . import continuous_theme_file as theme
from . import download_registry as registry
from .boundary_file import remember_boundary_zip
from .elevation_analysis_file import (
    browse_start_folder,
    connect_home_path_placeholder,
    connect_project_location_changed,
    default_data_root,
    disconnect_project_location_changed,
)
from . import download_toggle
from .download_toggle import DownloadToggle, lock_widgets
from .vworld_login import BIG_FILE_MARK, cancel_download_task, vworld_download_matching_file
from .download_progress_file import DownloadWatcher
from .wheel_guard import block_wheel
from .range_select import (
    RANGE_CANVAS, RANGE_DISTRICT, RANGE_ZONE, RangeSelector, range_rect, range_text, safe_name)
CADASTRAL_REGISTRY_KIND = "연속지적도"

ZONE_CODE_EXPRESSION = 'substr("MNUM", 21, 6)'

FARMLAND_LEGEND = (
    ("UEA110", "농업진흥구역", (230, 85, 13)),
    ("UEA120", "농업보호구역", (255, 220, 0)),
    ("UEA100", "농업진흥지역", (240, 150, 190)),
)
FOREST_LEGEND = (
    ("UFM110", "임업용산지", (35, 139, 69)),
    ("UFM120", "공익용산지", (78, 255, 204)),
    ("UFM200", "준보전산지", (203, 255, 208)),
)
LEGEND_HINT_HIDDEN = {"UEA100"}
OFFICIAL_NAMES = {"UE101": "농업진흥지역", "UF801": "보전산지"}
FILL_ALPHA = 255

ITEMS = (
    ("cb_farm_farmland", "농지", "03. 농지", "UE101", FARMLAND_LEGEND),
    ("cb_farm_forest", "산지", "04. 산지", "UF801", FOREST_LEGEND),
)
JIMOK_ITEMS = (
    ("cb_farm_jimok_farmland", "농지 지목", "농지법 제2조제1호가목",
     (("전", "전"), ("답", "답"), ("과", "과수원")), "UE101"),
    ("cb_farm_jimok_forest", "산지 지목", "산지관리법 제2조제1호가목",
     (("임", "임야"),), "UF801"),
)
JIBUN_FIELD_NAMES = ("JIBUN", "지번", "jibun")
AGRI_CHECKBOX = "cb_farm_jimok_farmland"
AGRI_FIELD = "농지구분"

CATEGORY_FOLDER = "05. 토지이용규제"
GROUP_SUFFIX = "농지산지"


SETTINGS = "khg_plugin/"
AREA_MARGIN = 200
AREA_MAX_PROVINCES = 3


def read_cpg(shp_path):
    try:
        with open(os.path.splitext(shp_path)[0] + ".cpg", encoding="ascii", errors="ignore") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def copy_cpg(source_shp, target_shp):
    text = read_cpg(source_shp)
    target = os.path.splitext(target_shp)[0] + ".cpg"
    if text:
        with open(target, "w", encoding="ascii", newline="") as handle:
            handle.write(text)
    elif os.path.exists(target):
        os.remove(target)


def _dbf_is_utf8(shp_path, sample=2000):
    import struct

    try:
        with open(os.path.splitext(shp_path)[0] + ".dbf", "rb") as handle:
            header = handle.read(32)
            records, header_length, record_length = struct.unpack("<IHH", header[4:12])
            handle.seek(header_length)
            data = handle.read(record_length * min(records, sample))
    except (OSError, struct.error):
        return True
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def repair_raw_cpg(source_shp, target_shp):
    source_cpg = read_cpg(source_shp)
    if source_cpg and read_cpg(target_shp).upper() in ("UTF-8", "UTF8") and source_cpg.upper() not in ("UTF-8", "UTF8") \
            and not _dbf_is_utf8(target_shp):
        copy_cpg(source_shp, target_shp)


def clip_files_to_rect(shp_paths, output_folder, rect, tag):
    from osgeo import gdal, ogr, osr

    os.makedirs(output_folder, exist_ok=True)
    clipped = []
    for shp_path in shp_paths:
        stem = f"{os.path.splitext(os.path.basename(shp_path))[0]}_{tag}"
        target = os.path.join(output_folder, stem + ".shp")
        empty_marker = os.path.join(output_folder, stem + ".없음")
        if os.path.isfile(target):
            repair_raw_cpg(shp_path, target)
            clipped.append(target)
            continue
        if os.path.isfile(empty_marker):
            continue
        source = ogr.Open(shp_path)
        if source is None:
            raise RuntimeError(f"SHP를 열 수 없습니다: {shp_path}")
        source_layer = source.GetLayer(0)
        definition = source_layer.GetLayerDefn()
        field_names = [definition.GetFieldDefn(i).GetName() for i in range(definition.GetFieldCount())]
        layer_srs = source_layer.GetSpatialRef()
        source = None
        xmin, ymin, xmax, ymax = rect
        ring = ogr.Geometry(ogr.wkbLinearRing)
        for x, y in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax), (xmin, ymin)):
            ring.AddPoint_2D(x, y)
        clip = ogr.Geometry(ogr.wkbPolygon)
        clip.AddGeometry(ring)
        if layer_srs is not None:
            area_srs = osr.SpatialReference()
            area_srs.ImportFromEPSG(5186)
            area_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            layer_srs = layer_srs.Clone()
            layer_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            clip.Transform(osr.CoordinateTransformation(area_srs, layer_srs))
        env = clip.GetEnvelope()
        work_folder = os.path.join(output_folder, ".작업중")
        os.makedirs(work_folder, exist_ok=True)
        work_target = os.path.join(work_folder, stem + ".shp")
        gdal.SetThreadLocalConfigOption("SHAPE_ENCODING", "")
        try:
            result = gdal.VectorTranslate(
                work_target,
                shp_path,
                options=gdal.VectorTranslateOptions(
                    format="ESRI Shapefile",
                    spatFilter=[env[0], env[2], env[1], env[3]],
                    clipSrc=clip.ExportToWkt(),
                    layerCreationOptions=["ENCODING="],
                ),
            )
        finally:
            gdal.SetThreadLocalConfigOption("SHAPE_ENCODING", None)
        if result is None:
            raise RuntimeError(gdal.GetLastErrorMsg() or "범위 자르기 실패")
        count = result.GetLayer(0).GetFeatureCount()
        result = None
        copy_cpg(shp_path, work_target)
        produced = [name for name in os.listdir(work_folder)
                    if os.path.splitext(name)[0].casefold() == stem.casefold()]
        if count == 0:
            for name in produced:
                os.remove(os.path.join(work_folder, name))
            with open(empty_marker, "w", encoding="utf-8") as marker:
                marker.write(f"{os.path.basename(shp_path)} 에 이 범위 자료가 없습니다.\n")
            continue
        for name in produced:
            os.replace(os.path.join(work_folder, name), os.path.join(output_folder, name))
        try:
            os.rmdir(work_folder)
        except OSError:
            pass
        clipped.append(target)
    return clipped


def catalog_dataset_id(item_folder, code):
    for category, items in theme.CATALOG:
        if category != CATEGORY_FOLDER:
            continue
        for folder, datasets in items:
            if folder == item_folder:
                for dataset_code, dataset_id in datasets:
                    if dataset_code == code:
                        return dataset_id
    raise KeyError(f"연속주제도 항목표에 없음: {item_folder} {code}")


def legend_html(legends=(FARMLAND_LEGEND, FOREST_LEGEND)):
    rows = []
    for legend in legends:
        rows.append(" ".join(
            f'<span style="color:rgb{color};">■</span> {label}'
            for code, label, color in legend if code not in LEGEND_HINT_HIDDEN
        ))
    return "<br/>".join(rows)


def legend_line_html(legend, outline_only=False):
    mark = "□" if outline_only else "■"
    swatches = " ".join(
        f'<span style="color:rgb{color};">{mark}</span> {label}'
        for code, label, color in legend if code not in LEGEND_HINT_HIDDEN
    )
    return f'<span style="color:rgb(120, 128, 142); font-size:8pt;">범례</span><br/>{swatches}'


def build_renderer(legend, outline_only=False):
    categories = []
    for code, label, (red, green, blue) in legend:
        if outline_only:
            symbol = QgsFillSymbol.createSimple({
                "style": "no",
                "outline_color": f"{red},{green},{blue},255",
                "outline_width": "0.5",
                "outline_width_unit": "MM",
            })
            categories.append(QgsRendererCategory(code, symbol, f"{code} {label}"))
            continue
        outline = tuple(int(value * 0.6) for value in (red, green, blue))
        symbol = QgsFillSymbol.createSimple({
            "color": f"{red},{green},{blue},{FILL_ALPHA}",
            "outline_color": f"{outline[0]},{outline[1]},{outline[2]},255",
            "outline_width": "0.1",
            "outline_width_unit": "MM",
        })
        categories.append(QgsRendererCategory(code, symbol, f"{code} {label}"))
    return QgsCategorizedSymbolRenderer(ZONE_CODE_EXPRESSION, categories)


def apply_legend(layer, legend, outline_only=False):
    layer.setRenderer(build_renderer(legend, outline_only))
    layer.triggerRepaint()


def jimok_color(code):
    from .jibun_export_file import JibunExportTabController
    return JibunExportTabController.JIMOK_COLOR_BY_VALUE.get(code, "#999999")


def jimok_expression(field):
    return f'right(trim("{field}"), 1)'


def find_jibun_field(layer):
    names = {field.name().casefold(): field.name() for field in layer.fields()}
    for candidate in JIBUN_FIELD_NAMES:
        if candidate.casefold() in names:
            return names[candidate.casefold()]
    return None


def build_jimok_renderer(field, jimok_classes):
    categories = []
    for code, label in jimok_classes:
        symbol = QgsFillSymbol.createSimple({
            "color": jimok_color(code),
            "outline_color": "120,120,120,160",
            "outline_width": "0.1",
        })
        symbol.setOpacity(FILL_ALPHA / 255)
        categories.append(QgsRendererCategory(code, symbol, label))
    return QgsCategorizedSymbolRenderer(jimok_expression(field), categories)


def count_jimok(layer, field, codes):
    counts = {code: 0 for code in codes}
    request = QgsFeatureRequest().setFlags(QgsFeatureRequest.Flag.NoGeometry).setSubsetOfAttributes([field], layer.fields())
    for feature in layer.getFeatures(request):
        value = feature[field]
        code = str(value).strip()[-1:] if value not in (None, "") else ""
        if code in counts:
            counts[code] += 1
    return counts


def layer_title(code, region, base_date):
    return f"{OFFICIAL_NAMES.get(code, code)} {region} ({base_date})"


class FarmForestController(QtCore.QObject):

    PREFIX = "farm"
    LOG_TAG = "[농지산지]"
    REGISTRY_KIND = theme.REGISTRY_KIND
    TITLE = "농지산지"

    COLOR_HINT = theme.ContinuousThemeController.COLOR_HINT
    COLOR_OK = theme.ContinuousThemeController.COLOR_OK
    COLOR_WARN = theme.ContinuousThemeController.COLOR_UPDATE
    ZONE_RANGE = True

    def __init__(self, iface, dock_widget):
        super().__init__(dock_widget)
        self.iface = iface
        self.dock_widget = dock_widget
        self._queue = []
        self._done_jobs = []
        self._results = []
        self._total = 0
        self._root_override = None
        self._task = None
        self._mode = None
        self._cancel_requested = False
        self._skipped_count = 0
        self._only_missing = False
        self._local_jobs = []
        self._province_override = None
        self._area_cache = {}
        self.range_selector = None
        self._bind_ui()
        self.refresh_action()

    def _bind_ui(self):
        dock = self.dock_widget
        p = self.PREFIX
        self.province_combo = getattr(dock, f"combo_{p}_province")
        self.district_combo = getattr(dock, f"combo_{p}_district")
        self.crs_combo = getattr(dock, f"combo_{p}_crs", None)
        self.root_edit = getattr(dock, f"input_{p}_root")
        self.root_browse = getattr(dock, f"btn_{p}_root_browse")
        self.download_button = getattr(dock, f"btn_{p}_download")
        self.load_button = getattr(dock, f"btn_{p}_load", None)
        self.check_button = getattr(dock, f"btn_{p}_check_update")
        self.load_checkbox = getattr(dock, f"cb_{p}_load_qgis")
        self.progress = getattr(dock, f"progress_{p}")
        self.status = getattr(dock, f"label_{p}_status")
        self._watcher = DownloadWatcher(None, self.status.setText, self.progress.setValue)
        self.checkboxes = {name: getattr(dock, name) for name in self.checkbox_names()}
        self.jimok_checkboxes = {} if self.PREFIX != "farm" else {
            item[0]: getattr(dock, item[0]) for item in JIMOK_ITEMS if hasattr(dock, item[0])
        }
        self._notes = []
        legend_label = getattr(dock, f"label_{p}_legend", None)
        if legend_label is not None:
            legend_label.setText(self.legend_text())
        for label_name, text in self.item_legend_texts().items():
            label = getattr(dock, label_name, None)
            if label is not None:
                label.setText(text)

        self.province_combo.clear()
        for province in theme.PROVINCES:
            self.province_combo.addItem(province[0], province)
        self.province_combo.setCurrentIndex(max(0, self.province_combo.findText("경기도")))
        if self.crs_combo is not None:
            self.crs_combo.clear()
            for code, full_name in (("5174", "Bessel 중부원점 (EPSG:5174)"), ("5186", "GRS80 중부원점 (EPSG:5186)")):
                self.crs_combo.addItem(code, code)
                self.crs_combo.setItemData(self.crs_combo.count() - 1, full_name, QtCore.Qt.ItemDataRole.ToolTipRole)

        connect_home_path_placeholder(self.root_edit, default_data_root)
        self.root_browse.setIcon(QgsApplication.getThemeIcon("mActionFileOpen.svg"))

        self._populate_districts()
        self.province_combo.currentIndexChanged.connect(self._populate_districts)
        self.root_browse.clicked.connect(self._choose_root)
        self.download_toggle = DownloadToggle(self.download_button, self.primary_action, self.cancel)
        self.check_toggle = DownloadToggle(self.check_button, self.check_updates, self.cancel, "확인")
        if self.load_button is not None:
            self.load_button.clicked.connect(self.load_local)
        self.province_combo.currentIndexChanged.connect(self.refresh_action)
        self.district_combo.currentTextChanged.connect(self.refresh_action)
        if self.crs_combo is not None:
            self.crs_combo.currentIndexChanged.connect(self.refresh_action)
        self.root_edit.textChanged.connect(self.refresh_action)
        for checkbox in (*self.checkboxes.values(), *self.jimok_checkboxes.values()):
            checkbox.toggled.connect(self.refresh_action)
        connect_project_location_changed(self._on_project_location_changed)
        for checkbox in self.jimok_checkboxes.values():
            checkbox.toggled.connect(self._warn_jimok_district)
        combos = [combo for combo in (self.province_combo, self.district_combo, self.crs_combo) if combo]
        self._wheel_guard = block_wheel(self, combos)
        self._bind_area_range()

    def _bind_area_range(self):
        if not self.ZONE_RANGE:
            return
        selector = RangeSelector(self, self.dock_widget, self.PREFIX, f"{SETTINGS}{self.PREFIX}_range", iface=self.iface)
        if not selector.available:
            return
        self.range_selector = selector
        selector.changed.connect(self._on_range_changed)
        selector.layer_combo.layerChanged.connect(lambda _layer: self.refresh_action())
        self._wheel_guard_zone = block_wheel(self, [selector.layer_combo])
        agri_box = self.jimok_checkboxes.get(AGRI_CHECKBOX)
        if agri_box is not None:
            agri_box.toggled.connect(lambda _checked: self._apply_range_lock())
        self._apply_range_lock()

    _area_override = None

    def area_range(self):
        if self._area_override is not None:
            return True
        return self.range_selector is not None and self.range_selector.is_area()

    def _zone_mode(self):
        return self._area_override is not None or (
            self.range_selector is not None and self.range_selector.value() == RANGE_ZONE)

    def _apply_range_lock(self, busy=None):
        if self.range_selector is None:
            return
        busy = bool(self._queue) if busy is None else busy
        self.range_selector.apply_ui(busy)
        district_radio = self.range_selector.radios.get(RANGE_DISTRICT)
        if district_radio is not None and self._agri_wanted():
            if district_radio.isChecked():
                self.range_selector.set_value(RANGE_ZONE)
            district_radio.setEnabled(False)
            district_radio.setToolTip("농지 지목(농지법)은 구역계·현재 화면 범위에서만 됩니다(토지(임야)대장을 읽어야 함)")
        elif district_radio is not None:
            district_radio.setToolTip("")
        area = self.area_range()
        self.province_combo.setEnabled(not area and not busy)
        self.district_combo.setEnabled(
            not area and not busy and theme.province_can_split(self.province_combo.currentData())
        )

    def _on_range_changed(self):
        self._apply_range_lock()
        self.refresh_action()
        value = self.range_selector.value()
        if value == RANGE_ZONE:
            self._set_status(f"구역계 레이어를 고르고 받으세요(걸친 시도 파일에서 {range_text(True)}만 잘라 불러옴).")
        elif value == RANGE_CANVAS:
            self._set_status(f"지도 화면을 맞추고 받으세요(걸친 시도 파일에서 {range_text(False)}만 잘라 불러옴).")
        else:
            self._set_status("시도·시군을 고르고 받으세요.")

    def _province_data(self):
        return self._province_override or self.province_combo.currentData()

    def _area_target(self, refine=False):
        from qgis.core import QgsCoordinateReferenceSystem
        from .zone_report_file import transformed

        if self._area_override is not None:
            geometry, crs, name, box = self._area_override
        else:
            picked, reason = self.range_selector.area()
            if picked is None:
                return None, reason
            geometry, crs, name = picked
            box = range_rect(geometry, crs, zone=self.range_selector.value() == RANGE_ZONE)
        rect = (round(box.xMinimum()), round(box.yMinimum()), round(box.xMaximum()), round(box.yMaximum()))
        cached = self._area_cache.get(rect)
        if cached is None or (refine and not cached["refined"]):
            zone_4326 = transformed(geometry, crs, QgsCoordinateReferenceSystem("EPSG:4326"))
            provinces, refined = self._area_provinces(zone_4326, refine)
            cached = {"provinces": provinces, "refined": refined}
            self._area_cache[rect] = cached
        provinces = cached["provinces"]
        if not provinces:
            return None, f"'{name}' 범위가 걸친 시도를 찾지 못했습니다(좌표계·위치 확인)."
        if len(provinces) > AREA_MAX_PROVINCES:
            return None, (f"'{name}' 범위가 시도 {len(provinces)}곳에 걸쳐 너무 넓습니다. "
                          "지도를 확대하거나 구역계를 좁혀 주세요.")
        zone = self._zone_mode()
        return {
            "rect": rect,
            "tag": hashlib.md5(repr(rect).encode()).hexdigest()[:6],
            "name": name,
            "group": f"{name} 구역계" if zone else name,
            "provinces": provinces,
        }, None

    def _area_provinces(self, zone_4326, refine):
        from .zone_auto_file import bbox_candidates, regions_from_codes, zone_region_codes

        def provinces_of(codes):
            found = []
            for region in regions_from_codes(codes):
                if region["province"] not in found:
                    found.append(region["province"])
            return found

        provinces = provinces_of(bbox_candidates(zone_4326))
        if not refine or len(provinces) <= 1:
            return provinces, len(provinces) <= 1
        api_edit = getattr(self.dock_widget, "input_API", None)
        api_key = api_edit.text().strip() if api_edit is not None else ""
        if api_key:
            from .Kras_api_file import _fetch_vworld_2d_pages

            codes, basis = zone_region_codes(zone_4326, api_key, _fetch_vworld_2d_pages)
            if basis == "VWorld 시군구 경계":
                provinces = provinces_of(codes) or provinces
        return provinces, True

    def area_jobs(self, create=False):
        target, reason = self._area_target(refine=create)
        if target is None:
            self._notes.append((reason, True))
            return []
        jobs = []
        many = len(target["provinces"]) > 1
        for province in target["provinces"]:
            self._province_override = province
            try:
                part = self.region_jobs(create)
            finally:
                self._province_override = None
            for job in part:
                if job.get("kind") == "cadastral":
                    continue
                where = f"{target['name']} {province[1][-1]}" if many else target["name"]
                job.update(
                    city=None, city_codes=set(), city_label=None, city_folder=None, legacy_city_folder=None,
                    area=target,
                    area_folder=os.path.join(job["folder"], f"범위_{safe_name(target['group'])}"),
                    label=re.sub(r" \([^()]*\)$", "", job["label"]) + f" ({where})",
                    region=where,
                    top_group=f"●{target['group']} {self.TITLE}",
                )
                jobs.append(job)
        return jobs

    def _cut_area(self, job, shp_paths):
        self._set_status(f"{job['label']} · 범위로 자르는 중...")
        area = job["area"]
        return theme.run_without_freezing(clip_files_to_rect, shp_paths, job["area_folder"], area["rect"], area["tag"])

    def checkbox_names(self):
        return [name for name, *_rest in ITEMS]

    def legend_text(self):
        return legend_html()

    def item_legend_texts(self):
        if self.PREFIX != "farm":
            return {}
        return {
            "label_farm_legend_farmland": legend_line_html(FARMLAND_LEGEND),
            "label_farm_legend_forest": legend_line_html(FOREST_LEGEND),
        }

    def _apply_job_legend(self, layer, job):
        apply_legend(layer, job["legend"])

    def extra_jobs(self, jobs):
        return []

    def layer_name(self, job, base_date):
        return layer_title(job.get("code", job["name"]), job["region"], base_date)

    BIG_FILE_HINT = "500MB 넘는 파일이라 VWorld 자동 받기 불가 · 사이트에서 직접 받아 폴더에 넣어 주세요"

    def _result_text(self, result, labels):
        text = f"{result['label']} {labels.get(result.get('status'), '?')}"
        if result.get("status") == "failed" and BIG_FILE_MARK in (result.get("error") or ""):
            text += f" ({self.BIG_FILE_HINT})"
        return text

    @staticmethod
    def _quiet_missing(result):
        return result.get("status") == "not_found" and result["job"].get("optional")

    def _cut_city(self, job, shp_paths):
        return theme.run_without_freezing(
            theme.extract_district_files, shp_paths, job["city_folder"], job["city"], job["city_codes"],
        )

    def _populate_districts(self, *_args):
        province = self.province_combo.currentData()
        current = self.district_combo.currentText()
        self.district_combo.blockSignals(True)
        self.district_combo.clear()
        self.district_combo.addItem(theme.ALL_DISTRICTS)
        can_split = theme.province_can_split(province)
        if can_split:
            self.district_combo.addItems(theme.province_cities(province[4]))
        index = self.district_combo.findText(current)
        self.district_combo.setCurrentIndex(index if index >= 0 else 0)
        self.district_combo.setEnabled(can_split and not self._queue)
        self.district_combo.blockSignals(False)

    def _choose_root(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self.dock_widget, "저장 폴더", browse_start_folder(self.root_edit.text())
        )
        if path:
            self.root_edit.setText(os.path.normpath(path))

    def _effective_root(self):
        return self._root_override or self.root_edit.text().strip() or default_data_root()

    def _jobs_at(self, root):
        saved, self._root_override = self._root_override, root
        try:
            return self.build_jobs(create=False)
        finally:
            self._root_override = saved

    def legacy_roots(self):
        return theme.legacy_data_roots()

    def _offer_existing(self, for_load=False):
        if self.area_range():
            return registry.NEW, None
        jobs = self.build_jobs(create=False)
        if not jobs:
            return registry.NEW, None
        selected = self._selected_city()
        city = selected if any(job.get("city") == selected for job in jobs) else None
        return theme.offer_existing_data(
            self.dock_widget, self.REGISTRY_KIND, self.province_combo.currentData()[0],
            self._effective_root(), self._jobs_at, f"{self.province_combo.currentText()} {self.TITLE}",
            extra=self.legacy_roots(),
            allow_update=not for_load,
            city=city, for_load=for_load,
        )

    def _load_city_copy(self, root):
        current_jobs = self.build_jobs(create=False)
        jobs = self._jobs_at(root)
        for job, current in zip(jobs, current_jobs):
            job["city_folder"] = current["city_folder"]
        self._root_override = root
        try:
            loaded = self._load_jobs(jobs)
        finally:
            self._root_override = None
        registry.remember(self.REGISTRY_KIND, self.province_combo.currentData()[0], root)
        self._set_status(f"{self._selected_city()}만 잘라 지금 저장 폴더에 저장·불러옴: {loaded}개 레이어 "
                         f"(시도 파일: {root})", self.COLOR_OK)

    def _load_from_root(self, root):
        self._root_override = root
        try:
            loaded = self._load_jobs(self.build_jobs(create=False))
        finally:
            self._root_override = None
        registry.remember(self.REGISTRY_KIND, self.province_combo.currentData()[0], root)
        self._set_status(f"받아 둔 폴더에서 불러옴: {loaded}개 레이어 · {root}", self.COLOR_OK)

    def _selected_city(self):
        if self._province_override is not None:
            return None
        province = self.province_combo.currentData()
        text = self.district_combo.currentText().strip()
        if not theme.province_can_split(province) or not text or text == theme.ALL_DISTRICTS:
            return None
        return text

    def build_jobs(self, create=False):
        if self.area_range():
            return self.area_jobs(create)
        return self.region_jobs(create)

    def region_jobs(self, create=False):
        province = self._province_data()
        crs = self.crs_combo.currentData() or "5174"
        _display, folder_names, theme_tokens, _cadastral_tokens, _district_key = province
        folder_label = folder_names[0]
        province_root = theme.resolve_province_folder(self._effective_root(), folder_names, create=create)
        category_folder = theme.resolve_child_folder(
            province_root, f"{CATEGORY_FOLDER}({folder_label})", create=create
        )
        city = self._selected_city()
        codes = theme.district_codes(city, set(folder_names) | set(theme_tokens)) if city else set()
        city = city if codes else None
        jobs = []
        for checkbox_name, name, item_folder, code, legend in ITEMS:
            if not self.checkboxes[checkbox_name].isChecked():
                continue
            folder = theme.resolve_child_folder(category_folder, item_folder, create=create)
            regex = theme.theme_filename_regex(code, crs, theme_tokens)
            jobs.append({
                "name": name,
                "label": f"{name} {code}" + (f" ({city})" if city else ""),
                "dataset_id": catalog_dataset_id(item_folder, code),
                "regex": regex,
                "version_regex": theme.local_version_regex(regex, name),
                "folder": folder,
                "root": self._effective_root(),
                "province_key": province[0],
                "code": code,
                "legend": legend,
                "city": city,
                "city_codes": codes,
                "city_folder": theme.district_folder(folder, city, folder_names) if city else None,
                "legacy_city_folder": theme.legacy_district_folder(folder, city) if city else None,
                "region": city or theme_tokens[0],
                "top_group": f"●{folder_label} {city} {GROUP_SUFFIX}" if city else f"●{folder_label} {GROUP_SUFFIX}",
            })
        return jobs + self.cadastral_jobs(province, crs, city, create)

    def _set_busy(self, busy):
        started = None
        if busy:
            started = self.check_button if self._mode == "check" else self.download_button
        lock_widgets(
            (self.check_button, self.download_button, self.load_button, self.load_checkbox,
             self.province_combo, self.crs_combo, self.root_edit, self.root_browse, *self.checkboxes.values()),
            busy, keep=started,
        )
        self.download_toggle.set_running(busy and self._mode == "download")
        self.check_toggle.set_running(busy and self._mode == "check")
        if busy:
            (self.download_button if self._mode == "check" else self.check_button).setEnabled(False)
        self.district_combo.setEnabled(
            not busy and theme.province_can_split(self.province_combo.currentData())
        )
        self._apply_range_lock(busy)
        if not busy:
            self.refresh_action()

    def local_state(self):
        notes = list(self._notes)
        try:
            jobs = self.build_jobs(create=False)
        except Exception:
            return "none"
        finally:
            self._notes = notes
        needed = [job for job in jobs if not job.get("optional")] or jobs
        if not needed:
            return "none"
        have = sum(1 for job in needed if theme.local_source(job) is not None)
        return "all" if have == len(needed) else ("some" if have else "none")

    def refresh_action(self, *_args):
        if not hasattr(self, "download_toggle"):
            return
        try:
            download_toggle.set_action_state(self.download_toggle, self.local_state())
        except RuntimeError:
            pass

    def _on_project_location_changed(self, *_args):
        try:
            if not self.root_edit.text().strip():
                self.refresh_action()
        except RuntimeError:
            disconnect_project_location_changed(self._on_project_location_changed)

    def primary_action(self):
        if (self.area_range() and self._jimok_wanted()
                and not any(box.isChecked() for box in self.checkboxes.values())):
            self._load_area_jimok_only()
            return
        state = self.local_state()
        if state == "all":
            self.load_local()
        else:
            self.start_download(only_missing=(state == "some"))

    def _set_status(self, text, color=None):
        notes, self._notes = getattr(self, "_notes", []), []
        notes = list(dict.fromkeys(notes))
        for note, warn in notes:
            text = f"{text} · {note}"
            if warn and color == self.COLOR_OK:
                color = self.COLOR_WARN
        from .error_text import humanize_status

        self.status.setStyleSheet(f"color: {color or self.COLOR_HINT};")
        self.status.setText(humanize_status(text))

    def start_download(self, only_missing=False):
        if self._queue:
            return
        choice = self._offer_existing()
        if choice is None:
            return
        action, root = choice
        if action == registry.LOAD:
            self._load_from_root(root)
            return
        if action == registry.CITY:
            self._load_city_copy(root)
            return
        self._root_override = root if action == registry.UPDATE else None
        self._only_missing = only_missing and action != registry.UPDATE
        self._start_queue("download")

    def check_updates(self):
        if self._queue:
            return
        self._root_override = None
        self._start_queue("check")

    def _start_queue(self, mode, jobs=None):
        only_missing, self._only_missing = self._only_missing, False
        if not theme.vworld_ready(self.iface, self.dock_widget, self._effective_root()):
            self._root_override = None
            return
        if jobs is None:
            jobs = self.build_jobs(create=(mode == "download"))
        self._local_jobs = []
        if mode == "download" and only_missing:
            self._local_jobs = [job for job in jobs if theme.local_source(job) is not None]
            jobs = [job for job in jobs if theme.local_source(job) is None]
        if not jobs:
            self._root_override = None
            self._set_status("받을 자료를 체크해 주세요.", self.COLOR_WARN)
            return
        if mode == "download":
            jobs = self.extra_jobs(jobs) + jobs
        self._mode = mode
        self._cancel_requested = False
        self._skipped_count = 0
        self._queue = list(jobs)
        self._done_jobs = []
        self._results = []
        self._total = len(jobs)
        self._set_busy(True)
        self.progress.setValue(0)
        self._next_job()

    def _next_job(self):
        if not self._queue:
            self._finish_download()
            return
        job = self._queue[0]
        done = self._total - len(self._queue)
        verb = "확인" if self._mode == "check" else "받는"
        self._set_status(f"{done + 1}/{self._total} · {job['label']} {verb} 중...")
        self._task = vworld_download_matching_file(
            self.dock_widget,
            job["dataset_id"],
            job["regex"],
            job["folder"],
            save_name_builder=job.get("save_name_builder") or (
                lambda filename, base_date, label=job["name"]: theme.labeled_filename(filename, base_date, label)
            ),
            result_callback=self._on_job_result,
            detail_url=job.get("detail_url"),
            row_name=job.get("row_name"),
            check_only=(self._mode == "check"),
        )
        if self._mode != "check":
            self._watcher.watch(self._task, self.status.text(), done + 1, self._total)

    def _on_job_result(self, result):
        if not self._queue:
            return
        job = self._queue.pop(0)
        result = dict(result, label=job["label"], job=job)
        self._results.append(result)
        if result.get("status") in ("downloaded", "skipped"):
            if job.get("is_boundary"):
                remember_boundary_zip(result.get("path"))
            else:
                registry.remember(job.get("registry_kind", self.REGISTRY_KIND), job["province_key"], job["root"])
        if result.get("status") in ("downloaded", "skipped") and not job.get("is_boundary"):
            self._done_jobs.append(job)
        if self._cancel_requested and self._queue:
            self._skipped_count = len(self._queue)
            self._queue = []
        done = self._total - len(self._queue)
        self.progress.setValue(int(done * 100 / max(self._total, 1)))
        QtCore.QTimer.singleShot(0, self._next_job)

    def _finish_download(self):
        if self._mode == "check":
            self._finish_check()
            return
        labels = {"downloaded": "받음", "skipped": "이미 최신", "not_found": "자료 없음", "failed": "실패",
                  "cancelled": "취소"}
        parts = [self._result_text(r, labels) for r in self._results if not self._quiet_missing(r)]
        for result in self._results:
            line = f"[{labels.get(result.get('status'), '?')}] {result['label']}"
            if result.get("filename"):
                line += f" · {result['filename']} ({result.get('base_date', '')})"
            if result.get("error"):
                line += f" · {result['error']}"
            print(f"{self.LOG_TAG} " + line)
        to_load = self._done_jobs + [job for job in self._local_jobs if job not in self._done_jobs]
        self._local_jobs = []
        loaded = self._load_jobs(to_load) if self.load_checkbox.isChecked() else 0
        self._root_override = None
        self._set_busy(False)
        self._mode = None
        self.progress.setValue(100)
        failed = any(r.get("status") in ("failed", "cancelled") for r in self._results)
        summary = " · ".join(parts) + (
            f" · 불러옴 {loaded}" if self.load_checkbox.isChecked() else " · 불러오기 안 함"
        )
        if self._cancel_requested:
            summary = "취소됨" + (f" · 남은 {self._skipped_count}개 건너뜀" if self._skipped_count else "") + " · " + summary
        self._cancel_requested = False
        self._set_status(summary, self.COLOR_WARN if failed or self._skipped_count else self.COLOR_OK)
        self._total = 0

    def _finish_check(self):
        parts = []
        update_count = 0
        update_labels = []
        for result in self._results:
            job = result["job"]
            local = theme.newest_local_date(job)
            status = result.get("status")
            if status == "available":
                remote = theme.short_date(result.get("base_date"))
                if theme.is_newer(remote, local):
                    update_count += 1
                    update_labels.append(job["label"])
                    parts.append(f"{job['label']} 폴더 {local or '없음'} → VWorld {remote} 갱신")
                else:
                    parts.append(f"{job['label']} 최신 {remote}")
            elif status == "not_found":
                if self._quiet_missing(result):
                    continue
                parts.append(f"{job['label']} VWorld 자료 없음")
            elif status == "cancelled":
                parts.append(f"{job['label']} 취소")
            else:
                parts.append(f"{job['label']} 확인 실패({result.get('error', status)})")
            print(f"{self.LOG_TAG} [갱신 확인] " + parts[-1])
        self._set_busy(False)
        self._mode = None
        self.progress.setValue(100)
        head = f"갱신 확인: 갱신 있음 {update_count}개"
        if self._cancel_requested:
            head = "취소됨" + (f" · 남은 {self._skipped_count}개 건너뜀" if self._skipped_count else "") + " · " + head
        self._cancel_requested = False
        summary = head + " · " + " · ".join(parts)
        self._set_status(summary, self.COLOR_WARN if update_count else self.COLOR_OK)
        self._total = 0
        if update_labels and not self._cancel_requested:
            QtCore.QTimer.singleShot(0, lambda labels=update_labels: self._offer_updates(labels))

    def _offer_updates(self, labels):
        if self._queue:
            return
        what = f"{self.province_combo.currentText()} {self.district_combo.currentText()}".strip()
        if not download_toggle.ask_download_updates(self.dock_widget, len(labels), what):
            return
        notes = list(self._notes)
        jobs = [job for job in self.build_jobs(create=True) if job["label"] in labels]
        self._notes = notes
        if jobs:
            self._root_override = None
            self._start_queue("download", jobs=jobs)

    def cancel(self):
        if not self._queue:
            return
        self._cancel_requested = True
        self._set_status("취소 중... 받던 파일을 멈추고 있습니다.", self.COLOR_WARN)
        cancel_download_task(self._task)

    def load_local(self):
        if self._queue:
            return
        jobs = self.build_jobs(create=False)
        if not jobs:
            self._set_status("불러올 자료를 체크해 주세요.", self.COLOR_WARN)
            return
        choice = self._offer_existing(for_load=True)
        if choice is None:
            return
        if choice[0] == registry.LOAD:
            self._load_from_root(choice[1])
            return
        if choice[0] == registry.CITY:
            self._load_city_copy(choice[1])
            return
        loaded = self._load_jobs(jobs)
        if loaded and not self.area_range():
            registry.remember(self.REGISTRY_KIND, self.province_combo.currentData()[0], self._effective_root())
        if loaded:
            self._set_status(f"불러오기 완료: {loaded}개 레이어 · 다운로드 없이 폴더 자료 사용", self.COLOR_OK)
        elif self._notes:
            self._set_status("새로 불러온 레이어 없음", self.COLOR_OK)
        else:
            self._set_status("이미 불러와 있습니다(범례만 다시 적용) · 다운로드 없음", self.COLOR_OK)

    def merge_parts(self, job, shp_paths):
        return shp_paths

    def _load_jobs(self, jobs):
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        loaded = 0
        missing = []
        none_here = []
        for order, job in enumerate(jobs):
            version = theme.local_source(job)
            if version is None:
                if not job.get("optional"):
                    missing.append(job["label"])
                continue
            try:
                if version[0] == "city":
                    shp_paths = version[2]
                else:
                    shp_paths = theme.run_without_freezing(theme.prepare_shapefiles, version[2])
                if len(shp_paths) > 1:
                    self._set_status(f"{job['label']} · 도엽 {len(shp_paths)}개 합치는 중...")
                    shp_paths = theme.run_without_freezing(self.merge_parts, job, shp_paths)
                if job["city"] and version[0] == "zip":
                    self._set_status(f"{job['label']} · {job['city']} 자르는 중...")
                    shp_paths = self._cut_city(job, shp_paths)
                elif job.get("area") and version[0] == "zip":
                    shp_paths = self._cut_area(job, shp_paths)
            except Exception as error:
                print(f"{self.LOG_TAG} 준비 실패: {job['label']} · {error}")
                self._notes.append((f"{job['label']} 불러오기 실패: {error}", True))
                continue
            if not shp_paths:
                if not job.get("optional"):
                    none_here.append(job)
                continue
            group = root.findGroup(job["top_group"]) or root.insertGroup(0, job["top_group"])
            if job.get("kind") == "cadastral":
                loaded += self._add_jimok_layers(group, job, shp_paths)
                continue
            for shp_path in shp_paths:
                existing = self._layer_in_group(group, shp_path)
                if existing is not None:
                    self._apply_job_legend(existing, job)
                    continue
                layer = QgsVectorLayer(shp_path, self.layer_name(job, version[1]), "ogr")
                if not layer.isValid():
                    print(f"{self.LOG_TAG} 불러오기 실패: {shp_path}")
                    continue
                self._apply_job_legend(layer, job)
                project.addMapLayer(layer, False)
                group.insertLayer(min(order, len(group.children())), layer)
                loaded += 1
        area_job = next((job for job in jobs if job.get("area")), None)
        if area_job is not None and self._jimok_wanted():
            loaded += self._load_area_jimok(area_job["area"], area_job["top_group"])
        self._flush_jimok_counts()
        if missing:
            self._notes.append(("폴더에 자료 없음: " + ", ".join(missing) + " · [다운로드·불러오기]로 받으세요.", True))
            print(f"{self.LOG_TAG} 폴더에 자료 없음: " + ", ".join(missing))
        if none_here:
            text = " · ".join(self.none_here_text(job) for job in none_here)
            self._notes.append((text, True))
            print(f"{self.LOG_TAG} {text}")
            if self.iface is not None:
                self.iface.messageBar().pushInfo(self.TITLE, text)
        return loaded

    @staticmethod
    def none_here_text(job):
        name = OFFICIAL_NAMES.get(job.get("code"), job["name"])
        last = name[-1:]
        particle = "이" if "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 else "가"
        where = job.get("province_key") or "시도"
        if job.get("area"):
            return f"{job['region']} 범위에는 {name}{particle} 없습니다(VWorld {where} 자료에 0건, 지정된 구역 없음)"
        return f"{job['city']}에는 {name}{particle} 없습니다(VWorld {where} 자료에 0건, 지정된 구역 없음)"

    def _warn_jimok_district(self, checked=True):
        if not checked:
            return
        if self.area_range():
            zone = self._zone_mode()
            tip = (f"지목은 범위({range_text(zone)})가 걸친 시군구의 VWorld 연속지적도 파일(지적도 도구 탭과 같은 "
                   "폴더·파일, 받아 둔 파일은 그대로)을 범위로 잘라 만듭니다. 받을 파일이 있으면 브이월드 로그인 필요.")
            if self.sender() is not None and hasattr(self.sender(), "setToolTip"):
                self.sender().setToolTip(tip)
            return
        if self._selected_city():
            return
        if theme.province_can_split(self.province_combo.currentData()):
            text = "지목은 시군구 단위로만 제공합니다(연속지적도가 시군구 파일). 시군구를 선택하세요."
        else:
            text = "지목은 시군구 단위 연속지적도로 만들어서 특별시·광역시·세종(시도 전체)에서는 쓸 수 없습니다."
        self._set_status(text, self.COLOR_WARN)

    def _jimok_wanted(self):
        return any(box.isChecked() for box in getattr(self, "jimok_checkboxes", {}).values())

    def cadastral_jobs(self, province, crs, city, create=False):
        if not self._jimok_wanted() or self.area_range():
            return []
        _display, folder_names, _theme_tokens, cadastral_tokens, district_key = province
        if self._agri_wanted():
            self._notes.append(("농지 지목: 시군구 범위는 전·답·과수원만 — 구거를 소유별로 나누려면 구역계·현재 화면", False))
        if not city:
            self._notes.append(("지목: 연속지적도는 시군구 단위 파일이라 시군구를 골라야 받습니다", True))
            return []
        districts = [name for name in theme.cadastral_district_names(district_key)
                     if name == city or name.startswith(city + " ")]
        if not districts:
            self._notes.append((f"지목: {city} 연속지적도 파일 이름을 찾지 못했습니다", True))
            return []
        folder = theme.resolve_province_folder(
            self._effective_root(), folder_names, create=create, suffix=theme.CADASTRAL_FOLDER_SUFFIX,
        )
        jobs = []
        for district in districts:
            regex = theme.cadastral_filename_regex(crs, cadastral_tokens, district)
            jobs.append({
                "kind": "cadastral",
                "name": theme.CADASTRAL_FOLDER_SUFFIX,
                "label": f"연속지적도 {district}",
                "dataset_id": theme.CADASTRAL_DATASETS[crs],
                "regex": regex,
                "version_regex": theme.local_version_regex(regex, theme.CADASTRAL_FOLDER_SUFFIX),
                "folder": folder,
                "root": self._effective_root(),
                "registry_kind": CADASTRAL_REGISTRY_KIND,
                "province_key": province[0],
                "code": "LDREG",
                "legend": None,
                "city": None,
                "city_codes": set(),
                "city_folder": None,
                "legacy_city_folder": None,
                "region": district,
                "district": district,
                "top_group": f"●{folder_names[0]} {city} {GROUP_SUFFIX}",
            })
        return jobs

    def _add_jimok_layers(self, group, job, shp_paths, skip=()):
        project = QgsProject.instance()
        added = 0
        counts_all = getattr(self, "_jimok_counts", None)
        if counts_all is None:
            counts_all = self._jimok_counts = {}
        for shp_path in shp_paths:
            probe = QgsVectorLayer(shp_path, "probe", "ogr")
            field = find_jibun_field(probe) if probe.isValid() else None
            if field is None:
                self._notes.append((f"지목: {os.path.basename(shp_path)} 에서 지번 필드를 못 찾음", True))
                continue
            for checkbox_name, title, law, classes, zone_code in JIMOK_ITEMS:
                box = self.jimok_checkboxes.get(checkbox_name)
                if box is None or not box.isChecked() or checkbox_name in skip:
                    continue
                counts = count_jimok(probe, field, [code for code, _label in classes])
                total = counts_all.setdefault(title, {code: 0 for code, _label in classes})
                for code, number in counts.items():
                    total[code] += number
                key = f"{checkbox_name}|{os.path.normcase(os.path.abspath(shp_path))}"
                renderer = build_jimok_renderer(field, classes)
                existing = next((node.layer() for node in group.findLayers() if node.layer() is not None
                                 and node.layer().customProperty("k_auto/jimok_of") == key), None)
                if existing is not None:
                    existing.setRenderer(renderer)
                    existing.triggerRepaint()
                    continue
                layer = QgsVectorLayer(shp_path, f"{title} ({law}) {job['district']}", "ogr")
                if not layer.isValid():
                    continue
                layer.setRenderer(renderer)
                layer.setCustomProperty("k_auto/jimok_of", key)
                project.addMapLayer(layer, False)
                group.insertLayer(self._jimok_position(group, zone_code), layer)
                added += 1
        return added

    def _load_area_jimok(self, target, top_group):
        import hashlib

        from qgis.core import QgsGeometry, QgsRectangle

        from .jibun_export_file import merge_shapefiles
        from .Kras_api_file import _fetch_vworld_2d_pages
        from .zone_auto_file import WGS84, WORK_CRS, regions_from_codes, run_blocking, zone_region_codes
        from .zone_report_file import transformed

        spatial = getattr(self.dock_widget, "spatial_tools_controller", None)
        if spatial is None:
            self._notes.append(("지목: 지적도 도구 탭을 찾지 못해 연속지적도 파일을 받을 수 없습니다", True))
            return 0
        try:
            rect = QgsRectangle(*target["rect"])
            area_4326 = transformed(QgsGeometry.fromRect(rect), WORK_CRS, WGS84)
            edit = getattr(self.dock_widget, "input_API", None)
            key = edit.text().strip() if edit is not None else ""
            codes, _basis = run_blocking(zone_region_codes, area_4326, key, _fetch_vworld_2d_pages)
            jobs = []
            for region in regions_from_codes(codes):
                district = "세종시" if region["token"] == "세종" else region["name"]
                job = spatial.cadastral_download_job(create=False, province=region["province"], district=district)
                if job is not None and all(other["district"] != district for other in jobs):
                    jobs.append(job)
            if not jobs:
                self._notes.append((f"지목: {target['name']} 범위가 걸친 시군구를 찾지 못했습니다", True))
                return 0
            zips, missing = [], []
            for job in jobs:
                versions = theme.local_versions(job["folder"], job["version_regex"])
                if versions:
                    zips.append((job, versions[0][2]))
                else:
                    missing.append(job)
            if missing:
                specs = []
                for job in missing:
                    made = spatial.cadastral_download_job(create=True, province=job["province"], district=job["district"])
                    specs.append({"dataset_id": made["dataset_id"], "regex": made["regex"], "folder": made["folder"],
                                  "label": f"연속지적도 {made['district']}", "save_label": "연속지적도"})
                if self._download_files(specs, lambda: self._area_jimok_after_download(target, top_group)):
                    self._notes.append((f"지목: 연속지적도 {', '.join(j['district'] for j in missing)} 받는 중 — "
                                        "다 받으면 지목 레이어를 붙입니다", False))
                else:
                    self._notes.append(("지목: 받아 둔 연속지적도가 없고 브이월드 로그인이 안 돼 있습니다(설정 탭)", True))
                return 0
            box = (round(rect.xMinimum()), round(rect.yMinimum()), round(rect.xMaximum()), round(rect.yMaximum()))
            tag = hashlib.md5(repr(box).encode()).hexdigest()[:6]
            clipped = []
            for job, zip_path in zips:
                self._set_status(f"지목: 연속지적도 {job['district']} 범위로 자르는 중...")
                shp_paths = theme.run_without_freezing(theme.prepare_shapefiles, zip_path)
                folder = os.path.join(job["folder"], f"범위_{safe_name(target['group'])}")
                clipped += theme.run_without_freezing(clip_files_to_rect, shp_paths, folder, box, tag)
            if not clipped:
                self._notes.append((f"지목: {target['name']} 범위에 연속지적도 필지가 없습니다", True))
                return 0
            path = clipped[0]
            if len(clipped) > 1:
                names = "|".join(sorted(os.path.basename(item) for item in clipped))
                merged = os.path.join(os.path.dirname(clipped[0]),
                                      f"연속지적도_합침_{hashlib.md5(names.encode()).hexdigest()[:6]}.gpkg")
                path = theme.run_without_freezing(merge_shapefiles, clipped, merged)
            root = QgsProject.instance().layerTreeRoot()
            group = root.findGroup(top_group) or root.insertGroup(0, top_group)
            skip, agri = (), 0
            if self._agri_wanted():
                agri = self._add_agri_layer(group, target, path)
                skip = (AGRI_CHECKBOX,)
            return agri + self._add_jimok_layers(group, {"district": target["name"]}, [path], skip=skip)
        except Exception as error:
            print(f"{self.LOG_TAG} 범위 지목 실패: {error}")
            self._notes.append((f"지목: 범위 연속지적도를 만들지 못했습니다({error})", True))
            return 0

    def _area_jimok_after_download(self, target, top_group):
        loaded = self._load_area_jimok(target, top_group)
        self._flush_jimok_counts()
        self._set_status(f"{target['name']} 범위 지목: {loaded}개 레이어", self.COLOR_OK if loaded else self.COLOR_WARN)

    def _agri_wanted(self):
        box = getattr(self, "jimok_checkboxes", {}).get(AGRI_CHECKBOX)
        return box is not None and box.isChecked()

    def _ledger_zips(self, pnus):
        from .elevation_analysis_file import default_data_root
        from .zone_auto_file import ledger_job, regions_from_codes

        provinces = []
        for region in regions_from_codes({pnu[:5] for pnu in pnus}):
            if region["province"] not in provinces:
                provinces.append(region["province"])
        zips, missing = [], []
        for province in provinces:
            found = None
            for root in dict.fromkeys((self._effective_root(), default_data_root())):
                job = ledger_job(root, province)
                versions = theme.local_versions(job["folder"], job["version_regex"])
                if versions:
                    found = versions[0][2]
                    break
            if found:
                zips.append(found)
            else:
                missing.append(ledger_job(self._effective_root(), province))
        return zips, missing

    def _add_agri_layer(self, group, target, gpkg):
        from qgis.core import QgsFeature, QgsField

        from .owner_classification_file import classify_owner_category
        from .zone_auto_file import is_krc_owner, ledger_owner_codes, run_blocking, save_layer
        from .zone_report_file import AGRI_NOTE, AGRI_OWNER_ROW, AGRI_ROWS, AGRI_UNKNOWN

        source = QgsVectorLayer(gpkg, "연속지적도", "ogr")
        field = find_jibun_field(source) if source.isValid() else None
        if field is None:
            self._notes.append(("농지(농지법): 범위 지적도에서 지번 필드를 못 찾음", True))
            return 0
        pnu_field = next((name for name in source.fields().names() if name.lower() == "pnu"), None)
        pnus = {str(f[pnu_field] or "") for f in source.getFeatures()} if pnu_field else set()
        pnus = {pnu for pnu in pnus if len(pnu) == 19}
        zips, missing = self._ledger_zips(pnus)
        if missing and not getattr(self, "_agri_downloading", False):
            from .zone_auto_file import LEDGER_DATASET_ID, LEDGER_LABEL, LEDGER_LIST_URL

            specs = [{"dataset_id": LEDGER_DATASET_ID, "regex": job["regex"], "folder": job["folder"],
                      "label": f"토지(임야)대장 {job['label']}", "save_label": LEDGER_LABEL, "detail_url": LEDGER_LIST_URL}
                     for job in missing]
            if self._download_files(specs, lambda: self._add_agri_layer(group, target, gpkg), flag="_agri_downloading"):
                self._notes.append(("농지(농지법): 토지(임야)대장을 받는 중 — 다 받으면 구거를 소유별로 나눈 레이어를 붙입니다",
                                    False))
                return 0
            self._notes.append(("농지(농지법): 토지(임야)대장이 없고 브이월드 로그인이 안 돼 구거 소유는 '미상'", True))
        found = run_blocking(ledger_owner_codes, zips, pnus) if zips and pnus else {}
        rows = {"과": "과수원", "전": "전", "답": "답"}
        layer = QgsVectorLayer(f"MultiPolygon?crs={source.crs().authid()}", "농지(농지법)", "memory")
        layer.dataProvider().addAttributes([QgsField(name, QtCore.QMetaType.Type.QString)
                                            for name in (field, "pnu", AGRI_FIELD)])
        layer.updateFields()
        features, counts = [], {}
        for feature in source.getFeatures():
            code = str(feature[field] or "").strip()[-1:]
            if code in rows:
                label = rows[code]
            elif code == "구":
                pnu = str(feature[pnu_field] or "") if pnu_field else ""
                values = found.get(pnu)
                if values and len(values) > 2 and is_krc_owner(values[0], values[2]):
                    label = "농어촌공사 구거"
                else:
                    owner = classify_owner_category(values[0]) if values else ""
                    label = AGRI_OWNER_ROW.get(owner, AGRI_UNKNOWN)
            else:
                continue
            row = QgsFeature(layer.fields())
            row.setGeometry(feature.geometry())
            row.setAttributes([feature[field], feature[pnu_field] if pnu_field else None, label])
            features.append(row)
            counts[label] = counts.get(label, 0) + 1
        layer.dataProvider().addFeatures(features)
        out = os.path.splitext(gpkg)[0] + "_농지법.gpkg"
        saved = save_layer(layer, out, "agri", f"농지 (농지법 제2조제1호) {target['name']}")
        categories = []
        for label, color in list(AGRI_ROWS) + [(AGRI_UNKNOWN, "#9ab0c8")]:
            symbol = QgsFillSymbol.createSimple({"color": color, "outline_color": "120,120,120,160", "outline_width": "0.1"})
            symbol.setOpacity(FILL_ALPHA / 255)
            categories.append(QgsRendererCategory(label, symbol, label))
        saved.setRenderer(QgsCategorizedSymbolRenderer(AGRI_FIELD, categories))
        old = [node for node in group.findLayers() if node.layer() is not None
               and node.layer().customProperty("k_auto/agri_of") == out]
        for node in old:
            QgsProject.instance().removeMapLayer(node.layerId())
        saved.setCustomProperty("k_auto/agri_of", out)
        QgsProject.instance().addMapLayer(saved, False)
        group.insertLayer(self._jimok_position(group, "UE101"), saved)
        summary = " · ".join(f"{label} {counts.get(label, 0):,}" for label, _color in AGRI_ROWS)
        self._notes.append((f"농지(농지법) {summary}필지", False))
        self._notes.append((AGRI_NOTE, False))
        print(f"{self.LOG_TAG} 농지(농지법) {summary} · 대장 {len(found):,}/{len(pnus):,}필지")
        return 1

    def _download_files(self, specs, then, flag="_files_downloading"):
        from .vworld_login import ensure_vworld_login

        if not ensure_vworld_login(self.dock_widget)[0]:
            return False
        setattr(self, flag, True)
        pending = list(specs)

        def finish():
            try:
                then()
            finally:
                setattr(self, flag, False)
                if self._notes:
                    self._set_status(" / ".join(text for text, _warn in self._notes))
                    self._notes = []

        def next_spec():
            if not pending:
                finish()
                return
            spec = pending.pop(0)
            os.makedirs(spec["folder"], exist_ok=True)
            self._set_status(f"{spec['label']} 받는 중... (VWorld 파일)")
            state = {}
            extra = {"detail_url": spec["detail_url"]} if spec.get("detail_url") else {}
            task = vworld_download_matching_file(
                self.dock_widget, spec["dataset_id"], spec["regex"], spec["folder"],
                save_name_builder=lambda filename, base_date, label=spec["save_label"]: theme.labeled_filename(
                    filename, base_date, label),
                result_callback=lambda result: state.setdefault("result", result), **extra,
            )
            if not task and "result" not in state:
                finish()
                return
            timer = QtCore.QTimer(self)

            def poll():
                if "result" in state:
                    timer.stop()
                    next_spec()

            timer.timeout.connect(poll)
            timer.start(400)

        next_spec()
        return True

    def _load_area_jimok_only(self):
        target, reason = self._area_target()
        if target is None:
            self._set_status(reason, self.COLOR_WARN)
            return
        self._set_busy(True)
        try:
            loaded = self._load_area_jimok(target, f"●{target['group']} {self.TITLE}")
            self._flush_jimok_counts()
        finally:
            self._set_busy(False)
        self._set_status(f"{target['name']} 범위 지목: {loaded}개 레이어", self.COLOR_OK if loaded else self.COLOR_WARN)

    def _flush_jimok_counts(self):
        counts_all, self._jimok_counts = getattr(self, "_jimok_counts", None), None
        if not counts_all:
            return
        labels = {title: dict(classes) for _box, title, _law, classes, _zone in JIMOK_ITEMS}
        note = " / ".join(
            f"{title} " + " · ".join(f"{labels[title][code]} {number:,}" for code, number in counts.items())
            for title, counts in counts_all.items()
        )
        self._notes.append((note, False))
        print(f"{self.LOG_TAG} {note}")

    @staticmethod
    def _jimok_position(group, zone_code):
        official = OFFICIAL_NAMES.get(zone_code, "")
        title = next((item[1] for item in JIMOK_ITEMS if item[4] == zone_code), None)
        children = group.children()
        position = None
        for index, node in enumerate(children):
            layer = getattr(node, "layer", lambda: None)()
            if layer is None:
                continue
            if (official and layer.name().startswith(official)) or (title and layer.name().startswith(title + " (")):
                position = index + 1
        return len(children) if position is None else position

    @staticmethod
    def _layer_in_group(group, shp_path):
        key = os.path.normcase(os.path.abspath(shp_path))
        for node in group.findLayers():
            layer = node.layer()
            if layer is not None and os.path.normcase(os.path.abspath(layer.source().split("|")[0])) == key:
                return layer
        return None


def setup_farm_forest_tab(iface, dock_widget):
    return FarmForestController(iface, dock_widget)
