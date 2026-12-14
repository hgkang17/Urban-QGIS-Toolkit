
import json
import os
import threading

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsFeatureRequest,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsSettings,
    QgsSingleSymbolRenderer,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt import QtCore, QtGui, QtWidgets

from . import ngii_api
from .download_toggle import DownloadToggle, lock_widgets
from .elevation_analysis_file import browse_start_folder, connect_home_path_placeholder, default_data_root
from .ngii_login import ngii_login, set_ngii_status
from .wheel_guard import block_wheel

TOP_FOLDER = "●수치지형도"
INDEX_NAME = "도엽목록.json"
CONFIRM_SHEETS = 100
ZONE_CRS = (("EPSG:5185", 125.0), ("EPSG:5186", 127.0), ("EPSG:5187", 129.0), ("EPSG:5188", 131.0))
CRS_5179 = "EPSG:5179"
SETTINGS = "khg_plugin/"

COLOR_HINT = "rgb(85, 93, 109)"
COLOR_OK = "rgb(30, 120, 60)"
COLOR_WARN = "rgb(200, 90, 20)"


def scale_folder_name(scale):
    return f"1-{int(scale)}"


def scale_label(scale):
    return f"1:{int(scale):,}"


def read_index(folder):
    path = os.path.join(folder, INDEX_NAME)
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_index(folder, index):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, INDEX_NAME)
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(index, handle, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def have_sheet(folder, index, item):
    entry = index.get(str(item["num"]))
    if not entry or entry.get("gosi") != item.get("gosiYer"):
        return False
    return os.path.isfile(os.path.join(folder, entry.get("file", "")))


def sheet_bbox(item):
    return [float(item["minx"]), float(item["miny"]), float(item["maxx"]), float(item["maxy"])]


def find_sheets(geometries, scale, cancel_event=None, depth_limit=5):
    found = {}

    def search(geometry, depth):
        if cancel_event is not None and cancel_event.is_set():
            raise ngii_api.DownloadCancelled()
        items = ngii_api.query_sheets(scale, wkt=geometry.asWkt(1))
        if len(items) >= ngii_api.SEARCH_LIMIT and depth < depth_limit:
            box = geometry.boundingBox()
            mid_x = (box.xMinimum() + box.xMaximum()) / 2
            mid_y = (box.yMinimum() + box.yMaximum()) / 2
            for rect in (
                QgsRectangle(box.xMinimum(), box.yMinimum(), mid_x, mid_y),
                QgsRectangle(mid_x, box.yMinimum(), box.xMaximum(), mid_y),
                QgsRectangle(box.xMinimum(), mid_y, mid_x, box.yMaximum()),
                QgsRectangle(mid_x, mid_y, box.xMaximum(), box.yMaximum()),
            ):
                part = geometry.intersection(QgsGeometry.fromRect(rect))
                if part is not None and not part.isEmpty():
                    search(part, depth + 1)
            return
        for item in items:
            found.setdefault(ngii_api.sheet_key(item), item)

    for geometry in geometries:
        search(geometry, 0)
    return sorted(found.values(), key=lambda item: str(item["num"]))


def fetch_sheets(cancel_event, todo, folder, purpose, cookie, progress=None):
    progress = progress or (lambda _percent, _text: None)
    birthday = ngii_api.request_birthday(cookie)
    index = read_index(folder)
    os.makedirs(folder, exist_ok=True)
    done = []
    total = len(todo)
    for start in range(0, total, ngii_api.ORDER_BATCH):
        batch = todo[start:start + ngii_api.ORDER_BATCH]
        if cancel_event.is_set():
            raise ngii_api.DownloadCancelled()
        progress(int(start * 100 / total), f"신청 중... ({start + 1}~{start + len(batch)} / {total}장)")
        unity_no, order_list = ngii_api.place_order(cookie, batch, purpose, birthday)
        if order_list:
            listed = ngii_api.order_files(unity_no, order_list)
        else:
            def waiting(ready, count, seconds, start=start):
                progress(int(start * 100 / total),
                         f"국토지리정보원이 자료를 준비하는 중... ({ready}/{count}장 준비됨 · {seconds}초)")

            listed = ngii_api.wait_history_files(cookie, batch, cancel_event, waiting)
        files = [f for f in listed if f["name"].lower().endswith(".dxf")]
        by_num = {str(item["num"]): item for item in batch}
        for file_info in files:
            if cancel_event.is_set():
                raise ngii_api.DownloadCancelled()
            item = next((by_num[num] for num in by_num if f"_{num}_" in file_info["name"]), None)
            progress(int(len(done) * 100 / total), f"받는 중... {len(done) + 1}/{total}장 · {file_info['name']}")
            path = ngii_api.download_file(file_info, os.path.join(folder, file_info["name"]), cancel_event)
            if item is None:
                print(f"{TopoMapController.LOG_TAG} 신청 목록에 없는 파일: {file_info['name']}")
                continue
            entry = {
                "name": item["name"], "gosi": item.get("gosiYer"), "make": item.get("makeYer"),
                "file": file_info["name"], "bbox": sheet_bbox(item), "crs": detect_crs(path, item),
            }
            index[str(item["num"])] = entry
            write_index(folder, index)
            done.append(str(item["num"]))
    return {"done": done}


def simplified_wkt_geometry(geometry, max_chars=150000):
    tolerance = 2.0
    result = geometry
    while len(result.asWkt(1)) > max_chars and tolerance < 200:
        result = geometry.simplify(tolerance)
        tolerance *= 2
    return result


def dxf_extent(path):
    try:
        from osgeo import ogr
        source = ogr.Open(path)
        if source is None or source.GetLayerCount() == 0:
            return None
        return source.GetLayer(0).GetExtent()
    except Exception:
        return None


def detect_crs(path, item):
    project = QgsCoordinateTransformContext()
    source = QgsCoordinateReferenceSystem(CRS_5179)
    center = QgsPointXY((float(item["minx"]) + float(item["maxx"])) / 2, (float(item["miny"]) + float(item["maxy"])) / 2)
    lon = QgsCoordinateTransform(source, QgsCoordinateReferenceSystem("EPSG:4326"), project).transform(center).x()
    zones = sorted(ZONE_CRS, key=lambda zone: abs(lon - zone[1]))
    extent = dxf_extent(path)
    if extent:
        margin = 2000.0
        for authid, _origin in zones:
            point = QgsCoordinateTransform(source, QgsCoordinateReferenceSystem(authid), project).transform(center)
            if extent[0] - margin <= point.x() <= extent[1] + margin and extent[2] - margin <= point.y() <= extent[3] + margin:
                return authid
    return zones[0][0]


class _Bridge(QtCore.QObject):
    progress = QtCore.pyqtSignal(int, str)
    finished = QtCore.pyqtSignal(object)


class TopoMapController(QtCore.QObject):
    LOG_TAG = "[수치지형도]"

    def __init__(self, iface, dock_widget):
        super().__init__(dock_widget)
        self.iface = iface
        self.dock_widget = dock_widget
        self._bridge = _Bridge(self)
        self._bridge.progress.connect(self._on_progress)
        self._bridge.finished.connect(self._on_worker_finished)
        self._cancel_event = threading.Event()
        self._mode = None
        self._stage = None
        self._plan = None
        self._relogged = False
        self._bind_ui()

    def _bind_ui(self):
        dock = self.dock_widget
        self.rb_canvas = dock.rb_topo_canvas
        self.rb_district = dock.rb_topo_district
        self.rb_layer = dock.rb_topo_layer
        self.province_combo = dock.combo_topo_province
        self.district_combo = dock.combo_topo_district
        self.layer_combo = dock.combo_topo_layer
        self.scale_combo = dock.combo_topo_scale
        self.purpose_group_combo = dock.combo_topo_purpose_group
        self.purpose_combo = dock.combo_topo_purpose
        self.root_edit = dock.input_topo_root
        self.root_browse = dock.btn_topo_root_browse
        self.agree_checkbox = dock.cb_topo_agree
        self.load_checkbox = dock.cb_topo_load_qgis
        self.check_button = dock.btn_topo_check
        self.download_button = dock.btn_topo_download
        self.load_button = getattr(dock, "btn_topo_load", None)
        self.progress = dock.progress_topo
        self.status = dock.label_topo_status

        settings = QgsSettings()
        for text, value in ngii_api.SCALES:
            self.scale_combo.addItem(text, value)
        index = self.scale_combo.findData(settings.value(SETTINGS + "ngii_scale", "5000"))
        self.scale_combo.setCurrentIndex(max(0, index))
        for code, name, _details in ngii_api.PURPOSES:
            self.purpose_group_combo.addItem(name, code)
        saved_purpose = settings.value(SETTINGS + "ngii_purpose", "CAAAB00002")
        self.purpose_group_combo.setCurrentIndex(max(0, self.purpose_group_combo.findData(saved_purpose[:5])))
        self._fill_purposes(saved_purpose)
        self.purpose_group_combo.currentIndexChanged.connect(lambda _i: self._fill_purposes())
        self.purpose_combo.currentIndexChanged.connect(self._save_choices)
        self.scale_combo.currentIndexChanged.connect(self._save_choices)

        try:
            from qgis.core import QgsMapLayerProxyModel
            self.layer_combo.setFilters(QgsMapLayerProxyModel.PolygonLayer)
        except Exception:
            from qgis.core import Qgis
            self.layer_combo.setFilters(Qgis.LayerFilter.PolygonLayer)

        connect_home_path_placeholder(self.root_edit, default_data_root)
        self.root_browse.setIcon(QgsApplication.getThemeIcon("mActionFileOpen.svg"))
        self.root_browse.clicked.connect(self._choose_root)

        for radio in (self.rb_canvas, self.rb_district, self.rb_layer):
            radio.toggled.connect(self._update_range_widgets)
        self.province_combo.currentIndexChanged.connect(self._populate_districts)
        self._regions_loaded = False
        self._update_range_widgets()

        self.download_toggle = DownloadToggle(self.download_button, self.start_download, self.cancel)
        self.check_toggle = DownloadToggle(self.check_button, self.check_sheets, self.cancel, "확인")
        if self.load_button is not None:
            self.load_button.clicked.connect(self.load_local)
        self._wheel_guard = block_wheel(
            self, (self.province_combo, self.district_combo, self.scale_combo,
                   self.purpose_group_combo, self.purpose_combo, self.layer_combo),
        )
        self._bind_settings_tab()

    def _bind_settings_tab(self):
        dock = self.dock_widget
        settings = QgsSettings()
        save_id = settings.value(SETTINGS + "save_ngii_id_checked", False, type=bool)
        save_pw = settings.value(SETTINGS + "save_ngii_pw_checked", False, type=bool)
        dock.cb_save_ngii_id.setChecked(save_id)
        dock.cb_save_ngii_pw.setChecked(save_pw)
        if save_id:
            dock.input_ngii_id.setText(settings.value(SETTINGS + "ngii_id", ""))
        if save_pw:
            dock.input_ngii_pw.setText(settings.value(SETTINGS + "ngii_password", ""))
        icon = os.path.join(os.path.dirname(__file__), "icons", "check_white.svg").replace("\\", "/")
        for checkbox in (dock.cb_save_ngii_id, dock.cb_save_ngii_pw):
            checkbox.setStyleSheet(checkbox.styleSheet() + f"QCheckBox::indicator:checked {{ image: url({icon}); }}")
            checkbox.toggled.connect(self._save_login_fields)
        dock.input_ngii_id.editingFinished.connect(self._save_login_fields)
        dock.input_ngii_pw.editingFinished.connect(self._save_login_fields)
        dock.btn_ngii_login.clicked.connect(lambda: ngii_login(dock, self._on_manual_login))
        dock.input_ngii_pw.returnPressed.connect(dock.btn_ngii_login.click)
        dock.setTabOrder(dock.input_ngii_id, dock.input_ngii_pw)
        dock.setTabOrder(dock.input_ngii_pw, dock.btn_ngii_login)
        dock.ngii_cookie = getattr(dock, "ngii_cookie", "")

    def _save_login_fields(self, *_args):
        dock = self.dock_widget
        settings = QgsSettings()
        for checkbox, key, edit in (
            (dock.cb_save_ngii_id, "ngii_id", dock.input_ngii_id),
            (dock.cb_save_ngii_pw, "ngii_password", dock.input_ngii_pw),
        ):
            checked = checkbox.isChecked()
            settings.setValue(SETTINGS + f"save_{key.replace('password', 'pw')}_checked", checked)
            if checked:
                settings.setValue(SETTINGS + key, edit.text())
            else:
                settings.remove(SETTINGS + key)

    def _on_manual_login(self, ok, reason):
        if not ok and reason:
            self._set_status(reason, COLOR_WARN)

    def _fill_purposes(self, selected=None):
        selected = selected or self.purpose_combo.currentData()
        group = self.purpose_group_combo.currentData()
        self.purpose_combo.blockSignals(True)
        self.purpose_combo.clear()
        for code, name, details in ngii_api.PURPOSES:
            if code == group:
                for detail_code, detail_name in details:
                    self.purpose_combo.addItem(detail_name, detail_code)
        self.purpose_combo.setCurrentIndex(max(0, self.purpose_combo.findData(selected)))
        self.purpose_combo.blockSignals(False)
        self._save_choices()

    def _save_choices(self, *_args):
        settings = QgsSettings()
        if self.purpose_combo.currentData():
            settings.setValue(SETTINGS + "ngii_purpose", self.purpose_combo.currentData())
        if self.scale_combo.currentData():
            settings.setValue(SETTINGS + "ngii_scale", self.scale_combo.currentData())

    def _update_range_widgets(self, *_args):
        busy = self._mode is not None
        district = self.rb_district.isChecked()
        self.province_combo.setEnabled(district and not busy)
        self.district_combo.setEnabled(district and not busy)
        self.layer_combo.setEnabled(self.rb_layer.isChecked() and not busy)
        if district and not self._regions_loaded:
            self._load_regions()

    def _load_regions(self):
        try:
            sidos = ngii_api.sido_list()
        except ngii_api.NgiiError as error:
            self._set_status(f"시도 목록을 읽지 못했습니다: {error}", COLOR_WARN)
            return
        self._regions_loaded = True
        self.province_combo.blockSignals(True)
        self.province_combo.clear()
        for code, name in sidos:
            self.province_combo.addItem(name, code)
        self.province_combo.setCurrentIndex(max(0, self.province_combo.findText("경기도")))
        self.province_combo.blockSignals(False)
        self._populate_districts()

    def _populate_districts(self, *_args):
        code = self.province_combo.currentData()
        if not code:
            return
        try:
            choices = ngii_api.district_choices(code)
        except ngii_api.NgiiError as error:
            self._set_status(f"시군구 목록을 읽지 못했습니다: {error}", COLOR_WARN)
            return
        current = self.district_combo.currentText()
        self.district_combo.blockSignals(True)
        self.district_combo.clear()
        for name, codes in choices:
            self.district_combo.addItem(name, codes)
        index = self.district_combo.findText(current)
        self.district_combo.setCurrentIndex(index if index >= 0 else 0)
        self.district_combo.blockSignals(False)

    def _choose_root(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self.dock_widget, "저장 폴더", browse_start_folder(self.root_edit.text()))
        if path:
            self.root_edit.setText(os.path.normpath(path))

    def _effective_root(self):
        return self.root_edit.text().strip() or default_data_root()

    def _scale(self):
        return int(self.scale_combo.currentData() or 5000)

    def _scale_folder(self, scale=None):
        return os.path.join(self._effective_root(), TOP_FOLDER, scale_folder_name(scale or self._scale()))

    def _set_status(self, text, color=None):
        from .error_text import humanize_status

        self.status.setStyleSheet(f"color: {color or COLOR_HINT};")
        self.status.setText(humanize_status(text))

    def _range_request(self):
        target = QgsCoordinateReferenceSystem(CRS_5179)
        project = QgsProject.instance()
        if self.rb_canvas.isChecked():
            settings = self.iface.mapCanvas().mapSettings()
            geometry = QgsGeometry.fromQPolygonF(settings.visiblePolygon())
            if geometry.isEmpty():
                raise ngii_api.NgiiError("지도 화면 범위를 읽지 못했습니다.")
            geometry.transform(QgsCoordinateTransform(settings.destinationCrs(), target, project))
            return "geometry", [geometry], "현재 화면"
        if self.rb_district.isChecked():
            codes = self.district_combo.currentData()
            if not codes:
                raise ngii_api.NgiiError("시군구를 골라 주세요.")
            return "codes", list(codes), self.district_combo.currentText()
        layer = self.layer_combo.currentLayer()
        if layer is None:
            raise ngii_api.NgiiError("구역계 레이어를 골라 주세요.")
        selected = layer.selectedFeatureIds()
        request = QgsFeatureRequest().setFilterFids(selected) if selected else QgsFeatureRequest()
        parts = [feature.geometry() for feature in layer.getFeatures(request) if feature.hasGeometry()]
        if not parts:
            raise ngii_api.NgiiError(f"'{layer.name()}' 레이어에 도형이 없습니다.")
        geometry = QgsGeometry.unaryUnion(parts)
        if not layer.crs().isValid():
            raise ngii_api.NgiiError(f"'{layer.name()}' 레이어의 좌표계가 정해져 있지 않습니다.")
        geometry.transform(QgsCoordinateTransform(layer.crs(), target, project))
        label = f"{layer.name()} " + (f"선택 {len(selected)}개" if selected else "전체")
        return "geometry", [simplified_wkt_geometry(geometry)], label

    def check_sheets(self):
        self._start("check")

    def start_download(self):
        if not self.purpose_combo.currentData():
            self._set_status("사용목적을 골라 주세요.", COLOR_WARN)
            return
        self._start("download")

    def _start(self, mode):
        if self._mode is not None:
            return
        try:
            kind, value, label = self._range_request()
        except ngii_api.NgiiError as error:
            self._set_status(str(error), COLOR_WARN)
            return
        self._mode = mode
        self._relogged = False
        self._cancel_event = threading.Event()
        self._set_busy(True)
        self.progress.setValue(0)
        scale = self._scale()
        folder = self._scale_folder(scale)
        self._plan = {"range_label": label, "scale": scale, "folder": folder}
        self._set_status(f"{label} · {scale_label(scale)} 도엽 찾는 중...")
        self._run_worker("search", self._search_worker, kind, value, scale, folder)

    def _run_worker(self, stage, function, *args):
        self._stage = stage
        cancel_event = self._cancel_event
        bridge = self._bridge

        def target():
            try:
                result = function(cancel_event, *args)
            except ngii_api.DownloadCancelled:
                result = {"cancelled": True}
            except ngii_api.NgiiLoginRequired as error:
                result = {"login_required": True, "error": str(error)}
            except ngii_api.NgiiError as error:
                result = {"error": str(error)}
            except Exception as error:
                result = {"error": f"오류: {error}"}
            bridge.finished.emit(result)

        threading.Thread(target=target, name=f"K_Auto-topo-{stage}", daemon=True).start()

    def _search_worker(self, cancel_event, kind, value, scale, folder):
        if kind == "codes":
            geometries = []
            for code in value:
                self._bridge.progress.emit(5, f"시군구 경계 받는 중... ({code})")
                wkt = ngii_api.sigu_wkt(code)
                if wkt:
                    geometries.append(QgsGeometry.fromWkt(wkt))
            if not geometries:
                raise ngii_api.NgiiError("국토지리정보원에서 시군구 경계를 찾지 못했습니다.")
        else:
            geometries = value
        self._bridge.progress.emit(10, "도엽 목록 검색 중...")
        items = find_sheets(geometries, scale, cancel_event)
        index = read_index(folder)
        usable = [item for item in items if ngii_api.downloadable(item)]
        todo = [item for item in usable if not have_sheet(folder, index, item)]
        return {"items": items, "usable": usable, "todo": todo, "geometries": geometries}

    def _fetch_worker(self, cancel_event, todo, folder, purpose, cookie):
        return fetch_sheets(cancel_event, todo, folder, purpose, cookie, self._bridge.progress.emit)

    def _on_progress(self, percent, text):
        if self._mode is None:
            return
        self.progress.setValue(max(0, min(100, percent)))
        self._set_status(text)

    def _on_worker_finished(self, result):
        stage, self._stage = self._stage, None
        if self._mode is None:
            return
        if result.get("cancelled"):
            self._finish("취소했습니다." + self._done_note(stage), COLOR_WARN)
            return
        if result.get("login_required") and stage == "fetch" and not self._relogged:
            self._relogged = True
            self._set_status("로그인이 풀려 다시 로그인하는 중...")
            self._plan["todo"] = self._remaining_todo()
            ngii_login(self.dock_widget, self._after_login, quiet=True)
            return
        if result.get("error"):
            self._finish(result["error"] + self._done_note(stage), COLOR_WARN)
            return
        try:
            if stage == "search":
                self._after_search(result)
            else:
                self._after_fetch(result)
        except Exception as error:
            print(f"{self.LOG_TAG} 결과 처리 오류: {error!r}")
            self._finish(f"결과 처리 중 오류: {error}", COLOR_WARN)

    @staticmethod
    def _done_note(stage):
        return " 이미 받은 도엽은 폴더에 남아 있어 다음에는 건너뜁니다." if stage == "fetch" else ""

    def _remaining_todo(self):
        folder = self._plan["folder"]
        index = read_index(folder)
        return [item for item in self._plan["todo"] if not have_sheet(folder, index, item)]

    def _after_search(self, result):
        plan = self._plan
        plan.update(result)
        items, usable, todo = result["items"], result["usable"], result["todo"]
        have = len(usable) - len(todo)
        unusable = len(items) - len(usable)
        head = f"{plan['range_label']} · {scale_label(plan['scale'])} 도엽 {len(usable)}장"
        detail = f"이미 받음 {have} · 새로 받을 것 {len(todo)}"
        if unusable:
            detail += f" · DXF 없음 {unusable}"
        if self._mode == "check":
            self._finish(f"{head} ({detail})", COLOR_WARN if todo else COLOR_OK)
            return
        if not usable:
            self._finish(f"{head} · 받을 도엽이 없습니다.", COLOR_WARN)
            return
        if not todo:
            self._finish(f"{head} · 모두 받아 둔 도엽입니다." + self._load_after(), COLOR_OK)
            return
        if len(todo) > CONFIRM_SHEETS:
            size_mb = len(todo) * 10
            answer = QtWidgets.QMessageBox.question(
                self.dock_widget, "수치지형도 받기",
                f"{head} 중 {len(todo)}장을 새로 받습니다(약 {size_mb:,}MB, 신청 "
                f"{(len(todo) + ngii_api.ORDER_BATCH - 1) // ngii_api.ORDER_BATCH}번).\n계속할까요?",
            )
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                self._finish("받기를 그만두었습니다. " + detail, COLOR_HINT)
                return
        if not self.agree_checkbox.isChecked():
            self._finish(f"{head} ({detail}) · 새로 받으려면 사용자 준수사항에 동의(체크)해 주세요.", COLOR_WARN)
            return
        self._set_status(f"{head} ({detail}) · 로그인 확인 중...")
        self._ensure_login()

    def _ensure_login(self):
        cookie = getattr(self.dock_widget, "ngii_cookie", "")
        if cookie and ngii_api.is_logged_in(cookie):
            self._after_login(True, "")
            return
        ngii_login(self.dock_widget, self._after_login, quiet=True)

    def _after_login(self, ok, reason):
        if self._mode != "download":
            return
        if self._cancel_event.is_set():
            self._finish("취소했습니다.", COLOR_WARN)
            return
        if not ok:
            self._finish(reason or "국토지리정보원 로그인에 실패했습니다.", COLOR_WARN)
            return
        todo = self._plan["todo"]
        if not todo:
            self._after_fetch({"done": []})
            return
        self._run_worker(
            "fetch", self._fetch_worker, todo, self._plan["folder"],
            self.purpose_combo.currentData(), self.dock_widget.ngii_cookie,
        )

    def _after_fetch(self, result):
        count = len(result.get("done", []))
        plan = self._plan
        message = f"{plan['range_label']} · {scale_label(plan['scale'])} {count}장 받음"
        print(f"{self.LOG_TAG} {message} · {plan['folder']}")
        self._finish(message + self._load_after(), COLOR_OK)

    def _load_after(self):
        if not self.load_checkbox.isChecked():
            return " · 불러오기 안 함"
        loaded = self._load_sheets(self._plan["folder"], self._plan["scale"], self._plan.get("usable", []))
        return f" · 불러옴 {loaded}장"

    def _finish(self, text, color):
        self._mode = None
        self._set_busy(False)
        self.progress.setValue(100)
        self._set_status(text, color)

    def cancel(self):
        if self._mode is None:
            return
        self._cancel_event.set()
        self._set_status("취소 중... 받던 파일을 멈추고 있습니다.", COLOR_WARN)
        if self._stage is None:
            self._finish("취소했습니다.", COLOR_WARN)

    def _set_busy(self, busy):
        started = None
        if busy:
            started = self.check_button if self._mode == "check" else self.download_button
        lock_widgets(
            [widget for widget in (
                self.check_button, self.download_button, self.load_button, self.load_checkbox, self.agree_checkbox,
                self.rb_canvas, self.rb_district, self.rb_layer, self.province_combo, self.district_combo,
                self.layer_combo, self.scale_combo, self.purpose_group_combo, self.purpose_combo,
                self.root_edit, self.root_browse) if widget is not None],
            busy, keep=started,
        )
        self.download_toggle.set_running(busy and self._mode == "download")
        self.check_toggle.set_running(busy and self._mode == "check")
        if busy:
            (self.download_button if self._mode == "check" else self.check_button).setEnabled(False)
        else:
            self._update_range_widgets()

    def load_local(self):
        if self._mode is not None:
            return
        scale = self._scale()
        folder = self._scale_folder(scale)
        index = read_index(folder)
        if not index:
            self._set_status(f"폴더에 받아 둔 {scale_label(scale)} 도엽이 없습니다 · {folder}", COLOR_WARN)
            return
        try:
            kind, value, label = self._range_request()
        except ngii_api.NgiiError as error:
            self._set_status(str(error), COLOR_WARN)
            return
        if kind == "codes":
            try:
                value = [QgsGeometry.fromWkt(w) for w in (ngii_api.sigu_wkt(code) for code in value) if w]
            except ngii_api.NgiiError as error:
                self._set_status(str(error), COLOR_WARN)
                return
        area = QgsGeometry.unaryUnion(value) if len(value) > 1 else value[0]
        items = []
        for num, entry in index.items():
            bbox = entry.get("bbox")
            if bbox and area.intersects(QgsGeometry.fromRect(QgsRectangle(*bbox))):
                items.append({"num": num, "name": entry.get("name", num), "gosiYer": entry.get("gosi")})
        if not items:
            self._set_status(f"{label} 범위에 받아 둔 {scale_label(scale)} 도엽이 없습니다. [다운로드·불러오기]로 받으세요.",
                             COLOR_WARN)
            return
        loaded = self._load_sheets(folder, scale, items)
        self._set_status(f"{label} · {scale_label(scale)} 받아 둔 도엽 {len(items)}장 중 {loaded}장 불러옴(다운로드 없음)",
                         COLOR_OK)

    def _load_sheets(self, folder, scale, items):
        index = read_index(folder)
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        group_name = f"●수치지형도 {scale_label(scale)}"
        group = root.findGroup(group_name) or root.insertGroup(0, group_name)
        loaded = 0
        for item in items:
            entry = index.get(str(item["num"]))
            if not entry:
                continue
            path = os.path.join(folder, entry["file"])
            if not os.path.isfile(path):
                continue
            sheet_name = f"{entry.get('name', item['num'])} ({item['num']})"
            if group.findGroup(sheet_name) is not None:
                continue
            crs = QgsCoordinateReferenceSystem(entry.get("crs") or "EPSG:5186")
            layers = []
            for geometry_type, suffix in (("LineString", "선"), ("Point", "글자")):
                options = QgsVectorLayer.LayerOptions()
                options.skipCrsValidation = True
                layer = QgsVectorLayer(f"{path}|layername=entities|geometrytype={geometry_type}",
                                       f"{entry.get('name', item['num'])} {suffix}", "ogr", options)
                if not layer.isValid():
                    continue
                layer.setCrs(crs)
                self._style(layer, geometry_type)
                layers.append(layer)
            if not layers:
                print(f"{self.LOG_TAG} 불러오기 실패: {path}")
                continue
            sheet_group = group.addGroup(sheet_name)
            for layer in reversed(layers):
                project.addMapLayer(layer, False)
                sheet_group.insertLayer(0, layer)
            sheet_group.setExpanded(False)
            loaded += 1
        return loaded

    @staticmethod
    def _style(layer, geometry_type):
        if geometry_type == "LineString":
            return
        symbol = QgsMarkerSymbol.createSimple(
            {"name": "circle", "size": "0.6", "color": "110,110,110", "outline_style": "no"}
        )
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
        if layer.fields().indexOf("Text") < 0:
            return
        settings = QgsPalLayerSettings()
        settings.fieldName = "Text"
        text_format = QgsTextFormat()
        text_format.setSize(7)
        text_format.setColor(QtGui.QColor(40, 40, 40))
        settings.setFormat(text_format)
        settings.scaleVisibility = True
        settings.maximumScale = 0
        settings.minimumScale = 10000
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(True)


def setup_topo_map_tab(iface, dock_widget):
    return TopoMapController(iface, dock_widget)
