
import json
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

DATA_URL = "https://api.vworld.kr/req/data"
DATA_CODE = "LT_C_BLDGINFO"
PAGE_SIZE = 1000
WORKERS = 4
MAX_BUILDINGS = 150_000
RETRY_COUNT = 2
RETRY_WAIT = 1.0
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

USE_NAMES = {
    "01000": "단독주택", "02000": "공동주택", "03000": "제1종근린생활시설", "04000": "제2종근린생활시설",
    "05000": "문화및집회시설", "06000": "종교시설", "07000": "판매시설", "08000": "운수시설",
    "09000": "의료시설", "10000": "교육연구시설", "11000": "노유자시설", "12000": "수련시설",
    "13000": "운동시설", "14000": "업무시설", "15000": "숙박시설", "16000": "위락시설",
    "17000": "공장", "18000": "창고시설", "19000": "위험물저장및처리시설", "20000": "자동차관련시설",
    "21000": "동물및식물관련시설", "22000": "자원순환관련시설", "23000": "교정및군사시설",
    "24000": "방송통신시설", "25000": "발전시설", "26000": "묘지관련시설", "27000": "관광휴게시설",
    "28000": "장례시설", "29000": "야영장시설",
    "Z3000": "근린생활시설", "Z5000": "문화및집회시설", "Z6000": "판매및영업시설",
    "Z7001": "축사", "Z7002": "가축시설", "Z8000": "교육연구및복지시설", "Z9000": "공공용시설",
    "Z3999": "근린생활시설", "Z6205": "대규모소매점", "Z6999": "판매및영업시설",
    "Z8999": "교육연구및복지시설", "Z9001": "교도소", "Z9999": "공공용시설",
}

STRUCT_NAMES = {
    "10": "조적구조", "11": "벽돌구조", "12": "블록구조", "13": "석구조", "19": "기타조적구조",
    "20": "콘크리트구조", "21": "철근콘크리트구조", "22": "프리케스트콘크리트구조", "29": "기타콘크리트구조",
    "30": "철골구조", "31": "일반철골구조", "32": "경량철골구조", "33": "강파이프구조", "39": "기타강구조",
    "40": "철골철근콘크리트구조", "41": "철골콘크리트구조", "42": "철골철근콘크리트구조",
    "49": "기타철골철근콘크리트구조", "50": "목구조", "51": "일반목구조", "52": "통나무구조", "99": "기타구조",
}

ERRORS = {
    "INVALID_KEY": "등록되지 않은 VWorld 인증키입니다. 설정 탭의 VWorld API 인증키를 확인해 주세요.",
    "INCORRECT_KEY": "VWorld 인증키가 맞지 않습니다. 설정 탭의 VWorld API 인증키를 확인해 주세요.",
    "UNAVAILABLE_KEY": "사용할 수 없는 VWorld 인증키입니다(기간 만료 등). VWorld 누리집에서 확인해 주세요.",
    "OVER_REQUEST_LIMIT": "오늘 쓸 수 있는 VWorld 호출 수를 다 썼습니다. 내일 다시 받아 주세요.",
}

TABLE_FIELDS = (
    ("PNU", None, "str"),
    ("건물명", "bld_nm", "str"),
    ("동명", "dong_nm", "str"),
    ("주용도", None, "str"),
    ("용도코드", "usability", "str"),
    ("구조", None, "str"),
    ("대지면적", "platarea", "float"),
    ("건축면적", "archarea", "float"),
    ("연면적", "totalarea", "float"),
    ("건폐율", "bc_rat", "float"),
    ("용적률", "vl_rat", "float"),
    ("지상층수", "grnd_flr", "int"),
    ("지하층수", "ugrnd_flr", "int"),
    ("높이", "height", "float"),
    ("사용승인일", "useapr_day", "date"),
    ("건물ID", None, "str"),
)

ZERO_MEANS_EMPTY = ("대지면적", "건축면적", "연면적", "건폐율", "용적률", "높이")


class VworldBuildingError(Exception):
    pass

class VworldBuildingCancelled(Exception):
    pass

def _open(request, timeout):
    return urllib.request.urlopen(request, timeout=timeout)


def box_text(box):
    return "BOX({:.7f},{:.7f},{:.7f},{:.7f})".format(*box)


def fetch_page(key, box, page, size=None, timeout=60):
    size = size or PAGE_SIZE
    params = {
        "service": "data", "request": "GetFeature", "format": "json", "data": DATA_CODE,
        "geomFilter": box_text(box), "crs": "epsg:4326", "key": key,
        "size": str(size), "page": str(page),
    }
    url = DATA_URL + "?" + urllib.parse.urlencode(params)
    last = None
    for attempt in range(RETRY_COUNT + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with _open(request, timeout) as response:
                data = json.loads(response.read().decode("utf-8", errors="replace"))
            break
        except Exception as error:
            last = getattr(error, "code", None)
            if attempt == RETRY_COUNT:
                raise VworldBuildingError(
                    f"VWorld 접속 실패{f'(HTTP {last})' if last else ''}. 잠시 뒤 다시 받아 주세요.") from None
            time.sleep(RETRY_WAIT * (attempt + 1))
    root = data.get("response", {})
    status = root.get("status")
    if status == "NOT_FOUND":
        return [], 0, 0
    if status != "OK":
        error = root.get("error", {}) or {}
        code = error.get("code", "")
        raise VworldBuildingError(ERRORS.get(code) or f"VWorld 오류: {error.get('text') or code or status}")
    features = root.get("result", {}).get("featureCollection", {}).get("features", []) or []
    try:
        total = int((root.get("record") or {}).get("total") or 0)
    except (TypeError, ValueError):
        total = len(features)
    try:
        pages = int((root.get("page") or {}).get("total") or 0)
    except (TypeError, ValueError):
        pages = 0
    pages = pages or -(-total // size)
    return features, total, pages


def fetch_buildings(key, box, cancel_event=None, progress=None, workers=WORKERS):
    cancel_event = cancel_event or threading.Event()
    first, total, pages = fetch_page(key, box, 1)
    if total > MAX_BUILDINGS:
        raise VworldBuildingError(
            f"범위 안 건물이 {total:,}동으로 너무 많습니다({MAX_BUILDINGS:,}동까지). 범위를 좁혀 주세요.")
    by_page = {1: first}
    lock = threading.Lock()
    failure = []
    if progress is not None:
        progress(1, max(1, pages), len(first))

    def work(page):
        if cancel_event.is_set() or failure:
            return
        try:
            features, _total, _pages = fetch_page(key, box, page)
        except VworldBuildingError as error:
            failure.append(error)
            cancel_event.set()
            return
        with lock:
            by_page[page] = features
            received = sum(len(items) for items in by_page.values())
            done = len(by_page)
        if progress is not None:
            progress(done, pages, received)

    if pages > 1:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(work, range(2, pages + 1)))
    if failure:
        raise failure[0]
    if cancel_event.is_set():
        raise VworldBuildingCancelled()
    seen, features = set(), []
    for page in sorted(by_page):
        for feature in by_page[page]:
            ident = feature.get("id") or json.dumps(feature.get("geometry"), sort_keys=True)
            if ident in seen:
                continue
            seen.add(ident)
            features.append(feature)
    return features


def _clean(value, kind):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if kind == "int":
        try:
            return int(float(text))
        except ValueError:
            return None
    if kind == "float":
        try:
            return float(text)
        except ValueError:
            return None
    if kind == "date":
        digits = "".join(ch for ch in text if ch.isdigit())
        if len(digits) == 8 and digits != "00000000":
            return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
        return None
    return text


def building_row(feature, pnu):
    props = feature.get("properties") or {}
    row = {}
    for name, source, kind in TABLE_FIELDS:
        if source is not None:
            row[name] = _clean(props.get(source), kind)
    code = (row.get("용도코드") or "").strip()
    row["주용도"] = USE_NAMES.get(code, code or None)
    struct = _clean(props.get("strct_cd"), "str") or ""
    row["구조"] = STRUCT_NAMES.get(struct, struct or None)
    for name in ZERO_MEANS_EMPTY:
        if row.get(name) == 0:
            row[name] = None
    if not code and row.get("지하층수") == 0:
        row["지하층수"] = None
    row["PNU"] = pnu
    row["건물ID"] = str(feature.get("id") or "") or None
    return row
