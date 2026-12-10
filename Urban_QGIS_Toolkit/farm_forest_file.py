
import os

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
from .elevation_analysis_file import connect_home_path_placeholder, default_data_root
from .download_toggle import DownloadToggle, lock_widgets
from .vworld_login import cancel_download_task, vworld_download_matching_file
from .wheel_guard import block_wheel
CADASTRAL_REGISTRY_KIND = "연속지적도"

ZONE_CODE_EXPRESSION = 'substr("MNUM", 21, 6)'

FARMLAND_LEGEND = (
    ("UEA110", "농업진흥구역", (230, 85, 13)),
    ("UEA120", "농업보호구역", (255, 220, 0)),
    ("UEA100", "농업진흥지역", (240, 150, 190)),
)
FOREST_LEGEND = (
    ("UFM110", "임업용산지", (35, 139, 69)),
    ("UFM120", "공익용산지", (101, 255, 162)),
    ("UFM200", "준보전산지", (190, 170, 90)),
)
LEGEND_HINT_HIDDEN = {"UEA100"}
OFFICIAL_NAMES = {"UE101": "농업진흥지역", "UF801": "보전산지"}
FILL_ALPHA = 200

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
            for code, label, color in legend if code not in LEGEND_HINT_HIDDEN
        ))
    return "<br/>".join(rows)


def legend_line_html(legend):
    swatches = " ".join(
        f'<span style="color:rgb{color};">■</span> {label}'
        for code, label, color in legend if code not in LEGEND_HINT_HIDDEN
    )
    return f'<span style="color:rgb(120, 128, 142); font-size:8pt;">범례</span><br/>{swatches}'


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
        categories.append(QgsRendererCategory(code, symbol, f"{code} {label}"))
    return QgsCategorizedSymbolRenderer(ZONE_CODE_EXPRESSION, categories)


def apply_legend(layer, legend):
    layer.setRenderer(build_renderer(legend))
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
        self.check_button = getattr(dock, f"btn_{p}_check_update")
        self.load_checkbox = getattr(dock, f"cb_{p}_load_qgis")
        self.progress = getattr(dock, f"progress_{p}")
        self.status = getattr(dock, f"label_{p}_status")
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
        self.download_toggle = DownloadToggle(self.download_button, self.start_download, self.cancel)
        self.check_toggle = DownloadToggle(self.check_button, self.check_updates, self.cancel, "확인")
        self.load_button.clicked.connect(self.load_local)
        combos = [combo for combo in (self.province_combo, self.district_combo, self.crs_combo) if combo]
        self._wheel_guard = block_wheel(self, combos)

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
            self.dock_widget, "저장 폴더", self.root_edit.text().strip()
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

    def _set_status(self, text, color=None):
        notes, self._notes = getattr(self, "_notes", []), []
        notes = list(dict.fromkeys(notes))
        for note, warn in notes:
            text = f"{text} · {note}"
            if warn and color == self.COLOR_OK:
                color = self.COLOR_WARN
        self.status.setStyleSheet(f"color: {color or self.COLOR_HINT};")
        self.status.setText(text)

    def start_download(self):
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
        self._start_queue("download")

    def check_updates(self):
        if self._queue:
            return
        self._root_override = None
        self._start_queue("check")

    def _start_queue(self, mode):
        if not theme.vworld_ready(self.iface, self.dock_widget, self._effective_root()):
            self._root_override = None
            return
        jobs = self.build_jobs(create=(mode == "download"))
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
        parts = [f"{r['label']} {labels.get(r.get('status'), '?')}" for r in self._results
                 if not self._quiet_missing(r)]
        for result in self._results:
            line = f"[{labels.get(result.get('status'), '?')}] {result['label']}"
            if result.get("filename"):
                line += f" · {result['filename']} ({result.get('base_date', '')})"
            if result.get("error"):
                line += f" · {result['error']}"
            print(f"{self.LOG_TAG} " + line)
        loaded = self._load_jobs(self._done_jobs) if self.load_checkbox.isChecked() else 0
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
        for result in self._results:
            job = result["job"]
            local = theme.newest_local_date(job)
            status = result.get("status")
            if status == "available":
                remote = theme.short_date(result.get("base_date"))
                if theme.is_newer(remote, local):
                    update_count += 1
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
        if update_count:
            summary += " · [신규 다운로드]를 누르면 새 기준일만 받습니다"
        self._set_status(summary, self.COLOR_WARN if update_count else self.COLOR_OK)
        self._total = 0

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
        if loaded:
            registry.remember(self.REGISTRY_KIND, self.province_combo.currentData()[0], self._effective_root())
        if loaded:
            self._set_status(f"불러오기 완료: {loaded}개 레이어 · 다운로드 없이 폴더 자료 사용", self.COLOR_OK)
        elif self._notes:
            self._set_status("새로 불러온 레이어 없음", self.COLOR_OK)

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
                if job["city"] and version[0] == "zip":
                    self._set_status(f"{job['label']} · {job['city']} 자르는 중...")
                    shp_paths = self._cut_city(job, shp_paths)
            except Exception as error:
                print(f"{self.LOG_TAG} 준비 실패: {job['label']} · {error}")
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
        self._flush_jimok_counts()
        if missing:
            self._notes.append(("폴더에 자료 없음: " + ", ".join(missing) + " · [신규 다운로드]로 받으세요.", True))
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
        return f"{job['city']}에는 {name}{particle} 없습니다(VWorld {where} 자료에 0건, 지정된 구역 없음)"

    def _jimok_wanted(self):
        return any(box.isChecked() for box in getattr(self, "jimok_checkboxes", {}).values())

    def cadastral_jobs(self, province, crs, city, create=False):
        if not self._jimok_wanted():
            return []
        _display, folder_names, _theme_tokens, cadastral_tokens, district_key = province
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

    def _add_jimok_layers(self, group, job, shp_paths):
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
                if box is None or not box.isChecked():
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
