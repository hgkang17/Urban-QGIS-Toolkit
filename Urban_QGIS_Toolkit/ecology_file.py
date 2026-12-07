
import html
import json
import os
import re
import urllib.parse
import urllib.request

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsFillSymbol,
    QgsRendererCategory,
)

from . import continuous_theme_file as theme
from .boundary_file import boundary_job, build_city_boundary, latest_boundary_zip
from .farm_forest_file import FILL_ALPHA, FarmForestController

DATASET_ID = "20230915DS00004"
ITEM_NAME = "생태자연도"
ITEM_FOLDER = "01. 생태자연도"
CATEGORY_FOLDER = "05. 토지이용규제"
GROUP_SUFFIX = "생태자연도"

GRADE_FIELDS = ("eczmGr", "eczm_gr", "ECZM_GR", "GRADE")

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


def build_ecology_renderer(field_name):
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
    digits = re.findall(r"\d+", short_or_full or "")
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
    source = None
    for srs in (boundary_srs, source_srs):
        if srs is not None:
            srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    if source_srs is not None:
        union.Transform(osr.CoordinateTransformation(boundary_srs, source_srs))

    os.makedirs(output_folder, exist_ok=True)
    work_folder = os.path.join(output_folder, ".작업중")
    os.makedirs(work_folder, exist_ok=True)
    work_target = os.path.join(work_folder, stem + ".shp")
    result = gdal.VectorTranslate(
        work_target,
        shp_path,
        options=gdal.VectorTranslateOptions(
            format="ESRI Shapefile",
            clipSrc=union.ExportToWkt(),
            layerCreationOptions=["ENCODING=UTF-8"],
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


class EcologyController(FarmForestController):

    PREFIX = "eco"
    LOG_TAG = "[생태자연도]"

    def checkbox_names(self):
        return []

    def legend_text(self):
        return ecology_legend_html()

    def build_jobs(self, create=False):
        province = self.province_combo.currentData()
        _display, folder_names, theme_tokens, _cadastral_tokens, _district_key = province
        folder_label = folder_names[0]
        province_root = theme.resolve_province_folder(self._effective_root(), folder_names, create=create)
        category_folder = theme.resolve_child_folder(
            province_root, f"{CATEGORY_FOLDER}({folder_label})", create=create
        )
        folder = theme.resolve_child_folder(category_folder, ITEM_FOLDER, create=create)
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
            "city_folder": theme.district_folder(folder, city) if city else None,
            "boundary_root": self._effective_root(),
            "region": city or theme_tokens[-1],
            "top_group": f"●{folder_label} {city} {GROUP_SUFFIX}" if city else f"●{folder_label} {GROUP_SUFFIX}",
        }]

    def extra_jobs(self, jobs):
        if jobs and jobs[0]["city"] and not latest_boundary_zip(jobs[0]["boundary_root"]):
            return [boundary_job(jobs[0]["boundary_root"])]
        return []

    def _cut_city(self, job, shp_paths):
        boundary_path = os.path.join(job["city_folder"], f"{job['city']} 경계.gpkg")
        if not os.path.isfile(boundary_path):
            zip_path = latest_boundary_zip(job["boundary_root"])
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

    NOTICE_HINT = "[에코뱅크 고시일 확인]을 누르면 VWorld 자료 날짜와 비교합니다."

    def _bind_ui(self):
        super()._bind_ui()
        button = getattr(self.dock_widget, "btn_eco_notice_check", None)
        if button is not None:
            button.clicked.connect(self.check_notice)
        self.province_combo.currentIndexChanged.connect(self._reset_notice)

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
            vworld_date = self._local_vworld_date()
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
                    " · 폴더에 VWorld 자료 없음" if notice else "에코뱅크 고시 목록에서 이 시도를 찾지 못했습니다.")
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
        layer.setRenderer(build_ecology_renderer(field))
        layer.triggerRepaint()


def setup_ecology_tab(iface, dock_widget):
    return EcologyController(iface, dock_widget)
