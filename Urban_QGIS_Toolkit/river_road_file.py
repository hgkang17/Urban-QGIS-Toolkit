
import os
import re

from qgis.core import QgsSingleSymbolRenderer, QgsSymbol, QgsWkbTypes

from . import continuous_theme_file as theme
from .boundary_file import boundary_job, build_city_boundary, find_boundary_zip
from .dict_DB import UMD_dict
from .ecology_file import clip_by_boundary
from .farm_forest_file import (
    CATEGORY_FOLDER, FarmForestController, apply_legend, catalog_dataset_id, legend_line_html,
)

RIVER_LEGEND = (
    ("UJB100", "하천구역", (30, 110, 220)),
    ("UJB200", "하천예정지", (130, 175, 240)),
)
SMALL_RIVER_LEGEND = (
    ("UJC100", "소하천구역", (0, 165, 185)),
    ("UJC200", "소하천예정지", (140, 220, 225)),
)
_RIPARIAN_COLOR = (90, 185, 70)
RIPARIAN_LEGEND = (
    ("UMK100", "수변구역(한강)", _RIPARIAN_COLOR),
    ("UMU100", "수변구역(금강)", _RIPARIAN_COLOR),
    ("UMV100", "수변구역(낙동강)", _RIPARIAN_COLOR),
    ("UMW100", "수변구역(영산강·섬진강)", _RIPARIAN_COLOR),
)
_WATER_COLOR = (150, 80, 200)
WATER_LEGEND = (
    ("UMI100", "상수원보호구역", _WATER_COLOR),
    ("UMK200", "상수원보호구역(한강)", _WATER_COLOR),
    ("UMU200", "상수원보호구역(금강)", _WATER_COLOR),
    ("UMV200", "상수원보호구역(낙동강)", _WATER_COLOR),
    ("UMW200", "상수원보호구역(영산강·섬진강)", _WATER_COLOR),
)
_SETBACK_COLOR = (250, 175, 40)
ROAD_LEGEND = (
    ("UIA100", "도로구역", (215, 60, 50)),
    ("UIA200", "접도구역", _SETBACK_COLOR),
    ("UIB100", "접도구역(옛 고속국도법)", _SETBACK_COLOR),
)
OUTLINE_CODES = {code for code, _label, _color in ROAD_LEGEND}


def outline_only(legend):
    codes = [code for code, _label, _color in legend]
    return bool(codes) and all(code in OUTLINE_CODES for code in codes)

ZONE_NAMES = {
    "UJ201": "하천구역", "UJ301": "소하천구역",
    "UM730": "수변구역(한강)", "UM731": "수변구역(금강)", "UM732": "수변구역(낙동강)", "UM733": "수변구역(영산강·섬진강)",
    "UM710": "상수원보호구역", "UI101": "도로구역·접도구역",
}

RIVER_ZONES = (
    ("cb_river_river", "하천구역", "07. 하천구역", ("UJ201",), RIVER_LEGEND),
    ("cb_river_small", "소하천구역", "07. 하천구역", ("UJ301",), SMALL_RIVER_LEGEND),
    ("cb_river_water", "상수원보호구역", "18. 상수원보호구역", ("UM710",), WATER_LEGEND),
    ("cb_river_riparian", "수변구역", "08. 수변구역", ("UM730", "UM731", "UM732", "UM733"), RIPARIAN_LEGEND),
)
ROAD_ZONES = (
    ("cb_road_zone", "도로구역·접도구역", "06. 도로 용도구역", ("UI101",), ROAD_LEGEND),
)

TOPO_FOLDER = "●연속수치지형도"
ADDRESS_FOLDER = "●도로명주소 실폭도로"
BOUNDARY_CACHE_FOLDER = "●시군구 경계"

FILE_ITEMS = {
    "cb_river_wide": {
        "name": "실폭하천", "dataset_id": 30207, "scope": "nation",
        "vworld_regex": r"N3A_E0032111\.zip", "folder": (TOPO_FOLDER, "실폭하천"),
        "style": ("fill", (70, 150, 230, 255), 0.1),
    },
    "cb_road_wide": {
        "name": "실폭도로", "dataset_id": 30057, "scope": "province",
        "folder": (ADDRESS_FOLDER,),
        "style": ("fill", (175, 175, 175, 255), 0.1),
    },
    "cb_road_sidewalk": {
        "name": "인도", "dataset_id": 30221, "scope": "nation",
        "vworld_regex": r"N3L_A0033320\.zip", "folder": (TOPO_FOLDER, "인도"),
        "style": ("line", (225, 90, 150, 255), 0.4),
    },
}
ADDRESS_PREFIX = "(도로명주소)"


def zone_label(folder):
    return re.sub(r"^\d+\.\s*", "", folder)


def address_vworld_regex(tokens):
    token_pattern = "|".join(re.escape(token) for token in tokens)
    return re.escape(ADDRESS_PREFIX) + rf"실폭도로_(?:{token_pattern})\.zip"


def address_saved_regex(tokens):
    token_pattern = "|".join(re.escape(token) for token in tokens)
    return theme.local_version_regex(rf"도로명주소_실폭도로_(?:{token_pattern})\.zip", "")


def address_save_name(filename, base_date):
    return theme.labeled_filename(filename.replace(ADDRESS_PREFIX, "도로명주소_"), base_date)


def province_codes(sido_names):
    sido_names = set(sido_names)
    codes = set()
    for code, full_name in UMD_dict.items():
        if code[5:] != "00000" or code[2:5] == "000":
            continue
        if full_name.split(" ", 1)[0] in sido_names:
            codes.add(code[:5])
    return codes


def build_style_renderer(style):
    kind, (red, green, blue, alpha), width = style
    geometry = QgsWkbTypes.LineGeometry if kind == "line" else QgsWkbTypes.PolygonGeometry
    symbol = QgsSymbol.defaultSymbol(geometry)
    if kind == "line":
        symbol.symbolLayer(0).setColor(_qcolor(red, green, blue, alpha))
        symbol.symbolLayer(0).setWidth(width)
    else:
        layer = symbol.symbolLayer(0)
        layer.setFillColor(_qcolor(red, green, blue, alpha))
        layer.setStrokeColor(_qcolor(int(red * 0.6), int(green * 0.6), int(blue * 0.6), 255))
        layer.setStrokeWidth(width)
    return QgsSingleSymbolRenderer(symbol)


def _qcolor(red, green, blue, alpha):
    from qgis.PyQt.QtGui import QColor

    return QColor(red, green, blue, alpha)


def file_legend(checkbox):
    item = FILE_ITEMS[checkbox]
    return (("", item["name"], item["style"][1][:3]),)


class RiverRoadController(FarmForestController):

    ZONES = ()
    FILE_CHECKBOXES = ()
    API_BUTTONS = ()
    ITEM_LEGENDS = {}
    GROUP_SUFFIX = ""

    def _bind_ui(self):
        super()._bind_ui()
        for button_name, target in self.API_BUTTONS:
            button = getattr(self.dock_widget, button_name)
            button.clicked.connect(lambda _checked=False, value=target: self.load_api(value))

    def checkbox_names(self):
        return [zone[0] for zone in self.ZONES] + list(self.FILE_CHECKBOXES)

    def item_legend_texts(self):
        return {
            f"label_{checkbox[3:]}_legend": legend_line_html(legend, outline_only=outline_only(legend))
            for checkbox, legend in self.ITEM_LEGENDS.items()
        }

    def layer_name(self, job, base_date):
        return f"{job['layer_label']} {job['region']} ({base_date})"

    def _apply_job_legend(self, layer, job):
        if job.get("style"):
            layer.setRenderer(build_style_renderer(job["style"]))
            layer.triggerRepaint()
        else:
            apply_legend(layer, job["legend"], outline_only=outline_only(job["legend"]))

    def build_jobs(self, create=False):
        province = self.province_combo.currentData()
        crs = self.crs_combo.currentData() or "5174"
        _display, folder_names, theme_tokens, _cadastral_tokens, _district_key = province
        folder_label = folder_names[0]
        short = folder_names[-1]
        root = self._effective_root()
        city = self._selected_city()
        codes = theme.district_codes(city, set(folder_names) | set(theme_tokens)) if city else set()
        city = city if codes else None
        top_group = f"●{folder_label} {city} {self.GROUP_SUFFIX}" if city else f"●{folder_label} {self.GROUP_SUFFIX}"
        common = {"root": root, "province_key": province[0], "top_group": top_group, "boundary_root": root}

        jobs = []
        for checkbox_name in self.FILE_CHECKBOXES:
            if not self.checkboxes[checkbox_name].isChecked():
                continue
            item = FILE_ITEMS[checkbox_name]
            folder = os.path.join(root, *item["folder"])
            if create:
                os.makedirs(folder, exist_ok=True)
            if item["scope"] == "province":
                regex = address_vworld_regex(theme_tokens)
                version_regex = address_saved_regex(theme_tokens)
                save_name_builder = address_save_name
                job_city, job_codes = city, codes
            else:
                regex = item["vworld_regex"]
                version_regex = theme.local_version_regex(regex, item["name"])
                save_name_builder = None
                job_city, job_codes = (city, codes) if city else (
                    "전체", province_codes(set(folder_names) | set(theme_tokens)))
            region = city or short
            jobs.append(dict(
                common,
                name=item["name"],
                label=f"{item['name']} ({city or short})",
                layer_label=item["name"],
                dataset_id=str(item["dataset_id"]),
                regex=regex,
                version_regex=version_regex,
                save_name_builder=save_name_builder,
                folder=folder,
                style=item["style"],
                kind="file",
                city=job_city,
                city_codes=job_codes,
                city_label=f"{short} {job_city}" if job_city else None,
                city_folder=theme.district_folder(folder, job_city, folder_names) if job_city else None,
                legacy_city_folder=theme.legacy_district_folder(folder, f"{short} {job_city}") if job_city else None,
                region=region,
            ))

        province_root = theme.resolve_province_folder(root, folder_names, create=create)
        category_folder = theme.resolve_child_folder(province_root, f"{CATEGORY_FOLDER}({folder_label})", create=create)
        for checkbox_name, display, item_folder, file_codes, legend in self.ZONES:
            if not self.checkboxes[checkbox_name].isChecked():
                continue
            folder = theme.resolve_child_folder(category_folder, item_folder, create=create)
            label = zone_label(item_folder)
            for code in file_codes:
                regex = theme.theme_filename_regex(code, crs, theme_tokens)
                jobs.append(dict(
                    common,
                    name=label,
                    label=f"{ZONE_NAMES.get(code, display)} {code}" + (f" ({city})" if city else ""),
                    layer_label=ZONE_NAMES.get(code, display),
                    dataset_id=catalog_dataset_id(item_folder, code),
                    regex=regex,
                    version_regex=theme.local_version_regex(regex, label),
                    folder=folder,
                    code=code,
                    legend=legend,
                    kind="zone",
                    optional=len(file_codes) > 1,
                    city=city,
                    city_codes=codes,
                    city_folder=theme.district_folder(folder, city, folder_names) if city else None,
                    legacy_city_folder=theme.legacy_district_folder(folder, city) if city else None,
                    region=city or theme_tokens[0],
                ))
        return jobs

    def extra_jobs(self, jobs):
        needs = any(job.get("kind") == "file" and job.get("city") for job in jobs)
        if needs and not find_boundary_zip(jobs[0]["boundary_root"]):
            return [boundary_job(jobs[0]["boundary_root"])]
        return []

    def _cut_city(self, job, shp_paths):
        if job.get("kind") != "file":
            return super()._cut_city(job, shp_paths)
        cache = os.path.join(job["boundary_root"], BOUNDARY_CACHE_FOLDER)
        boundary_path = os.path.join(cache, f"{job['city_label']} 경계.gpkg")
        if not os.path.isfile(boundary_path):
            zip_path = find_boundary_zip(job["boundary_root"])
            if zip_path is None:
                raise RuntimeError("시군구 경계 자료(법정구역정보)가 없습니다. [다운로드·불러오기]로 받아 주세요.")
            self._set_status(f"{job['city_label']} 경계 만드는 중(법정구역정보)...")
            theme.run_without_freezing(build_city_boundary, zip_path, job["city_codes"], boundary_path)
        clipped = []
        for index, shp_path in enumerate(shp_paths, 1):
            self._set_status(f"{job['label']} · {job['city_label']} 경계로 자르는 중... ({index}/{len(shp_paths)})")
            path = theme.run_without_freezing(
                clip_by_boundary, shp_path, job["city_folder"], job["city"], boundary_path
            )
            if path:
                clipped.append(path)
        return clipped

    def load_api(self, target_value):
        from .Kras_api_file import show_map_Vworld_2Dapi

        self._set_status(f"{target_value}: 현재 화면 범위를 VWorld API 로 불러오는 중...")
        layer = show_map_Vworld_2Dapi(self.iface, target_value, self.dock_widget)
        if layer is not None:
            self._set_status(f"{target_value} 불러옴 · 현재 화면 범위 {layer.featureCount():,}건", self.COLOR_OK)
        else:
            self._set_status(f"{target_value}: 불러온 자료가 없습니다(인증키·화면 범위 확인).", self.COLOR_WARN)


class RiverController(RiverRoadController):
    PREFIX = "river"
    LOG_TAG = "[하천수변]"
    TITLE = "하천수변"
    GROUP_SUFFIX = "하천수변"
    ZONES = RIVER_ZONES
    FILE_CHECKBOXES = ("cb_river_wide",)
    ITEM_LEGENDS = {
        "cb_river_river": RIVER_LEGEND,
        "cb_river_small": SMALL_RIVER_LEGEND,
        "cb_river_riparian": (("", "수변구역", _RIPARIAN_COLOR),),
        "cb_river_water": (("", "상수원보호구역", _WATER_COLOR),),
        "cb_river_wide": file_legend("cb_river_wide"),
    }


class RoadController(RiverRoadController):
    PREFIX = "road"
    LOG_TAG = "[도로]"
    TITLE = "도로"
    GROUP_SUFFIX = "도로"
    ZONES = ROAD_ZONES
    FILE_CHECKBOXES = ("cb_road_wide", "cb_road_sidewalk")
    API_BUTTONS = (
        ("btn_road_api_center", "도로중심선"),
        ("btn_road_api_link", "교통링크"),
        ("btn_road_api_node", "교통노드"),
    )
    ITEM_LEGENDS = {
        "cb_road_zone": ROAD_LEGEND[:2],
        "cb_road_wide": file_legend("cb_road_wide"),
        "cb_road_sidewalk": file_legend("cb_road_sidewalk"),
    }


def setup_river_tab(iface, dock_widget):
    return RiverController(iface, dock_widget)


def setup_road_tab(iface, dock_widget):
    return RoadController(iface, dock_widget)
