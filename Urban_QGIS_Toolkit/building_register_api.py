
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .ecobank_api import normalize_key

TITLE_URL = "https://apis.data.go.kr/1613000/BldRgstHubService/getBrTitleInfo"
PAGE_SIZE = 100
WORKERS = 4
COUNT_MIN = 3
RETRY_WAIT = 1.0
RETRY_COUNT = 3
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

GATEWAY_ERRORS = {
    "SERVICE_KEY_IS_NOT_REGISTERED_ERROR": (True, "등록되지 않은 인증키입니다. 설정 탭의 공공데이터포털 인증키를 확인해 주세요."),
    "SERVICE_KEY_IS_NULL": (True, "공공데이터포털 인증키가 없습니다. 설정 탭에 넣어 주세요."),
    "SERVICE_ACCESS_DENIED_ERROR": (True, "이 인증키로 건축물대장 서비스를 쓸 권한이 없습니다. data.go.kr 에서 '국토교통부_건축HUB_건축물대장정보 서비스' 활용신청을 해 주세요."),
    "PERMISSION_DENIED": (True, "이 인증키로 건축물대장 서비스를 쓸 권한이 없습니다. data.go.kr 활용신청을 확인해 주세요."),
    "DEADLINE_HAS_EXPIRED_ERROR": (True, "공공데이터포털 인증키 사용 기한이 지났습니다. data.go.kr 에서 연장해 주세요."),
    "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR": (True, "오늘 쓸 수 있는 건축물대장 호출 수를 다 썼습니다. 내일 다시 조회해 주세요."),
    "LIMITED_NUMBER_OF_SERVICE_REQUESTS_PER_SECOND_EXCEEDS_ERROR": (False, "짧은 시간에 요청이 너무 많았습니다."),
    "SERVICETIMEOUT_ERROR": (False, "건축물대장 서버 응답이 없습니다."),
}
RETRY_CODES = ("LIMITED_NUMBER_OF_SERVICE_REQUESTS_PER_SECOND_EXCEEDS_ERROR", "SERVICETIMEOUT_ERROR")

TABLE_FIELDS = (
    ("PNU", None, "str"),
    ("대장구분", "regstrGbCdNm", "str"),
    ("대장종류", "regstrKindCdNm", "str"),
    ("주부속", "mainAtchGbCdNm", "str"),
    ("건물명", "bldNm", "str"),
    ("동명", "dongNm", "str"),
    ("대지위치", "platPlc", "str"),
    ("도로명주소", "newPlatPlc", "str"),
    ("주용도", "mainPurpsCdNm", "str"),
    ("기타용도", "etcPurps", "str"),
    ("구조", "strctCdNm", "str"),
    ("대지면적", "platArea", "float"),
    ("건축면적", "archArea", "float"),
    ("연면적", "totArea", "float"),
    ("건폐율", "bcRat", "float"),
    ("용적률", "vlRat", "float"),
    ("지상층수", "grndFlrCnt", "int"),
    ("지하층수", "ugrndFlrCnt", "int"),
    ("높이", "heit", "float"),
    ("세대수", "hhldCnt", "int"),
    ("호수", "hoCnt", "int"),
    ("허가일", "pmsDay", "date"),
    ("착공일", "stcnsDay", "date"),
    ("사용승인일", "useAprDay", "date"),
    ("대장PK", "mgmBldrgstPk", "str"),
)

SUMMARY_FIELDS = (
    ("PNU", "str"),
    ("조회결과", "str"),
    ("건물수", "int"),
    ("주용도", "str"),
    ("연면적합계", "float"),
    ("건축면적합계", "float"),
    ("최고층수", "int"),
    ("사용승인일", "date"),
)

RESULT_FOUND = "건물 있음"
RESULT_EMPTY = "건물 없음"
RESULT_ERROR = "조회 오류"


class BuildingRegisterError(Exception):

    def __init__(self, message, fatal=False, retry=False):
        super().__init__(message)
        self.fatal = fatal
        self.retry = retry
        self.partial = ({}, {})
        self.stats = {}


class BuildingRegisterCancelled(Exception):

    def __init__(self):
        super().__init__("취소")
        self.partial = ({}, {})
        self.stats = {}


def split_pnu(pnu):
    digits = re.sub(r"\D", "", str(pnu or ""))
    if len(digits) != 19:
        return None
    plat = {"1": "0", "2": "1"}.get(digits[10])
    if plat is None:
        return None
    return {
        "sigunguCd": digits[0:5],
        "bjdongCd": digits[5:10],
        "platGbCd": plat,
        "bun": digits[11:15],
        "ji": digits[15:19],
    }


def _open(request, timeout):
    return urllib.request.urlopen(request, timeout=timeout)


def gateway_error(text):
    head = text[:3000]
    if "OpenAPI_ServiceResponse" not in head and "returnAuthMsg" not in head and "errMsg" not in head:
        return None
    for code, (fatal, message) in GATEWAY_ERRORS.items():
        if code in head:
            return BuildingRegisterError(message, fatal=fatal, retry=code in RETRY_CODES)
    found = re.search(r"<returnAuthMsg>([^<]+)</returnAuthMsg>", head) or re.search(r"<errMsg>([^<]+)</errMsg>", head)
    return BuildingRegisterError(f"건축물대장 API 오류: {found.group(1) if found else '알 수 없는 오류'}")


def parse_response(text):
    error = gateway_error(text)
    if error is not None:
        raise error
    try:
        data = json.loads(text)
    except ValueError:
        raise BuildingRegisterError("건축물대장 응답을 읽지 못했습니다(JSON 아님).") from None
    response = data.get("response", {})
    header = response.get("header", {})
    code = str(header.get("resultCode", ""))
    if code not in ("00", "0", "000"):
        raise BuildingRegisterError(f"건축물대장 API 오류: {header.get('resultMsg') or code}")
    body = response.get("body") or {}
    items = body.get("items") or {}
    item = items.get("item") if isinstance(items, dict) else None
    if item is None:
        item = []
    elif isinstance(item, dict):
        item = [item]
    try:
        total = int(body.get("totalCount") or 0)
    except (TypeError, ValueError):
        total = len(item)
    return item, total


def fetch_titles(key, pnu, timeout=30):
    params = split_pnu(pnu)
    if params is None:
        raise BuildingRegisterError(f"PNU 모양이 틀립니다: {pnu}")
    items, page = [], 1
    while True:
        query = dict(params, serviceKey=normalize_key(key), numOfRows=str(PAGE_SIZE), pageNo=str(page), _type="json")
        url = TITLE_URL + "?" + urllib.parse.urlencode(query)
        page_items, total = _request_with_retry(url, timeout)
        items.extend(page_items)
        if not page_items or len(items) >= total:
            return items
        page += 1


def _request_with_retry(url, timeout):
    for attempt in range(RETRY_COUNT + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with _open(request, timeout) as response:
                    text = response.read().decode("utf-8", errors="replace")
            except Exception as error:
                code = getattr(error, "code", None)
                raise BuildingRegisterError(
                    f"건축물대장 API 접속 실패{f'(HTTP {code})' if code else ''}.", retry=True
                ) from None
            return parse_response(text)
        except BuildingRegisterError as error:
            if not error.retry or attempt == RETRY_COUNT:
                raise
            time.sleep(RETRY_WAIT * (attempt + 1))
    raise BuildingRegisterError("건축물대장 API 오류")


def item_pnu(item):
    plat = {"0": "1", "1": "2"}.get(str(item.get("platGbCd", "")).strip())
    parts = [str(item.get(name, "") or "").strip() for name in ("sigunguCd", "bjdongCd", "bun", "ji")]
    if plat is None or not all(part.isdigit() for part in parts):
        return None
    sigungu, bjdong, bun, ji = parts
    if len(sigungu) != 5 or len(bjdong) != 5:
        return None
    return f"{sigungu}{bjdong}{plat}{int(bun):04d}{int(ji):04d}"


def _dong_url(key, dong, rows, page):
    query = {"serviceKey": normalize_key(key), "sigunguCd": dong[:5], "bjdongCd": dong[5:10],
             "numOfRows": str(rows), "pageNo": str(page), "_type": "json"}
    return TITLE_URL + "?" + urllib.parse.urlencode(query)


def count_dong(key, dong, timeout=30):
    _items, total = _request_with_retry(_dong_url(key, dong, 1, 1), timeout)
    return total


def fetch_dong_page(key, dong, page, timeout=60):
    items, _total = _request_with_retry(_dong_url(key, dong, PAGE_SIZE, page), timeout)
    return items


def plan_queries(pnu_groups, dong_totals):
    bulk, singles, empty = {}, [], []
    for dong, pnus in pnu_groups.items():
        total = dong_totals.get(dong)
        if total is None:
            singles.extend(pnus)
        elif total == 0:
            empty.extend(pnus)
        else:
            pages = -(-total // PAGE_SIZE)
            if pages < len(pnus):
                bulk[dong] = pages
            else:
                singles.extend(pnus)
    return bulk, singles, empty


def fetch_many(key, pnus, cancel_event=None, progress=None, workers=WORKERS):
    cancel_event = cancel_event or threading.Event()
    pnus = sorted(set(pnus))
    groups = {}
    for pnu in pnus:
        groups.setdefault(pnu[:10], []).append(pnu)
    lock = threading.Lock()
    fatal = []
    stats = {"calls": 0, "bulk_dongs": 0, "bulk_pages": 0, "single_parcels": 0, "dongs": len(groups)}

    def run(tasks, job, stage):
        outcome = {}
        done = [0, 0]

        def work(task):
            if cancel_event.is_set() or fatal:
                return
            try:
                value = job(task)
                state = ("ok", value)
            except BuildingRegisterError as error:
                if error.fatal:
                    with lock:
                        fatal.append(error)
                    cancel_event.set()
                    return
                state = ("error", str(error))
            with lock:
                outcome[task] = state
                stats["calls"] += 1
                done[0] += 1
                if state[0] == "ok" and isinstance(state[1], list):
                    done[1] += len(state[1])
                finished, received = done
            if progress is not None:
                progress(stage, finished, len(tasks), received)

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(work, tasks))
        return outcome

    count_tasks = [dong for dong, members in groups.items() if len(members) >= COUNT_MIN]
    counted = run(count_tasks, lambda dong: count_dong(key, dong), "count")
    dong_totals = {dong: value for dong, (state, value) in counted.items() if state == "ok"}
    bulk, singles, empty = plan_queries(groups, dong_totals)
    stats["bulk_dongs"] = len(bulk)
    stats["bulk_pages"] = sum(bulk.values())
    stats["single_parcels"] = len(singles)

    tasks = [("page", dong, page) for dong, pages in bulk.items() for page in range(1, pages + 1)]
    tasks += [("parcel", pnu, 0) for pnu in singles]

    def job(task):
        kind, target, page = task
        if kind == "page":
            return fetch_dong_page(key, target, page)
        return fetch_titles(key, target)

    fetched = run(tasks, job, "fetch") if not cancel_event.is_set() else {}

    retry_dongs = [dong for dong, pages in bulk.items()
                   if any((fetched.get(("page", dong, page)) or ("",))[0] == "error" for page in range(1, pages + 1))]
    if retry_dongs and not cancel_event.is_set():
        retry_tasks = [("parcel", pnu, 0) for dong in retry_dongs for pnu in groups[dong]]
        fetched.update(run(retry_tasks, job, "fetch"))
        stats["retried_parcels"] = len(retry_tasks)
    retried = set(retry_dongs)

    results = {pnu: [] for pnu in empty}
    errors = {}
    for dong, pages in bulk.items():
        if dong in retried:
            singles.extend(groups[dong])
            continue
        page_states = [fetched.get(("page", dong, page)) for page in range(1, pages + 1)]
        if any(state is None for state in page_states):
            continue
        targets = set(groups[dong])
        found = {pnu: [] for pnu in targets}
        for _state, items in page_states:
            for item in items:
                pnu = item_pnu(item)
                if pnu in targets:
                    found[pnu].append(item)
        results.update(found)
    for pnu in singles:
        state = fetched.get(("parcel", pnu, 0))
        if state is None:
            continue
        if state[0] == "ok":
            results[pnu] = state[1]
        else:
            errors[pnu] = state[1]

    if fatal:
        fatal[0].partial = (results, errors)
        fatal[0].stats = stats
        raise fatal[0]
    if cancel_event.is_set():
        cancelled = BuildingRegisterCancelled()
        cancelled.partial = (results, errors)
        cancelled.stats = stats
        raise cancelled
    return results, errors, stats


CACHE_DAYS = 3
CACHE_FOLDER_NAME = "●건축물대장 조회(3일 보관)"


def _cache_path(folder, dong):
    return os.path.join(folder, f"{dong}.json")


def _read_cache_file(path):
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def cache_purge(folder, days=CACHE_DAYS):
    if not folder or not os.path.isdir(folder):
        return 0
    limit = time.time() - days * 86400
    removed = 0
    for name in os.listdir(folder):
        if not name.endswith(".json"):
            continue
        path = os.path.join(folder, name)
        data = _read_cache_file(path)
        kept = {pnu: entry for pnu, entry in data.items()
                if isinstance(entry, dict) and float(entry.get("t", 0)) >= limit}
        removed += len(data) - len(kept)
        try:
            if not kept:
                os.remove(path)
            elif len(kept) != len(data):
                with open(path, "w", encoding="utf-8") as file:
                    json.dump(kept, file, ensure_ascii=False)
        except OSError:
            pass
    return removed


def cache_load(folder, pnus, days=CACHE_DAYS):
    if not folder or not os.path.isdir(folder):
        return {}
    limit = time.time() - days * 86400
    by_dong = {}
    for pnu in pnus:
        by_dong.setdefault(pnu[:10], []).append(pnu)
    found = {}
    for dong, members in by_dong.items():
        data = _read_cache_file(_cache_path(folder, dong))
        for pnu in members:
            entry = data.get(pnu)
            if isinstance(entry, dict) and float(entry.get("t", 0)) >= limit and isinstance(entry.get("items"), list):
                found[pnu] = entry["items"]
    return found


def cache_save(folder, results):
    if not folder or not results:
        return
    os.makedirs(folder, exist_ok=True)
    now = time.time()
    by_dong = {}
    for pnu, items in results.items():
        by_dong.setdefault(pnu[:10], {})[pnu] = {"t": now, "items": items}
    for dong, entries in by_dong.items():
        path = _cache_path(folder, dong)
        data = _read_cache_file(path)
        data.update(entries)
        try:
            with open(path, "w", encoding="utf-8") as file:
                json.dump(data, file, ensure_ascii=False)
        except OSError as error:
            print(f"[건축물대장] 조회 결과 보관 실패({dong}): {error}")


def fetch_many_cached(key, pnus, cache_dir, cancel_event=None, progress=None, workers=WORKERS):
    pnus = sorted(set(pnus))
    if not cache_dir:
        return fetch_many(key, pnus, cancel_event, progress, workers)
    cache_purge(cache_dir)
    cached = cache_load(cache_dir, pnus)
    rest = [pnu for pnu in pnus if pnu not in cached]
    try:
        results, errors, stats = fetch_many(key, rest, cancel_event, progress, workers) if rest else (
            {}, {}, {"calls": 0, "bulk_dongs": 0, "bulk_pages": 0, "single_parcels": 0, "dongs": 0})
    except (BuildingRegisterError, BuildingRegisterCancelled) as error:
        partial = getattr(error, "partial", None)
        if partial is not None:
            cache_save(cache_dir, partial[0])
            error.partial = ({**cached, **partial[0]}, partial[1])
        raise
    cache_save(cache_dir, results)
    stats["cached_parcels"] = len(cached)
    return {**cached, **results}, errors, stats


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
        digits = re.sub(r"\D", "", text)
        if len(digits) == 8 and digits != "00000000":
            return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
        return None
    return text


def building_row(pnu, item):
    row = {}
    for name, source, kind in TABLE_FIELDS:
        row[name] = pnu if source is None else _clean(item.get(source), kind)
    return row


def summarize(pnu, rows, error=None):
    if error is not None:
        summary = {name: None for name, _kind in SUMMARY_FIELDS}
        summary.update({"PNU": pnu, "조회결과": RESULT_ERROR})
        return summary
    if not rows:
        summary = {name: None for name, _kind in SUMMARY_FIELDS}
        summary.update({"PNU": pnu, "조회결과": RESULT_EMPTY, "건물수": 0})
        return summary
    mains = [row for row in rows if row.get("주부속") != "부속건축물"] or rows
    biggest = max(mains, key=lambda row: row.get("연면적") or 0)
    approvals = [row["사용승인일"] for row in rows if row.get("사용승인일")]
    floors = [row["지상층수"] for row in rows if row.get("지상층수") is not None]

    def known_sum(name):
        values = [row[name] for row in rows if row.get(name) is not None]
        return round(sum(values), 2) if values else None

    return {
        "PNU": pnu,
        "조회결과": RESULT_FOUND,
        "건물수": len(rows),
        "주용도": biggest.get("주용도"),
        "연면적합계": known_sum("연면적"),
        "건축면적합계": known_sum("건축면적"),
        "최고층수": max(floors) if floors else None,
        "사용승인일": min(approvals) if approvals else None,
    }
