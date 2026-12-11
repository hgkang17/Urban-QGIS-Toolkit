
import os
import re

BOUNDARY_DATASET_ID = "20171128DS00001"
BOUNDARY_LABEL = "법정구역정보"
BOUNDARY_FOLDER = "●전국 법정구역정보"
BOUNDARY_LIST_URL = (
    "https://www.vworld.kr/dtmk/dtmk_ntads_s002.do?svcCde=NA&dsId=21"
    "&fileGbnCd=AL&formatSelect=SHP&datPageSize=100&datPageIndex={}"
)
_ZIP_REGEX = re.compile(r"법정구역정보\((\d{6}|\d{2}\.\d{2}\.\d{2})\)\.zip$")


def _day(text):
    match = _ZIP_REGEX.search(text)
    return re.sub(r"\D", "", match.group(1) if match else text)


def boundary_folder(root):
    return os.path.join(root, BOUNDARY_FOLDER)


def boundary_row_name(row_text):
    if BOUNDARY_LABEL in row_text and "전체데이터" in row_text and "SHP" in row_text:
        return BOUNDARY_LABEL
    return None


def boundary_save_name(_filename, base_date):
    short = base_date[2:].replace("-", "") if base_date else "날짜없음"
    return f"{BOUNDARY_LABEL}({short}).zip"


def latest_boundary_zip(root):
    folder = boundary_folder(root)
    if not os.path.isdir(folder):
        return None
    found = []
    for name in os.listdir(folder):
        match = _ZIP_REGEX.fullmatch(name)
        if match:
            found.append((match.group(1), os.path.join(folder, name)))
    return max(found, key=lambda item: _day(item[0]))[1] if found else None


REGISTRY_KIND = "법정구역정보"
REGISTRY_KEY = "전국"


def _legacy_boundary_roots():
    from .elevation_analysis_file import LEGACY_OUTPUT_FOLDER_NAME, project_home_or_desktop

    home = project_home_or_desktop()
    return [home, os.path.join(home, LEGACY_OUTPUT_FOLDER_NAME)]


def find_boundary_zip(root):
    from . import download_registry as registry

    paths = [latest_boundary_zip(root)]
    for other in registry.other_locations(
        REGISTRY_KIND, REGISTRY_KEY, root, lambda loc: latest_boundary_zip(loc) is not None,
        extra=_legacy_boundary_roots(),
    ):
        paths.append(latest_boundary_zip(other))
    found = [(_day(os.path.basename(path)), path) for path in paths if path]
    if not found:
        return None
    newest = max(day for day, _path in found)
    return next(path for day, path in found if day == newest)


def remember_boundary_zip(zip_path):
    from . import download_registry as registry

    if zip_path:
        registry.remember(REGISTRY_KIND, REGISTRY_KEY, os.path.dirname(os.path.dirname(zip_path)))


def boundary_job(root):
    return {
        "label": "시군구 경계(법정구역정보)",
        "name": BOUNDARY_LABEL,
        "is_boundary": True,
        "dataset_id": BOUNDARY_DATASET_ID,
        "regex": BOUNDARY_LABEL,
        "folder": boundary_folder(root),
        "detail_url": BOUNDARY_LIST_URL,
        "row_name": boundary_row_name,
        "save_name_builder": boundary_save_name,
    }


def _umd_sources(zip_path):
    from osgeo import gdal

    def walk(vsi_root, depth):
        found = []
        for entry in gdal.ReadDirRecursive(vsi_root) or []:
            path = f"{vsi_root}/{entry}"
            lower = entry.lower()
            if lower.endswith(".shp"):
                found.append(path)
            elif lower.endswith(".zip") and depth < 2:
                found.extend(walk("/vsizip/{" + path + "}", depth + 1))
        return found

    shp_paths = walk("/vsizip/" + zip_path.replace("\\", "/"), 0)
    def kind(path):
        name = os.path.basename(path).upper()
        if "(SIG)" in name or "_SIG" in name:
            return 0
        if "UMD" in name or "(EMD)" in name or "_EMD" in name:
            return 1
        if "(LIO)" in name or "_LIO" in name or "_RI_" in name:
            return 3
        return 2
    ordered = sorted((path for path in shp_paths if kind(path) < 3), key=kind)
    return ordered or shp_paths


def build_city_boundary(zip_path, codes, output_path):
    from osgeo import ogr

    codes = set(codes)
    prefixes = {code[:2] for code in codes}
    sources = _umd_sources(zip_path)
    preferred = [path for path in sources
                 if any(f"_{prefix}_" in os.path.basename(path) for prefix in prefixes)]
    union = None
    srs = None
    for path in preferred or sources:
        source = ogr.Open(path)
        if source is None:
            continue
        layer = source.GetLayer(0)
        names = [layer.GetLayerDefn().GetFieldDefn(i).GetName().upper()
                 for i in range(layer.GetLayerDefn().GetFieldCount())]
        named = "EMD_CD" in names or "COL_ADM_SE" in names
        for feature in layer:
            if named:
                emd = str(feature.GetField("EMD_CD") or "") if "EMD_CD" in names else ""
                sgg = str(feature.GetField("COL_ADM_SE") or "") if "COL_ADM_SE" in names else ""
                if sgg not in codes and emd[:5] not in codes:
                    continue
            else:
                values = {str(feature.GetField(i) or "").strip() for i in range(len(names))}
                if not any(value in codes or (len(value) == 8 and value.isdigit() and value[:5] in codes)
                           for value in values):
                    continue
            geometry = feature.GetGeometryRef()
            if geometry is None:
                continue
            geometry = geometry.Clone()
            union = geometry if union is None else union.Union(geometry)
            srs = srs or layer.GetSpatialRef().Clone()
        source = None
        if union is not None:
            break
    if union is None:
        raise RuntimeError(f"법정구역정보에서 시군구 코드 {', '.join(sorted(codes))} 를 찾지 못했습니다.")
    if not union.IsValid():
        union = union.Buffer(0)

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    work_path = output_path + ".작업중.gpkg"
    if os.path.exists(work_path):
        os.remove(work_path)
    target = ogr.GetDriverByName("GPKG").CreateDataSource(work_path)
    out_layer = target.CreateLayer("boundary", srs, ogr.wkbMultiPolygon)
    out_layer.CreateField(ogr.FieldDefn("SGG_CD", ogr.OFTString))
    feature = ogr.Feature(out_layer.GetLayerDefn())
    feature.SetField("SGG_CD", ",".join(sorted(codes)))
    feature.SetGeometry(ogr.ForceToMultiPolygon(union))
    out_layer.CreateFeature(feature)
    target = None
    os.replace(work_path, output_path)
    return output_path


def boundary_geojson_4326(boundary_path):
    import json

    from osgeo import ogr, osr

    source = ogr.Open(boundary_path)
    layer = source.GetLayer(0)
    feature = layer.GetNextFeature()
    geometry = feature.GetGeometryRef().Clone()
    target_srs = osr.SpatialReference()
    target_srs.ImportFromEPSG(4326)
    source_srs = layer.GetSpatialRef()
    for srs in (source_srs, target_srs):
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    geometry.Transform(osr.CoordinateTransformation(source_srs, target_srs))
    source = None
    return json.loads(geometry.ExportToJson())
