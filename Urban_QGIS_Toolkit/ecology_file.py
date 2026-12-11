
import datetime
import hashlib
import html
import json
import os
import re
import shutil
import threading
import urllib.parse
import urllib.request

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFillSymbol,
    QgsMapLayerProxyModel,
    QgsProject,
    QgsRectangle,
    QgsRendererCategory,
    QgsSettings,
    QgsVectorLayer,
)
from qgis.PyQt import QtCore, QtWidgets

from . import continuous_theme_file as theme
from . import ecobank_api
from .boundary_file import boundary_job, build_city_boundary, find_boundary_zip
from .city_bbox_data import CITY_BBOX
from .farm_forest_file import FILL_ALPHA, FarmForestController
from .wheel_guard import block_wheel
from .range_select import RANGE_CANVAS, RANGE_DISTRICT, RANGE_ZONE, RangeSelector

DATASET_ID = "20230915DS00004"
ITEM_NAME = "생태자연도"
ECOLOGY_FOLDER = "●생태자연도"
GROUP_SUFFIX = "생태자연도"

GRADE_FIELDS = ("eczmGr", "eczm_gr", "ECZM_GR", "eczm_grad", "GRADE", "생태자연도")

ECOLOGY_LEGEND = (
    ("1", "1등급", (47, 152, 47)),
    ("2", "2등급", (155, 210, 129)),
    ("3", "3등급", (255, 255, 255)),
    ("9", "별도관리지역", (255, 155, 0)),
)


def ecology_filename_regex(tokens):
    token_pattern = "|".join(re.escape(token) for token in tokens)
    return rf"ECONATR_(?:{token_pattern})\.zip"


def grade_field(field_names):
    lower = {name.lower(): name for name in field_names}
    for candidate in GRADE_FIELDS:
        if candidate.lower() in lower:
            return lower[candidate.lower()]
    return None


def ecology_legend_html():
    return " ".join(
        f'<span style="color:rgb{color};">■</span> {label}' if min(color) < 240
        else f'<span style="color:#999999;">□</span> {label}'
        for _value, label, color in ECOLOGY_LEGEND
    )


def build_ecology_renderer(field_name, numeric=False):
    if numeric:
        field_name = f'to_string(to_int("{field_name}"))'
    categories = []
    for value, label, (red, green, blue) in ECOLOGY_LEGEND:
        outline = tuple(int(v * 0.6) for v in (red, green, blue))
        symbol = QgsFillSymbol.createSimple({
            "color": f"{red},{green},{blue},{FILL_ALPHA}",
            "outline_color": f"{outline[0]},{outline[1]},{outline[2]},255",
            "outline_width": "0.1",
            "outline_width_unit": "MM",
        })
        categories.append(QgsRendererCategory(value, symbol, label))
    return QgsCategorizedSymbolRenderer(field_name, categories)


ECOBANK_LIST_URL = "https://www.nie-ecobank.kr/opn/file/list.do"
ECOBANK_QUERY = {"svcId": "101", "fileTyCode": "101", "unitCode": "U004", "pageIndex": "1"}
ECOBANK_SIDO_CODES = {
    "서울특별시": "11", "부산광역시": "26", "대구광역시": "27", "인천광역시": "28", "광주광역시": "29",
    "대전광역시": "30", "울산광역시": "31", "세종특별자치시": "36", "경기도": "41", "강원도": "42",
    "충청북도": "43", "충청남도": "44", "전라북도": "45", "전라남도": "46", "경상북도": "47",
    "경상남도": "48", "제주특별자치도": "50",
}
ECOBANK_CACHE_SECONDS = 3600
_ecobank_cache = {}


def ecobank_sido_code(sido_names):
    for name in sido_names:
        if name in ECOBANK_SIDO_CODES:
            return ECOBANK_SIDO_CODES[name]
    return None


def parse_ecobank_rows(page_html):
    rows = []
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", page_html, re.S):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", cell)).strip()
                 for cell in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)]
        if len(cells) < 5 or not cells[2].startswith("생태자연도") or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[4]):
            continue
        number = re.search(r"고시\s*(제\s*\d{4}-\d+\s*호)", cells[2])
        rows.append({"sido": cells[1], "title": cells[2], "date": cells[4],
                     "notice_no": number.group(1).replace(" ", "") if number else ""})
    return rows


def fetch_ecobank_notices(sido_code=None, urlopen=None, now=None):
    import time
    now = time.time() if now is None else now
    cached = _ecobank_cache.get(sido_code)
    if cached and now - cached[0] < ECOBANK_CACHE_SECONDS:
        return cached[1]
    query = dict(ECOBANK_QUERY)
    if sido_code:
        query.update(unitSeCode=sido_code, unitSeRealCode=sido_code)
    request = urllib.request.Request(
        ECOBANK_LIST_URL + "?" + urllib.parse.urlencode(query), headers={"User-Agent": "Mozilla/5.0"}
    )
    with (urlopen or urllib.request.urlopen)(request, timeout=30) as response:
        rows = parse_ecobank_rows(response.read().decode("utf-8", "ignore"))
    _ecobank_cache[sido_code] = (now, rows)
    return rows


def latest_notice(rows, sido_names):
    matches = [row for row in rows if row["sido"] in sido_names]
    return max(matches, key=lambda row: row["date"]) if matches else None


def full_date(short_or_full):
    text = short_or_full or ""
    if text.isdigit() and len(text) in (4, 6):
        text = ".".join(text[index:index + 2] for index in range(0, len(text), 2))
    digits = re.findall(r"\d+", text)
    if not digits:
        return ""
    year = digits[0] if len(digits[0]) == 4 else "20" + digits[0]
    return "-".join([year] + [part.zfill(2) for part in digits[1:]])


def notice_message(vworld_date, notice):
    vworld = full_date(vworld_date)
    if notice is None:
        return f"VWorld 갱신 {vworld or '?'} · 에코뱅크 고시 목록에서 이 시도를 찾지 못했습니다.", False
    text = (f"VWorld 갱신 {vworld or '?'} · 에코뱅크 최신 고시 {notice['date']}"
            f"({notice['notice_no'] or notice['title']})")
    if vworld and vworld >= notice["date"]:
        return text + " → 최신 고시 이후 자료", True
    return (text + " → 날짜가 달라 최신 고시본으로 확인 필요 "
            f'(<a href="{ECOBANK_LIST_URL}">에코뱅크</a>)'), False


def fetch_city_boundary(codes, api_key, urlopen=None):
    urlopen = urlopen or urllib.request.urlopen
    features = []
    for code in sorted(codes):
        params = {
            "service": "data", "request": "GetFeature", "format": "json", "size": "100",
            "data": "LT_C_ADSIGG_INFO", "attrFilter": f"sig_cd:=:{code}",
            "crs": "EPSG:4326", "geometry": "true", "attribute": "true",
            "key": api_key, "domain": "localhost",
        }
        request = urllib.request.Request(
            "https://api.vworld.kr/req/data?" + urllib.parse.urlencode(params),
            headers={"User-Agent": "Mozilla/5.0"},
        )
        try:
            with urlopen(request, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception as error:
            raise RuntimeError("VWorld 시군구 경계 요청에 실패했습니다.") from error
        root = data.get("response", {})
        if root.get("status") == "NOT_FOUND":
            continue
        if root.get("status") != "OK":
            raise RuntimeError(root.get("error", {}).get("text", "VWorld 시군구 경계 응답 오류"))
        features.extend(root.get("result", {}).get("featureCollection", {}).get("features", []))
    if not features:
        raise RuntimeError("VWorld 에서 시군구 경계를 찾지 못했습니다.")
    return {"type": "FeatureCollection", "features": features}


def valid_polygon(geometry):
    from osgeo import ogr

    if geometry is None or geometry.IsValid():
        return geometry
    fixed = None
    try:
        fixed = geometry.MakeValid()
    except Exception:
        fixed = None
    if fixed is not None and ogr.GT_Flatten(fixed.GetGeometryType()) == ogr.wkbGeometryCollection:
        polygons = ogr.Geometry(ogr.wkbMultiPolygon)
        for index in range(fixed.GetGeometryCount()):
            part = fixed.GetGeometryRef(index)
            kind = ogr.GT_Flatten(part.GetGeometryType())
            if kind == ogr.wkbPolygon:
                polygons.AddGeometry(part)
            elif kind == ogr.wkbMultiPolygon:
                for sub in range(part.GetGeometryCount()):
                    polygons.AddGeometry(part.GetGeometryRef(sub))
        fixed = polygons
    if fixed is None or fixed.IsEmpty() or not fixed.IsValid():
        fixed = geometry.Buffer(0)
    return fixed


MERGED_LAYER_NAME = "생태자연도"


def merge_sheet_files(paths, target):
    from osgeo import gdal

    newest = max(os.path.getmtime(path) for path in paths)
    if os.path.isfile(target) and os.path.getmtime(target) >= newest:
        return target
    work = target + ".작업중.gpkg"
    if os.path.exists(work):
        os.remove(work)
    gdal.UseExceptions()
    for index, path in enumerate(paths):
        options = gdal.VectorTranslateOptions(
            format="GPKG",
            layerName=MERGED_LAYER_NAME,
            geometryType="PROMOTE_TO_MULTI",
            accessMode=None if index == 0 else "append",
        )
        result = gdal.VectorTranslate(work, path, options=options)
        if result is None:
            raise RuntimeError(f"도엽을 합치지 못했습니다: {os.path.basename(path)}")
        result = None
    os.replace(work, target)
    return target


def clip_by_boundary(shp_path, output_folder, city, boundary_path):
    from osgeo import gdal, ogr, osr

    stem = theme.district_filename_stem(os.path.splitext(os.path.basename(shp_path))[0], city)
    target = os.path.join(output_folder, stem + ".shp")
    empty_marker = os.path.join(output_folder, stem + ".없음")
    if os.path.isfile(target):
        return target
    if os.path.isfile(empty_marker):
        return None

    boundary_source = ogr.Open(boundary_path)
    boundary_layer = boundary_source.GetLayer(0)
    union = None
    for feature in boundary_layer:
        geometry = feature.GetGeometryRef().Clone()
        union = geometry if union is None else union.Union(geometry)
    boundary_srs = boundary_layer.GetSpatialRef() or osr.SpatialReference()
    if not boundary_layer.GetSpatialRef():
        boundary_srs.ImportFromEPSG(4326)
    boundary_source = None
    source = ogr.Open(shp_path)
    if source is None:
        raise RuntimeError(f"SHP를 열 수 없습니다: {shp_path}")
    source_srs = source.GetLayer(0).GetSpatialRef()
    definition = source.GetLayer(0).GetLayerDefn()
    encoding = "UTF-8"
    if any(len(definition.GetFieldDefn(i).GetName().encode("utf-8", "surrogatepass")) > 10 for i in range(definition.GetFieldCount())):
        encoding = "CP949"
    source = None
    for srs in (boundary_srs, source_srs):
        if srs is not None:
            srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    if source_srs is not None:
        union.Transform(osr.CoordinateTransformation(boundary_srs, source_srs))
    union = valid_polygon(union)

    os.makedirs(output_folder, exist_ok=True)
    work_folder = os.path.join(output_folder, ".작업중")
    os.makedirs(work_folder, exist_ok=True)
    work_target = os.path.join(work_folder, stem + ".shp")
    min_x, max_x, min_y, max_y = union.GetEnvelope()
    result = gdal.VectorTranslate(
        work_target,
        shp_path,
        options=gdal.VectorTranslateOptions(
            format="ESRI Shapefile",
            spatFilter=[min_x, min_y, max_x, max_y],
            clipSrc=union.ExportToWkt(),
            layerCreationOptions=[f"ENCODING={encoding}"],
        ),
    )
    if result is None:
        raise RuntimeError(gdal.GetLastErrorMsg() or "시군 경계 자르기 실패")
    count = result.GetLayer(0).GetFeatureCount()
    result = None
    produced = [name for name in os.listdir(work_folder)
                if os.path.splitext(name)[0].casefold() == stem.casefold()]
    if count == 0:
        for name in produced:
            os.remove(os.path.join(work_folder, name))
        with open(empty_marker, "w", encoding="utf-8") as marker:
            marker.write(f"{os.path.basename(shp_path)} 에 {city} 경계 안 자료가 없습니다.\n")
        return None
    for name in produced:
        os.replace(os.path.join(work_folder, name), os.path.join(output_folder, name))
    try:
        os.rmdir(work_folder)
    except OSError:
        pass
    return target


SOURCE_VWORLD = "vworld"
SOURCE_ECOBANK = "ecobank"
SOURCES = (
    (SOURCE_ECOBANK, "공공데이터 API(에코뱅크) (최신 고시 · 인증키)"),
)
DEFAULT_SOURCE = SOURCE_ECOBANK
GROUP_TITLES = {
    SOURCE_VWORLD: "생태자연도 (VWorld 공간정보 다운로드)",
    SOURCE_ECOBANK: "생태자연도 (공공데이터 API(에코뱅크))",
}
API_FOLDER = "에코뱅크 API"
SETTINGS = "khg_plugin/"
BBOX_MARGIN = 500
ZONE_MARGIN = 200


def safe_file_part(text):
    return re.sub(r'[\\/:*?"<>|]+', "_", str(text)).strip(" ._") or "구역계"


def api_filename(region, day=None):
    day = day or datetime.date.today()
    return f"생태자연도_{region}_에코뱅크({day:%y%m%d}).gpkg"


def api_file_regex(region):
    return re.escape(f"생태자연도_{region}_에코뱅크(") + r"(\d{6}|\d{2}\.\d{2}\.\d{2})\)\.gpkg"


def latest_api_file(folder, region):
    if not os.path.isdir(folder):
        return None
    pattern = re.compile(api_file_regex(region))
    found = [(match.group(1), name) for name in os.listdir(folder) if (match := pattern.fullmatch(name))]
    if not found:
        return None
    day, name = max(found, key=lambda item: item[0].replace(".", ""))
    return os.path.join(folder, name), day


def wgs84_box_to_5186(rows, margin=BBOX_MARGIN):
    transform = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:4326"), QgsCoordinateReferenceSystem("EPSG:5186"), QgsProject.instance()
    )
    rect = None
    for row in rows:
        part = transform.transformBoundingBox(QgsRectangle(row[2], row[3], row[4], row[5]))
        if rect is None:
            rect = part
        else:
            rect.combineExtentWith(part)
    return (rect.xMinimum() - margin, rect.yMinimum() - margin, rect.xMaximum() + margin, rect.yMaximum() + margin)


class _ApiBridge(QtCore.QObject):

    progress = QtCore.pyqtSignal(int, str)
    finished = QtCore.pyqtSignal(object)


class EcologyController(FarmForestController):

    PREFIX = "eco"
    LOG_TAG = "[생태자연도]"
    ZONE_RANGE = False
    BIG_FILE_HINT = "500MB 넘는 시도 파일이라 VWorld 자동 받기 불가 → '자료 선택'을 공공데이터 API(에코뱅크) 로 바꿔 받아 주세요"
    REGISTRY_KIND = "생태자연도"
    TITLE = "생태자연도"

    def legacy_roots(self):
        return []

    def checkbox_names(self):
        return []

    def legend_text(self):
        return ecology_legend_html()

    def build_jobs(self, create=False):
        province = self.province_combo.currentData()
        _display, folder_names, theme_tokens, _cadastral_tokens, _district_key = province
        folder_label = folder_names[0]
        folder = os.path.join(self._effective_root(), ECOLOGY_FOLDER)
        if create:
            os.makedirs(folder, exist_ok=True)
        city = self._selected_city()
        codes = theme.district_codes(city, set(folder_names) | set(theme_tokens)) if city else set()
        city = city if codes else None
        regex = ecology_filename_regex(theme_tokens)
        return [{
            "name": ITEM_NAME,
            "label": ITEM_NAME + (f" ({city})" if city else ""),
            "dataset_id": DATASET_ID,
            "regex": regex,
            "version_regex": theme.local_version_regex(regex, ITEM_NAME),
            "folder": folder,
            "legend": ECOLOGY_LEGEND,
            "city": city,
            "city_codes": codes,
            "city_folder": theme.district_folder(folder, city, folder_names) if city else None,
            "legacy_city_folder": theme.legacy_district_folder(folder, f"{folder_names[-1]} {city}") if city else None,
            "boundary_root": self._effective_root(),
            "root": self._effective_root(),
            "province_key": province[0],
            "region": city or theme_tokens[-1],
            "top_group": f"●{folder_label} {city} {GROUP_SUFFIX}" if city else f"●{folder_label} {GROUP_SUFFIX}",
        }]

    def extra_jobs(self, jobs):
        if jobs and jobs[0]["city"] and not find_boundary_zip(jobs[0]["boundary_root"]):
            return [boundary_job(jobs[0]["boundary_root"])]
        return []

    def merge_parts(self, job, shp_paths):
        stems = [os.path.splitext(os.path.basename(path))[0] for path in shp_paths]
        whole = [path for path, stem in zip(shp_paths, stems) if stem.endswith(")")]
        if whole:
            return whole[:1]
        match = re.match(r"^(.*?\(\d[\d.]*\))", stems[0])
        stem = match.group(1) if match else stems[0]
        folder = os.path.commonpath([os.path.dirname(path) for path in shp_paths])
        return [merge_sheet_files(shp_paths, os.path.join(folder, stem + ".gpkg"))]

    def _cut_city(self, job, shp_paths):
        boundary_path = os.path.join(job["city_folder"], f"{job['city']} 경계.gpkg")
        if not os.path.isfile(boundary_path):
            zip_path = find_boundary_zip(job["boundary_root"])
            if zip_path is None:
                raise RuntimeError("시군구 경계 자료(법정구역정보)가 없습니다. [다운로드·불러오기]로 받아 주세요.")
            self._set_status(f"{job['city']} 경계 만드는 중(법정구역정보)...")
            theme.run_without_freezing(build_city_boundary, zip_path, job["city_codes"], boundary_path)
        clipped = []
        for shp_path in shp_paths:
            path = theme.run_without_freezing(
                clip_by_boundary, shp_path, job["city_folder"], job["city"], boundary_path
            )
            if path:
                clipped.append(path)
        return clipped

    NOTICE_HINT = "[에코뱅크 고시일 확인]을 누르면 최신 고시일을 보여 줍니다."

    def _bind_ui(self):
        super()._bind_ui()
        button = getattr(self.dock_widget, "btn_eco_notice_check", None)
        if button is not None:
            button.clicked.connect(self.check_notice)
        self.province_combo.currentIndexChanged.connect(self._reset_notice)
        if self.crs_combo is not None:
            self.crs_combo.clear()
            self.crs_combo.addItem("5186", "5186")
            self.crs_combo.setItemData(0, "GRS80 중부원점 (EPSG:5186)", QtCore.Qt.ItemDataRole.ToolTipRole)
            self.crs_combo.setEnabled(False)
        self._bind_source()
        self._bind_range()
        self._bind_settings_key()

    def _bind_range(self):
        dock = self.dock_widget
        self.range_zone_radio = getattr(dock, "rb_eco_range_zone", None)
        self.range_district_radio = getattr(dock, "rb_eco_range_district", None)
        selector = RangeSelector(self, dock, "eco", SETTINGS + "eco_range", iface=self.iface)
        self.zone_layer_combo = selector.layer_combo if selector.available else None
        if not selector.available:
            return
        self.eco_range_selector = selector
        selector.changed.connect(self._on_range_changed)
        self.zone_layer_combo.layerChanged.connect(lambda _layer: self.refresh_action())
        self._wheel_guard_zone = block_wheel(self, [self.zone_layer_combo])
        self._apply_range_ui()

    _zone_override = None

    def eco_range(self):
        if self._zone_override is not None:
            return RANGE_ZONE
        selector = getattr(self, "eco_range_selector", None)
        return selector.value() if selector is not None else RANGE_DISTRICT

    def _on_range_changed(self, *_args):
        self._apply_range_ui()
        self.refresh_action()
        value = self.eco_range()
        if value == RANGE_ZONE:
            self._set_status("구역계 레이어를 고르고 [다운로드·불러오기]를 누르세요(구역계 2.5배 범위만 받음).")
        elif value == RANGE_CANVAS:
            self._set_status("지도 화면을 맞추고 [다운로드·불러오기]를 누르세요(화면 범위 +200m 만 받음).")
        else:
            self._set_status("시도·시군을 고르고 [다운로드·불러오기]를 누르세요.")

    def _apply_range_ui(self):
        selector = getattr(self, "eco_range_selector", None)
        if selector is None:
            return
        busy = bool(self._queue)
        selector.apply_ui(busy)
        area = selector.is_area()
        self.province_combo.setEnabled(not area and not busy)
        self.district_combo.setEnabled(
            not area and not busy and theme.province_can_split(self.province_combo.currentData())
        )

    def _zone_request(self, folder):
        from .zone_report_file import transformed

        from .range_select import range_rect

        if self._zone_override is not None:
            _zone, _crs, name, rect = self._zone_override
        else:
            picked, reason = self.eco_range_selector.area()
            if picked is None:
                return None, reason
            zone, crs, name = picked
            rect = range_rect(zone, crs, zone=self.eco_range() != RANGE_CANVAS)
        bbox = (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())
        if self.eco_range() == RANGE_CANVAS:
            tag = hashlib.md5(repr(tuple(round(v) for v in bbox)).encode()).hexdigest()[:6]
            return {
                "parts": [({}, name, bbox)], "region": f"{name}_{tag}", "label": name, "city": None,
                "zone": True, "folder": folder, "bbox": bbox, "top_group": f"●{name} {GROUP_SUFFIX}",
            }, None
        region = f"구역계 {safe_file_part(name)}"
        if self._zone_override is not None:
            region += "_" + hashlib.md5(repr(tuple(round(v) for v in bbox)).encode()).hexdigest()[:6]
        return {
            "parts": [({}, f"{name} 구역계", bbox)], "region": region,
            "label": f"{name} 구역계", "city": None, "zone": True, "folder": folder, "bbox": bbox,
            "top_group": f"●{name} 구역계 {GROUP_SUFFIX}",
        }, None

    def _bind_source(self):
        dock = self.dock_widget
        self._api_cancel = threading.Event()
        self._api_running = False
        self._api_bridge = _ApiBridge(self)
        self._api_bridge.progress.connect(self._on_api_progress)
        self._api_bridge.finished.connect(self._on_api_finished)
        self.source_combo = getattr(dock, "combo_eco_source", None)
        if self.source_combo is None:
            return
        self.source_combo.clear()
        for value, label in SOURCES:
            self.source_combo.addItem(label, value)
        saved = QgsSettings().value(SETTINGS + "eco_source", DEFAULT_SOURCE)
        self.source_combo.setCurrentIndex(max(0, self.source_combo.findData(saved)))
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        self._wheel_guard_source = block_wheel(self, [self.source_combo])
        if self.source_combo.count() <= 1:
            self.source_combo.hide()
            label = getattr(dock, "label_eco_source", None)
            if label is not None:
                label.hide()
        self._apply_source_ui()
        if self.source() == SOURCE_ECOBANK:
            self._set_status("공공데이터 API(에코뱅크): 시군을 고르고 [다운로드·불러오기]를 누르세요(설정 탭 공공데이터포털 인증키 필요).")

    def source(self):
        combo = getattr(self, "source_combo", None)
        return (combo.currentData() if combo is not None else None) or DEFAULT_SOURCE

    def _on_source_changed(self, *_args):
        QgsSettings().setValue(SETTINGS + "eco_source", self.source())
        self._apply_source_ui()
        self.refresh_action()
        if self.source() == SOURCE_ECOBANK:
            self._set_status("공공데이터 API(에코뱅크): 시군을 고르고 [다운로드·불러오기]를 누르세요(설정 탭 공공데이터포털 인증키 필요).")
        else:
            self._set_status("시도·시군을 고르고 [다운로드·불러오기]를 누르세요.")

    def _apply_source_ui(self):
        api = self.source() == SOURCE_ECOBANK
        group = getattr(self.dock_widget, "group_ecology", None)
        if group is not None:
            group.setTitle(GROUP_TITLES[self.source()])
        if not self._queue:
            self.check_button.setEnabled(not api)
        self.check_button.setToolTip(
            "공공데이터 API(에코뱅크) 는 받을 때마다 최신 고시본이라 갱신 확인이 필요 없습니다." if api
            else "VWorld 최신 기준일만 읽어 폴더 자료와 비교합니다."
        )

    def _set_busy(self, busy):
        super()._set_busy(busy)
        self._apply_range_ui()
        if self.crs_combo is not None:
            self.crs_combo.setEnabled(False)
        if self.source_combo is not None:
            self.source_combo.setEnabled(not busy)
        if not busy:
            self._apply_source_ui()

    def _bind_settings_key(self):
        dock = self.dock_widget
        edit = getattr(dock, "input_datagokr_key", None)
        checkbox = getattr(dock, "cb_save_datagokr_key", None)
        if edit is None or checkbox is None:
            return
        settings = QgsSettings()
        saved = settings.value(SETTINGS + "save_datagokr_key_checked", False, type=bool)
        checkbox.setChecked(saved)
        if saved:
            edit.setText(settings.value(SETTINGS + "datagokr_key", ""))
        icon = os.path.join(os.path.dirname(__file__), "icons", "check_white.svg").replace("\\", "/")
        checkbox.setStyleSheet(checkbox.styleSheet() + f"QCheckBox::indicator:checked {{ image: url({icon}); }}")
        checkbox.toggled.connect(self._save_key)
        edit.editingFinished.connect(self._save_key)

    def _save_key(self, *_args):
        dock = self.dock_widget
        settings = QgsSettings()
        checked = dock.cb_save_datagokr_key.isChecked()
        settings.setValue(SETTINGS + "save_datagokr_key_checked", checked)
        if checked:
            settings.setValue(SETTINGS + "datagokr_key", dock.input_datagokr_key.text().strip())
        else:
            settings.remove(SETTINGS + "datagokr_key")

    def _api_key(self):
        edit = getattr(self.dock_widget, "input_datagokr_key", None)
        return ecobank_api.normalize_key(edit.text() if edit is not None else "")

    def uses_api(self):
        return self.source() == SOURCE_ECOBANK

    def start_download(self, only_missing=False):
        if self.source() == SOURCE_ECOBANK:
            self._start_api()
            return
        super().start_download(only_missing)

    def local_state(self):
        if self.source() != SOURCE_ECOBANK:
            return super().local_state()
        notes = list(self._notes)
        try:
            request, _problem = self._api_request()
            if request is None:
                return "none"
            return "all" if latest_api_file(request["folder"], request["region"]) else "none"
        except Exception:
            return "none"
        finally:
            self._notes = notes

    def load_local(self):
        if self.source() == SOURCE_ECOBANK:
            self._load_api_local()
            return
        super().load_local()

    def cancel(self):
        if self._api_running:
            self._api_cancel.set()
            self._set_status("취소 중... 지금 받던 요청이 끝나면 멈춥니다.", self.COLOR_WARN)
            return
        super().cancel()

    def _api_request(self):
        province = self.province_combo.currentData()
        _display, folder_names, theme_tokens, _cadastral, _district_key = province
        sido_names = set(folder_names) | set(theme_tokens) | {province[0]}
        city = self._selected_city()
        folder = os.path.join(self._effective_root(), ECOLOGY_FOLDER, API_FOLDER)
        if self.eco_range() in (RANGE_ZONE, RANGE_CANVAS):
            return self._zone_request(folder)
        if city:
            codes = theme.district_codes(city, sido_names)
            current = sorted(code for code in codes if code in CITY_BBOX)
            if not current:
                return None, f"{city} 의 시군구 코드를 찾지 못했습니다."
            parts = [({"signguCd": code}, CITY_BBOX[code][1], wgs84_box_to_5186([CITY_BBOX[code]])) for code in current]
            region = f"{folder_names[-1]} {city}"
            label = city
        else:
            code = ecobank_sido_code(sido_names)
            rows = [row for row in CITY_BBOX.values() if row[0] in sido_names]
            if not code or not rows:
                return None, f"{province[0]} 의 시도 코드를 찾지 못했습니다."
            parts = [({"ctprvnCd": code}, province[0], wgs84_box_to_5186(rows))]
            region = folder_names[-1]
            label = province[0]
        bbox = wgs84_box_to_5186([CITY_BBOX[c] for c in current]) if city else parts[0][2]
        return {
            "parts": parts, "region": region, "label": label, "city": city, "folder": folder,
            "bbox": bbox, "top_group": self.build_jobs()[0]["top_group"],
        }, None

    def _start_api(self):
        if self._queue or self._api_running:
            return
        key = self._api_key()
        if not key:
            self._set_status("설정 탭에 공공데이터포털 인증키를 넣어 주세요(data.go.kr '국립생태원_생태자연도 서비스' 활용신청).",
                             self.COLOR_WARN)
            return
        request, problem = self._api_request()
        if request is None:
            self._set_status(problem, self.COLOR_WARN)
            return
        if not request["city"] and not request.get("zone") and theme.province_can_split(self.province_combo.currentData()):
            answer = QtWidgets.QMessageBox.question(
                self.dock_widget, "공공데이터 API(에코뱅크) 생태자연도",
                f"{request['label']} 전체를 받습니다. 도 단위는 도형이 많아(경기도 약 19만 건) 수백 번 요청하고 "
                "오래 걸립니다(하루 호출 한도 10,000건).\n시군을 고르는 것을 권합니다. 계속할까요?",
            )
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        os.makedirs(request["folder"], exist_ok=True)
        self._api_request_info = request
        self._api_cancel.clear()
        self._api_running = True
        self._mode = "download"
        self._queue = [{"label": "공공데이터 API(에코뱅크)"}]
        self._set_busy(True)
        self.progress.setValue(0)
        self._set_status(f"공공데이터 API(에코뱅크)로 {request['label']} 생태자연도 받는 중...")
        threading.Thread(target=self._api_worker, args=(key, request), daemon=True).start()

    def _api_worker(self, key, request):
        work = os.path.join(request["folder"], ".작업중")
        try:
            shutil.rmtree(work, ignore_errors=True)
            pages = []
            total = len(request["parts"])
            for index, (filters, name, bbox) in enumerate(request["parts"]):
                def progress(requests, features, index=index, name=name):
                    self._api_bridge.progress.emit(
                        int(index * 90 / total),
                        f"공공데이터 API(에코뱅크)로 받는 중... {name} ({index + 1}/{total}) · 요청 {requests}번 · {features:,}건",
                    )
                part_pages, _count = ecobank_api.collect_region(
                    key, filters, bbox, os.path.join(work, str(index)), self._api_cancel, progress,
                    bbox_first=bool(request.get("zone")),
                )
                pages.extend(part_pages)
            self._api_bridge.progress.emit(92, "받은 자료를 하나로 합치는 중...")
            target = os.path.join(request["folder"], api_filename(request["region"]))
            count = ecobank_api.merge_pages(pages, target, request["bbox"])
            result = {"path": target if count else None, "count": count}
        except ecobank_api.EcobankCancelled:
            result = {"cancelled": True}
        except ecobank_api.EcobankError as error:
            result = {"error": str(error)}
        except Exception as error:
            result = {"error": f"에코뱅크 자료 처리 오류: {error}"}
        finally:
            shutil.rmtree(work, ignore_errors=True)
        self._api_bridge.finished.emit(result)

    def _on_api_progress(self, percent, text):
        if self._api_running:
            self.progress.setValue(percent)
            self._set_status(text)

    def _on_api_finished(self, result):
        request = self._api_request_info
        self._api_running = False
        self._queue = []
        self._mode = None
        self._set_busy(False)
        self.progress.setValue(100)
        if result.get("cancelled"):
            self._set_status("취소했습니다(받던 자료는 저장하지 않음).", self.COLOR_WARN)
            return
        if result.get("error"):
            self._set_status(result["error"], self.COLOR_WARN)
            print(f"{self.LOG_TAG} [공공데이터 API(에코뱅크)] {result['error']}")
            return
        if not result.get("path"):
            self._set_status(f"공공데이터 API(에코뱅크)에 {request['label']} 생태자연도 자료가 없습니다.", self.COLOR_WARN)
            return
        print(f"{self.LOG_TAG} [공공데이터 API(에코뱅크)] {request['label']} {result['count']:,}건 · {result['path']}")
        text = f"공공데이터 API(에코뱅크) · {request['label']} {result['count']:,}건 받음"
        try:
            if self.load_checkbox.isChecked():
                loaded = self._load_api_file(result["path"], request)
                text += " · 불러옴" if loaded else " · 이미 불러와 있음"
            else:
                text += " · 불러오기 안 함"
        except Exception as error:
            text += f" · 불러오기 오류: {error}"
        self._set_status(text, self.COLOR_OK)

    def _load_api_local(self):
        if self._queue or self._api_running:
            return
        request, problem = self._api_request()
        if request is None:
            self._set_status(problem, self.COLOR_WARN)
            return
        found = latest_api_file(request["folder"], request["region"])
        if found is None:
            self._set_status(f"폴더에 공공데이터 API(에코뱅크)로 받은 {request['label']} 생태자연도가 없습니다. [다운로드·불러오기]로 받으세요.",
                             self.COLOR_WARN)
            return
        loaded = self._load_api_file(found[0], request)
        self._set_status(f"공공데이터 API(에코뱅크) 자료({found[1]} 받음) " + ("불러옴" if loaded else "이미 불러와 있음")
                         + " · 다운로드 없음", self.COLOR_OK)

    def _load_api_file(self, path, request):
        root = QgsProject.instance().layerTreeRoot()
        group = root.findGroup(request["top_group"]) or root.insertGroup(0, request["top_group"])
        existing = self._layer_in_group(group, path)
        if existing is not None:
            self._apply_job_legend(existing, None)
            return False
        day = re.search(r"\((\d{6}|\d{2}\.\d{2}\.\d{2})\)\.gpkg$", path)
        layer = QgsVectorLayer(path, f"생태자연도 {request['label']} (공공데이터 API {day.group(1) if day else ''})", "ogr")
        if not layer.isValid():
            raise RuntimeError(f"불러오기 실패: {path}")
        self._apply_job_legend(layer, None)
        QgsProject.instance().addMapLayer(layer, False)
        group.insertLayer(0, layer)
        return True

    def _reset_notice(self, *_args):
        label = getattr(self.dock_widget, "label_eco_notice", None)
        if label is not None:
            label.setStyleSheet(f"color: {self.COLOR_HINT};")
            label.setText(self.NOTICE_HINT)

    def _local_vworld_date(self):
        for job in self.build_jobs()[:1]:
            version = theme.choose_version(theme.local_versions(job["folder"], job["version_regex"]))
            if version is not None:
                return version[1]
        return None

    def check_notice(self):
        label = getattr(self.dock_widget, "label_eco_notice", None)
        if label is None:
            return
        try:
            vworld_date = self._local_vworld_date() if self.source() == SOURCE_VWORLD else None
        except Exception as error:
            print(f"{self.LOG_TAG} 폴더 자료 날짜 확인 실패: {error}")
            vworld_date = None
        province = self.province_combo.currentData()
        sido_names = set(province[1]) | {province[0]}
        button = getattr(self.dock_widget, "btn_eco_notice_check", None)
        if button is not None:
            button.setEnabled(False)
        try:
            label.setStyleSheet(f"color: {self.COLOR_HINT};")
            label.setText("에코뱅크 최신 고시일 확인 중... (7초쯤)")
            rows = theme.run_without_freezing(fetch_ecobank_notices, ecobank_sido_code(sido_names))
        except Exception as error:
            print(f"{self.LOG_TAG} 에코뱅크 고시 확인 실패: {error}")
            label.setStyleSheet(f"color: {self.COLOR_WARN};")
            label.setText("에코뱅크 고시 확인 실패(인터넷 연결 확인)")
            return
        finally:
            if button is not None:
                button.setEnabled(True)
        notice = latest_notice(rows, sido_names)
        if vworld_date is None:
            text = (f"에코뱅크 최신 고시 {notice['date']}({notice['notice_no'] or notice['title']})"
                    if notice else "에코뱅크 고시 목록에서 이 시도를 찾지 못했습니다.")
            label.setStyleSheet(f"color: {self.COLOR_HINT};")
            label.setText(text)
            return
        text, latest = notice_message(vworld_date, notice)
        label.setStyleSheet(f"color: {self.COLOR_OK if latest else self.COLOR_WARN};")
        label.setText(text)
        print(f"{self.LOG_TAG} 고시 확인: " + re.sub(r"<[^>]+>", "", text))

    def _apply_job_legend(self, layer, job):
        field = grade_field(layer.fields().names())
        if field is None:
            print(f"{self.LOG_TAG} 등급 필드를 못 찾아 범례를 못 입혔습니다. 필드: {layer.fields().names()}")
            self._set_status("등급 필드를 못 찾아 범례를 못 입혔습니다(로그에 필드 목록).", self.COLOR_WARN)
            return
        numeric = layer.fields().field(field).isNumeric()
        layer.setRenderer(build_ecology_renderer(field, numeric))
        layer.triggerRepaint()


def setup_ecology_tab(iface, dock_widget):
    return EcologyController(iface, dock_widget)
