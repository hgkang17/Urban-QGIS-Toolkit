
import os
import re
import threading

from qgis.core import QgsProject, QgsVectorLayer
from qgis.PyQt import QtCore, QtGui, QtWidgets

from . import download_registry as registry
from .elevation_analysis_file import (
    DEFAULT_DATA_FOLDER_NAME,
    DISTRICTS,
    ElevationAnalysisController,
    connect_home_path_placeholder,
    connect_project_location_changed,
    browse_start_folder,
    default_data_root,
    disconnect_project_location_changed,
    project_home_or_desktop,
)
from .dict_DB import UMD_dict
from .mnum_symbol import apply_mnum_symbol_to_layer, has_mnum_field
from .utils import check_playwright_installed
from . import download_toggle
from .download_toggle import DownloadToggle, lock_widgets
from .vworld_login import cancel_download_task, vworld_download_matching_file
from .download_progress_file import DownloadWatcher
from .wheel_guard import block_wheel


PROVINCES = (
    ("서울특별시", ("서울특별시", "서울"), ("서울",), ("서울",), "서울"),
    ("부산광역시", ("부산광역시", "부산"), ("부산",), ("부산",), "부산"),
    ("대구광역시", ("대구광역시", "대구"), ("대구",), ("대구",), "대구"),
    ("인천광역시", ("인천광역시", "인천"), ("인천",), ("인천",), "인천"),
    ("광주광역시", ("광주광역시", "광주"), ("전남광주통합특별시", "광주"), ("전남광주", "광주"), "광주"),
    ("대전광역시", ("대전광역시", "대전"), ("대전",), ("대전",), "대전"),
    ("울산광역시", ("울산광역시", "울산"), ("울산",), ("울산",), "울산"),
    ("세종특별자치시", ("세종특별자치시", "세종"), ("세종",), ("세종",), "세종"),
    ("경기도", ("경기도", "경기"), ("경기",), ("경기",), "경기"),
    ("강원특별자치도", ("강원특별자치도", "강원도", "강원"), ("강원특별자치도", "강원"), ("강원특별자치도", "강원"), "강원"),
    ("충청북도", ("충청북도", "충북"), ("충북",), ("충북",), "충북"),
    ("충청남도", ("충청남도", "충남"), ("충남",), ("충남",), "충남"),
    ("전북특별자치도", ("전북특별자치도", "전라북도", "전북"), ("전북특별자치도", "전북"), ("전북특별자치도", "전북"), "전북"),
    ("전라남도", ("전라남도", "전남"), ("전남광주통합특별시", "전남"), ("전남광주", "전남"), "전남"),
    ("경상북도", ("경상북도", "경북"), ("경북",), ("경북",), "경북"),
    ("경상남도", ("경상남도", "경남"), ("경남",), ("경남",), "경남"),
    ("제주특별자치도", ("제주특별자치도", "제주"), ("제주",), ("제주",), "제주"),
)

CATALOG = (
    ("01. 용도지역", (
        ("01. 도시지역", (("UQ111", 30300),)),
        ("02. 관리지역", (("UQ112", 30291),)),
        ("03. 농림지역", (("UQ113", 30297),)),
        ("04. 자연환경보호지역", (("UQ114", 30310),)),
    )),
    ("02. 용도지구", (
        ("01. 경관지구", (("UQ121", 30287),)),
        ("02. 고도지구", (("UQ123", 30288),)),
        ("03. 방화지구", (("UQ124", 30305),)),
        ("04. 방재지구", (("UQ125", 30304),)),
        ("05. 보호지구", (("UQ126", 30307),)),
        ("06. 취락지구", (("UQ128", 30311),)),
        ("07. 개발진흥지구", (("UQ129", 30286),)),
        ("08. 특정용도제한지구", (("UQ130", 30312),)),
        ("09. 복합용도지구", (("UQ132", 30453),)),
    )),
    ("03. 구역", (
        ("01. 국토계획", (("UQ141", 30293),)),
        ("02. 도시개발", (("UD901", 30333),)),
        ("03. 공공주택", (("UD620", 30272),)),
        ("04. 산업단지", (("UH101", 30358),)),
        ("05. 물류단지", (("UH511", 30344),)),
        ("06. 정비구역", (("UD602", 30335),)),
        ("07. 지역개발", (("UB950", 30423),)),
        ("08. 택지개발", (("UD301", 30435),)),
        ("09. 지역특구", ()),
        ("10. 수도권정비권역", (("UB101", 30420),)),
    )),
    ("04. 도시계획시설", (
        ("01. 방재시설", (("UQ165", 30303),)),
        ("02. 보건위생시설", (("UQ166", 30306),)),
        ("03. 환경기초시설", (("UQ167", 30313),)),
        ("04. 교통시설", (("UQ161", 30292),)),
        ("05. 공간시설", (("UQ162", 30289),)),
        ("06. 유통공급시설", (("UQ163", 30309),)),
        ("07. 공공문화체육시설", (("UQ164", 30290),)),
    )),
    ("05. 토지이용규제", (
        ("01. 생태자연도", ()),
        ("02. 국토환경성평가지도", ()),
        ("03. 농지", (("UE101", 30325),)),
        ("04. 산지", (("UF801", 30362), ("UF811", 30361))),
        ("05. 학교환경위생", (("UO101", 30442),)),
        ("06. 도로 용도구역", (("UI101", 30331),)),
        ("07. 하천구역", (("UJ201", 30441), ("UJ301", 30369))),
        ("08. 수변구역", (("UM730", 30443), ("UM731", 30314), ("UM732", 30320), ("UM733", 30387))),
        ("09. 문화재", (
            ("UO301", 30342), ("ZH002", 30265), ("ZI002", 30260), ("ZO002", 30266),
            ("ZN002", 30268), ("ZE002", 30279), ("ZC002", 30326), ("ZF002", 30329), ("ZB002", 30349),
        )),
        ("10. 산림", (("UF151", 30355), ("UF141", 30356))),
        ("11. 농어촌 농업", (("UE301", 30321), ("UE000", 30323))),
        ("12. 초지", (("UF401", 30430),)),
        ("13. 사방지", (("UF301", 30350),)),
        ("14. 온천", (("UJ401", 30388),)),
        ("15. 비행", (("UI701", 30444), ("UI702", 30275))),
        ("16. 자연재해", (("UP201", 30396), ("UP401", 30315))),
        ("17. 폐기물 환경", (("UM501", 30439),)),
        ("18. 상수원보호구역", (("UM710", 30372),)),
    )),
)

CODE_LAYER_LABELS = {
    "UJ201": "하천구역",
    "UJ301": "소하천구역",
    "UM730": "수변구역(한강)",
    "UM731": "수변구역(금강)",
    "UM732": "수변구역(낙동강)",
    "UM733": "수변구역(영산강·섬진강)",
}


def layer_display_name(stem):
    match = re.match(r"LSMD_CONT_([A-Z0-9]+)_", stem)
    label = CODE_LAYER_LABELS.get(match.group(1)) if match else None
    if not label:
        return stem
    return re.sub(r"\((?![\d.]+\))[^()]*\)", f"({label})", stem, count=1)


CADASTRAL_FOLDER_SUFFIX = "연속지적도"
CADASTRAL_DATASETS = {"5174": 30564, "5186": 30563}

ORDINANCE_PROVINCE = {
    "ZH002": "경기", "ZI002": "강원", "ZO002": "경남", "ZN002": "경북",
    "ZE002": "광주", "ZC002": "대구", "ZF002": "대전", "ZB002": "부산",
}

CATEGORY_DRAW_ORDER = ("토지이용규제", "연속지적도", "구역", "용도지구", "도시계획시설", "용도지역")


def category_draw_rank(group_name):
    name = re.sub(r"^\d+\.\s*", "", group_name or "")
    for rank, key in enumerate(CATEGORY_DRAW_ORDER):
        if name.startswith(key):
            return rank
    return len(CATEGORY_DRAW_ORDER)


def group_display_name(folder_name):
    return re.sub(r"^\d+\.\s*", "", folder_name or "")


def category_group(top_group, name):
    existing = top_group.findGroup(name)
    if existing is not None:
        return existing
    for child in top_group.children():
        if child.name() != name and group_display_name(child.name()) == name:
            child.setName(name)
            return child
    rank = category_draw_rank(name)
    children = top_group.children()
    index = next(
        (i for i, child in enumerate(children) if category_draw_rank(child.name()) > rank),
        len(children),
    )
    return top_group.insertGroup(index, name)


def sort_category_groups(top_group):
    desired = sorted(top_group.children(), key=lambda node: category_draw_rank(node.name()))
    for index, node in enumerate(desired):
        if top_group.children()[index] is node:
            continue
        clone = node.clone()
        top_group.insertChildNode(index, clone)
        top_group.removeChildNode(node)


def theme_filename_regex(code, crs, tokens):
    token_pattern = "|".join(re.escape(token) for token in tokens)
    crs_part = "_5174" if crs == "5174" else ""
    return rf"LSMD_CONT_{re.escape(code)}{crs_part}_(?:{token_pattern})\.zip"


def cadastral_filename_regex(crs, tokens, district):
    token_pattern = "|".join(re.escape(token) for token in tokens)
    district_name = re.sub(r"\s+", "_", district.strip())
    district_part = re.escape(district_name)
    crs_part = "_5174" if crs == "5174" else ""
    if any(district_name.startswith(token) for token in tokens):
        return rf"LSMD_CONT_LDREG{crs_part}_(?:(?:{token_pattern})_)?{district_part}\.zip"
    return rf"LSMD_CONT_LDREG{crs_part}_(?:{token_pattern})_{district_part}\.zip"


def labeled_filename(filename, base_date, label=""):
    stem, extension = os.path.splitext(filename)
    date_text = short_date(base_date)
    if label:
        stem += f"({label})"
    if date_text:
        stem += f"({date_text})"
    return stem + extension


DATE_IN_NAME = r"\d{2}\.\d{2}(?:\.\d{2})?|\d{6}|\d{4}"


def local_version_regex(vworld_regex, label):
    assert vworld_regex.endswith(r"\.zip")
    base = vworld_regex[: -len(r"\.zip")]
    label_part = re.escape(f"({label})") if label else ""
    return base + label_part + rf"\(({DATE_IN_NAME})\)(?:\.zip)?"


def date_key(date_text):
    text = date_text or ""
    if text.isdigit() and len(text) in (4, 6):
        return tuple(int(text[index:index + 2]) for index in range(0, len(text), 2))
    parts = re.findall(r"\d+", text)
    if parts and len(parts[0]) == 4:
        parts[0] = parts[0][-2:]
    return tuple(int(part) for part in parts)


def is_newer(remote, local):
    if not remote:
        return False
    if not local:
        return True
    remote_key, local_key = date_key(remote), date_key(local)
    size = min(len(remote_key), len(local_key))
    return remote_key[:size] > local_key[:size]


def same_version(remote, local):
    if not remote or not local:
        return False
    remote_key, local_key = date_key(remote), date_key(local)
    size = min(len(remote_key), len(local_key))
    return remote_key[:size] == local_key[:size]


def short_date(base_date):
    digits = re.findall(r"\d+", base_date or "")
    if len(digits) < 2:
        return ""
    return digits[0][-2:] + "".join(part.zfill(2) for part in digits[1:])


def local_versions(folder, version_regex):
    if not os.path.isdir(folder):
        return []
    pattern = re.compile(version_regex)
    found = {}
    for name in os.listdir(folder):
        match = pattern.fullmatch(name)
        if not match:
            continue
        date_text = match.group(1)
        stem = name[:-4] if name.lower().endswith(".zip") else name
        found.setdefault(date_text, os.path.join(folder, stem + ".zip"))
    return sorted(
        ((date_key(text), text, path) for text, path in found.items()),
        reverse=True,
    )


def choose_version(versions, as_of=None):
    if as_of is None:
        return versions[0] if versions else None
    limit = date_key(as_of)
    for version in versions:
        if version[0] <= limit:
            return version
    return None


def prepare_shapefiles(zip_path):
    folder = os.path.splitext(zip_path)[0]
    new_stem = os.path.basename(folder)
    from .vworld_login import INSTALLER_ZIP_MESSAGE, installer_only_zip
    if os.path.isfile(zip_path) and installer_only_zip(zip_path):
        raise RuntimeError(f"{os.path.basename(zip_path)}: {INSTALLER_ZIP_MESSAGE} (이 ZIP 은 지우고 다시 넣어 주세요)")
    if not os.path.isdir(folder):
        if not os.path.isfile(zip_path):
            return []
        ElevationAnalysisController._extract_zip_safely(zip_path, folder)

    shapefiles = []
    for current_root, _, filenames in os.walk(folder):
        for filename in filenames:
            if filename.lower().endswith(".shp"):
                shapefiles.append(os.path.join(current_root, filename))
    shapefiles.sort()

    renamed = []
    for shp_path in shapefiles:
        directory = os.path.dirname(shp_path)
        old_stem = os.path.splitext(os.path.basename(shp_path))[0]
        if old_stem == new_stem or old_stem.startswith(new_stem + "_"):
            renamed.append(shp_path)
            continue
        target_stem = new_stem if len(shapefiles) == 1 else f"{new_stem}_{old_stem}"
        for sidecar in os.listdir(directory):
            sidecar_stem, sidecar_ext = os.path.splitext(sidecar)
            if sidecar_stem.casefold() == old_stem.casefold():
                os.replace(
                    os.path.join(directory, sidecar),
                    os.path.join(directory, target_stem + sidecar_ext.lower()),
                )
        renamed.append(os.path.join(directory, target_stem + ".shp"))
    return renamed


def run_without_freezing(function, *args):
    outcome = {}

    def work():
        try:
            outcome["value"] = function(*args)
        except Exception as error:
            outcome["error"] = error

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    while thread.is_alive():
        QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
        thread.join(0.03)
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def _catalog_names():
    names = set()
    for category, items in CATALOG:
        names.add(group_display_name(category))
        names.update(group_display_name(item) for item, _datasets in items)
    return names


def resolve_child_folder(parent, default_name, create=True):
    number_match = re.match(r"^(\d+\.)", default_name)
    if number_match and os.path.isdir(parent):
        exact = os.path.join(parent, default_name)
        if os.path.isdir(exact):
            return exact
        bare = group_display_name(default_name)
        folders = [name for name in sorted(os.listdir(parent)) if os.path.isdir(os.path.join(parent, name))]
        for name in folders:
            if group_display_name(name) == bare:
                return os.path.join(parent, name)
        prefix = number_match.group(1)

        def base(name):
            return re.sub(r"\(.*\)$", "", group_display_name(name)).strip()

        others = _catalog_names() - {base(default_name)}
        for name in folders:
            if name.startswith(prefix) and base(name) not in others:
                return os.path.join(parent, name)
    path = os.path.join(parent, default_name)
    if create:
        os.makedirs(path, exist_ok=True)
    return path


def resolve_province_folder(root, folder_names, create=True, suffix="연속주제도"):
    for name in folder_names:
        path = os.path.join(root, f"●{name} {suffix}")
        if os.path.isdir(path):
            return path
    path = os.path.join(root, f"●{folder_names[0]} {suffix}")
    if create:
        os.makedirs(path, exist_ok=True)
    return path


def resolve_cadastral_folder(root, folder_names, district, create=True):
    city = district.split(" ", 1)[0]
    mark = re.compile("_" + re.escape(district.replace(" ", "_")) + r"(?=[_(.]|$)")

    def has_district(folder):
        try:
            return any(mark.search(name) for name in os.listdir(folder))
        except OSError:
            return False

    new_path = os.path.join(root, f"●{folder_names[0]} {city} {CADASTRAL_FOLDER_SUFFIX}")
    for name in folder_names:
        path = os.path.join(root, f"●{name} {city} {CADASTRAL_FOLDER_SUFFIX}")
        if os.path.isdir(path):
            new_path = path
            break
    old_path = resolve_province_folder(root, folder_names, create=False, suffix=CADASTRAL_FOLDER_SUFFIX)
    if not has_district(new_path) and has_district(old_path):
        return old_path
    if create:
        os.makedirs(new_path, exist_ok=True)
    return new_path


ALL_DISTRICTS = "시도 전체"
DISTRICT_SUBFOLDER = "시군구"
DISTRICT_CODE_FIELD = "COL_ADM_SE"


def province_cities(district_key):
    cities = []
    for name in DISTRICTS.get(district_key, []):
        city = name.split(" ", 1)[0]
        if city not in cities:
            cities.append(city)
    return cities


CADASTRAL_DISTRICT_SPLITS = {
    ("경기", "화성시"): ("화성시 동탄구", "화성시 만세구", "화성시 병점구", "화성시 효행구"),
}
CADASTRAL_DISTRICT_OVERRIDES = {
    "인천": ("강화군", "검단구", "계양구", "남동구", "미추홀구", "부평구",
             "서해구", "연수구", "영종구", "옹진군", "제물포구"),
}


def cadastral_district_names(district_key):
    if district_key in CADASTRAL_DISTRICT_OVERRIDES:
        return list(CADASTRAL_DISTRICT_OVERRIDES[district_key])
    names = []
    for name in DISTRICTS.get(district_key, []):
        names.extend(CADASTRAL_DISTRICT_SPLITS.get((district_key, name), (name,)))
    return names


def province_can_split(province):
    return bool(province) and not province[0].endswith("시")


def district_codes(city, sido_names):
    sido_names = set(sido_names)
    codes = set()
    for code, full_name in UMD_dict.items():
        if code[5:] != "00000" or code[2:5] == "000":
            continue
        parts = full_name.split(" ", 1)
        if len(parts) < 2 or parts[0] not in sido_names:
            continue
        if parts[1] == city or parts[1].startswith(city + " "):
            codes.add(code[:5])
    return codes


def district_filename_stem(stem, city):
    return re.sub(r"^([^()]*)", lambda m: f"{m.group(1)}_{city}", stem, count=1)


def district_folder(item_folder, city, province_names=()):
    top = os.path.normpath(item_folder)
    while not os.path.basename(top).startswith("●"):
        parent = os.path.dirname(top)
        if parent == top:
            return legacy_district_folder(item_folder, city)
        top = parent
    name = os.path.basename(top)[1:]
    region = city if city and city != "전체" else ""
    province = next((p for p in province_names if name.startswith(p + " ")), None)
    if province:
        rest = name[len(province) + 1:]
        new_name = " ".join(part for part in (province, region, rest) if part)
    else:
        lead = province_names[0] if province_names else ""
        new_name = " ".join(part for part in (lead, region, name) if part)
    relative = os.path.relpath(os.path.normpath(item_folder), top)
    return os.path.normpath(os.path.join(os.path.dirname(top), "●" + new_name, relative))


def legacy_district_folder(item_folder, city):
    return os.path.join(item_folder, DISTRICT_SUBFOLDER, city)


def district_filter(field_names, codes):
    code_list = ", ".join(f"'{code}'" for code in sorted(codes))
    upper = {name.upper(): name for name in field_names}
    if DISTRICT_CODE_FIELD in upper:
        return f'"{upper[DISTRICT_CODE_FIELD]}" IN ({code_list})'
    if "MNUM" in upper:
        return f'SUBSTR("{upper["MNUM"]}", 8, 5) IN ({code_list})'
    return None


def extract_district(shp_path, output_folder, city, codes):
    from osgeo import gdal, ogr

    stem = district_filename_stem(os.path.splitext(os.path.basename(shp_path))[0], city)
    target = os.path.join(output_folder, stem + ".shp")
    empty_marker = os.path.join(output_folder, stem + ".없음")
    if os.path.isfile(target):
        return target
    if os.path.isfile(empty_marker):
        return None

    source = ogr.Open(shp_path)
    if source is None:
        raise RuntimeError(f"SHP를 열 수 없습니다: {shp_path}")
    definition = source.GetLayer(0).GetLayerDefn()
    field_names = [definition.GetFieldDefn(i).GetName() for i in range(definition.GetFieldCount())]
    source = None
    encoding = "UTF-8"
    if any(len(name.encode("utf-8", "surrogatepass")) > 10 for name in field_names):
        encoding = "CP949"
    where = district_filter(field_names, codes)
    if where is None:
        raise RuntimeError(f"시군구 코드 필드({DISTRICT_CODE_FIELD}·MNUM)가 없어 자를 수 없습니다")

    os.makedirs(output_folder, exist_ok=True)
    work_folder = os.path.join(output_folder, ".작업중")
    os.makedirs(work_folder, exist_ok=True)
    work_target = os.path.join(work_folder, stem + ".shp")
    result = gdal.VectorTranslate(
        work_target,
        shp_path,
        options=gdal.VectorTranslateOptions(
            format="ESRI Shapefile",
            where=where,
            layerCreationOptions=[f"ENCODING={encoding}"],
        ),
    )
    if result is None:
        raise RuntimeError(gdal.GetLastErrorMsg() or "시군 자르기 실패")
    count = result.GetLayer(0).GetFeatureCount()
    result = None

    produced = [name for name in os.listdir(work_folder)
                if os.path.splitext(name)[0].casefold() == stem.casefold()]
    if count == 0:
        for name in produced:
            os.remove(os.path.join(work_folder, name))
        with open(empty_marker, "w", encoding="utf-8") as marker:
            marker.write(f"{os.path.basename(shp_path)} 에 {city} 자료가 없습니다.\n")
        return None
    for name in produced:
        os.replace(os.path.join(work_folder, name), os.path.join(output_folder, name))
    try:
        os.rmdir(work_folder)
    except OSError:
        pass
    return target


def extract_district_files(shp_paths, output_folder, city, codes):
    extracted = []
    for shp_path in shp_paths:
        path = extract_district(shp_path, output_folder, city, codes)
        if path:
            extracted.append(path)
    return extracted


def vworld_ready(iface, dock_widget, root):
    if not os.path.isdir(root) and os.path.basename(root) == DEFAULT_DATA_FOLDER_NAME and os.path.isdir(
        os.path.dirname(root)
    ):
        os.makedirs(root, exist_ok=True)
    if not os.path.isdir(root):
        QtWidgets.QMessageBox.warning(dock_widget, "저장 폴더 확인", f"폴더가 없습니다:\n{root}")
        return False
    if not check_playwright_installed(iface):
        return False
    from .vworld_login import ensure_vworld_login

    logged_in, reason = ensure_vworld_login(dock_widget)
    if not logged_in:
        QtWidgets.QMessageBox.warning(
            dock_widget,
            "브이월드 로그인 필요",
            f"설정 탭에서 브이월드 로그인을 먼저 해 주세요.\n({reason})",
        )
        return False
    return True


REGISTRY_KIND = "연속주제도"


def legacy_data_roots():
    return [project_home_or_desktop()]


def city_versions(job):
    city = job.get("city")
    folders = [folder for folder in (job.get("city_folder"), job.get("legacy_city_folder"))
               if folder and os.path.isdir(folder)]
    if not city or not folders:
        return []
    pattern = re.compile(job["version_regex"])
    found = {}
    for folder in folders:
        for name in os.listdir(folder):
            stem, extension = os.path.splitext(name)
            if extension.lower() not in (".shp", ".없음"):
                continue
            original = stem.replace(f"_{city}", "", 1)
            match = pattern.match(original)
            if not match:
                continue
            paths = found.setdefault(match.group(1), [])
            if extension.lower() == ".shp":
                paths.append(os.path.join(folder, name))
    return sorted(((date_key(text), text, sorted(paths)) for text, paths in found.items()), reverse=True)


def newest_local_date(job):
    dates = [versions[0] for versions in (local_versions(job["folder"], job["version_regex"]),
                                          city_versions(job)) if versions]
    return max(dates, key=lambda version: version[0])[1] if dates else None


def local_source(job, as_of=None):
    version = choose_version(local_versions(job["folder"], job["version_regex"]), as_of)
    if version is not None:
        return "zip", version[1], version[2]
    city_version = choose_version(city_versions(job), as_of) if job.get("city") else None
    if city_version is not None:
        return "city", city_version[1], city_version[2]
    return None


def object_particle(word):
    last = word[-1:] if word else ""
    if not ("가" <= last <= "힣"):
        return "을(를)"
    return "을" if (ord(last) - 0xAC00) % 28 else "를"


def offer_existing_data(parent, kind, key, current_root, jobs_at, what,
                        extra=None, allow_update=True, new_text="현재 폴더에 새로 받기", city=None, for_load=False):
    current_jobs = jobs_at(current_root)
    missing = [index for index, job in enumerate(current_jobs) if not newest_local_date(job)]
    if not current_jobs or not missing:
        return registry.NEW, None

    def fills_missing(root):
        jobs = jobs_at(root)
        return any(index < len(jobs) and newest_local_date(jobs[index]) for index in missing)

    def summary(root):
        jobs = jobs_at(root)
        dates = [date for date in (newest_local_date(job) for job in jobs) if date]
        newest = max(dates, key=date_key) if dates else None
        return len(dates), len(jobs), newest

    candidates = registry.other_locations(
        kind, key, current_root, lambda root: summary(root)[0] > 0,
        extra=legacy_data_roots() if extra is None else extra,
    )
    candidates = [root for root in candidates if fills_missing(root)]
    if not candidates:
        return registry.NEW, None
    rows = []
    for root in candidates:
        found, total, newest = summary(root)
        if total <= 1:
            rows.append((root, f"최신 기준일 {newest}"))
        elif found == total:
            rows.append((root, f"최신 기준일 {newest} · 받을 자료 {total}개 모두 있음"))
        else:
            rows.append((root, f"최신 기준일 {newest} · 받을 자료 {total}개 중 {found}개만 있음"))
    where = f"{candidates[0]} 폴더에" if len(candidates) == 1 else "아래 폴더에"
    if city and for_load:
        how = f"{city}{object_particle(city)} 잘라 불러올까요?"
    elif city:
        how = f"{city}{object_particle(city)} 잘라 불러올 수 있습니다. 어떻게 할까요?"
    elif for_load:
        how = "그 폴더 자료를 불러올까요?"
    else:
        how = "그 폴더 자료를 그대로 불러올 수 있습니다. 어떻게 할까요?"
    message = f"{where} {what} 자료가 있습니다.\n{how}"
    del allow_update
    new_text = None if for_load else "VWorld에서 새로 받기"
    new_tip = None if for_load else "아래 폴더는 쓰지 않고 지금 저장 폴더에 VWorld 에서 새로 받습니다(로그인 필요)."
    city_text = f"{city} 불러오기" if city else None
    return registry.ask_reuse(parent, "받아 둔 자료가 있습니다", message, rows,
                              allow_update=False, new_text=new_text, city_text=city_text, new_tip=new_tip,
                              show_load=not city, compact=True, load_text="불러오기")


class ContinuousThemeController(QtCore.QObject):

    ROLE_JOB = QtCore.Qt.ItemDataRole.UserRole
    COLOR_HINT = "#555d6d"
    COLOR_OK = "#167d48"
    COLOR_UPDATE = "#c0392b"

    def __init__(self, iface, dock_widget):
        super().__init__(dock_widget)
        self.iface = iface
        self.dock_widget = dock_widget
        self._jobs = []
        self._results = []
        self._total = 0
        self._mode = None
        self._cancel_requested = False
        self._cancelled_count = 0
        self._root_override = None
        self._only_missing = False
        self._local_jobs = []
        self._update_labels = []
        self._bind_ui()

    def _bind_ui(self):
        dock = self.dock_widget
        self.province_combo = dock.combo_theme_province
        self.crs_combo = dock.combo_theme_crs
        self.root_edit = dock.input_theme_root
        self.root_browse = dock.btn_theme_root_browse
        self.district_combo = dock.combo_theme_district
        self.tree = dock.tree_theme_items
        self.check_toggle_button = dock.btn_theme_check_toggle
        self.expand_toggle_button = dock.btn_theme_expand_toggle
        self.load_date_combo = dock.combo_theme_load_date
        self.load_checkbox = dock.cb_theme_load_qgis
        self.check_button = dock.btn_theme_check_update
        self.download_button = dock.btn_theme_download
        self.load_button = getattr(dock, "btn_theme_load", None)
        self.progress = dock.progress_theme
        self.status = dock.label_theme_status
        self._watcher = DownloadWatcher(None, self.status.setText, self.progress.setValue)

        self.province_combo.clear()
        for province in PROVINCES:
            self.province_combo.addItem(province[0], province)
        self.province_combo.setCurrentIndex(max(0, self.province_combo.findText("경기도")))
        self.crs_combo.clear()
        for code, full_name in (("5174", "Bessel 중부원점 (EPSG:5174)"), ("5186", "GRS80 중부원점 (EPSG:5186)")):
            self.crs_combo.addItem(code, code)
            self.crs_combo.setItemData(self.crs_combo.count() - 1, full_name, QtCore.Qt.ItemDataRole.ToolTipRole)

        connect_home_path_placeholder(self.root_edit, default_data_root)
        connect_project_location_changed(self._on_home_path_changed)
        try:
            from qgis.core import QgsApplication
            self.root_browse.setIcon(QgsApplication.getThemeIcon("mActionFileOpen.svg"))
        except Exception:
            pass

        self._fill_tree()
        self._populate_districts()

        self.province_combo.currentIndexChanged.connect(self._on_region_changed)
        self.crs_combo.currentIndexChanged.connect(self._refresh_local)
        self.district_combo.currentTextChanged.connect(self._refresh_local)
        self.root_edit.editingFinished.connect(self._refresh_local)
        self.root_browse.clicked.connect(self._choose_root)
        self.check_toggle_button.clicked.connect(self._toggle_all_checked)
        self.expand_toggle_button.clicked.connect(self._toggle_all_expanded)
        self.tree.itemExpanded.connect(self._update_expand_toggle_text)
        self.tree.itemCollapsed.connect(self._update_expand_toggle_text)
        self.check_toggle = DownloadToggle(self.check_button, self.check_updates, self.cancel, "확인")
        self.download_toggle = DownloadToggle(self.download_button, self.primary_action, self.cancel)
        if self.load_button is not None:
            self.load_button.clicked.connect(self.load_selected)
        self.tree.itemChanged.connect(self._on_item_changed)
        self._wheel_guard = block_wheel(
            self,
            (self.province_combo, self.crs_combo, self.district_combo, self.load_date_combo),
        )
        self._on_item_changed()
        self._update_expand_toggle_text()
        self._refresh_local()
        self.tab_page = getattr(dock, "tab_continuous_theme", None)
        if self.tab_page is not None:
            self.tab_page.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is self.tab_page and event.type() == QtCore.QEvent.Type.Show:
            if not (self.download_toggle.running or self.check_toggle.running):
                try:
                    self._refresh_local()
                except RuntimeError:
                    pass
        return False

    def _fill_tree(self):
        checked = QtCore.Qt.CheckState.Checked
        flag_check = QtCore.Qt.ItemFlag.ItemIsUserCheckable
        flag_tristate = QtCore.Qt.ItemFlag.ItemIsAutoTristate
        self.tree.blockSignals(True)
        self.tree.clear()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        for category, items in CATALOG:
            top = QtWidgets.QTreeWidgetItem([category, ""])
            top.setFlags(top.flags() | flag_check | flag_tristate)
            self.tree.addTopLevelItem(top)
            for item_folder, datasets in items:
                child = QtWidgets.QTreeWidgetItem([item_folder, ""])
                child.setFlags(child.flags() | flag_check)
                child.setCheckState(0, checked)
                child.setData(0, self.ROLE_JOB, ("theme", category, item_folder, datasets))
                if datasets:
                    child.setToolTip(0, ", ".join(f"LSMD_CONT_{code}" for code, _ in datasets))
                else:
                    child.setToolTip(0, "VWorld 연속주제도에 없는 자료라 빈 폴더만 만듭니다.")
                top.addChild(child)
        self.tree.expandToDepth(0)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.tree.blockSignals(False)

    def _on_region_changed(self, *_args):
        self._populate_districts()
        self._refresh_local()

    def _populate_districts(self, *_args):
        province = self.province_combo.currentData()
        current = self.district_combo.currentText()
        self.district_combo.blockSignals(True)
        self.district_combo.clear()
        self.district_combo.addItem(ALL_DISTRICTS)
        if province_can_split(province):
            self.district_combo.addItems(province_cities(province[4]))
            self.district_combo.setToolTip(
                "시도 전체: 시도 파일 그대로 불러옵니다.\n"
                "시군 선택: 시도 파일을 받은 뒤 그 시군만 잘라(COL_ADM_SE·MNUM 시군구 코드) 따로 저장·불러옵니다."
            )
        else:
            self.district_combo.setToolTip("특별시·광역시·세종은 시군으로 나누지 않고 시도 전체로 받습니다.")
        index = self.district_combo.findText(current)
        self.district_combo.setCurrentIndex(index if index >= 0 else 0)
        self.district_combo.setEnabled(province_can_split(province) and not self._jobs)
        self.district_combo.blockSignals(False)

    def _selected_city(self):
        text = self.district_combo.currentText().strip()
        return None if not text or text == ALL_DISTRICTS else text

    def _set_all_checked(self, checked):
        state = QtCore.Qt.CheckState.Checked if checked else QtCore.Qt.CheckState.Unchecked
        for index in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(index).setCheckState(0, state)

    def _any_checked(self):
        unchecked = QtCore.Qt.CheckState.Unchecked
        return any(
            self.tree.topLevelItem(i).checkState(0) != unchecked
            for i in range(self.tree.topLevelItemCount())
        )

    def _toggle_all_checked(self):
        self._set_all_checked(not self._any_checked())

    def _update_check_toggle_text(self):
        self.check_toggle_button.setText("전체해제" if self._any_checked() else "전체선택")

    def _any_expanded(self):
        return any(self.tree.topLevelItem(i).isExpanded() for i in range(self.tree.topLevelItemCount()))

    def _toggle_all_expanded(self):
        if self._any_expanded():
            self.tree.collapseAll()
        else:
            self.tree.expandAll()
        self._update_expand_toggle_text()

    def _update_expand_toggle_text(self, *_args):
        self.expand_toggle_button.setText("접기" if self._any_expanded() else "펼치기")

    def _job_items(self, checked_only=True):
        items = []
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            item = iterator.value()
            if item.data(0, self.ROLE_JOB) and (
                not checked_only or item.checkState(0) == QtCore.Qt.CheckState.Checked
            ):
                items.append(item)
            iterator += 1
        return items

    def _on_item_changed(self, *_args):
        jobs = self._job_items()
        self._refresh_action()
        self._update_check_toggle_text()
        if not self._jobs:
            self.status.setStyleSheet(f"color: {self.COLOR_HINT};")
            self.status.setText(f"선택한 항목 {len(jobs)}개")

    def _choose_root(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self.dock_widget, "연속주제도 저장 폴더", browse_start_folder(self.root_edit.text())
        )
        if path:
            self.root_edit.setText(os.path.normpath(path))
            self._refresh_local()

    def _effective_root(self):
        return self._root_override or self.root_edit.text().strip() or default_data_root()

    def _jobs_at(self, root):
        saved, self._root_override = self._root_override, root
        try:
            return self.build_jobs(create=False)
        finally:
            self._root_override = saved

    def _province_key(self):
        return self.province_combo.currentData()[0]

    def _on_home_path_changed(self, *_args):
        try:
            if not self.root_edit.text().strip():
                self._refresh_local()
        except RuntimeError:
            disconnect_project_location_changed(self._on_home_path_changed)

    def jobs_for_item(self, item, create=False):
        province = self.province_combo.currentData()
        crs = self.crs_combo.currentData() or "5174"
        root = self._effective_root()
        _display, folder_names, theme_tokens, _cadastral_tokens, district_key = province
        folder_label = folder_names[0]
        province_root = resolve_province_folder(root, folder_names, create=create)
        kind, category, item_folder, datasets = item.data(0, self.ROLE_JOB)
        category_folder = resolve_child_folder(
            province_root, f"{category}({folder_label})", create=create
        )
        jobs = []
        city = self._selected_city() if province_can_split(province) else None
        codes = district_codes(city, set(folder_names) | set(theme_tokens)) if city else set()
        split_city = city if codes else None
        item_name = item_folder.split(". ", 1)[-1]
        folder = resolve_child_folder(category_folder, item_folder, create=create)
        for code, dataset_id in datasets:
            owner = ORDINANCE_PROVINCE.get(code)
            if owner is not None and owner != district_key:
                continue
            regex = theme_filename_regex(code, crs, theme_tokens)
            jobs.append({
                "label": f"{item_name} {code}" + (f" ({split_city})" if split_city else ""),
                "name_label": item_name,
                "dataset_id": dataset_id,
                "regex": regex,
                "version_regex": local_version_regex(regex, item_name),
                "folder": folder,
                "root": root,
                "province_key": province[0],
                "province_root": province_root,
                "category_folder": category_folder,
                "item": item,
                "city": split_city,
                "city_codes": codes if split_city else set(),
                "city_folder": district_folder(folder, split_city, folder_names) if split_city else None,
                "legacy_city_folder": legacy_district_folder(folder, split_city) if split_city else None,
                "top_group": f"●{folder_label} {split_city} 연속주제도" if split_city else None,
            })
        return jobs

    def build_jobs(self, create=False):
        jobs = []
        for item in self._job_items():
            jobs.extend(self.jobs_for_item(item, create=create))
        return jobs

    def _refresh_local(self, *_args):
        all_dates = set()
        for item in self._job_items(checked_only=False):
            if not item.data(0, self.ROLE_JOB)[3] and item.data(0, self.ROLE_JOB)[0] == "theme":
                self._set_item_state(item, "VWorld 자료 없음", "#9aa0a6")
                continue
            newest = None
            for job in self.jobs_for_item(item, create=False):
                versions = local_versions(job["folder"], job["version_regex"]) + city_versions(job)
                all_dates.update(version[1] for version in versions)
                for version in versions:
                    if newest is None or version[0] > date_key(newest):
                        newest = version[1]
            self._set_item_state(item, f"로컬 {newest}" if newest else "로컬 없음", self.COLOR_HINT)

        current = self.load_date_combo.currentData()
        self.load_date_combo.blockSignals(True)
        self.load_date_combo.clear()
        self.load_date_combo.addItem("최신", None)
        for date_text in sorted(all_dates, key=date_key, reverse=True):
            self.load_date_combo.addItem(f"{date_text} 기준", date_text)
        index = self.load_date_combo.findData(current)
        self.load_date_combo.setCurrentIndex(index if index >= 0 else 0)
        self.load_date_combo.blockSignals(False)
        self._refresh_action()

    def local_state(self):
        try:
            jobs = self.build_jobs(create=False)
        except Exception:
            return "none"
        if not jobs:
            return "none"
        have = sum(1 for job in jobs if local_source(job) is not None)
        return "all" if have == len(jobs) else ("some" if have else "none")

    def _refresh_action(self, *_args):
        if not hasattr(self, "download_toggle"):
            return
        if getattr(self, "_action_timer", None) is None:
            self._action_timer = QtCore.QTimer(self)
            self._action_timer.setSingleShot(True)
            self._action_timer.timeout.connect(self._apply_action_state)
        self._action_timer.start(0)

    def _apply_action_state(self):
        try:
            download_toggle.set_action_state(self.download_toggle, self.local_state())
        except RuntimeError:
            pass

    def primary_action(self):
        state = self.local_state()
        self._apply_action_state()
        if state == "all":
            self.load_selected()
        else:
            self.start_download(only_missing=(state == "some"))

    def _set_item_state(self, item, text, color):
        blocked = self.tree.blockSignals(True)
        try:
            item.setText(1, text)
            item.setForeground(1, QtGui.QBrush(QtGui.QColor(color)))
        finally:
            self.tree.blockSignals(blocked)

    def _ready_for_vworld(self):
        return vworld_ready(self.iface, self.dock_widget, self._effective_root())

    def _set_busy(self, busy):
        started = None
        if busy:
            started = self.check_button if self._mode == "check" else self.download_button
        lock_widgets(
            (self.check_button, self.download_button, self.load_button,
             self.province_combo, self.crs_combo, self.root_edit, self.root_browse,
             self.district_combo, self.tree, self.check_toggle_button),
            busy, keep=started,
        )
        self.check_toggle.set_running(busy and self._mode == "check")
        self.download_toggle.set_running(busy and self._mode == "download")
        if busy:
            (self.download_button if self._mode == "check" else self.check_button).setEnabled(False)
        if not busy:
            self._on_item_changed()
            self.district_combo.setEnabled(province_can_split(self.province_combo.currentData()))

    def check_updates(self):
        self._start_queue("check")

    def start_download(self, only_missing=False):
        if self._jobs:
            return
        choice = offer_existing_data(
            self.dock_widget, REGISTRY_KIND, self._province_key(), self._effective_root(),
            self._jobs_at, f"{self.province_combo.currentText()} 연속주제도",
            city=self._split_city(),
        )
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
        if not self._jobs:
            self._root_override = None

    def _split_city(self):
        province = self.province_combo.currentData()
        city = self._selected_city() if province_can_split(province) else None
        if not city:
            return None
        return city if district_codes(city, set(province[1]) | set(province[2])) else None

    def _load_city_copy(self, root):
        current_jobs = self.build_jobs(create=False)
        self._root_override = root
        try:
            jobs = self.build_jobs(create=False)
        finally:
            self._root_override = None
        for job, current in zip(jobs, current_jobs):
            job["city_folder"] = current["city_folder"]
        loaded = self._load_jobs(jobs, as_of=None)
        registry.remember(REGISTRY_KIND, self._province_key(), root)
        self._refresh_local()
        self.status.setStyleSheet(f"color: {self.COLOR_OK};")
        self.status.setText(f"{self._split_city()}만 잘라 지금 저장 폴더에 저장·불러옴: {loaded}개 레이어 "
                            f"(시도 파일: {root})")

    def _load_from_root(self, root):
        self._root_override = root
        try:
            loaded = self._load_jobs(self.build_jobs(create=False), as_of=None)
        finally:
            self._root_override = None
        registry.remember(REGISTRY_KIND, self._province_key(), root)
        self.status.setStyleSheet(f"color: {self.COLOR_OK};")
        self.status.setText(f"받아 둔 폴더에서 불러옴: {loaded}개 레이어 · {root}")

    def _start_queue(self, mode, jobs=None):
        only_missing, self._only_missing = self._only_missing, False
        if self._jobs:
            return
        if not self._ready_for_vworld():
            return
        if jobs is None:
            jobs = self.build_jobs(create=(mode == "download"))
        self._local_jobs = []
        if mode == "download" and only_missing:
            self._local_jobs = [job for job in jobs if local_source(job) is not None]
            jobs = [job for job in jobs if local_source(job) is None]
        if not jobs:
            self._warn_status("받을 항목을 체크해 주세요.")
            return
        self._mode = mode
        self._cancel_requested = False
        self._cancelled_count = 0
        self._jobs = jobs
        self._results = []
        self._total = len(jobs)
        self._set_busy(True)
        self.progress.setValue(0)
        self._next_job()

    def _next_job(self):
        if not self._jobs:
            self._finish()
            return
        job = self._jobs[0]
        done = self._total - len(self._jobs)
        verb = "확인" if self._mode == "check" else "받는"
        self.status.setStyleSheet(f"color: {self.COLOR_HINT};")
        self.status.setText(f"{done + 1}/{self._total} · {job['label']} {verb} 중...")
        self._task = vworld_download_matching_file(
            self.dock_widget,
            job["dataset_id"],
            job["regex"],
            job["folder"],
            save_name_builder=lambda filename, base_date, label=job["name_label"]: (
                labeled_filename(filename, base_date, label)
            ),
            result_callback=self._on_job_result,
            check_only=(self._mode == "check"),
        )
        if self._mode != "check":
            self._watcher.watch(self._task, self.status.text(), done + 1, self._total)

    def _on_job_result(self, result):
        if not self._jobs:
            return
        job = self._jobs.pop(0)
        result = dict(result)
        result["job"] = job
        result["label"] = job["label"]
        if self._mode == "download" and result.get("status") in ("downloaded", "skipped"):
            registry.remember(REGISTRY_KIND, job["province_key"], job["root"])
            try:
                shp_paths = run_without_freezing(prepare_shapefiles, result["path"])
            except Exception as error:
                result["status"] = "failed"
                result["error"] = f"압축 해제 실패: {error}"
            else:
                if job.get("city"):
                    self.status.setText(f"{job['label']} · {job['city']} 자르는 중...")
                    try:
                        extracted = run_without_freezing(
                            extract_district_files, shp_paths, job["city_folder"],
                            job["city"], job["city_codes"],
                        )
                        if not extracted:
                            result["error"] = f"{job['city']} 자료 없음(시도 파일에만 있음)"
                    except Exception as error:
                        result["status"] = "failed"
                        result["error"] = f"시군 자르기 실패: {error}"
        self._results.append(result)
        if self._cancel_requested and self._jobs:
            self._cancelled_count = len(self._jobs)
            self._jobs = []
        done = self._total - len(self._jobs)
        self.progress.setValue(int(done * 100 / max(self._total, 1)))
        QtCore.QTimer.singleShot(0, self._next_job)

    def _finish(self):
        mode = self._mode
        self._mode = None
        self._set_busy(False)
        self.progress.setValue(100)
        if self._root_override:
            override_root = self._root_override
        else:
            override_root = None
        self._refresh_local()
        if mode == "check":
            summary = self._show_check_results()
        else:
            summary = self._download_summary()
            if self.load_checkbox.isChecked():
                loaded = self._load_jobs(
                    [result["job"] for result in self._results] + self._local_jobs, as_of=None
                )
                summary += f" · QGIS 불러옴 {loaded}"
        if self._cancelled_count:
            summary = f"취소됨 · 남은 {self._cancelled_count}개 건너뜀 · " + summary
        failed = any(result.get("status") == "failed" for result in self._results)
        self.status.setStyleSheet(f"color: {self.COLOR_UPDATE if failed else self.COLOR_OK};")
        self.status.setText(summary)
        labels = {
            "downloaded": "받음", "skipped": "이미 최신", "available": "VWorld",
            "not_found": "자료 없음", "failed": "실패", "cancelled": "취소",
        }
        lines = [summary, ""]
        for result in self._results:
            line = f"[{labels.get(result.get('status'), '?')}] {result['label']}"
            if result.get("filename"):
                line += f" · {result['filename']} ({result.get('base_date', '')})"
            if result.get("error"):
                line += f" · {result['error']}"
            lines.append(line)
        print("[연속주제도]\n" + "\n".join(lines))
        if self.iface is not None:
            self.iface.messageBar().pushInfo("K_Auto 연속주제도", summary)
        if override_root:
            self._root_override = None
            self._refresh_local()
        self._total = 0
        self._local_jobs = []
        if mode == "check" and self._update_labels and not self._cancelled_count:
            labels, self._update_labels = self._update_labels, []
            QtCore.QTimer.singleShot(0, lambda: self._offer_updates(labels))

    def _offer_updates(self, labels):
        if self._jobs:
            return
        what = f"{self.province_combo.currentText()} 연속주제도"
        if not download_toggle.ask_download_updates(self.dock_widget, len(labels), what):
            return
        jobs = [job for job in self.build_jobs(create=True) if job["label"] in labels]
        if jobs:
            self._root_override = None
            self._start_queue("download", jobs=jobs)

    def _download_summary(self):
        counts = {}
        for result in self._results:
            counts[result.get("status")] = counts.get(result.get("status"), 0) + 1
        return (
            f"다운로드 완료: 받음 {counts.get('downloaded', 0)} · 이미 최신 {counts.get('skipped', 0)} · "
            f"자료 없음 {counts.get('not_found', 0)} · 실패 {counts.get('failed', 0)}"
        )

    def _show_check_results(self):
        by_item = {}
        self._update_labels = []
        for result in self._results:
            by_item.setdefault(id(result["job"]["item"]), []).append(result)
        update_count = 0
        for results in by_item.values():
            item = results[0]["job"]["item"]
            local_newest = None
            remote_newest = None
            needs_update = False
            for result in results:
                job = result["job"]
                local = newest_local_date(job)
                remote = short_date(result.get("base_date")) if result.get("status") == "available" else None
                if local and (local_newest is None or date_key(local) > date_key(local_newest)):
                    local_newest = local
                if remote and (remote_newest is None or date_key(remote) > date_key(remote_newest)):
                    remote_newest = remote
                if remote and is_newer(remote, local):
                    needs_update = True
                    self._update_labels.append(job["label"])
            if remote_newest is None:
                self._set_item_state(item, f"로컬 {local_newest or '없음'} · VWorld 자료 없음", self.COLOR_HINT)
            elif needs_update:
                update_count += 1
                self._set_item_state(
                    item, f"로컬 {local_newest or '없음'} → VWorld {remote_newest} 갱신", self.COLOR_UPDATE
                )
            else:
                self._set_item_state(item, f"최신 {remote_newest}", self.COLOR_OK)
        return f"갱신 확인 완료: 갱신 있음 {update_count}개 항목 (빨간 글씨)"

    def cancel(self):
        if not self._jobs:
            return
        self._cancel_requested = True
        self.status.setStyleSheet(f"color: {self.COLOR_UPDATE};")
        self.status.setText("취소 중... 받던 파일을 멈추고 있습니다.")
        cancel_download_task(getattr(self, "_task", None))

    def load_selected(self):
        if self._jobs:
            return
        choice = offer_existing_data(
            self.dock_widget, REGISTRY_KIND, self._province_key(), self._effective_root(),
            self._jobs_at, f"{self.province_combo.currentText()} 연속주제도",
            allow_update=False, city=self._split_city(), for_load=True,
        )
        if choice is None:
            return
        if choice[0] == registry.LOAD:
            self._load_from_root(choice[1])
            return
        if choice[0] == registry.CITY:
            self._load_city_copy(choice[1])
            return
        as_of = self.load_date_combo.currentData()
        jobs = []
        for item in self._job_items():
            jobs.extend(self.jobs_for_item(item, create=False))
        loaded = self._load_jobs(jobs, as_of=as_of)
        if loaded:
            registry.remember(REGISTRY_KIND, self._province_key(), self._effective_root())
        label = "최신" if as_of is None else f"{as_of} 기준"
        if loaded is None:
            return
        self.status.setStyleSheet(f"color: {self.COLOR_OK};")
        self.status.setText(f"불러오기({label}) 완료: {loaded}개 레이어 · 다운로드 없이 폴더 자료 사용")

    def _load_jobs(self, jobs, as_of=None):
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        opened = {
            os.path.normcase(os.path.abspath(layer.source().split("|")[0]))
            for layer in project.mapLayers().values()
        }
        loaded = 0
        missing = []
        seen = set()
        touched_groups = {}
        for job in jobs:
            job_key = (job["folder"], job["version_regex"], job.get("city"))
            if job_key in seen:
                continue
            seen.add(job_key)
            source = local_source(job, as_of)
            if source is None:
                missing.append(job["label"])
                continue
            if source[0] == "city":
                shp_paths = source[2]
            else:
                try:
                    shp_paths = run_without_freezing(prepare_shapefiles, source[2])
                except Exception as error:
                    print(f"[연속주제도] 압축 해제 실패: {source[2]} · {error}")
                    continue
            if job.get("city") and source[0] == "zip":
                self.status.setText(f"{job['label']} · {job['city']} 자르는 중...")
                try:
                    shp_paths = run_without_freezing(
                        extract_district_files, shp_paths, job["city_folder"],
                        job["city"], job["city_codes"],
                    )
                except Exception as error:
                    print(f"[연속주제도] 시군 자르기 실패: {job['label']} · {error}")
                    continue
                if not shp_paths:
                    missing.append(f"{job['label']}(시군 자료 없음)")
                    continue
            for shp_path in shp_paths:
                key = os.path.normcase(os.path.abspath(shp_path))
                if key in opened:
                    continue
                layer = QgsVectorLayer(
                    shp_path, layer_display_name(os.path.splitext(os.path.basename(shp_path))[0]), "ogr"
                )
                if not layer.isValid():
                    print(f"[연속주제도] 불러오기 실패: {shp_path}")
                    continue
                top_name = job.get("top_group") or os.path.basename(job["province_root"])
                top_group = root.findGroup(top_name) or root.insertGroup(0, top_name)
                category_name = group_display_name(os.path.basename(job["category_folder"]))
                target_group = category_group(top_group, category_name)
                touched_groups[top_name] = top_group
                project.addMapLayer(layer, False)
                node = target_group.addLayer(layer)
                if node is not None:
                    node.setExpanded(False)
                opened.add(key)
                loaded += 1
                self._apply_style(layer)
        for top_group in touched_groups.values():
            sort_category_groups(top_group)
        if missing:
            print("[연속주제도] 폴더에 해당 기준일 자료 없음: " + ", ".join(missing))
        return loaded

    def _apply_style(self, layer):
        if not has_mnum_field(layer):
            return False
        counter = [0]

        def keep_screen_alive():
            counter[0] += 1
            if counter[0] % 300 == 0:
                QtWidgets.QApplication.processEvents()

        self.status.setText(f"'{layer.name()}' 심볼 분류 중...")
        QtWidgets.QApplication.processEvents()
        try:
            return apply_mnum_symbol_to_layer(
                layer,
                iface=self.iface,
                dock_widget=self.dock_widget,
                rename_layer=False,
                on_feature=keep_screen_alive,
                message=lambda _text: None,
            )
        except Exception as error:
            print(f"[연속주제도] 심볼 분류 실패: {layer.name()} · {error}")
            return False

    def _warn_status(self, text):
        self.status.setStyleSheet(f"color: {self.COLOR_UPDATE};")
        self.status.setText(text)


def setup_continuous_theme_tab(iface, dock_widget):
    return ContinuousThemeController(iface, dock_widget)
