
import hashlib
import os
import re
import urllib.parse
import urllib.request

WFS_URL = "https://apis.data.go.kr/B553084/ecoapi/EcologyzmpService/wfs/getEcologyzmpWFS"
TYPE_NAME = "tbl_opn_eczm"
CRS = "EPSG:5186"
PAGE_SIZE = 500
MAX_SPLIT_DEPTH = 7
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

GATEWAY_ERRORS = {
    "SERVICE_KEY_IS_NOT_REGISTERED_ERROR": "등록되지 않은 인증키입니다. 설정 탭의 공공데이터포털 인증키와 활용신청 여부를 확인해 주세요.",
    "SERVICE_KEY_IS_NULL": "공공데이터포털 인증키가 없습니다. 설정 탭에 넣어 주세요.",
    "SERVICE_ACCESS_DENIED_ERROR": "이 인증키로 생태자연도 서비스를 쓸 권한이 없습니다. data.go.kr 에서 '국립생태원_생태자연도 서비스' 활용신청을 해 주세요.",
    "PERMISSION_DENIED": "이 인증키로 생태자연도 서비스를 쓸 권한이 없습니다. data.go.kr 활용신청을 확인해 주세요.",
    "DEADLINE_HAS_EXPIRED_ERROR": "공공데이터포털 인증키 사용 기한이 지났습니다. data.go.kr 에서 연장해 주세요.",
    "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR": "오늘 쓸 수 있는 호출 수(개발계정 10,000건)를 다 썼습니다. 내일 다시 받아 주세요.",
    "LIMITED_NUMBER_OF_SERVICE_REQUESTS_PER_SECOND_EXCEEDS_ERROR": "짧은 시간에 요청이 너무 많았습니다. 잠시 뒤 다시 받아 주세요.",
    "SERVICETIMEOUT_ERROR": "에코뱅크 서버 응답이 없습니다. 잠시 뒤 다시 받아 주세요.",
}


class EcobankError(Exception):
    pass

class EcobankCancelled(Exception):
    pass

def normalize_key(key):
    key = (key or "").strip().strip('"').strip()
    return urllib.parse.unquote(key) if "%" in key else key


def _open(request, timeout):
    return urllib.request.urlopen(request, timeout=timeout)


def wfs_params(key, filters=None, bbox=None, start_index=None):
    params = {"serviceKey": normalize_key(key), "typeName": TYPE_NAME, "maxFeatures": str(PAGE_SIZE)}
    params.update(filters or {})
    if bbox is not None:
        params["bbox"] = ",".join(f"{value:.3f}" for value in bbox) + "," + CRS
    if start_index:
        params["startIndex"] = str(start_index)
    return params


def gateway_error(text):
    head = text[:3000]
    if "OpenAPI_ServiceResponse" not in head and "returnAuthMsg" not in head and "errMsg" not in head:
        return None
    for code, message in GATEWAY_ERRORS.items():
        if code in head:
            return message
    found = re.search(r"<returnAuthMsg>([^<]+)</returnAuthMsg>", head) or re.search(r"<errMsg>([^<]+)</errMsg>", head)
    return f"공공데이터 API(에코뱅크) 오류: {found.group(1) if found else '알 수 없는 오류'}"


def wfs_exception(text):
    if "ExceptionReport" not in text[:2000] and "ServiceException" not in text[:2000]:
        return None
    found = re.search(r"<(?:\w+:)?(?:ExceptionText|ServiceException)[^>]*>(.*?)</", text, re.S)
    return "에코뱅크 WFS 오류: " + (found.group(1).strip()[:200] if found else "알 수 없는 오류")


def fetch_page(key, filters=None, bbox=None, start_index=None, timeout=120):
    url = WFS_URL + "?" + urllib.parse.urlencode(wfs_params(key, filters, bbox, start_index))
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with _open(request, timeout) as response:
            text = response.read().decode("utf-8", errors="replace")
    except Exception as error:
        code = getattr(error, "code", None)
        raise EcobankError(f"공공데이터 API(에코뱅크) 접속 실패{f'(HTTP {code})' if code else ''}. 잠시 뒤 다시 받아 주세요.") from None
    message = gateway_error(text) or wfs_exception(text)
    if message:
        raise EcobankError(message)
    return text


_GML_ID = re.compile(r'(?:gml:id|fid)="([^"]+)"')


def feature_ids(text):
    if text.lstrip().startswith("{"):
        return re.findall(r'"id"\s*:\s*"?([^",}]+)', text)
    ids = _GML_ID.findall(text)
    ids = [value for value in ids if TYPE_NAME in value or "." in value] or ids
    if ids:
        return ids
    chunks = re.findall(rf"<(?:\w+:)?{TYPE_NAME}\b.*?</(?:\w+:)?{TYPE_NAME}>", text, re.S)
    return [hashlib.md5(chunk.encode("utf-8")).hexdigest() for chunk in chunks]


def split_bbox(bbox):
    minx, miny, maxx, maxy = bbox
    midx, midy = (minx + maxx) / 2, (miny + maxy) / 2
    return [(minx, miny, midx, midy), (midx, miny, maxx, midy), (minx, midy, midx, maxy), (midx, midy, maxx, maxy)]


def collect_region(key, filters, bbox, page_folder, cancel_event=None, progress=None, bbox_first=False):
    os.makedirs(page_folder, exist_ok=True)
    pages = []
    seen = set()
    state = {"requests": 0}

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise EcobankCancelled()

    def save(text):
        extension = ".json" if text.lstrip().startswith("{") else ".gml"
        path = os.path.join(page_folder, f"page_{len(pages) + 1:04d}{extension}")
        with open(path, "w", encoding="utf-8") as output:
            output.write(text)
        pages.append(path)

    def request(bbox_part=None, start_index=None):
        check_cancel()
        state["requests"] += 1
        if progress is not None:
            progress(state["requests"], len(seen))
        text = fetch_page(key, filters, bbox_part, start_index)
        ids = feature_ids(text)
        return text, ids

    text, ids = request(bbox if bbox_first else None)
    save(text)
    seen.update(ids)
    if len(ids) < PAGE_SIZE:
        return pages, len(seen)

    if bbox is None:
        raise EcobankError("한 번에 500건이 넘어 범위를 나눠야 하는데 지역 범위를 모릅니다.")
    first_ids = None

    def walk(part, depth):
        nonlocal first_ids
        part_text, part_ids = request(part)
        if first_ids is None:
            first_ids = set(part_ids)
        elif depth == 1 and set(part_ids) == first_ids and len(part_ids) >= PAGE_SIZE:
            raise EcobankError("공공데이터 API(에코뱅크) 가 범위 조건을 무시해 500건 넘게 받을 수 없습니다(개발자 확인 필요).")
        save(part_text)
        seen.update(part_ids)
        if len(part_ids) >= PAGE_SIZE:
            if depth >= MAX_SPLIT_DEPTH:
                raise EcobankError("범위를 여러 번 나눠도 500건이 넘습니다(개발자 확인 필요).")
            for child in split_bbox(part):
                walk(child, depth + 1)

    for part in split_bbox(bbox):
        walk(part, 1)
    return pages, len(seen)


def _envelope_hits(envelope, bbox):
    minx, maxx, miny, maxy = envelope
    return not (maxx < bbox[0] or minx > bbox[2] or maxy < bbox[1] or miny > bbox[3])


def merge_pages(pages, target_path, region_bbox=None, layer_name="생태자연도"):
    from osgeo import gdal, ogr, osr

    gdal.UseExceptions()
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(5186)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    work_path = target_path + ".작업중.gpkg"
    if os.path.exists(work_path):
        os.remove(work_path)
    driver = ogr.GetDriverByName("GPKG")
    output = driver.CreateDataSource(work_path)
    out_layer = None
    seen = set()
    swap = None
    count = 0
    for page in pages:
        source = ogr.Open(page)
        if source is None or source.GetLayerCount() == 0:
            continue
        layer = source.GetLayer(0)
        definition = layer.GetLayerDefn()
        if out_layer is None:
            out_layer = output.CreateLayer(layer_name, srs, ogr.wkbMultiPolygon, ["GEOMETRY_NAME=geom"])
            for index in range(definition.GetFieldCount()):
                out_layer.CreateField(definition.GetFieldDefn(index))
        out_names = {out_layer.GetLayerDefn().GetFieldDefn(i).GetName()
                     for i in range(out_layer.GetLayerDefn().GetFieldCount())}
        for index in range(definition.GetFieldCount()):
            field = definition.GetFieldDefn(index)
            if field.GetName() not in out_names:
                out_layer.CreateField(field)
                out_names.add(field.GetName())
        for feature in layer:
            geometry = feature.GetGeometryRef()
            if geometry is None:
                continue
            ident = None
            if feature.GetFieldIndex("gml_id") >= 0:
                ident = feature.GetField("gml_id")
            if not ident:
                ident = hashlib.md5(geometry.ExportToWkb() + str(feature.items()).encode("utf-8")).hexdigest()
            if ident in seen:
                continue
            seen.add(ident)
            geometry = geometry.Clone()
            if swap is None and region_bbox is not None:
                envelope = geometry.GetEnvelope()
                swapped = (envelope[2], envelope[3], envelope[0], envelope[1])
                swap = not _envelope_hits(envelope, region_bbox) and _envelope_hits(swapped, region_bbox)
            if swap:
                geometry.SwapXY()
            geometry = ogr.ForceToMultiPolygon(geometry)
            out_feature = ogr.Feature(out_layer.GetLayerDefn())
            for name, value in feature.items().items():
                if value is not None and out_feature.GetFieldIndex(name) >= 0:
                    out_feature.SetField(name, value)
            out_feature.SetGeometry(geometry)
            out_layer.CreateFeature(out_feature)
            count += 1
        source = None
    output = None
    if count == 0:
        if os.path.exists(work_path):
            os.remove(work_path)
        return 0
    os.replace(work_path, target_path)
    return count
