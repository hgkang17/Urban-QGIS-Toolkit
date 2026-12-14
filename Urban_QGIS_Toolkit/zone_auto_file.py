
import hashlib
import json
import os
import re
import threading

from osgeo import ogr

from qgis.core import (
    Qgis,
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
from qgis.PyQt import QtCore, QtGui, QtWidgets

from .city_bbox_data import CITY_BBOX
from . import continuous_theme_file as theme

WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
WORK_CRS = QgsCoordinateReferenceSystem("EPSG:5186")
CADASTRAL_CODE = "LP_PA_CBND_BUBUN"
SIGG_CODE = "LT_C_ADSIGG_INFO"
OWNER_FIELD = "소유_소유대분류"

KRC_FIELD = "소유_농어촌공사"
CADASTRAL_THEMES = {"cadastral", "agri", "imya"}
CONTOUR_MARGIN = 200.0
POLL_MS = 400
MAX_SPLIT_DEPTH = 4
NEIGHBOR_VIEW_MAX_KM2 = 25.0
VIEW_MARGIN_RATIO = 0.4
VIEW_MARGIN_MIN = 200.0
VIEW_MARGIN_MAX = 1500.0
DATA_GROW_RATIO = 0.15

PLAN_THEMES = (
    ("zoning", "용도지역", ("LT_C_UQ111", "LT_C_UQ112", "LT_C_UQ113", "LT_C_UQ114"), "uname"),
    ("use_district", "용도지구",
     ("LT_C_UQ121", "LT_C_UQ123", "LT_C_UQ124", "LT_C_UQ125", "LT_C_UQ126", "LT_C_UQ128", "LT_C_UQ129", "LT_C_UQ130"),
     "uname"),
    ("facility", "도시계획시설",
     ("LT_C_UPISUQ151", "LT_C_UPISUQ152", "LT_C_UPISUQ153", "LT_C_UPISUQ154", "LT_C_UPISUQ155",
      "LT_C_UPISUQ156", "LT_C_UPISUQ157", "LT_C_UPISUQ158"), "atrb_se"),
    ("unit_plan", "지구단위계획구역", ("LT_C_UPISUQ161",), "atrb_se"),
)


def view_margin(rect):
    side = max(rect.width(), rect.height())
    return min(VIEW_MARGIN_MAX, max(VIEW_MARGIN_MIN, side * VIEW_MARGIN_RATIO))


def view_rect(zone, zone_crs):
    from .zone_report_file import MAP_ASPECT, transformed

    rect = transformed(zone, zone_crs, WORK_CRS).boundingBox()
    margin = view_margin(rect)
    rect = rect.buffered(margin)
    width, height = rect.width(), rect.height()
    if width < height * MAP_ASPECT:
        width = height * MAP_ASPECT
    else:
        height = width / MAP_ASPECT
    center = rect.center()
    return QgsRectangle(center.x() - width / 2, center.y() - height / 2,
                        center.x() + width / 2, center.y() + height / 2), margin


def data_rect(view):
    return view.buffered(max(view.width(), view.height()) * DATA_GROW_RATIO)


def run_blocking(func, *args, on_tick=None, **kwargs):
    box = {}

    def work():
        try:
            box["value"] = func(*args, **kwargs)
        except BaseException as error:
            box["error"] = error

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    while thread.is_alive():
        QtWidgets.QApplication.processEvents()
        if on_tick is not None:
            on_tick()
        thread.join(0.05)
    if on_tick is not None:
        on_tick()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def stable_color(text):
    digest = hashlib.md5(text.encode("utf-8")).digest()
    from qgis.PyQt import QtGui

    return QtGui.QColor.fromHsv(digest[0] * 359 // 255, 110 + digest[1] % 80, 200 + digest[2] % 50).name()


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


def zone_region_codes(zone_4326, api_key, fetch, shapes=None):
    candidates = bbox_candidates(zone_4326)
    if api_key:
        try:
            features, _total = fetch_features(api_key, SIGG_CODE, zone_4326.boundingBox(), fetch)
            codes = []
            for feature in features:
                props = {str(k).lower(): v for k, v in (feature.get("properties") or {}).items()}
                code = str(props.get("sig_cd") or "").strip()
                shape = geometry_from_geojson(feature.get("geometry"))
                if code and shape.intersects(zone_4326):
                    codes.append(code)
                    if shapes is not None:
                        shapes.append(shape)
            if codes:
                return codes, "VWorld 시군구 경계"
        except Exception as error:
            print(f"[종합분석] 시군구 경계 조회 실패, 경계 사각형으로 대신함: {error}")
    return candidates, "시군구 경계 사각형"


def fetch_cadastral_features(api_key, zone_4326, fetch, rect=None, depth=0, progress=None, code=CADASTRAL_CODE):
    rect = rect or zone_4326.boundingBox()
    features, total = fetch_features(api_key, code, rect, fetch)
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
        for feature in fetch_cadastral_features(api_key, zone_4326, fetch, quarter, depth + 1, progress, code):
            key = feature_pnu(feature) or feature.get("id") or id(feature)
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


def cadastral_layer(features, zone_4326, owner_by_pnu=None, name="연속지적도", krc_pnus=None):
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
        + [QgsField(OWNER_FIELD, QtCore.QMetaType.Type.QString), QgsField(KRC_FIELD, QtCore.QMetaType.Type.QString)]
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
        pnu = feature_pnu(feature)
        owner = (owner_by_pnu or {}).get(pnu, "")
        krc = "Y" if krc_pnus and pnu in krc_pnus else ""
        row.setAttributes([None if props.get(key) is None else str(props.get(key)) for key in field_names] + [owner, krc])
        rows.append(row)
    provider.addFeatures(rows)
    layer.updateExtents()
    return layer


def shapefile_features(paths):
    from qgis.core import QgsCoordinateTransform

    features, seen = [], set()
    for path in paths:
        layer = QgsVectorLayer(path, os.path.basename(path), "ogr")
        if not layer.isValid():
            continue
        transform = QgsCoordinateTransform(layer.crs(), WGS84, QgsProject.instance())
        names = [field.name() for field in layer.fields()]
        for feature in layer.getFeatures():
            geometry = feature.geometry()
            if geometry.isEmpty():
                continue
            props = {}
            for name in names:
                value = feature[name]
                props[name.lower()] = None if value is None or (hasattr(value, "isNull") and value.isNull()) else value
            pnu = str(props.get("pnu") or "")
            if pnu and pnu in seen:
                continue
            seen.add(pnu)
            geometry.transform(transform)
            features.append({"type": "Feature", "geometry": json.loads(geometry.asJson()), "properties": props})
    return features


LANDPRICE_FIELD = "공시지가"
LANDPRICE_CLASS_FIELD = "공시지가구간"
LANDPRICE_UNKNOWN = "공시지가 없음"
LANDPRICE_CLASSES = 5
LANDPRICE_STATS_PROPERTY = "k_auto/landprice_stats"


TOPO_BASE_COLOR = "180,180,180,255"
TOPO_BASE_WIDTH = 0.1


def landprice_layer(parcels, prices, title, breaks=None, classes=LANDPRICE_CLASSES):
    from qgis.core import QgsCategorizedSymbolRenderer, QgsFillSymbol, QgsRendererCategory
    from . import landprice_api as lp

    values = [row["공시지가"] for row in prices.values()]
    if breaks == "자동":
        import numpy

        from .zone_report_file import AUTO_PERCENTILES, AUTO_PRICE_STEPS, auto_breaks

        known = [value for value in values if value]
        if known:
            low, high = (float(numpy.percentile(known, p)) for p in AUTO_PERCENTILES)
            breaks = list(auto_breaks(low, high, AUTO_PRICE_STEPS))
            print(f"[종합분석] 공시지가 구간 자동: {low:,.0f}~{high:,.0f}원/㎡(아래·위 5% 뺌) → "
                  + ", ".join(lp.format_won(value) for value in breaks))
        else:
            breaks = None
    breaks = list(breaks) if breaks else lp.quantile_breaks(values, classes or LANDPRICE_CLASSES)
    labels = lp.class_labels(breaks)
    colors = lp.ramp_colors(len(labels))

    def class_of(price):
        if price is None:
            return LANDPRICE_UNKNOWN
        for index, edge in enumerate(breaks):
            if price < edge:
                return labels[index]
        return labels[-1]

    layer = QgsVectorLayer(f"MultiPolygon?crs={parcels.crs().authid()}", title, "memory")
    provider = layer.dataProvider()
    provider.addAttributes([QgsField("pnu", QtCore.QMetaType.Type.QString),
                            QgsField("jibun", QtCore.QMetaType.Type.QString),
                            QgsField(LANDPRICE_FIELD, QtCore.QMetaType.Type.LongLong),
                            QgsField("기준연도", QtCore.QMetaType.Type.QString),
                            QgsField(LANDPRICE_CLASS_FIELD, QtCore.QMetaType.Type.QString)])
    layer.updateFields()
    pnu_index, jibun_index = parcels.fields().indexOf("pnu"), parcels.fields().indexOf("jibun")
    rows, used = [], set()
    for feature in parcels.getFeatures():
        pnu = str(feature[pnu_index] or "") if pnu_index >= 0 else ""
        row_price = prices.get(pnu)
        price = row_price["공시지가"] if row_price else None
        label = class_of(price)
        used.add(label)
        row = QgsFeature(layer.fields())
        row.setGeometry(feature.geometry())
        row.setAttributes([pnu, str(feature[jibun_index] or "") if jibun_index >= 0 else None, price,
                           row_price["기준연도"] if row_price else None, label])
        rows.append(row)
    provider.addFeatures(rows)
    layer.updateExtents()
    categories = [
        QgsRendererCategory(label, QgsFillSymbol.createSimple(
            {"color": ",".join(str(c) for c in color), "outline_color": "#606060", "outline_width": "0.1"}), label)
        for label, color in zip(labels, colors)
    ]
    if LANDPRICE_UNKNOWN in used:
        categories.append(QgsRendererCategory(LANDPRICE_UNKNOWN, QgsFillSymbol.createSimple(
            {"color": "#d0d0d0", "outline_color": "#606060", "outline_width": "0.1"}), LANDPRICE_UNKNOWN))
    layer.setRenderer(QgsCategorizedSymbolRenderer(LANDPRICE_CLASS_FIELD, categories))
    years = sorted({row["기준연도"] for row in prices.values() if row.get("기준연도")})
    layer.setCustomProperty(LANDPRICE_STATS_PROPERTY, json.dumps({
        "min": min(values), "max": max(values), "mean": sum(values) / len(values), "count": len(values),
        "year": years[-1] if years else "",
    }))
    return layer


LEDGER_DATASET_ID = "20250221DS00002"
LEDGER_LIST_URL = ("https://www.vworld.kr/dtmk/dtmk_ntads_s002.do?dsId=20250221DS00002&svcCde=MK"
                   "&datPageSize=100&datPageIndex={}")
LEDGER_FOLDER = "●토지(임야)대장"
LEDGER_LABEL = "토지임야대장"


def ledger_job(root, province):
    _display, _folder_names, theme_tokens, _cadastral_tokens, _district_key = province
    tokens = "|".join(re.escape(token) for token in theme_tokens)
    regex = rf"ABPM_LAND_FRST_LEDG_(?:{tokens})\.zip"
    return {"label": province[0], "regex": regex, "version_regex": theme.local_version_regex(regex, LEDGER_LABEL),
            "folder": os.path.join(root, LEDGER_FOLDER)}


KRC_ADDRESS_KEYS = ("의왕시포일동487", "의왕면포일리487", "안양판교로98", "나주시그린로20")


def is_krc_owner(code, address):
    key = re.sub(r"\s", "", str(address or ""))
    return str(code or "").strip() == "06" and any(token in key for token in KRC_ADDRESS_KEYS)


def ledger_owner_codes(zip_paths, pnus):
    import io
    import zipfile

    wanted = set(pnus)
    found = {}
    for zip_path in zip_paths:
        with zipfile.ZipFile(zip_path) as archive:
            for info in archive.infolist():
                if not info.filename.lower().endswith(".txt"):
                    continue
                with archive.open(info) as raw:
                    lines = io.TextIOWrapper(raw, encoding="cp949", errors="replace")
                    header = next(lines, "").rstrip("\r\n").split("|")
                    index = {name: number for number, name in enumerate(header)}
                    keys = ("ADM_SECT_CD", "LAND_LOC_CD", "LEDG_GBN", "BOBN", "BUBN", "OWN_GBN", "SHR_CNT")
                    if any(key not in index for key in keys):
                        raise RuntimeError(f"토지(임야)대장 칸 이름이 다릅니다: {info.filename}")
                    a, b, c, d, e, own, share = (index[key] for key in keys)
                    addr = index.get("OWNER_ADDR")
                    for line in lines:
                        row = line.rstrip("\r\n").split("|")
                        if len(row) <= max(a, b, c, d, e, own, share):
                            continue
                        pnu = row[a] + row[b] + row[c] + row[d] + row[e]
                        if pnu in wanted:
                            address = row[addr].strip() if addr is not None and addr < len(row) else ""
                            found[pnu] = (row[own].strip(), row[share].strip(), address)
    return found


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


def _prop(props, name):
    for key, value in props.items():
        if str(key).lower() == name:
            return None if value is None else str(value).strip()
    return None


UNCLASSIFIED_NAME = "미분류"


def plan_class(props, field):
    from .dict_DB import kcode_dict, kcode_dict_Reverse

    if field == "uname":
        name = _prop(props, "uname") or ""
        return kcode_dict_Reverse.get(name, ""), name
    code = _prop(props, "atrb_se") or ""
    name = kcode_dict.get(code, "") or _prop(props, "dgm_nm") or code
    if "?" in name or "\ufffd" in name:
        name = UNCLASSIFIED_NAME
    return code, name


def plan_color(code, name):
    from qgis.core import QgsApplication, QgsSymbol
    from .dict_DB import STYLES_RANDOM, STYLES_dict
    from .symbol_style_utils import build_symbol_from_style

    key = f"{code} {name}".strip()
    if code and code[:3] not in STYLES_RANDOM and key in STYLES_dict:
        try:
            symbol = QgsSymbol.defaultSymbol(QgsWkbTypes.PolygonGeometry)
            symbol.deleteSymbolLayer(0)
            build_symbol_from_style(symbol, dict(STYLES_dict[key]), QgsApplication.symbolLayerRegistry())
            return symbol.color().name()
        except Exception:
            pass
    return stable_color(name or code or "?")


def plan_symbol(code, name):
    from qgis.core import QgsApplication, QgsFillSymbol, QgsSymbol
    from .dict_DB import STYLES_RANDOM, STYLES_dict
    from .symbol_style_utils import build_symbol_from_style

    key = f"{code} {name}".strip()
    if code and code[:3] not in STYLES_RANDOM and key in STYLES_dict:
        try:
            symbol = QgsSymbol.defaultSymbol(QgsWkbTypes.PolygonGeometry)
            symbol.deleteSymbolLayer(0)
            build_symbol_from_style(symbol, dict(STYLES_dict[key]), QgsApplication.symbolLayerRegistry())
            if symbol.symbolLayerCount():
                return symbol
        except Exception:
            pass
    return QgsFillSymbol.createSimple({"color": "0,0,0,0", "style": "no", "outline_color": "230,0,0,255",
                                       "outline_width": "0.15"})


def plan_layer(features, field, title, dissolve=False):
    from qgis.core import QgsCategorizedSymbolRenderer, QgsCoordinateTransform, QgsFillSymbol, QgsRendererCategory

    layer = QgsVectorLayer(f"MultiPolygon?crs={WORK_CRS.authid()}", title, "memory")
    provider = layer.dataProvider()
    provider.addAttributes([QgsField("코드", QtCore.QMetaType.Type.QString),
                            QgsField("분류명", QtCore.QMetaType.Type.QString),
                            QgsField(CODEPLUS_FIELD, QtCore.QMetaType.Type.QString)]
                           + [QgsField(name, QtCore.QMetaType.Type.QString) for name in ROAD_STAMP_FIELDS])
    layer.updateFields()
    transform = QgsCoordinateTransform(WGS84, WORK_CRS, QgsProject.instance())
    rows, names = [], {}
    for feature in features:
        geometry = geometry_from_geojson(feature.get("geometry"))
        if geometry.isEmpty():
            continue
        code, name = plan_class(feature.get("properties") or {}, field)
        if not name:
            continue
        geometry.transform(transform)
        geometry.convertToMultiType()
        row = QgsFeature(layer.fields())
        row.setGeometry(geometry)
        props = feature.get("properties") or {}
        row.setAttributes([code, name, codeplus(code, name)]
                          + [_prop(props, field_name) for field_name in ROAD_STAMP_FIELDS])
        rows.append(row)
        names.setdefault(name, code)
    if dissolve:
        rows = _dissolve_rows(layer, rows)
    provider.addFeatures(rows)
    layer.updateExtents()
    layer.setRenderer(codeplus_renderer({codeplus(code, name): (code, name) for name, code in names.items()}))
    return layer


def _dissolve_rows(layer, rows):
    groups = {}
    for row in rows:
        attributes = row.attributes()
        groups.setdefault((attributes[0], attributes[1]), []).append(row)
    merged = []
    for group in groups.values():
        union = QgsGeometry.unaryUnion([row.geometry().buffer(0.01, 2) for row in group])
        if union is None or union.isEmpty():
            merged += group
            continue
        attributes = group[0].attributes()
        for part in union.asGeometryCollection():
            if part.isEmpty() or part.area() <= 0:
                continue
            part.convertToMultiType()
            row = QgsFeature(layer.fields())
            row.setGeometry(part)
            row.setAttributes(attributes)
            merged.append(row)
    return merged


CODEPLUS_FIELD = "codeplus"
ROAD_DATA_CODE = "LT_C_UPISUQ151"


def codeplus(code, name):
    return f"{code or ''} {name or ''}".strip()


def codeplus_renderer(classes):
    from qgis.core import QgsCategorizedSymbolRenderer, QgsRendererCategory

    categories = []
    for value in sorted(classes, key=lambda item: classes[item]):
        code, name = classes[value]
        categories.append(QgsRendererCategory(value, plan_symbol(code, name), value))
    return QgsCategorizedSymbolRenderer(CODEPLUS_FIELD, categories)


def api_layer_name(data_code):
    from .dict_DB import api_dict

    return next((name for name, code in api_dict.items() if code == data_code), data_code)


PLAN_PARTS_TITLES = (("zoning", "용도지역"), ("use_district", "용도지구"), ("facility", "도시계획시설"),
                     ("unit_plan", "지구단위계획구역"))
PLAN_DOWNLOAD_CODES = {
    "zoning": ("UQ111", "UQ112", "UQ113", "UQ114"),
    "use_district": ("UQ121", "UQ123", "UQ124", "UQ125", "UQ126", "UQ128", "UQ129", "UQ130", "UQ132"),
    "facility": ("UQ161", "UQ162", "UQ163", "UQ164", "UQ165", "UQ166", "UQ167"),
    "unit_plan": ("UQ141",),
}
PLAN_DOWNLOAD_CRS = "5174"


def UNIT_PLAN_FILTER(code, _name):
    return str(code).startswith("UQQ3")


def catalog_entry(code):
    for category, items in theme.CATALOG:
        for item_folder, datasets in items:
            for dataset_code, dataset_id in datasets:
                if dataset_code == code:
                    return category, item_folder, dataset_id
    return None


def plan_download_job(root, province, code, create=False):
    entry = catalog_entry(code)
    if entry is None:
        return None
    category, item_folder, dataset_id = entry
    _display, folder_names, theme_tokens, _cadastral_tokens, _district_key = province
    folder_label = folder_names[0]
    province_root = theme.resolve_province_folder(root, folder_names, create=create)
    category_folder = theme.resolve_child_folder(province_root, f"{category}({folder_label})", create=create)
    folder = theme.resolve_child_folder(category_folder, item_folder, create=create)
    item_name = item_folder.split(". ", 1)[-1]
    regex = theme.theme_filename_regex(code, PLAN_DOWNLOAD_CRS, theme_tokens)
    return {
        "code": code, "label": f"{item_name} {code} ({folder_label})", "name_label": item_name,
        "dataset_id": dataset_id, "regex": regex, "version_regex": theme.local_version_regex(regex, item_name),
        "folder": folder, "root": root, "province_key": province[0], "province": province,
    }


def plan_area_layer(shp_paths, title, keep=None):
    from qgis.core import QgsCoordinateTransform
    from .dict_DB import kcode_dict

    layers = [QgsVectorLayer(path, os.path.basename(path), "ogr") for path in shp_paths]
    layers = [layer for layer in layers if layer.isValid()]
    crs = layers[0].crs() if layers else WORK_CRS
    memory = QgsVectorLayer(f"MultiPolygon?crs={crs.authid()}", title, "memory")
    provider = memory.dataProvider()
    provider.addAttributes([QgsField("MNUM", QtCore.QMetaType.Type.QString),
                            QgsField(CODEPLUS_FIELD, QtCore.QMetaType.Type.QString)])
    memory.updateFields()
    rows, names = [], {}
    for layer in layers:
        index = next((i for i, field in enumerate(layer.fields()) if field.name().upper() == "MNUM"), -1)
        if index < 0:
            continue
        transform = None if layer.crs() == crs else QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance())
        for feature in layer.getFeatures():
            mnum = str(feature[index] or "")
            code = mnum[20:26] if len(mnum) >= 26 else ""
            name = kcode_dict.get(code, "")
            if not code or (keep is not None and not keep(code, name)):
                continue
            geometry = feature.geometry()
            if geometry.isEmpty():
                continue
            if transform is not None:
                geometry.transform(transform)
            geometry.convertToMultiType()
            row = QgsFeature(memory.fields())
            row.setGeometry(geometry)
            row.setAttributes([mnum, codeplus(code, name)])
            rows.append(row)
            names.setdefault(codeplus(code, name), (code, name))
    provider.addFeatures(rows)
    memory.updateExtents()
    memory.setRenderer(codeplus_renderer(names))
    return memory


ROAD_STAMP_FIELDS = ("grad_se", "pmi_nam", "road_ty", "road_no")
ROAD_STAMP_EXPRESSION = (
    "CASE WHEN coalesce(\"road_no\", '') <> '' THEN "
    "left(coalesce(\"grad_se\", ''), 1) || '(' || left(coalesce(\"pmi_nam\", ''), 1) || ')' || '\n' || "
    "coalesce(\"road_ty\", '') || '-' || \"road_no\" END"
)
STAMP_RED = "#ff0000"
STAMP_BLUE = "#0000ff"
ROAD_STAMP_COLOR_EXPRESSION = (
    f"CASE WHEN left(coalesce(\"grad_se\", ''), 1) IN ('광', '중') THEN '{STAMP_RED}' ELSE '{STAMP_BLUE}' END"
)
STAMP_FONT_SIZE = 7
STAMP_MIN_PAPER_MM2 = 400


def _stamp_format(color, background):
    from qgis.core import QgsTextFormat

    text = QgsTextFormat()
    text.setFont(QtGui.QFont("Malgun Gothic"))
    text.setSize(STAMP_FONT_SIZE)
    text.setSizeUnit(Qgis.RenderUnit.Points)
    text.setColor(QtGui.QColor(color))
    text.setBackground(background)
    return text


def zoning_stamp_labeling():
    from qgis.core import QgsPalLayerSettings, QgsProperty, QgsTextBackgroundSettings, QgsVectorLayerSimpleLabeling

    box = QgsTextBackgroundSettings()
    box.setEnabled(True)
    box.setType(QgsTextBackgroundSettings.ShapeType.ShapeRectangle)
    box.setSizeType(QgsTextBackgroundSettings.SizeType.SizeBuffer)
    box.setSize(QtCore.QSizeF(1.2, 0.6))
    box.setSizeUnit(Qgis.RenderUnit.Millimeters)
    box.setFillColor(QtGui.QColor(0, 0, 0, 0))
    box.setStrokeColor(QtGui.QColor(STAMP_RED))
    box.setStrokeWidth(0.26)
    box.setStrokeWidthUnit(Qgis.RenderUnit.Millimeters)
    settings = QgsPalLayerSettings()
    settings.fieldName = "분류명"
    settings.placement = Qgis.LabelPlacement.Horizontal
    settings.centroidInside = True
    settings.setFormat(_stamp_format(STAMP_RED, box))
    settings.dataDefinedProperties().setProperty(
        QgsPalLayerSettings.Property.Show,
        QgsProperty.fromExpression(
            f"area($geometry) * 1000000 / (@map_scale * @map_scale) >= {STAMP_MIN_PAPER_MM2}"))
    settings.dataDefinedProperties().setProperty(
        QgsPalLayerSettings.Property.Priority,
        QgsProperty.fromExpression(
            "min(10, 3 + area($geometry) * 1000000 / (@map_scale * @map_scale) / 1000)"))
    return QgsVectorLayerSimpleLabeling(settings)


def road_stamp_labeling():
    from qgis.core import (QgsMarkerSymbol, QgsPalLayerSettings, QgsProperty, QgsSimpleMarkerSymbolLayer,
                           QgsSimpleMarkerSymbolLayerBase, QgsSymbolLayer, QgsTextBackgroundSettings,
                           QgsVectorLayerSimpleLabeling)

    color = QgsProperty.fromExpression(ROAD_STAMP_COLOR_EXPRESSION)

    marker = QgsMarkerSymbol()
    marker.deleteSymbolLayer(0)
    circle = QgsSimpleMarkerSymbolLayer()
    circle.setColor(QtGui.QColor(0, 0, 0, 0))
    circle.setStrokeColor(QtGui.QColor(STAMP_BLUE))
    circle.setDataDefinedProperty(QgsSymbolLayer.Property.StrokeColor, color)
    marker.appendSymbolLayer(circle)
    bar = QgsSimpleMarkerSymbolLayer()
    bar.setShape(QgsSimpleMarkerSymbolLayerBase.Shape.Line)
    bar.setAngle(90)
    bar.setColor(QtGui.QColor(STAMP_BLUE))
    bar.setStrokeColor(QtGui.QColor(STAMP_BLUE))
    bar.setDataDefinedProperty(QgsSymbolLayer.Property.StrokeColor, color)
    bar.setDataDefinedProperty(QgsSymbolLayer.Property.FillColor, color)
    marker.appendSymbolLayer(bar)
    background = QgsTextBackgroundSettings()
    background.setEnabled(True)
    background.setType(QgsTextBackgroundSettings.ShapeType.ShapeMarkerSymbol)
    background.setSizeType(QgsTextBackgroundSettings.SizeType.SizeBuffer)
    background.setSize(QtCore.QSizeF(1.5, 1.5))
    background.setSizeUnit(Qgis.RenderUnit.Millimeters)
    background.setMarkerSymbol(marker)
    settings = QgsPalLayerSettings()
    settings.fieldName = ROAD_STAMP_EXPRESSION
    settings.isExpression = True
    settings.multilineAlign = Qgis.LabelMultiLineAlignment.Center
    settings.placement = Qgis.LabelPlacement.Horizontal
    settings.setFormat(_stamp_format(STAMP_BLUE, background))
    settings.dataDefinedProperties().setProperty(QgsPalLayerSettings.Property.Color, color)
    return QgsVectorLayerSimpleLabeling(settings)


def building_layer(features, title, age_limits=None, floor_limits=None):
    age_limits = age_limits or AGE_LIMITS
    floor_limits = floor_limits or FLOOR_LIMITS
    from qgis.core import QgsCategorizedSymbolRenderer, QgsCoordinateTransform, QgsFillSymbol, QgsRendererCategory
    from . import vworld_building_api as vapi

    layer = QgsVectorLayer(f"MultiPolygon?crs={WORK_CRS.authid()}", title, "memory")
    provider = layer.dataProvider()
    provider.addAttributes([QgsField("주용도", QtCore.QMetaType.Type.QString),
                            QgsField("건물명", QtCore.QMetaType.Type.QString),
                            QgsField(BUILDING_AGE_FIELD, QtCore.QMetaType.Type.QString),
                            QgsField(BUILDING_FLOOR_FIELD, QtCore.QMetaType.Type.QString),
                            QgsField(BUILDING_FLOORS_NUMBER_FIELD, QtCore.QMetaType.Type.Int)])
    layer.updateFields()
    transform = QgsCoordinateTransform(WGS84, WORK_CRS, QgsProject.instance())
    rows, uses = [], set()
    for feature in features:
        geometry = geometry_from_geojson(feature.get("geometry"))
        if geometry.isEmpty():
            continue
        row_values = vapi.building_row(feature, None)
        use = row_values.get("주용도") or "미분류"
        geometry.transform(transform)
        geometry.convertToMultiType()
        row = QgsFeature(layer.fields())
        row.setGeometry(geometry)
        row.setAttributes([use, row_values.get("건물명"),
                           building_age_class(row_values.get("사용승인일"), limits=age_limits),
                           building_floor_class(row_values.get("지상층수"), floor_limits),
                           _int_or_none(row_values.get("지상층수"))])
        rows.append(row)
        uses.add(use)
    provider.addFeatures(rows)
    layer.updateExtents()
    categories = [
        QgsRendererCategory(use, QgsFillSymbol.createSimple(
            {"color": building_use_color(use), "outline_color": "#505050", "outline_width": "0.1"}), use)
        for use in sorted(uses)
    ]
    layer.setRenderer(QgsCategorizedSymbolRenderer("주용도", categories))
    return layer


BUILDING_AGE_FIELD = "노후도"
BUILDING_FLOOR_FIELD = "층수구분"
BUILDING_FLOORS_NUMBER_FIELD = "지상층수"


def _int_or_none(value):
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None
UNKNOWN_CLASS = "미상"
UNKNOWN_COLOR = "#d0d0d0"
AGE_LIMITS = (10, 20, 30)
FLOOR_LIMITS = (1, 2, 3, 5, 10)
AGE_COLORS = ("#4daf4a", "#a6d96a", "#fdae61", "#d7191c")
FLOOR_COLORS = ("#fff3b0", "#a1dab4", "#41b6c4", "#2c7fb8", "#253494", "#7a0177")


def parse_limits(text):
    import re

    values = set()
    for part in re.split(r"[,\s]+", str(text or "").strip()):
        if not part:
            continue
        if not part.isdigit() or int(part) < 1:
            raise ValueError(f"'{part}' 는 1 이상 정수가 아닙니다(예: 10, 20, 30)")
        values.add(int(part))
    if not values:
        raise ValueError("경계를 하나 이상 적어 주세요(예: 10, 20, 30)")
    return tuple(sorted(values))


def ramp_hex(stops, count):
    if count == len(stops):
        return list(stops)
    if count == 1:
        return [stops[-1]]
    rgb = [tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)) for color in stops]
    colors = []
    for index in range(count):
        position = index / (count - 1) * (len(rgb) - 1)
        low = min(int(position), len(rgb) - 2)
        t = position - low
        colors.append("#" + "".join(f"{round(a + (b - a) * t):02x}" for a, b in zip(rgb[low], rgb[low + 1])))
    return colors


def age_names(limits):
    limits = tuple(limits)
    return ([f"{limits[0]}년 미만"] + [f"{a}~{b}년" for a, b in zip(limits, limits[1:])]
            + [f"{limits[-1]}년 이상"])


def floor_names(limits):
    names, previous = [], 0
    for limit in limits:
        names.append(f"{limit}층" if limit == previous + 1 else f"{previous + 1}~{limit}층")
        previous = limit
    return names + [f"{previous + 1}층 이상"]


def age_classes(limits=AGE_LIMITS):
    names = age_names(limits)
    return tuple(zip(names, ramp_hex(AGE_COLORS, len(names)))) + ((UNKNOWN_CLASS, UNKNOWN_COLOR),)


def floor_classes(limits=FLOOR_LIMITS):
    names = floor_names(limits)
    return tuple(zip(names, ramp_hex(FLOOR_COLORS, len(names)))) + ((UNKNOWN_CLASS, UNKNOWN_COLOR),)


BUILDING_AGE_CLASSES = age_classes()
BUILDING_FLOOR_CLASSES = floor_classes()


def building_age_class(approval, today=None, limits=AGE_LIMITS):
    import datetime

    try:
        year, month, day = (int(part) for part in str(approval)[:10].split("-"))
    except (TypeError, ValueError):
        return UNKNOWN_CLASS
    today = today or datetime.date.today()
    years = today.year - year - ((today.month, today.day) < (month, day))
    if years < 0:
        return UNKNOWN_CLASS
    names = age_names(limits)
    for limit, name in zip(limits, names):
        if years < limit:
            return name
    return names[-1]


def building_floor_class(floors, limits=FLOOR_LIMITS):
    try:
        floors = int(floors)
    except (TypeError, ValueError):
        return UNKNOWN_CLASS
    if floors <= 0:
        return UNKNOWN_CLASS
    names = floor_names(limits)
    for limit, name in zip(limits, names):
        if floors <= limit:
            return name
    return names[-1]


def building_class_layer(source, field, classes, title):
    from qgis.core import QgsCategorizedSymbolRenderer, QgsFillSymbol, QgsRendererCategory

    layer = source.clone()
    layer.setName(title)
    layer.setRenderer(QgsCategorizedSymbolRenderer(field, [
        QgsRendererCategory(name, QgsFillSymbol.createSimple(
            {"color": color, "outline_color": "#505050", "outline_width": "0.1"}), name)
        for name, color in classes
    ]))
    return layer


BUILDING_USE_COLORS = {
    "단독주택": "#fff3a0",
    "공동주택": "#f39c38",
    "제1종근린생활시설": "#f7b2b2",
    "제2종근린생활시설": "#e8606f",
    "문화및집회시설": "#e07bc0",
    "종교시설": "#c9a0e6",
    "판매시설": "#d9363e",
    "운수시설": "#8c8c8c",
    "의료시설": "#5cc8b0",
    "교육연구시설": "#5bb4f0",
    "노유자시설": "#a6e3d6",
    "수련시설": "#a8d86e",
    "운동시설": "#5fbf4f",
    "업무시설": "#3f63d0",
    "숙박시설": "#b04080",
    "위락시설": "#ff66b3",
    "공장": "#7a3fb0",
    "창고시설": "#9aa8b8",
    "위험물저장및처리시설": "#5a4a6a",
    "자동차관련시설": "#b8b8b8",
    "동물및식물관련시설": "#8b5a2b",
    "자원순환관련시설": "#6b7b4a",
    "교정시설": "#4d4d4d",
    "국방군사시설": "#556b2f",
    "방송통신시설": "#2ea3a3",
    "발전시설": "#e0c030",
    "묘지관련시설": "#7a6650",
    "관광휴게시설": "#ffb86b",
    "장례시설": "#3d3d5c",
    "야영장시설": "#2f7d32",
    "미분류": "#d0d0d0",
}


BUILDING_USE_ORDER = (
    ("단독주택",), ("공동주택",), ("제1종근린생활시설",), ("제2종근린생활시설",), ("문화및집회시설",),
    ("종교시설",), ("판매시설",), ("운수시설",), ("의료시설",), ("교육연구시설",), ("노유자시설",),
    ("수련시설",), ("운동시설",), ("업무시설",), ("숙박시설",), ("위락시설",), ("공장",), ("창고시설",),
    ("위험물저장및처리시설",), ("자동차관련시설",), ("동물및식물관련시설",),
    ("자원순환관련시설", "분뇨쓰레기처리시설"), ("교정시설", "교정및군사시설"), ("국방군사시설",),
    ("방송통신시설",), ("발전시설",), ("묘지관련시설",), ("관광휴게시설",), ("장례시설", "장례식장"),
    ("야영장시설",),
)
_BUILDING_USE_RANK = {name: rank for rank, names in enumerate(BUILDING_USE_ORDER) for name in names}


def building_use_rank(use):
    import re

    key = re.sub(r"[\s·ㆍ.,]", "", str(use or ""))
    if key in ("", "미분류"):
        return len(BUILDING_USE_ORDER) + 1
    return _BUILDING_USE_RANK.get(key, len(BUILDING_USE_ORDER))


def building_use_color(use):
    rank = building_use_rank(use)
    if rank < len(BUILDING_USE_ORDER):
        return BUILDING_USE_COLORS[BUILDING_USE_ORDER[rank][0]]
    if rank > len(BUILDING_USE_ORDER):
        return BUILDING_USE_COLORS["미분류"]
    return stable_color(use or "미분류")


def renderer_codes(layer):
    from qgis.core import QgsCategorizedSymbolRenderer

    renderer = layer.renderer() if hasattr(layer, "renderer") else None
    if isinstance(renderer, QgsCategorizedSymbolRenderer):
        return {str(category.value()) for category in renderer.categories()}
    return set()


def sort_theme_layers(layers):
    from .farm_forest_file import FARMLAND_LEGEND, FOREST_LEGEND
    from .ecology_file import ECOLOGY_LEGEND
    from .river_road_file import RIPARIAN_LEGEND, RIVER_LEGEND, ROAD_LEGEND, SMALL_RIVER_LEGEND

    farmland = {code for code, _label, _color in FARMLAND_LEGEND}
    forest = {code for code, _label, _color in FOREST_LEGEND}
    ecology = {code for code, _label, _color in ECOLOGY_LEGEND}
    road = {code for code, _label, _color in ROAD_LEGEND}
    river = {code for legend in (RIVER_LEGEND, SMALL_RIVER_LEGEND, RIPARIAN_LEGEND) for code, _label, _color in legend}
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
        elif codes and codes <= road:
            key = "road"
        elif codes and codes <= river:
            key = "river"
        elif layer.name().startswith("생태자연도") or (codes and codes <= ecology):
            key = "ecology"
        else:
            continue
        if layer not in found.setdefault(key, []):
            found[key].append(layer)
    return found


def empty_theme_layer(name, legend):
    from .farm_forest_file import apply_legend

    layer = QgsVectorLayer(f"MultiPolygon?crs={WORK_CRS.authid()}&field=MNUM:string(40)", name, "memory")
    if legend:
        apply_legend(layer, legend)
    layer.setCustomProperty("k_auto/zone_empty", True)
    return layer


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
        self.zone, self.zone_crs = zone, zone_crs
        view_5186, self.view_margin = view_rect(zone, zone_crs)
        self.view_4326 = transformed(QgsGeometry.fromRect(data_rect(view_5186)), WORK_CRS, WGS84)
        self.view_5186 = view_5186
        self.region_shapes = []
        self.zone_pnus = set()
        self._cancel_event = threading.Event()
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
        self._posted = None
        self._download_task = None
        self._ngii = None

    def api_key(self):
        edit = getattr(self.dock, "input_API", None)
        return edit.text().strip() if edit is not None else ""

    def logged_in(self):
        from .vworld_login import ensure_vworld_login

        return ensure_vworld_login(self.dock)[0]

    def _post(self, percent, text):
        self._posted = (percent, text)

    def _threaded(self, func, *args, **kwargs):
        def tick():
            if getattr(self, "_posted", None) is not None:
                percent, text = self._posted
                self._posted = None
                self.report(percent, text)

        return run_blocking(func, *args, on_tick=tick, **kwargs)

    def note(self, title, reason):
        from .error_text import humanize

        reason = humanize(reason, 400)
        self.notes.append((title, reason))
        print(f"[종합분석] {title} 건너뜀: {reason}")

    def start(self):
        steps = [(5, "시군구", "구역계가 걸친 시군구 찾는 중...", self.step_regions)]
        steps.append((10, "지목·소유자", "VWorld 연속지적도 받는 중...", self.step_cadastral))
        if "plan" in self.wanted:
            steps.append((22, "관리계획", "VWorld 관리계획(용도지역·지구·시설·지구단위) 받는 중...", self.step_plan))
        if self.wanted & {"building", "building_age", "building_floor"}:
            steps.append((26, "건축물", "건축물 정보 받는 중...", self.step_building))
        if "elevation" in self.wanted:
            steps.append((30, "표고·경사", "수치지형도 준비 중...", self.step_elevation))
        if "farm" in self.wanted:
            steps.append((55, "농지·산지", "농지·산지 준비 중...", self.step_farm))
        if self.wanted & {"road", "river", "plan"}:
            steps.append((58, "수치지형도 백판", "수치지형도 백판 준비 중...", self.step_topo_base))
        if "road" in self.wanted:
            steps.append((60, "도로구역·접도구역", "도로구역·접도구역 준비 중...", self.step_road))
        if "river" in self.wanted:
            steps.append((65, "하천·수변구역", "하천·수변구역 준비 중...", self.step_river))
        if "ecology" in self.wanted:
            steps.append((70, "생태자연도", "생태자연도 준비 중...", self.step_ecology))
        if "ecvam" in self.wanted:
            steps.append((78, "국토환경성평가", "국토환경성평가지도 준비 중...", self.step_ecvam))
        self._steps = steps
        self._next()

    def cancel(self):
        self.cancelled = True
        self._cancel_event.set()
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
        if title in ("시군구", "지목·소유자", "관리계획", "건축물", "국토환경성평가", "수치지형도 백판") \
                or not self.regions_failed:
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

    def _watch_download(self, label):
        from .download_progress_file import DownloadWatcher

        self._watcher = getattr(self, "_watcher", None) or DownloadWatcher(None, lambda text: self.report(None, text))
        self._watcher.watch(self._download_task, label)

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
        self.region_shapes = []
        codes, basis = self._threaded(zone_region_codes, self.zone_4326, self.api_key(), self.fetch,
                                      self.region_shapes)
        self.regions = regions_from_codes(codes)
        names = ", ".join(f"{r['sido']} {r['name']}" for r in self.regions) or "없음"
        self.report(None, f"구역계가 걸친 시군구({basis}): {names}")
        print(f"[종합분석] 시군구({basis}): {names}")
        if not self.regions:
            raise RuntimeError("구역계가 걸친 시군구를 찾지 못했습니다(구역계 좌표계를 확인하세요).")
        self._next()

    def step_cadastral(self):
        spatial = getattr(self.dock, "spatial_tools_controller", None)
        codes = []
        view_km2 = self.view_5186.width() * self.view_5186.height() / 1e6
        if view_km2 > NEIGHBOR_VIEW_MAX_KM2:
            codes = [region["code"] for region in self.regions]
            names = ", ".join(region["name"] for region in self.regions)
            self.note("지적 백판", f"보여 줄 범위가 {view_km2:,.0f}km² 로 넓어 주변 시군 연속지적도는 받지 않음"
                                f"(구역계가 걸친 {names}만)")
        else:
            try:
                codes, _basis = self._threaded(zone_region_codes, self.view_4326, self.api_key(), self.fetch)
            except Exception as error:
                print(f"[종합분석] 지적 시군구 찾기 실패: {error}")
        jobs = []
        for region in regions_from_codes(codes):
            district = "세종시" if region["token"] == "세종" else region["name"]
            job = spatial.cadastral_download_job(create=False, province=region["province"], district=district) \
                if spatial is not None else None
            if job is not None and all(other["district"] != district for other in jobs):
                jobs.append(job)
        if not jobs:
            self._cadastral_from_api("연속지적도 파일 작업을 만들지 못함")
            return
        self._cad = {"jobs": jobs, "zips": [], "ready": False}
        self._cadastral_download_next()

    def _cadastral_download_next(self):
        cad = self._cad
        while cad["jobs"]:
            job = cad["jobs"][0]
            versions = theme.local_versions(job["folder"], job["version_regex"])
            if not versions:
                break
            cad["jobs"].pop(0)
            cad["zips"].append((job, versions[0][2]))
        if self.cancelled:
            self._next()
            return
        if not cad["jobs"]:
            self._cadastral_from_files()
            return
        if not cad["ready"]:
            if not self.logged_in():
                self._cadastral_from_api("받아 둔 연속지적도가 없고 브이월드 로그인이 안 돼 있음")
                return
            cad["ready"] = True
        spatial = getattr(self.dock, "spatial_tools_controller", None)
        pending = cad["jobs"].pop(0)
        job = spatial.cadastral_download_job(create=True, province=pending["province"], district=pending["district"])
        label = f"연속지적도 {job['district']} 받는 중... (VWorld 파일)"
        self.report(None, label)
        state = {}

        def done(result):
            state["result"] = result

        self._download_task = theme.vworld_download_matching_file(
            self.dock, job["dataset_id"], job["regex"], job["folder"],
            save_name_builder=lambda filename, base_date: theme.labeled_filename(filename, base_date, "연속지적도"),
            result_callback=done,
        )
        self._watch_download(label)
        if not self._download_task and "result" not in state:
            self._download_task = None
            self._cadastral_from_api(f"연속지적도 {job['district']} 받기를 시작하지 못함")
            return
        self._wait(lambda: "result" in state, lambda: self._cadastral_downloaded(job, state["result"]))

    def _cadastral_downloaded(self, job, result):
        from . import download_registry as registry

        self._download_task = None
        status = result.get("status")
        if status == "cancelled":
            self._next()
            return
        if status not in ("downloaded", "skipped"):
            reason = "VWorld 에 파일 없음" if status == "not_found" else result.get("error", status)
            self._cadastral_from_api(f"연속지적도 {job['district']} 받기 실패({reason})")
            return
        registry.remember("연속지적도", job["province_key"], job["root"])
        self._cad["zips"].append((job, result["path"]))
        self._cadastral_download_next()

    def _landprice(self, parcels):
        import datetime

        from . import landprice_api as lp

        key = self.api_key()
        if not key:
            self.note("공시지가", "VWorld API 인증키가 없습니다(설정 탭)")
            return
        if not self.zone_pnus:
            self.note("공시지가", "구역계에 걸친 필지(PNU)가 없습니다")
            return
        self.report(None, f"공시지가 조회 중... {len(self.zone_pnus):,}필지 (VWorld 개별공시지가)")

        def lookup():
            queries, _checks = lp.plan_queries(key, self.zone_pnus, None, datetime.date.today().year)
            records, _calls = lp.fetch_records(key, queries)
            return lp.pick_prices(records, self.zone_pnus)

        try:
            prices = self._threaded(lookup)
        except Exception as error:
            self.note("공시지가", f"공시지가 조회 실패: {error}")
            return
        if not prices:
            self.note("공시지가", "구역계 필지의 공시지가를 찾지 못했습니다")
            return
        layer = landprice_layer(parcels, prices, f"공시지가 ({self.zone_title})",
                                getattr(self, "landprice_breaks", None),
                                getattr(self, "landprice_classes", None) or LANDPRICE_CLASSES)
        saved = save_layer(layer, os.path.join(self.folder, "연속지적도.gpkg"), "landprice",
                           f"공시지가 ({self.zone_title})")
        saved.setRenderer(layer.renderer().clone())
        saved.setCustomProperty(LANDPRICE_STATS_PROPERTY, layer.customProperty(LANDPRICE_STATS_PROPERTY))
        self.sources["landprice"] = [saved]

    def _cadastral_from_files(self):
        import hashlib

        from .farm_forest_file import clip_files_to_rect
        from .range_select import safe_name

        rect = data_rect(self.view_5186)
        box = (round(rect.xMinimum()), round(rect.yMinimum()), round(rect.xMaximum()), round(rect.yMaximum()))
        tag = hashlib.md5(repr(box).encode()).hexdigest()[:6]
        clipped = []
        try:
            for job, zip_path in self._cad["zips"]:
                if self.cancelled:
                    self._next()
                    return
                self.report(None, f"연속지적도 {job['district']} 범위로 자르는 중...")
                shp_paths = theme.run_without_freezing(theme.prepare_shapefiles, zip_path)
                folder = os.path.join(job["folder"], f"범위_{safe_name(self.zone_title)}")
                clipped += theme.run_without_freezing(clip_files_to_rect, shp_paths, folder, box, tag)
            if self.cancelled:
                self._next()
                return
            features = shapefile_features(clipped)
        except Exception as error:
            self._cadastral_from_api(f"연속지적도 파일 풀기·자르기 실패({error})")
            return
        names = ", ".join(job["district"] for job, _path in self._cad["zips"])
        print(f"[종합분석] 지적: VWorld 연속지적도 파일({names}) {len(features):,}필지")
        self._cadastral_continue(features)

    def _cadastral_from_api(self, reason):
        key = self.api_key()
        wanted = bool(self.wanted & CADASTRAL_THEMES)
        if not key:
            self.note("지목·소유자" if wanted else "지적 백판", f"{reason}, VWorld API 인증키도 없습니다(설정 탭)")
            self._next()
            return
        self.note("지적(API 로 대신)", reason)
        count = [0]

        def progress(added):
            count[0] += added
            self._post(None, f"VWorld 연속지적도 받는 중... {count[0]:,}필지 (구역계 주변까지 · 백판 · API)")

        features = self._threaded(fetch_cadastral_features, key, self.view_4326, self.fetch, progress=progress)
        self._cadastral_continue(features)

    def _cadastral_continue(self, features):
        key = self.api_key()
        wanted = bool(self.wanted & CADASTRAL_THEMES)
        base = cadastral_layer(features, self.view_4326)
        if base.featureCount():
            self.sources["base"] = [save_layer(base, os.path.join(self.folder, "연속지적도.gpkg"), "base",
                                               f"지적 백판 ({self.zone_title})")]
        layer = cadastral_layer(features, self.zone_4326)
        if layer.featureCount() == 0:
            if wanted:
                self.note("지목·소유자", "구역계 안에 연속지적도 필지가 없습니다")
            self._next()
            return
        pnus = {str(f["pnu"] or "") for f in layer.getFeatures()} if layer.fields().indexOf("pnu") >= 0 else set()
        self.zone_pnus = {pnu for pnu in pnus if len(pnu) == 19}
        if "landprice" in self.wanted:
            self._landprice(layer)
        if not wanted:
            self._next()
            return
        self._owner_from_ledger(features, pnus)

    def _owner_from_ledger(self, features, pnus):
        from .elevation_analysis_file import default_data_root

        provinces = []
        for region in regions_from_codes({pnu[:5] for pnu in pnus}):
            if region["province"] not in provinces:
                provinces.append(region["province"])
        jobs = [ledger_job(default_data_root(), province) for province in provinces]
        if not jobs:
            self._owner_from_api(features, pnus, "토지(임야)대장 시도를 찾지 못함")
            return
        self._ledger = {"features": features, "pnus": pnus, "jobs": jobs, "zips": [], "ready": False}
        self._ledger_next()

    def _ledger_next(self):
        ledger = self._ledger
        while ledger["jobs"]:
            job = ledger["jobs"][0]
            versions = theme.local_versions(job["folder"], job["version_regex"])
            if not versions:
                break
            ledger["jobs"].pop(0)
            ledger["zips"].append(versions[0][2])
        if self.cancelled:
            self._next()
            return
        if not ledger["jobs"]:
            self._ledger_read()
            return
        if not ledger["ready"]:
            if not self.logged_in():
                self._owner_from_api(ledger["features"], ledger["pnus"], "받아 둔 토지(임야)대장이 없고 브이월드 로그인이 안 돼 있음")
                return
            ledger["ready"] = True
        job = ledger["jobs"].pop(0)
        os.makedirs(job["folder"], exist_ok=True)
        label = f"토지(임야)대장 {job['label']} 받는 중... (VWorld 데이터마켓, 시도 파일이라 오래 걸릴 수 있음)"
        self.report(None, label)
        state = {}

        def done(result):
            state["result"] = result

        self._download_task = theme.vworld_download_matching_file(
            self.dock, LEDGER_DATASET_ID, job["regex"], job["folder"],
            save_name_builder=lambda filename, base_date: theme.labeled_filename(filename, base_date, LEDGER_LABEL),
            result_callback=done, detail_url=LEDGER_LIST_URL,
        )
        self._watch_download(label)
        if not self._download_task and "result" not in state:
            self._download_task = None
            self._owner_from_api(ledger["features"], ledger["pnus"], f"토지(임야)대장 {job['label']} 받기를 시작하지 못함")
            return
        self._wait(lambda: "result" in state, lambda: self._ledger_downloaded(job, state["result"]))

    def _ledger_downloaded(self, job, result):
        self._download_task = None
        status = result.get("status")
        if status == "cancelled":
            self._next()
            return
        if status not in ("downloaded", "skipped"):
            reason = "VWorld 에 파일 없음" if status == "not_found" else result.get("error", status)
            self._owner_from_api(self._ledger["features"], self._ledger["pnus"],
                                 f"토지(임야)대장 {job['label']} 받기 실패({reason})")
            return
        self._ledger["zips"].append(result["path"])
        self._ledger_next()

    def _ledger_read(self):
        ledger = self._ledger
        self.report(None, f"토지(임야)대장에서 소유구분 찾는 중... {len(ledger['pnus']):,}필지")
        try:
            found = self._threaded(ledger_owner_codes, ledger["zips"], ledger["pnus"])
        except Exception as error:
            self._owner_from_api(ledger["features"], ledger["pnus"], f"토지(임야)대장 읽기 실패({error})")
            return
        from .owner_classification_file import classify_owner_category

        owners = {pnu: classify_owner_category(values[0]) for pnu, values in found.items()}
        self.krc_pnus = {pnu for pnu, values in found.items() if len(values) > 2 and is_krc_owner(values[0], values[2])}
        names = ", ".join(os.path.basename(path) for path in ledger["zips"])
        print(f"[종합분석] 소유자: 토지(임야)대장({names}) {len(found):,}/{len(ledger['pnus']):,}필지")
        missing = {pnu for pnu in ledger["pnus"] if pnu not in owners}
        key = self.api_key()
        if missing and key:
            self.report(None, f"토지(임야)대장에 없는 {len(missing):,}필지 소유자 조회 중... (VWorld 토지소유정보)")
            try:
                owners.update(self._threaded(owner_categories, key, missing))
            except Exception as error:
                self.note("소유자", f"대장에 없는 {len(missing):,}필지 소유정보 조회 실패: {error}")
        self._cadastral_finish(ledger["features"], owners)

    def _owner_from_api(self, features, pnus, reason=None):
        key = self.api_key()
        if reason:
            self.note("소유자(API 로 대신)", reason)
        owners = {}
        if not key:
            self.note("소유자", "VWorld API 인증키가 없어 소유정보를 조회하지 못했습니다(설정 탭)")
        else:
            self.report(18, f"소유자 조회 중... {len(pnus):,}필지 (VWorld 토지소유정보)")

            def owner_progress(query_index, query_total, page_number, page_total, record_count):
                self._post(None, f"소유자 조회 중... {query_index}/{query_total}묶음 · 응답 {record_count:,}건")

            try:
                owners = self._threaded(owner_categories, key, pnus, progress=owner_progress)
            except Exception as error:
                self.note("소유자", f"소유정보 조회 실패: {error}")
        self._cadastral_finish(features, owners)

    def _cadastral_finish(self, features, owners):
        layer = cadastral_layer(features, self.zone_4326, owners, krc_pnus=getattr(self, "krc_pnus", None))
        saved = save_layer(layer, os.path.join(self.folder, "연속지적도.gpkg"), "cadastral",
                           f"연속지적도 ({self.zone_title})")
        if not owners:
            saved.setCustomProperty("k_auto/zone_no_owner", True)
        self.sources["cadastral"] = [saved]
        self._next()

    def step_plan(self):
        key = self.api_key()
        map_layers = {}
        if not key:
            self.note("관리계획 그림", "VWorld API 인증키가 없어 그림용 자료를 못 받습니다(설정 탭)")
        else:
            gpkg = os.path.join(self.folder, "관리계획.gpkg")
            area = self.view_4326
            for theme_key, title, codes, field in PLAN_THEMES:
                for code in codes:
                    if self.cancelled:
                        break
                    name = api_layer_name(code)
                    self.report(None, f"관리계획(그림): {name} 받는 중... (VWorld API)")
                    QtWidgets.QApplication.processEvents()
                    try:
                        features = self._threaded(fetch_cadastral_features, key, area, self.fetch, code=code)
                    except Exception as error:
                        print(f"[종합분석] {name} {code} 받기 실패: {error}")
                        continue
                    if not features:
                        continue
                    layer = plan_layer(features, field, name,
                                       dissolve=theme_key in ("zoning", "use_district"))
                    renderer = layer.renderer()
                    saved = save_layer(layer, gpkg, f"{theme_key}_{code}", name)
                    saved.setRenderer(renderer.clone())
                    stamp = zoning_stamp_labeling if theme_key in ("zoning", "use_district") else (
                        road_stamp_labeling if code == ROAD_DATA_CODE else None)
                    if stamp is not None:
                        saved.setLabeling(stamp())
                        saved.setLabelsEnabled(True)
                    map_layers.setdefault(theme_key, []).append(saved)
        self.sources["plan_map"] = map_layers
        self._plan_area_start()

    def _plan_area_start(self):
        from .elevation_analysis_file import default_data_root

        topic = getattr(self.dock, "continuous_theme_controller", None)
        root = (topic._effective_root() if topic is not None and hasattr(topic, "_effective_root")
                else default_data_root())
        provinces = []
        for region in self.regions:
            if region["province"] not in provinces:
                provinces.append(region["province"])
        jobs = [(part, plan_download_job(root, province, code))
                for province in provinces for part, codes in PLAN_DOWNLOAD_CODES.items() for code in codes]
        self._plan = {"jobs": [(part, job) for part, job in jobs if job is not None], "zips": [], "failed": set(),
                      "ready": False}
        if not self._plan["jobs"]:
            self._plan_area_finish()
            return
        self._plan_download_next()

    def _plan_download_next(self):
        plan = self._plan
        while plan["jobs"]:
            part, job = plan["jobs"][0]
            versions = theme.local_versions(job["folder"], job["version_regex"])
            if not versions:
                break
            plan["jobs"].pop(0)
            plan["zips"].append((part, job, versions[0][2]))
        if self.cancelled or not plan["jobs"]:
            self._plan_area_finish()
            return
        if not plan["ready"]:
            if not self.logged_in():
                missing = sorted({part for part, _job in plan["jobs"]})
                plan["failed"].update(missing)
                names = ", ".join(dict(PLAN_PARTS_TITLES)[part] for part in missing)
                self.note("관리계획 면적", f"받아 둔 연속주제도가 없고 브이월드 로그인이 안 돼 있어 API 자료로 셈({names})")
                plan["jobs"] = []
                self._plan_area_finish()
                return
            plan["ready"] = True
        part, job = plan["jobs"].pop(0)
        job = plan_download_job(job["root"], job["province"], job["code"], create=True)
        label = f"관리계획(면적): {job['label']} 받는 중... (VWorld 연속주제도, 남은 {len(plan['jobs'])}개)"
        self.report(None, label)
        state = {}

        def done(result):
            state["result"] = result

        self._download_task = theme.vworld_download_matching_file(
            self.dock, job["dataset_id"], job["regex"], job["folder"],
            save_name_builder=lambda filename, base_date, label=job["name_label"]: theme.labeled_filename(
                filename, base_date, label),
            result_callback=done,
        )
        self._watch_download(label)
        if not self._download_task and "result" not in state:
            self._download_task = None
            plan["failed"].add(part)
            self.note("관리계획 면적", f"{job['label']} 받기를 시작하지 못해 API 자료로 셈")
            QtCore.QTimer.singleShot(0, self._plan_download_next)
            return
        self._wait(lambda: "result" in state, lambda: self._plan_downloaded(part, job, state["result"]))

    def _plan_downloaded(self, part, job, result):
        from . import download_registry as registry

        self._download_task = None
        status = result.get("status")
        if status in ("downloaded", "skipped"):
            registry.remember(theme.REGISTRY_KIND, job["province_key"], job["root"])
            self._plan["zips"].append((part, job, result["path"]))
        elif status == "not_found":
            pass
        elif status != "cancelled":
            self._plan["failed"].add(part)
            self.note("관리계획 면적", f"{job['label']} 받기 실패({result.get('error', status)}) — API 자료로 셈")
        self._plan_download_next()

    def _plan_area_finish(self):
        import hashlib

        from .farm_forest_file import clip_files_to_rect
        from .range_select import safe_name

        plan = self._plan
        rect = self._zone_range_rect()
        box = (round(rect.xMinimum()), round(rect.yMinimum()), round(rect.xMaximum()), round(rect.yMaximum()))
        tag = hashlib.md5(repr(box).encode()).hexdigest()[:6]
        clipped = {}
        for part, job, zip_path in plan["zips"]:
            if self.cancelled:
                break
            try:
                self.report(None, f"관리계획(면적): {job['label']} 범위로 자르는 중...")
                shp_paths = theme.run_without_freezing(theme.prepare_shapefiles, zip_path)
                folder = os.path.join(job["folder"], f"범위_{safe_name(self.zone_title)}")
                clipped.setdefault(part, []).extend(
                    theme.run_without_freezing(clip_files_to_rect, shp_paths, folder, box, tag))
            except Exception as error:
                plan["failed"].add(part)
                self.note("관리계획 면적", f"{job['label']} 풀기·자르기 실패({error}) — API 자료로 셈")
        map_layers = self.sources.get("plan_map") or {}
        for part, title in PLAN_PARTS_TITLES:
            if part in plan["failed"]:
                if map_layers.get(part):
                    self.sources[part] = list(map_layers[part])
                continue
            keep = UNIT_PLAN_FILTER if part == "unit_plan" else None
            self.sources[part] = [plan_area_layer(clipped.get(part, []), f"{title}(연속주제도)", keep)]
        self._next()

    def step_building(self):
        age_limits = getattr(self, "building_age_limits", None) or AGE_LIMITS
        floor_limits = getattr(self, "building_floor_limits", None) or FLOOR_LIMITS
        self.sources["building_classes"] = {"building_age": age_classes(age_limits),
                                            "building_floor": floor_classes(floor_limits)}
        from . import building_register_api as api
        from . import vworld_building_api as vapi

        key = self.api_key()
        if key:
            self.report(None, "VWorld 건축물정보(건물 도형) 받는 중...")
            box = self.view_4326.boundingBox()
            try:
                features = run_blocking(vapi.fetch_buildings, key,
                                        (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()),
                                        cancel_event=self._cancel_event)
                layer = building_layer(features, f"건축물정보 ({self.zone_title})", age_limits, floor_limits)
                renderer = layer.renderer()
                saved = save_layer(layer, os.path.join(self.folder, "건축물.gpkg"), "building",
                                   f"건축물정보 ({self.zone_title})")
                saved.setRenderer(renderer.clone())
                if "building" in self.wanted:
                    self.sources["building"] = [saved]
                if "building_age" in self.wanted:
                    self.sources["building_age"] = [building_class_layer(
                        saved, BUILDING_AGE_FIELD, age_classes(age_limits), f"건축물 노후도 ({self.zone_title})")]
                if "building_floor" in self.wanted:
                    self.sources["building_floor"] = [building_class_layer(
                        saved, BUILDING_FLOOR_FIELD, floor_classes(floor_limits), f"건축물 층수 ({self.zone_title})")]
            except Exception as error:
                self.note("건축물", f"VWorld 건축물정보 받기 실패: {error}")
        else:
            self.note("건축물", "VWorld API 인증키가 없어 건물 도형을 못 받습니다(설정 탭)")

        edit = getattr(self.dock, "input_datagokr_key", None)
        register_key = edit.text().strip() if edit is not None else ""
        if not register_key:
            self.note("건축물", "공공데이터포털 인증키가 없어 건축물대장 주용도를 못 셉니다(설정 탭)")
        elif not self.zone_pnus:
            self.note("건축물", "구역계에 걸친 필지(PNU)가 없어 건축물대장을 조회하지 못했습니다")
        else:
            self.report(None, f"건축물대장 조회 중... 구역계 필지 {len(self.zone_pnus):,}개 (공공데이터포털)")

            def progress(stage, done, total, received):
                what = "법정동별 건물 수 확인" if stage == "count" else "건물 정보 받기"
                self._post(None, f"건축물대장 조회 중... {what} 요청 {done:,}/{total:,}건 · 받은 건물 {received:,}건 "
                                 "(공공데이터포털)")

            from .elevation_analysis_file import default_data_root

            cache_dir = os.path.join(default_data_root(), api.CACHE_FOLDER_NAME)
            try:
                results, errors, _stats = self._threaded(api.fetch_many_cached, register_key, self.zone_pnus, cache_dir,
                                                         cancel_event=self._cancel_event, progress=progress)
                if _stats.get("cached_parcels"):
                    print(f"[종합분석] 건축물대장: 3일 안에 조회해 둔 {_stats['cached_parcels']:,}필지는 보관 자료로 씀"
                          f"(새로 조회 {len(self.zone_pnus) - _stats['cached_parcels']:,}필지)")
            except Exception as error:
                partial = getattr(error, "partial", None)
                if partial is None:
                    self.note("건축물", f"건축물대장 조회 실패: {error}")
                    results, errors = None, {}
                else:
                    results, errors = partial
                    self.note("건축물", f"건축물대장 일부만 조회: {error}")
            if results is not None:
                counts, ages, floors = {}, {}, {}
                for pnu, items in results.items():
                    for item in items:
                        row = api.building_row(pnu, item)
                        use = row.get("주용도") or "미분류"
                        counts[use] = counts.get(use, 0) + 1
                        age = building_age_class(row.get("사용승인일"), limits=age_limits)
                        ages[age] = ages.get(age, 0) + 1
                        floor = building_floor_class(row.get("지상층수"), floor_limits)
                        floors[floor] = floors.get(floor, 0) + 1
                for name, value in (("building", counts), ("building_age", ages), ("building_floor", floors)):
                    if name in self.wanted:
                        self.sources[f"{name}_counts"] = value
                if errors:
                    self.note("건축물", f"건축물대장 조회 오류 {len(errors):,}필지(그 필지 건물은 빠짐)")
        self._next()

    def elevation_controller(self):
        tools = getattr(self.dock, "spatial_tools_controller", None)
        return getattr(tools, "elevation_controller", None)

    def step_elevation(self):
        from .elevation_analysis_file import SOURCE_NGII

        ctrl = self.elevation_controller()
        if ctrl is None:
            raise RuntimeError("표고경사 탭을 찾지 못했습니다")
        source = getattr(self, "elevation_source", None) or getattr(ctrl, "source", lambda: None)()
        print(f"[종합분석] 표고·경사 자료: {'국토지리정보원 수치지형도' if source == SOURCE_NGII else 'VWorld 수치지형도'}")
        if source == SOURCE_NGII:
            self._step_elevation_ngii()
        else:
            self._step_elevation_vworld()

    def _step_elevation_vworld(self):
        ctrl = self.elevation_controller()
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
            self._build_elevation_vworld()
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
        self._watch_download(f"수치지형도 받는 중... {filename}")
        if not self._download_task:
            self._download_task = None
            self.note("표고·경사", f"{filename} 받기를 시작하지 못했습니다")
            QtCore.QTimer.singleShot(0, self._download_next_zip)
            return
        self._wait(lambda: state["done"], self._after_zip)

    def _after_zip(self):
        self._download_task = None
        self._download_next_zip()

    def _build_elevation_vworld(self):
        from .zone_report_file import safe_name

        ctrl = self.elevation_controller()
        if not self._elevation_zips:
            self.note("표고·경사", "쓸 수 있는 수치지형도가 없습니다")
            self._next()
            return
        self.report(35, "수치지형도 압축 풀고 등고선 찾는 중...")
        contours = []
        broken = []
        for zip_path in self._elevation_zips:
            extracted = os.path.join(os.path.dirname(zip_path), "수치지형도_SHP")
            found = ctrl._find_contour_shapefiles(extracted) if ctrl._extracted_complete(extracted) else []
            if not found:
                ctrl._background(ctrl._extract_zip_safely, zip_path, extracted)
                found = ctrl._find_contour_shapefiles(extracted)
            broken += ctrl._extract_skipped(extracted)
            contours += found
            QtWidgets.QApplication.processEvents()
        if broken:
            shown = ", ".join(os.path.splitext(name)[0] for name in broken[:5]) + (" 등" if len(broken) > 5 else "")
            self.note("수치지형도 일부 도엽", f"VWorld 원본 ZIP 에서 깨진 도엽 {len(broken)}장 제외({shown})")
        if not contours:
            raise RuntimeError("수치지형도에서 등고선(F0010000)을 찾지 못했습니다")

        work = os.path.join(self.folder, "표고경사")
        os.makedirs(work, exist_ok=True)
        analysis_name = f"종합분석_{safe_name(self.zone_title)}"
        ctrl._remove_result_group(analysis_name)
        margin = ogr.CreateGeometryFromWkt(QgsGeometry.fromRect(data_rect(self.view_5186)).asWkt())
        near = ctrl._background(ctrl._contours_near, contours, margin, WORK_CRS.authid())
        if not near:
            raise RuntimeError("구역계 근처의 등고선 도엽이 없습니다(구역계 위치·좌표계 확인)")
        self.report(42, f"구역계 근처 등고선 {len(near)}개 도엽을 잘라 합치는 중... (전체 {len(contours)}장)")
        QtWidgets.QApplication.processEvents()
        source_gpkg = os.path.join(work, "원본등고선.gpkg")
        ctrl._background(ctrl._merge_contours, near, source_gpkg, WORK_CRS.authid(), margin)
        self._make_elevation_outputs(work, analysis_name, source_gpkg)

    def _make_elevation_outputs(self, work, analysis_name, source_gpkg):
        ctrl = self.elevation_controller()
        self.report(48, "TIN 표고·경사도 만드는 중...")
        QtWidgets.QApplication.processEvents()
        interval = getattr(self, "elevation_interval", None) or ctrl.contour_interval.value()
        slope_interval = getattr(self, "slope_interval", None) or ctrl.slope_interval.value()
        ctrl._build_elevation_outputs(
            work, analysis_name, source_gpkg, None,
            float(ctrl.pixel_size.value()), interval, WORK_CRS.authid(),
            True, True, slope_interval,
        )
        project = QgsProject.instance()
        for key, name in (("elevation", f"{analysis_name}_TIN 표고"), ("slope", f"{analysis_name}_경사도(°)")):
            layers = [layer for layer in project.mapLayersByName(name) if isinstance(layer, QgsRasterLayer)]
            if layers and getattr(self, "elevation_auto", None) and (
                    (key == "elevation" and getattr(self, "elevation_auto_breaks", False))
                    or (key == "slope" and getattr(self, "slope_auto", False))):
                self._auto_raster_style(ctrl, layers[0], key)
            if layers:
                self.sources[key] = [layers[0].clone()]
                self.sources.setdefault("tab_layer_ids", []).append(layers[0].id())
            else:
                self.note("표고" if key == "elevation" else "경사", "결과 래스터를 만들지 못했습니다(표고경사 탭 상태 글 참고)")
        self._next()

    def _auto_raster_style(self, ctrl, layer, key):
        from .zone_report_file import AUTO_SLOPE_STEPS, AUTO_STEPS, auto_breaks, raster_percentiles

        zone, zone_crs = self.elevation_auto
        title, unit = ("표고", "m") if key == "elevation" else ("경사", "°")
        try:
            self.report(None, f"대상지 {title} 분포 보는 중... ({title} 구간 자동)")
            values = raster_percentiles(layer, zone, zone_crs)
            if not values:
                raise RuntimeError(f"구역계 안 {title} 값이 없음")
            breaks = auto_breaks(*values, AUTO_STEPS if key == "elevation" else AUTO_SLOPE_STEPS)
            if key == "elevation":
                ctrl._style_tin(layer, breaks)
            else:
                ctrl._style_slope(layer, breaks)
            step = breaks[1] - breaks[0] if len(breaks) > 1 else breaks[0]
            print(f"[종합분석] {title} 구간 자동: 대상지 {title} {values[0]:.1f}~{values[1]:.1f}{unit}(아래·위 5% 뺌) → "
                  f"{step:g}{unit} 간격 {', '.join(f'{v:g}' for v in breaks)}")
        except Exception as error:
            self.note(f"{title} 구간 자동", f"대상지 {title}로 구간을 정하지 못해 표고경사 탭 값으로 칠함({error})")


    def topo_controller(self):
        return getattr(self.dock, "topo_map_controller", None)

    def _topo_folder(self):
        from .elevation_analysis_file import NGII_SCALE, default_data_root
        from .topo_map_file import TOP_FOLDER, scale_folder_name

        topo = self.topo_controller()
        root = topo._effective_root() if topo is not None else default_data_root()
        return os.path.join(root, TOP_FOLDER, scale_folder_name(NGII_SCALE))

    def _step_elevation_ngii(self):
        if self.elevation_controller() is None:
            raise RuntimeError("표고경사 탭을 찾지 못했습니다")
        self._ngii_prepare(self._build_elevation_ngii, "표고·경사")

    def _ngii_prepare(self, then, title):
        from . import ngii_api
        from .elevation_analysis_file import NGII_SCALE
        from .topo_map_file import CRS_5179, find_sheets, have_sheet, read_index
        from .zone_report_file import transformed

        area = transformed(QgsGeometry.fromRect(data_rect(self.view_5186)), WORK_CRS,
                           QgsCoordinateReferenceSystem(CRS_5179))
        self.report(None, "국토지리정보원 수치지형도(1:5,000) 도엽 찾는 중...")
        items = self._threaded(find_sheets, [area], NGII_SCALE, self._cancel_event)
        usable = [item for item in items if ngii_api.downloadable(item)]
        if not usable:
            raise RuntimeError("구역계 범위에 받을 수 있는 수치지형도(DXF) 도엽이 없습니다")
        if len(usable) < len(items):
            self.note("수치지형도 일부 도엽", f"DXF 가 없는 도엽 {len(items) - len(usable)}장 제외")
        folder = self._topo_folder()
        index = read_index(folder)
        todo = [item for item in usable if not have_sheet(folder, index, item)]
        self._ngii = {"folder": folder, "usable": usable, "todo": todo, "relogged": False, "then": then}
        print(f"[종합분석] 수치지형도 도엽 {len(usable)}장 (받아 둠 {len(usable) - len(todo)} · 새로 받을 것 {len(todo)})"
              f" · {folder}")
        if not todo:
            then()
            return
        if not self._ngii_agreed(len(todo)):
            self.note(title, "국토지리정보원 사용자 준수사항에 동의하지 않아 수치지형도를 받지 않았습니다")
            self._next()
            return
        self._ngii_login_then(self._fetch_sheets)

    def _ngii_agreed(self, count):
        topo = self.topo_controller()
        checkbox = getattr(topo, "agree_checkbox", None)
        if checkbox is not None and checkbox.isChecked():
            return True
        answer = QtWidgets.QMessageBox.question(
            self.dock, "국토지리정보원 수치지형도",
            f"표고·경사 분석에 쓸 수치지형도(1:5,000) {count}장을 국토지리정보원에서 받습니다.\n\n"
            "국토지리정보원 신청서의 '사용자 준수사항'에 동의합니까?\n"
            "(동의하면 [수치지형도] 탭의 동의 칸도 체크해 둡니다)",
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return False
        if checkbox is not None:
            checkbox.setChecked(True)
        return True

    def _ngii_login_then(self, then):
        from . import ngii_api
        from .ngii_login import ngii_login

        cookie = getattr(self.dock, "ngii_cookie", "")
        if cookie and self._threaded(ngii_api.is_logged_in, cookie):
            then()
            return
        self.report(None, "국토지리정보원 로그인 중... (설정 탭 아이디·비밀번호)")
        state = {}

        def done(ok, reason):
            state.update(done=True, ok=ok, reason=reason)

        ngii_login(self.dock, done, quiet=True)

        def after():
            ok = state["ok"] if state.get("done") else bool(getattr(self.dock, "ngii_cookie", ""))
            if not ok:
                self.note("표고·경사", state.get("reason") or "국토지리정보원 로그인 실패(설정 탭 아이디·비밀번호 확인)")
                self._next()
                return
            then()

        self._wait(lambda: state.get("done") or not getattr(self.dock, "_ngii_login_running", False), after)

    def _fetch_sheets(self):
        from . import ngii_api
        from .topo_map_file import fetch_sheets, have_sheet, read_index

        ngii = self._ngii
        topo = self.topo_controller()
        purpose = (topo.purpose_combo.currentData() if topo is not None else None) or "CAAAB00002"
        total = len(ngii["todo"])
        self.report(None, f"수치지형도 {total}장 받는 중... (국토지리정보원)")

        def progress(_percent, text):
            self._post(None, f"수치지형도: {text}")

        try:
            self._threaded(fetch_sheets, self._cancel_event, ngii["todo"], ngii["folder"], purpose,
                           self.dock.ngii_cookie, progress)
        except ngii_api.DownloadCancelled:
            self._next()
            return
        except ngii_api.NgiiLoginRequired:
            if ngii["relogged"]:
                raise
            ngii["relogged"] = True
            index = read_index(ngii["folder"])
            ngii["todo"] = [item for item in ngii["todo"] if not have_sheet(ngii["folder"], index, item)]
            self.dock.ngii_cookie = ""
            self._ngii_login_then(self._fetch_sheets)
            return
        ngii["then"]()

    def step_topo_base(self):
        from .elevation_analysis_file import SOURCE_NGII

        if getattr(self, "elevation_source", None) != SOURCE_NGII:
            self.note("수치지형도 백판", "국토지리정보원 아이디가 없어(또는 준수사항 미동의) 수치지형도 백판을 깔지 못함(도로·하천수변은 지적 백판)")
            self._next()
            return
        if getattr(self, "_ngii", None):
            self._topo_base_layers()
            return
        self._ngii_prepare(self._topo_base_layers, "수치지형도 백판")

    def _topo_base_layers(self):
        from .topo_map_file import TopoMapController, read_index

        ngii = self._ngii
        index = read_index(ngii["folder"])
        layers = []
        for item in ngii["usable"]:
            entry = index.get(str(item["num"]))
            path = os.path.join(ngii["folder"], entry.get("file", "")) if entry else ""
            if not entry or not os.path.isfile(path):
                continue
            crs = QgsCoordinateReferenceSystem(entry.get("crs") or "EPSG:5186")
            for geometry_type, suffix in (("LineString", "선"),):
                options = QgsVectorLayer.LayerOptions()
                options.skipCrsValidation = True
                layer = QgsVectorLayer(f"{path}|layername=entities|geometrytype={geometry_type}",
                                       f"{entry.get('name', item['num'])} {suffix}", "ogr", options)
                if not layer.isValid():
                    continue
                layer.setCrs(crs)
                TopoMapController._style(layer, geometry_type)
                if geometry_type == "LineString":
                    from qgis.core import QgsLineSymbol, QgsSingleSymbolRenderer

                    layer.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple(
                        {"line_color": TOPO_BASE_COLOR, "line_width": str(TOPO_BASE_WIDTH), "line_width_unit": "MM"})))
                layers.append(layer)
        if layers:
            self.sources["topo_base"] = layers
        else:
            self.note("수치지형도 백판", "받은 도엽이 없어 도로·하천수변 그림에 지적 백판을 씀")
        self._next()

    def _build_elevation_ngii(self):
        from .topo_map_file import read_index
        from .zone_report_file import safe_name

        ctrl = self.elevation_controller()
        ngii = self._ngii
        index = read_index(ngii["folder"])
        sheets, missing = [], []
        for item in ngii["usable"]:
            entry = index.get(str(item["num"]))
            path = os.path.join(ngii["folder"], entry.get("file", "")) if entry else ""
            if entry and os.path.isfile(path):
                sheets.append((path, entry.get("crs") or "EPSG:5186"))
            else:
                missing.append(str(item["num"]))
        if not sheets:
            raise RuntimeError("받은 수치지형도 도엽이 없습니다")
        if missing:
            shown = ", ".join(missing[:5]) + (" 등" if len(missing) > 5 else "")
            self.note("수치지형도 일부 도엽", f"받지 못한 도엽 {len(missing)}장 제외({shown})")

        work = os.path.join(self.folder, "표고경사")
        os.makedirs(work, exist_ok=True)
        analysis_name = f"종합분석_{safe_name(self.zone_title)}"
        ctrl._remove_result_group(analysis_name)
        margin = ogr.CreateGeometryFromWkt(QgsGeometry.fromRect(data_rect(self.view_5186)).asWkt())
        self.report(40, f"수치지형도 도엽 {len(sheets)}장에서 등고선 모으는 중...")
        source_gpkg = os.path.join(work, "원본등고선.gpkg")
        ctrl._background(ctrl._merge_dxf_contours, sheets, source_gpkg, WORK_CRS.authid(), margin, with_report=True)
        self._make_elevation_outputs(work, analysis_name, source_gpkg)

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

        rect = self._zone_range_rect()

        def configure():
            for name, checkbox in ctrl.checkboxes.items():
                checkbox.setChecked(True)
            for checkbox in ctrl.jimok_checkboxes.values():
                checkbox.setChecked(False)
            ctrl._area_override = (self.zone, self.zone_crs, self.zone_title, rect)

        self._run_tab(ctrl, "농지·산지", configure, ("farmland", "forest"), targets=self.tab_targets()[:1])

    def step_road(self):
        self._run_zone_tab("road_controller", "도로", "도로구역·접도구역", ("road",), {"cb_road_zone"})

    def step_river(self):
        self._run_zone_tab("river_controller", "하천수변", "하천·수변구역", ("river",),
                           {"cb_river_river", "cb_river_small", "cb_river_riparian"})

    def _run_zone_tab(self, attribute, tab_title, title, keys, wanted_checkboxes):
        ctrl = getattr(self.dock, attribute, None)
        if ctrl is None:
            raise RuntimeError(f"{tab_title} 탭을 찾지 못했습니다")
        rect = self._zone_range_rect()
        restore = {checkbox: checkbox.isChecked() for checkbox in ctrl.checkboxes.values()}

        def configure():
            for name, checkbox in ctrl.checkboxes.items():
                checkbox.setChecked(name in wanted_checkboxes)
            ctrl._area_override = (self.zone, self.zone_crs, self.zone_title, rect)

        self._run_tab(ctrl, title, configure, keys, targets=self.tab_targets()[:1], restore=restore)

    def step_ecvam(self):
        from .ecvam_file import apply_grade_renderer, build_grade_raster, ecvam_key
        from .zone_report_file import transformed

        key = ecvam_key(self.dock)
        if not key:
            self.note("국토환경성평가", "설정 탭에 국토환경성평가지도 API KEY 가 없습니다")
            self._next()
            return
        rect = transformed(QgsGeometry.fromRect(data_rect(self.view_5186)), WORK_CRS,
                           QgsCoordinateReferenceSystem("EPSG:3857")).boundingBox()
        output = os.path.join(self.folder, "국토환경성평가.tif")

        def progress(done, total):
            self._post(None, f"국토환경성평가지도 타일 받는 중... {done}/{total}")

        tiles, zoom = self._threaded(build_grade_raster, key, rect, output, WORK_CRS.authid(),
                                     self._cancel_event, progress)
        layer = QgsRasterLayer(output, "국토환경성평가 (종합)")
        if not layer.isValid():
            raise RuntimeError("국토환경성평가 등급 래스터를 열지 못했습니다")
        apply_grade_renderer(layer)
        print(f"[종합분석] 국토환경성평가지도 타일 {tiles}장(줌 {zoom}) → {output}")
        self.sources["ecvam"] = [layer]
        self._next()

    def _zone_range_rect(self):
        from .range_select import range_rect

        rect = range_rect(self.zone, self.zone_crs, zone=True)
        rect.combineExtentWith(data_rect(self.view_5186))
        return rect

    def step_ecology(self):
        ctrl = getattr(self.dock, "ecology_controller", None)
        if ctrl is None:
            raise RuntimeError("생태자연도 탭을 찾지 못했습니다")

        rect = self._zone_range_rect()

        def configure():
            ctrl._zone_override = (self.zone, self.zone_crs, self.zone_title, rect)

        self._run_tab(ctrl, "생태자연도", configure, ("ecology",), targets=self.tab_targets()[:1])

    def _run_tab(self, ctrl, title, configure, keys, targets=None, restore=None):
        self._tab = {"ctrl": ctrl, "title": title, "configure": configure, "keys": keys,
                     "targets": self.tab_targets() if targets is None else list(targets), "layers": [],
                     "restore": restore or {}}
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
        api = getattr(ctrl, "uses_api", lambda: False)()
        if state == "all":
            self.report(None, f"{tab['title']}: {where} 받아 둔 파일 불러오는 중...")
            if api:
                ctrl.load_local()
            else:
                ctrl._load_jobs(ctrl.build_jobs(create=False))
            self._collect_tab(ctrl)
            QtCore.QTimer.singleShot(0, self._tab_next)
            return
        if api:
            if not ctrl._api_key():
                self.note(tab["title"], f"{where}: 받아 둔 파일이 없고 설정 탭에 공공데이터포털 인증키가 없습니다")
                QtCore.QTimer.singleShot(0, self._tab_next)
                return
            self.report(None, f"{tab['title']}: {where} 공공데이터 API(에코뱅크)로 받는 중... ([{tab['title']}] 탭에 진행 표시)")
            ctrl.start_download()
            if not ctrl._queue:
                self.note(tab["title"], f"{where}: 받기를 시작하지 못했습니다(생태자연도 탭 상태 글 참고)")
                QtCore.QTimer.singleShot(0, self._tab_next)
                return
            self._busy_tab = ctrl
            self._wait(lambda: not ctrl._queue and ctrl._mode is None, lambda: self._after_tab(ctrl))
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
        if getattr(ctrl, "uses_api", lambda: False)():
            make_request = getattr(ctrl, "_api_request", None)
            request = make_request()[0] if make_request is not None else None
            if request is not None:
                groups.add(request["top_group"])
        for group in groups:
            for layer in group_layers(group):
                if layer not in self._tab["layers"]:
                    self._tab["layers"].append(layer)

    THEME_NAMES = {"farmland": "농지", "forest": "산지", "ecology": "생태자연도",
                   "road": "도로구역·접도구역", "river": "하천·수변구역"}
    THEME_JOB_NAMES = {"farmland": ("농지",), "forest": ("산지",), "road": ("도로 용도구역",),
                       "river": ("하천구역", "수변구역")}

    def _tab_finish(self):
        tab = self._tab
        found = sort_theme_layers(tab["layers"])
        names = self.THEME_NAMES
        wanted = [job_name for key in tab["keys"] if not found.get(key) for job_name in self.THEME_JOB_NAMES.get(key, ())]
        empty = self._empty_area_jobs(tab["ctrl"], wanted)
        for name in ("_zone_override", "_area_override"):
            if hasattr(tab["ctrl"], name):
                setattr(tab["ctrl"], name, None)
        for checkbox, checked in (tab.get("restore") or {}).items():
            checkbox.setChecked(checked)
        for key in tab["keys"]:
            legends = [legend for job_name in self.THEME_JOB_NAMES.get(key, ()) for legend in empty.get(job_name, [])]
            if found.get(key):
                self.sources[key] = [layer.clone() for layer in found[key]]
                self.sources.setdefault("tab_layer_ids", []).extend(layer.id() for layer in found[key])
            elif legends:
                legend = []
                for part in legends:
                    legend += [item for item in part if item[0] not in {code for code, *_rest in legend}]
                self.sources[key] = [empty_theme_layer(names[key], tuple(legend))]
            elif not any(title == tab["title"] for title, _reason in self.notes):
                self.note(names[key], "불러온 레이어가 없습니다(해당 탭 상태 글 참고)")
        self._next()

    @staticmethod
    def _empty_area_jobs(ctrl, wanted_names):
        if not wanted_names or getattr(ctrl, "_area_override", None) is None:
            return {}
        try:
            jobs = ctrl.build_jobs(create=False)
        except Exception as error:
            print(f"[종합분석] 빈 자료 확인 실패: {error}")
            return {}
        empty = {}
        for job in jobs:
            area, folder = job.get("area"), job.get("area_folder")
            if job.get("name") not in wanted_names or not area or not folder or not os.path.isdir(folder):
                continue
            tag = f"_{area['tag']}"
            code = job.get("code")
            files = [os.path.splitext(name) for name in os.listdir(folder)]
            mine = [(stem, ext) for stem, ext in files if stem.endswith(tag) and (not code or code in stem)]
            has_shp = any(ext.lower() == ".shp" for _stem, ext in mine)
            has_empty = any(ext == ".없음" for _stem, ext in mine)
            if has_empty and not has_shp:
                empty.setdefault(job["name"], []).append(job.get("legend") or ())
        return empty
