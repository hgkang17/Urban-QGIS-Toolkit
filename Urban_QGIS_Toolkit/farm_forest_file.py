
import os

from qgis.core import (
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsFillSymbol,
    QgsProject,
    QgsRendererCategory,
    QgsVectorLayer,
)
from qgis.PyQt import QtCore, QtWidgets

from . import continuous_theme_file as theme
from .elevation_analysis_file import connect_home_path_placeholder, project_home_or_desktop
from .vworld_login import vworld_download_matching_file
from .wheel_guard import block_wheel

ZONE_CODE_EXPRESSION = 'substr("MNUM", 21, 6)'

FARMLAND_LEGEND = (
    ("UEA110", "농업진흥구역", (255, 140, 0)),
    ("UEA120", "농업보호구역", (255, 210, 60)),
    ("UEA100", "농업진흥지역(구분 미기재)", (255, 236, 170)),
)
FOREST_LEGEND = (
    ("UFM110", "임업용산지", (46, 139, 87)),
    ("UFM120", "공익용산지", (0, 104, 55)),
    ("UFM200", "준보전산지", (173, 221, 142)),
)
FILL_ALPHA = 200

ITEMS = (
    ("cb_farm_farmland", "농지", "03. 농지", "UE101", FARMLAND_LEGEND),
    ("cb_farm_forest", "산지", "04. 산지", "UF801", FOREST_LEGEND),
)
CATEGORY_FOLDER = "05. 토지이용규제"
GROUP_SUFFIX = "농지산지"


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
            for code, label, color in legend if not label.endswith(")")
        ))
    return "<br/>".join(rows)


def build_renderer(legend):
    categories = []
    for code, label, (red, green, blue) in legend:
        outline = tuple(int(value * 0.6) for value in (red, green, blue))
        symbol = QgsFillSymbol.createSimple({
            "color": f"{red},{green},{blue},{FILL_ALPHA}",
            "outline_color": f"{outline[0]},{outline[1]},{outline[2]},255",
            "outline_width": "0.1",
            "outline_width_unit": "MM",
        })
        categories.append(QgsRendererCategory(code, symbol, label))
    return QgsCategorizedSymbolRenderer(ZONE_CODE_EXPRESSION, categories)


def apply_legend(layer, legend):
    layer.setRenderer(build_renderer(legend))
    layer.triggerRepaint()


def layer_title(name, region, base_date):
    return f"{name} {region} ({base_date})"


class FarmForestController(QtCore.QObject):

    PREFIX = "farm"
    LOG_TAG = "[농지산지]"

    COLOR_HINT = theme.ContinuousThemeController.COLOR_HINT
    COLOR_OK = theme.ContinuousThemeController.COLOR_OK
    COLOR_WARN = theme.ContinuousThemeController.COLOR_UPDATE

    def __init__(self, iface, dock_widget):
        super().__init__(dock_widget)
        self.iface = iface
        self.dock_widget = dock_widget
        self._queue = []
        self._done_jobs = []
        self._results = []
        self._total = 0
        self._bind_ui()

    def _bind_ui(self):
        dock = self.dock_widget
        p = self.PREFIX
        self.province_combo = getattr(dock, f"combo_{p}_province")
        self.district_combo = getattr(dock, f"combo_{p}_district")
        self.crs_combo = getattr(dock, f"combo_{p}_crs", None)
        self.root_edit = getattr(dock, f"input_{p}_root")
        self.root_browse = getattr(dock, f"btn_{p}_root_browse")
        self.download_button = getattr(dock, f"btn_{p}_download")
        self.load_button = getattr(dock, f"btn_{p}_load")
        self.progress = getattr(dock, f"progress_{p}")
        self.status = getattr(dock, f"label_{p}_status")
        self.checkboxes = {name: getattr(dock, name) for name in self.checkbox_names()}
        getattr(dock, f"label_{p}_legend").setText(self.legend_text())

        self.province_combo.clear()
        for province in theme.PROVINCES:
            self.province_combo.addItem(province[0], province)
        self.province_combo.setCurrentIndex(max(0, self.province_combo.findText("경기도")))
        if self.crs_combo is not None:
            self.crs_combo.clear()
            self.crs_combo.addItem("Bessel 중부원점 (EPSG:5174)", "5174")
            self.crs_combo.addItem("GRS80 중부원점 (EPSG:5186)", "5186")

        connect_home_path_placeholder(self.root_edit, project_home_or_desktop)
        self.root_browse.setIcon(QgsApplication.getThemeIcon("mActionFileOpen.svg"))

        self._populate_districts()
        self.province_combo.currentIndexChanged.connect(self._populate_districts)
        self.root_browse.clicked.connect(self._choose_root)
        self.download_button.clicked.connect(self.start_download)
        self.load_button.clicked.connect(self.load_local)
        combos = [combo for combo in (self.province_combo, self.district_combo, self.crs_combo) if combo]
        self._wheel_guard = block_wheel(self, combos)

    def checkbox_names(self):
        return [name for name, *_rest in ITEMS]

    def legend_text(self):
        return legend_html()

    def _apply_job_legend(self, layer, job):
        apply_legend(layer, job["legend"])

    def extra_jobs(self, jobs):
        return []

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
            self.dock_widget, "저장 폴더", self.root_edit.text().strip()
        )
        if path:
            self.root_edit.setText(os.path.normpath(path))

    def _effective_root(self):
        return self.root_edit.text().strip() or project_home_or_desktop()

    def _selected_city(self):
        province = self.province_combo.currentData()
        text = self.district_combo.currentText().strip()
        if not theme.province_can_split(province) or not text or text == theme.ALL_DISTRICTS:
            return None
        return text

    def build_jobs(self, create=False):
        province = self.province_combo.currentData()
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
                "legend": legend,
                "city": city,
                "city_codes": codes,
                "city_folder": theme.district_folder(folder, city) if city else None,
                "region": city or theme_tokens[0],
                "top_group": f"●{folder_label} {city} {GROUP_SUFFIX}" if city else f"●{folder_label} {GROUP_SUFFIX}",
            })
        return jobs

    def _set_busy(self, busy):
        for widget in (self.download_button, self.load_button, self.province_combo, self.crs_combo,
                       self.root_edit, self.root_browse, *self.checkboxes.values()):
            if widget is not None:
                widget.setEnabled(not busy)
        self.district_combo.setEnabled(
            not busy and theme.province_can_split(self.province_combo.currentData())
        )

    def _set_status(self, text, color=None):
        self.status.setStyleSheet(f"color: {color or self.COLOR_HINT};")
        self.status.setText(text)

    def start_download(self):
        if self._queue:
            return
        if not theme.vworld_ready(self.iface, self.dock_widget, self._effective_root()):
            return
        jobs = self.build_jobs(create=True)
        if not jobs:
            self._set_status("받을 자료를 체크해 주세요.", self.COLOR_WARN)
            return
        jobs = self.extra_jobs(jobs) + jobs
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
        self._set_status(f"{done + 1}/{self._total} · {job['label']} 받는 중...")
        vworld_download_matching_file(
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
        )

    def _on_job_result(self, result):
        if not self._queue:
            return
        job = self._queue.pop(0)
        result = dict(result, label=job["label"])
        self._results.append(result)
        if result.get("status") in ("downloaded", "skipped") and not job.get("is_boundary"):
            self._done_jobs.append(job)
        done = self._total - len(self._queue)
        self.progress.setValue(int(done * 100 / max(self._total, 1)))
        QtCore.QTimer.singleShot(0, self._next_job)

    def _finish_download(self):
        labels = {"downloaded": "받음", "skipped": "이미 최신", "not_found": "자료 없음", "failed": "실패"}
        parts = [f"{r['label']} {labels.get(r.get('status'), '?')}" for r in self._results]
        for result in self._results:
            line = f"[{labels.get(result.get('status'), '?')}] {result['label']}"
            if result.get("filename"):
                line += f" · {result['filename']} ({result.get('base_date', '')})"
            if result.get("error"):
                line += f" · {result['error']}"
            print(f"{self.LOG_TAG} " + line)
        loaded = self._load_jobs(self._done_jobs)
        self._set_busy(False)
        self.progress.setValue(100)
        failed = any(r.get("status") == "failed" for r in self._results)
        self._set_status(" · ".join(parts) + f" · 불러옴 {loaded}", self.COLOR_WARN if failed else self.COLOR_OK)
        self._total = 0

    def load_local(self):
        jobs = self.build_jobs(create=False)
        if not jobs:
            self._set_status("불러올 자료를 체크해 주세요.", self.COLOR_WARN)
            return
        loaded = self._load_jobs(jobs)
        if loaded:
            self._set_status(f"불러오기 완료: {loaded}개 레이어 · 다운로드 없이 폴더 자료 사용", self.COLOR_OK)

    def _load_jobs(self, jobs):
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        loaded = 0
        missing = []
        for order, job in enumerate(jobs):
            version = theme.choose_version(theme.local_versions(job["folder"], job["version_regex"]))
            if version is None:
                missing.append(job["label"])
                continue
            try:
                shp_paths = theme.run_without_freezing(theme.prepare_shapefiles, version[2])
                if job["city"]:
                    self._set_status(f"{job['label']} · {job['city']} 자르는 중...")
                    shp_paths = self._cut_city(job, shp_paths)
            except Exception as error:
                print(f"{self.LOG_TAG} 준비 실패: {job['label']} · {error}")
                continue
            if not shp_paths:
                missing.append(f"{job['label']}(시군 자료 없음)")
                continue
            group = root.findGroup(job["top_group"]) or root.insertGroup(0, job["top_group"])
            for shp_path in shp_paths:
                existing = self._layer_in_group(group, shp_path)
                if existing is not None:
                    self._apply_job_legend(existing, job)
                    continue
                layer = QgsVectorLayer(shp_path, layer_title(job["name"], job["region"], version[1]), "ogr")
                if not layer.isValid():
                    print(f"{self.LOG_TAG} 불러오기 실패: {shp_path}")
                    continue
                self._apply_job_legend(layer, job)
                project.addMapLayer(layer, False)
                group.insertLayer(min(order, len(group.children())), layer)
                loaded += 1
        if missing:
            self._set_status(
                "폴더에 자료 없음: " + ", ".join(missing) + " · [다운로드·불러오기]로 받으세요.", self.COLOR_WARN
            )
            print(f"{self.LOG_TAG} 폴더에 자료 없음: " + ", ".join(missing))
        return loaded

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
