
import json
import os

from osgeo import ogr

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt import QtCore, QtWidgets

from .city_bbox_data import CITY_BBOX
from . import continuous_theme_file as theme

WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
WORK_CRS = QgsCoordinateReferenceSystem("EPSG:5186")
CADASTRAL_CODE = "LP_PA_CBND_BUBUN"
SIGG_CODE = "LT_C_ADSIGG_INFO"
OWNER_FIELD = "소유_소유대분류"
CONTOUR_MARGIN = 200.0
POLL_MS = 400
MAX_SPLIT_DEPTH = 4


def resolve_region(sido, name):
    from .elevation_analysis_file import DISTRICTS

    candidates = [p for p in theme.PROVINCES if sido == p[0] or sido in p[1] or sido in p[2]]
    for province in candidates:
        token = province[4]
        if token == "세종" or name in DISTRICTS.get(token, []):
            return province, token
    if candidates:
        return candidates[0], candidates[0][4]
    return None, None


def regions_from_codes(codes):
    regions = []
    for code in sorted(set(codes)):
        if code not in CITY_BBOX:
            continue
        sido, name = CITY_BBOX[code][:2]
        province, token = resolve_region(sido, name)
        if province is None:
            continue
        regions.append({"code": code, "sido": sido, "name": name, "province": province, "token": token})
    return regions


def bbox_candidates(zone_4326):
    box = zone_4326.boundingBox()
    found = []
    for code, (_sido, _name, xmin, ymin, xmax, ymax) in CITY_BBOX.items():
        if QgsRectangle(xmin, ymin, xmax, ymax).intersects(box):
            found.append(code)
    return found


def geometry_from_geojson(geometry_json):
    ogr_geometry = ogr.CreateGeometryFromJson(json.dumps(geometry_json))
    if ogr_geometry is None:
        return QgsGeometry()
    return QgsGeometry.fromWkt(ogr_geometry.ExportToWkt())


def fetch_features(api_key, code, rect, fetch):
    params = {
        "service": "data",
        "request": "GetFeature",
        "format": "json",
        "data": code,
        "geomFilter": f"BOX({rect.xMinimum()},{rect.yMinimum()},{rect.xMaximum()},{rect.yMaximum()})",
        "crs": "epsg:4326",
        "key": api_key,
    }
    data = fetch(params)
    root = (data or {}).get("response", {})
    status = root.get("status")
    if status == "NOT_FOUND":
        return [], 0
    if status != "OK":
        text = (root.get("error") or {}).get("text") or f"응답 상태 {status}"
        raise RuntimeError(text.replace(api_key, "***"))
    features = root.get("result", {}).get("featureCollection", {}).get("features", []) or []
    try:
        total = int((root.get("record") or {}).get("total") or len(features))
    except (TypeError, ValueError):
        total = len(features)
    return features, total


def zone_region_codes(zone_4326, api_key, fetch):
    candidates = bbox_candidates(zone_4326)
    if api_key:
        try:
            features, _total = fetch_features(api_key, SIGG_CODE, zone_4326.boundingBox(), fetch)
            codes = []
            for feature in features:
                props = {str(k).lower(): v for k, v in (feature.get("properties") or {}).items()}
                code = str(props.get("sig_cd") or "").strip()
                if code and geometry_from_geojson(feature.get("geometry")).intersects(zone_4326):
                    codes.append(code)
            if codes:
                return codes, "VWorld 시군구 경계"
        except Exception as error:
            print(f"[종합분석] 시군구 경계 조회 실패, 경계 사각형으로 대신함: {error}")
    return candidates, "시군구 경계 사각형"


def fetch_cadastral_features(api_key, zone_4326, fetch, rect=None, depth=0, progress=None):
    rect = rect or zone_4326.boundingBox()
    features, total = fetch_features(api_key, CADASTRAL_CODE, rect, fetch)
    if progress:
        progress(len(features))
    if total <= len(features) or depth >= MAX_SPLIT_DEPTH:
        return features
    merged, seen = [], set()
    cx, cy = rect.center().x(), rect.center().y()
    quarters = (
        QgsRectangle(rect.xMinimum(), rect.yMinimum(), cx, cy),
        QgsRectangle(cx, rect.yMinimum(), rect.xMaximum(), cy),
        QgsRectangle(rect.xMinimum(), cy, cx, rect.yMaximum()),
        QgsRectangle(cx, cy, rect.xMaximum(), rect.yMaximum()),
    )
    for quarter in quarters:
        if not QgsGeometry.fromRect(quarter).intersects(zone_4326):
            continue
        for feature in fetch_cadastral_features(api_key, zone_4326, fetch, quarter, depth + 1, progress):
            key = feature_pnu(feature) or id(feature)
            if key in seen:
                continue
            seen.add(key)
            merged.append(feature)
    return merged


def feature_pnu(feature):
    props = feature.get("properties") or {}
    for key, value in props.items():
        if str(key).lower() == "pnu":
            return str(value or "").strip()
    return ""


def cadastral_layer(features, zone_4326, owner_by_pnu=None, name="연속지적도"):
    from qgis.core import QgsCoordinateTransform

    field_names = []
    for feature in features:
        for key in (feature.get("properties") or {}):
            if key not in field_names:
                field_names.append(key)
    layer = QgsVectorLayer(f"MultiPolygon?crs={WORK_CRS.authid()}", name, "memory")
    provider = layer.dataProvider()
    provider.addAttributes(
        [QgsField(key, QtCore.QMetaType.Type.QString) for key in field_names]
        + [QgsField(OWNER_FIELD, QtCore.QMetaType.Type.QString)]
    )
    layer.updateFields()
    transform = QgsCoordinateTransform(WGS84, WORK_CRS, QgsProject.instance())
    engine = QgsGeometry.createGeometryEngine(zone_4326.constGet())
    engine.prepareGeometry()
    rows = []
    for feature in features:
        geometry = geometry_from_geojson(feature.get("geometry"))
        if geometry.isEmpty() or not engine.intersects(geometry.constGet()):
            continue
        geometry.transform(transform)
        geometry.convertToMultiType()
        props = feature.get("properties") or {}
        row = QgsFeature(layer.fields())
        row.setGeometry(geometry)
        owner = (owner_by_pnu or {}).get(feature_pnu(feature), "")
        row.setAttributes([None if props.get(key) is None else str(props.get(key)) for key in field_names] + [owner])
        rows.append(row)
    provider.addFeatures(rows)
    layer.updateExtents()
    return layer


def owner_categories(api_key, pnus, progress=None):
    from .owner_classification_file import (
        aggregate_possession_records,
        fetch_possession_records,
        plan_pnu_queries,
    )

    pnus = {pnu for pnu in pnus if pnu}
    if not pnus:
        return {}
    queries = plan_pnu_queries(api_key, pnus)
    records = fetch_possession_records(api_key, queries, progress_callback=progress)
    aggregated = aggregate_possession_records(records, pnus)
    return {pnu: (aggregated.get(pnu) or {}).get("소유대분류") or "조회없음" for pnu in pnus}


def save_layer(layer, gpkg_path, layer_name, title):
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = layer_name
    options.fileEncoding = "UTF-8"
    options.actionOnExistingFile = (
        QgsVectorFileWriter.CreateOrOverwriteLayer if os.path.exists(gpkg_path)
        else QgsVectorFileWriter.CreateOrOverwriteFile
    )
    error = QgsVectorFileWriter.writeAsVectorFormatV3(layer, gpkg_path, QgsProject.instance().transformContext(), options)
    if error[0] != QgsVectorFileWriter.NoError:
        raise RuntimeError(f"저장 실패({layer_name}): {error[1]}")
    saved = QgsVectorLayer(f"{gpkg_path}|layername={layer_name}", title, "ogr")
    if not saved.isValid():
        raise RuntimeError(f"저장한 {title} 을(를) 열지 못했습니다.")
    return saved


def renderer_codes(layer):
    from qgis.core import QgsCategorizedSymbolRenderer

    renderer = layer.renderer() if hasattr(layer, "renderer") else None
    if isinstance(renderer, QgsCategorizedSymbolRenderer):
        return {str(category.value()) for category in renderer.categories()}
    return set()


def sort_theme_layers(layers):
    from .farm_forest_file import FARMLAND_LEGEND, FOREST_LEGEND
    from .ecology_file import ECOLOGY_LEGEND

    farmland = {code for code, _label, _color in FARMLAND_LEGEND}
    forest = {code for code, _label, _color in FOREST_LEGEND}
    ecology = {code for code, _label, _color in ECOLOGY_LEGEND}
    found = {}
    for layer in layers:
        if not isinstance(layer, QgsVectorLayer) or layer.geometryType() != QgsWkbTypes.PolygonGeometry:
            continue
        if layer.customProperty("k_auto/jimok_of"):
            continue
        codes = renderer_codes(layer)
        if codes and codes <= farmland:
            key = "farmland"
        elif codes and codes <= forest:
            key = "forest"
        elif layer.name().startswith("생태자연도") or (codes and codes <= ecology):
            key = "ecology"
        else:
            continue
        if layer not in found.setdefault(key, []):
            found[key].append(layer)
    return found


def group_layers(group_name):
    group = QgsProject.instance().layerTreeRoot().findGroup(group_name)
    if group is None:
        return []
    return [node.layer() for node in group.findLayers() if node.layer() is not None]


class ZoneAutoPipeline(QtCore.QObject):

    def __init__(self, dock, iface, zone, zone_crs, zone_title, folder, wanted, report, done, fetch=None):
        super().__init__(dock)
        self.dock = dock
        self.iface = iface
        self.zone_title = zone_title
        self.folder = folder
        self.wanted = set(wanted)
        self.report = report
        self.done = done
        if fetch is None:
            from .Kras_api_file import _fetch_vworld_2d_pages

            def fetch(params):
                return _fetch_vworld_2d_pages(params)
        self.fetch = fetch
        from .zone_report_file import transformed

        self.zone_4326 = transformed(zone, zone_crs, WGS84)
        self.sources = {}
        self.notes = []
        self.regions = []
        self.regions_failed = False
        self.cancelled = False
        self._steps = []
        self._waiting = None
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)
        self._busy_tab = None
        self._download_task = None

    def api_key(self):
        edit = getattr(self.dock, "input_API", None)
        return edit.text().strip() if edit is not None else ""

    def logged_in(self):
        return bool(getattr(self.dock, "vworld_context", None))

    def note(self, title, reason):
        self.notes.append((title, reason))
        print(f"[종합분석] {title} 건너뜀: {reason}")

    def start(self):
        steps = [(5, "시군구", "구역계가 걸친 시군구 찾는 중...", self.step_regions)]
        if "cadastral" in self.wanted:
            steps.append((10, "지목·소유자", "VWorld 연속지적도 받는 중...", self.step_cadastral))
        if "elevation" in self.wanted:
            steps.append((30, "표고·경사", "수치지형도 준비 중...", self.step_elevation))
        if "farm" in self.wanted:
            steps.append((55, "농지·산지", "농지·산지 준비 중...", self.step_farm))
        if "ecology" in self.wanted:
            steps.append((70, "생태자연도", "생태자연도 준비 중...", self.step_ecology))
        self._steps = steps
        self._next()

    def cancel(self):
        self.cancelled = True
        from .vworld_login import cancel_download_task

        if self._download_task is not None:
            cancel_download_task(self._download_task)
        if self._busy_tab is not None and self._busy_tab._queue:
            self._busy_tab.cancel()

    def _next(self):
        if self.cancelled or not self._steps:
            self._timer.stop()
            self.done(self.sources, self.notes, self.cancelled)
            return
        percent, title, text, step = self._steps.pop(0)
        self._step_title = title
        if title in ("시군구", "지목·소유자") or not self.regions_failed:
            self.report(percent, text)
            try:
                step()
            except Exception as error:
                if title == "시군구":
                    self.regions_failed = True
                self.note(title, str(error))
                QtCore.QTimer.singleShot(0, self._next)
        else:
            QtCore.QTimer.singleShot(0, self._next)

    def _wait(self, finished, then):
        self._waiting = (finished, then)
        self._timer.start()

    def _poll(self):
        if self._waiting is None:
            self._timer.stop()
            return
        finished, then = self._waiting
        if not finished():
            return
        self._waiting = None
        self._timer.stop()
        try:
            then()
        except Exception as error:
            self.note(getattr(self, "_step_title", "자료 준비"), str(error))
            QtCore.QTimer.singleShot(0, self._next)

    def step_regions(self):
        codes, basis = zone_region_codes(self.zone_4326, self.api_key(), self.fetch)
        self.regions = regions_from_codes(codes)
        names = ", ".join(f"{r['sido']} {r['name']}" for r in self.regions) or "없음"
        self.report(None, f"구역계가 걸친 시군구({basis}): {names}")
        print(f"[종합분석] 시군구({basis}): {names}")
        if not self.regions:
            raise RuntimeError("구역계가 걸친 시군구를 찾지 못했습니다(구역계 좌표계를 확인하세요).")
        self._next()

    def step_cadastral(self):
        key = self.api_key()
        if not key:
            self.note("지목·소유자", "VWorld API 인증키가 없습니다(설정 탭)")
            self._next()
            return
        count = [0]

        def progress(added):
            count[0] += added
            self.report(None, f"VWorld 연속지적도 받는 중... {count[0]:,}필지")
            QtWidgets.QApplication.processEvents()

        features = fetch_cadastral_features(key, self.zone_4326, self.fetch, progress=progress)
        layer = cadastral_layer(features, self.zone_4326)
        if layer.featureCount() == 0:
            self.note("지목·소유자", "구역계 안에 연속지적도 필지가 없습니다")
            self._next()
            return
        pnus = {str(f["pnu"] or "") for f in layer.getFeatures()} if layer.fields().indexOf("pnu") >= 0 else set()
        self.report(18, f"소유자 조회 중... {len(pnus):,}필지 (VWorld 토지소유정보)")

        def owner_progress(query_index, query_total, page_number, page_total, record_count):
            self.report(None, f"소유자 조회 중... {query_index}/{query_total}묶음 · 응답 {record_count:,}건")
            QtWidgets.QApplication.processEvents()

        owners = {}
        try:
            owners = owner_categories(key, pnus, progress=owner_progress)
        except Exception as error:
            self.note("소유자", f"소유정보 조회 실패: {error}")
        layer = cadastral_layer(features, self.zone_4326, owners)
        saved = save_layer(layer, os.path.join(self.folder, "연속지적도.gpkg"), "cadastral",
                           f"연속지적도 ({self.zone_title})")
        if not owners:
            saved.setCustomProperty("k_auto/zone_no_owner", True)
        self.sources["cadastral"] = [saved]
        self._next()

    def elevation_controller(self):
        tools = getattr(self.dock, "spatial_tools_controller", None)
        return getattr(tools, "elevation_controller", None)

    def step_elevation(self):
        ctrl = self.elevation_controller()
        if ctrl is None:
            raise RuntimeError("표고경사 탭을 찾지 못했습니다")
        self._elevation_zips = []
        self._elevation_missing = []
        for region in self.regions:
            district = "세종시" if region["token"] == "세종" else region["name"]
            filename = ctrl._vworld_filename(region["token"], district)
            analysis = os.path.splitext(filename)[0].replace("2MAP5000_SHP_", "")
            folders = ctrl._existing_zip_folders(filename, analysis)
            if folders:
                self._elevation_zips.append(os.path.join(folders[0], filename))
            else:
                self._elevation_missing.append((filename, analysis))
        if self._elevation_missing and not self.logged_in():
            names = ", ".join(name for name, _a in self._elevation_missing)
            self.note("표고·경사", f"받아 둔 수치지형도가 없고 브이월드 로그인이 안 돼 있습니다({names})")
            self._elevation_missing = []
            if not self._elevation_zips:
                self._next()
                return
        self._download_next_zip()

    def _download_next_zip(self):
        if self.cancelled:
            self._next()
            return
        if not self._elevation_missing:
            self._build_elevation()
            return
        from .vworld_login import vworld_download_named_file

        ctrl = self.elevation_controller()
        filename, analysis = self._elevation_missing.pop(0)
        self.report(None, f"수치지형도 받는 중... {filename} (크기가 커서 몇 분 걸릴 수 있습니다)")
        state = {"done": False}

        def completed(zip_path):
            from . import download_registry as registry

            registry.remember("수치지형도", filename, os.path.dirname(zip_path))
            self._elevation_zips.append(zip_path)
            state["done"] = True

        def failed(error_text, cancelled=False):
            self.note("표고·경사", f"{filename} 받기 실패: {error_text or '취소'}")
            state["done"] = True

        self._download_task = vworld_download_named_file(
            self.dock, filename, ctrl._output_directory(analysis), completed, failed_callback=failed
        )
        if not self._download_task:
            self._download_task = None
            self.note("표고·경사", f"{filename} 받기를 시작하지 못했습니다")
            QtCore.QTimer.singleShot(0, self._download_next_zip)
            return
        self._wait(lambda: state["done"], self._after_zip)

    def _after_zip(self):
        self._download_task = None
        self._download_next_zip()

    def _build_elevation(self):
        from .zone_report_file import safe_name

        ctrl = self.elevation_controller()
        if not self._elevation_zips:
            self.note("표고·경사", "쓸 수 있는 수치지형도가 없습니다")
            self._next()
            return
        self.report(35, "수치지형도 압축 풀고 등고선 찾는 중...")
        contours = []
        for zip_path in self._elevation_zips:
            extracted = os.path.join(os.path.dirname(zip_path), "수치지형도_SHP")
            found = ctrl._find_contour_shapefiles(extracted) if os.path.isdir(extracted) else []
            if not found:
                ctrl._background(ctrl._extract_zip_safely, zip_path, extracted)
                found = ctrl._find_contour_shapefiles(extracted)
            contours += found
            QtWidgets.QApplication.processEvents()
        if not contours:
            raise RuntimeError("수치지형도에서 등고선(F0010000)을 찾지 못했습니다")

        work = os.path.join(self.folder, "표고경사")
        os.makedirs(work, exist_ok=True)
        analysis_name = f"종합분석_{safe_name(self.zone_title)}"
        ctrl._remove_result_group(analysis_name)
        boundary_path = os.path.join(work, "구역계.gpkg")
        zone_json = json.loads(self.zone_4326.asJson())
        boundary = ctrl._write_boundary_geometry(zone_json, WORK_CRS.authid(), boundary_path)
        margin = boundary.Buffer(CONTOUR_MARGIN)
        near = ctrl._background(ctrl._contours_near, contours, margin, WORK_CRS.authid())
        if not near:
            raise RuntimeError("구역계 근처의 등고선 도엽이 없습니다(구역계 위치·좌표계 확인)")
        self.report(42, f"구역계 근처 등고선 {len(near)}개 도엽을 잘라 합치는 중... (전체 {len(contours)}장)")
        QtWidgets.QApplication.processEvents()
        source_gpkg = os.path.join(work, "원본등고선.gpkg")
        ctrl._background(ctrl._merge_contours, near, source_gpkg, WORK_CRS.authid(), margin)
        self.report(48, "TIN 표고·경사도 만드는 중...")
        QtWidgets.QApplication.processEvents()
        ctrl._build_elevation_outputs(
            work, analysis_name, source_gpkg, boundary_path,
            float(ctrl.pixel_size.value()), float(ctrl.contour_interval.value()), WORK_CRS.authid(),
            True, True, float(ctrl.slope_interval.value()),
        )
        project = QgsProject.instance()
        for key, name in (("elevation", f"{analysis_name}_TIN 표고"), ("slope", f"{analysis_name}_경사도(°)")):
            layers = [layer for layer in project.mapLayersByName(name) if isinstance(layer, QgsRasterLayer)]
            if layers:
                self.sources[key] = layers[:1]
            else:
                self.note("표고" if key == "elevation" else "경사", "결과 래스터를 만들지 못했습니다(표고경사 탭 상태 글 참고)")
        self._next()

    def tab_targets(self):
        targets = []
        for region in self.regions:
            province = region["province"]
            city = region["name"].split(" ", 1)[0] if theme.province_can_split(province) else None
            if (province, city) not in targets:
                targets.append((province, city))
        return targets

    def step_farm(self):
        ctrl = getattr(self.dock, "farm_forest_controller", None)
        if ctrl is None:
            raise RuntimeError("농지산지 탭을 찾지 못했습니다")

        def configure():
            for name, checkbox in ctrl.checkboxes.items():
                checkbox.setChecked(True)
            for checkbox in ctrl.jimok_checkboxes.values():
                checkbox.setChecked(False)

        self._run_tab(ctrl, "농지·산지", configure, ("farmland", "forest"))

    def step_ecology(self):
        ctrl = getattr(self.dock, "ecology_controller", None)
        if ctrl is None:
            raise RuntimeError("생태자연도 탭을 찾지 못했습니다")

        def configure():
            combo = getattr(ctrl, "source_combo", None)
            if combo is not None:
                from .ecology_file import SOURCE_VWORLD

                combo.setCurrentIndex(max(0, combo.findData(SOURCE_VWORLD)))

        self._run_tab(ctrl, "생태자연도", configure, ("ecology",))

    def _run_tab(self, ctrl, title, configure, keys):
        self._tab = {"ctrl": ctrl, "title": title, "configure": configure, "keys": keys,
                     "targets": self.tab_targets(), "layers": []}
        self._tab_next()

    def _select_target(self, ctrl, province, city):
        index = ctrl.province_combo.findText(province[0])
        ctrl.province_combo.setCurrentIndex(max(0, index))
        city_index = ctrl.district_combo.findText(city) if city else 0
        ctrl.district_combo.setCurrentIndex(max(0, city_index))

    def _tab_next(self):
        tab = self._tab
        ctrl = tab["ctrl"]
        if self.cancelled or not tab["targets"]:
            self._busy_tab = None
            self._tab_finish()
            return
        province, city = tab["targets"].pop(0)
        where = f"{province[0]} {city or ''}".strip()
        self._select_target(ctrl, province, city)
        tab["configure"]()
        ctrl.load_checkbox.setChecked(True)
        ctrl._notes = []
        state = ctrl.local_state()
        if state == "all":
            self.report(None, f"{tab['title']}: {where} 받아 둔 파일 불러오는 중...")
            ctrl._load_jobs(ctrl.build_jobs(create=False))
            self._collect_tab(ctrl)
            QtCore.QTimer.singleShot(0, self._tab_next)
            return
        if not self.logged_in():
            self.note(tab["title"], f"{where}: 받아 둔 파일이 없고 브이월드 로그인이 안 돼 있습니다")
            QtCore.QTimer.singleShot(0, self._tab_next)
            return
        self.report(None, f"{tab['title']}: {where} VWorld 에서 받는 중... ([{tab['title']}] 탭에 진행 표시)")
        ctrl._root_override = None
        ctrl._only_missing = state == "some"
        ctrl._start_queue("download")
        if not ctrl._queue:
            self.note(tab["title"], f"{where}: 받기를 시작하지 못했습니다")
            QtCore.QTimer.singleShot(0, self._tab_next)
            return
        self._busy_tab = ctrl
        self._wait(lambda: not ctrl._queue and ctrl._mode is None, lambda: self._after_tab(ctrl))

    def _after_tab(self, ctrl):
        self._busy_tab = None
        self._collect_tab(ctrl)
        self._tab_next()

    def _collect_tab(self, ctrl):
        groups = {job["top_group"] for job in ctrl.build_jobs(create=False)}
        for group in groups:
            for layer in group_layers(group):
                if layer not in self._tab["layers"]:
                    self._tab["layers"].append(layer)

    def _tab_finish(self):
        tab = self._tab
        found = sort_theme_layers(tab["layers"])
        names = {"farmland": "농지", "forest": "산지", "ecology": "생태자연도"}
        for key in tab["keys"]:
            if found.get(key):
                self.sources[key] = found[key]
            elif not any(title == tab["title"] for title, _reason in self.notes):
                self.note(names[key], "불러온 레이어가 없습니다(해당 탭 상태 글 참고)")
        self._next()
