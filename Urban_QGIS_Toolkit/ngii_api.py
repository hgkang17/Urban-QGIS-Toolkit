
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request

MAP_BASE = "https://map.ngii.go.kr"
PD_BASE = "https://nlippd.ngii.go.kr/nlippd/pd/innorix"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
LOGIN_URL = MAP_BASE + "/anyid/common/login.do?redirectUrl=" + urllib.parse.quote(MAP_BASE + "/ms/map/NlipMap.do", safe="")

SEARCH_LIMIT = 500
ORDER_BATCH = 50
SCALES = (("1:5,000", "5000"), ("1:1,000", "1000"), ("1:25,000", "25000"))

PURPOSES = (
    ("CAAAA", "행위허가", (
        ("CAAAA00001", "지형·지물 등의 위치확인"),
        ("CAAAA00002", "상권·대지·환경 등 공간분석"),
        ("CAAAA00003", "교육시설 사전 조사"),
    )),
    ("CAAAB", "도시계획", (
        ("CAAAB00001", "토목·건축·하천 등 설계"),
        ("CAAAB00002", "국토·도시·지역 등 계획 수립 및 평가"),
        ("CAAAB00003", "도로 및 교통 활용"),
        ("CAAAB00004", "설계 및 공사 활용"),
    )),
    ("CAAAC", "제작 및 활용", (
        ("CAAAC00001", "융·복합 등을 통한 주제도 제작"),
        ("CAAAC00002", "내비·인터넷 등 지도서비스"),
        ("CAAAC00003", "응용시스템 및 플랫폼 구축"),
        ("CAAAC00004", "공간정보 분석 활용"),
        ("CAAAC00005", "측량 및 지도 제작"),
        ("CAAAC00006", "교육, 학술, 연구"),
        ("CAAAC00007", "콘텐츠 제작"),
    )),
    ("CAAAD", "행정 및 소송", (
        ("CAAAD00001", "민원 및 소송"),
        ("CAAAD00002", "행정업무"),
    )),
)


class NgiiError(Exception):
    pass

class NgiiLoginRequired(NgiiError):
    pass

class DownloadCancelled(Exception):
    pass

def _open(request, timeout):
    return urllib.request.urlopen(request, timeout=timeout)


def _request(url, data=None, cookie="", timeout=60, ajax=True):
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    if ajax:
        headers["X-Requested-With"] = "XMLHttpRequest"
    if cookie:
        headers["Cookie"] = cookie
    body = urllib.parse.urlencode(data, doseq=True).encode("utf-8") if data is not None else None
    return urllib.request.Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")


def post_text(url, data, cookie="", timeout=60):
    try:
        with _open(_request(url, data, cookie), timeout) as response:
            return response.read().decode("utf-8", errors="replace")
    except NgiiError:
        raise
    except Exception as error:
        raise NgiiError(f"국토정보플랫폼 접속 실패: {error}") from error


def post_json(url, data, cookie="", timeout=60):
    text = post_text(url, data, cookie, timeout)
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except ValueError as error:
        raise NgiiError("국토정보플랫폼 응답을 읽지 못했습니다(사이트가 바뀌었거나 점검 중).") from error


_REGION_CACHE = {}


def sido_list():
    if "si" not in _REGION_CACHE:
        data = post_json(MAP_BASE + "/ms/map/siQuery.do", {})
        _REGION_CACHE["si"] = [(item["code"], item["codeNm"].strip()) for item in data.get("siList", [])]
    return _REGION_CACHE["si"]


def gu_list(sido_code):
    key = ("gu", sido_code)
    if key not in _REGION_CACHE:
        data = post_json(MAP_BASE + "/ms/map/selectGuData.do", {"code": sido_code})
        _REGION_CACHE[key] = [(item["code"], item["codeNm"].strip()) for item in data.get("guList", [])]
    return _REGION_CACHE[key]


def district_choices(sido_code):
    choices = []
    city_codes = {}
    order = []
    for code, name in gu_list(sido_code):
        parts = name.split()
        if len(parts) >= 2 and parts[0].endswith("시"):
            if parts[0] not in city_codes:
                city_codes[parts[0]] = []
                order.append(("city", parts[0]))
            city_codes[parts[0]].append(code)
            order.append(("gu", (name, code)))
        else:
            order.append(("gu", (name, code)))
    for kind, value in order:
        if kind == "city":
            choices.append((f"{value} 전체", city_codes[value]))
        else:
            choices.append((value[0], [value[1]]))
    return choices


def sigu_wkt(code):
    data = post_json(MAP_BASE + "/ms/map/combineSiguQuery.do", {"sigu": code})
    items = data.get("items") or []
    return items[0].get("wkt") if items else None


def query_sheets(scale, wkt=None, sigu=None):
    data = {"type": "0", "scale": str(scale)}
    if sigu:
        data["sigu"] = sigu
    else:
        data["wkt"] = wkt
    result = post_json(MAP_BASE + "/ms/map/suchiQuery.do", data, timeout=180)
    return result.get("items") or []


def sheet_key(item):
    return (str(item.get("num")), str(item.get("historyNo", 0)))


def downloadable(item):
    return str(item.get("fileExt", "")).lower() == "dxf"


def is_logged_in(cookie):
    if not cookie:
        return False
    try:
        return bool(post_json(MAP_BASE + "/mn/loginCheck.do", {}, cookie, timeout=20).get("isLogin"))
    except NgiiError:
        return False


def request_birthday(cookie):
    form = post_text(
        MAP_BASE + "/pd/shbtManage/dowloadRequestForm.do",
        {"mapType": "1", "orderGb": "online", "dType": ""}, cookie,
    )
    match = re.search(r'name="onBrthdy"[^>]*value="([^"]*)"', form)
    if not match:
        if "onBrthdy" not in form:
            raise NgiiLoginRequired("국토정보플랫폼 로그인이 풀렸습니다.")
        raise NgiiError("신청서에서 생년월일을 읽지 못했습니다. 국토정보플랫폼 회원정보를 확인해 주세요.")
    birthday = match.group(1).strip()
    if not birthday:
        raise NgiiError("국토정보플랫폼 회원정보에 생년월일이 없습니다. 사이트에서 회원정보를 채운 뒤 다시 받으세요.")
    return birthday


def order_form(sheets, purpose_code, birthday):
    data = [
        ("orderGb", "online"), ("brthdy", birthday), ("purchsPurps", purpose_code), ("detailCn", ""),
        ("organType", ""), ("postNo", ""), ("adresCn", ""), ("adresDetailCn", ""),
        ("email1", ""), ("email2", ""), ("phone1", ""), ("phone2", ""), ("phone3", ""),
        ("telno1", ""), ("telno2", ""), ("telno3", ""), ("etcAppData", ""),
        ("lyr_dtl", ""), ("landmark", ""), ("file_cd", ""), ("product_year", ""), ("domn_mn", ""),
    ]
    for index, item in enumerate(sheets):
        row = {
            "orderTp": "0",
            "mapScale": str(item["scale"]),
            "mapNo": str(item["num"]),
            "mapName": str(item["name"]),
            "mapHistoryNo": str(item.get("historyNo", 0)),
            "mapKind": "0",
            "ext": str(item.get("fileExt", "")),
        }
        data.extend((f"data[{index}][{key}]", value) for key, value in row.items())
    return data


def place_order(cookie, sheets, purpose_code, birthday):
    result = post_json(MAP_BASE + "/pd/shbtManage/shbtInsertNRM.do", order_form(sheets, purpose_code, birthday),
                       cookie, timeout=180)
    if not result:
        raise NgiiLoginRequired("국토정보플랫폼 로그인이 풀렸습니다.")
    if str(result.get("resultCode")) != "1":
        raise NgiiError("수치지형도 신청에 실패했습니다(국토정보플랫폼 응답 오류).")
    info = result.get("allDataMap") or {}
    unity_no = info.get("unityOrderNo")
    order_list = info.get("orderDownList")
    if not unity_no:
        raise NgiiError("신청번호를 받지 못했습니다.")
    if not order_list:
        return unity_no, None
    return unity_no, order_list


_FILE_ROW = re.compile(
    r'printFileName\s*:\s*"([^"]*)"\s*,\s*fileSize\s*:\s*"(\d*)"\s*,\s*downloadUrl\s*:\s*"([^"]*)"'
)


def order_files(unity_no, order_list):
    data = [("unityOrderNo", unity_no), ("prcCode", "undefined")]
    data.extend(("orderList", value) for value in str(order_list).split(","))
    page = post_text(PD_BASE + "/innorixdownLoad.do", data)
    files = [
        {"name": html.unescape(name), "size": int(size or 0), "token": token}
        for name, size, token in _FILE_ROW.findall(page)
    ]
    if not files:
        raise NgiiError("받을 파일 목록을 읽지 못했습니다(국토정보플랫폼 받기 화면이 바뀌었을 수 있음).")
    return files


_HISTORY_ROW = re.compile(
    r'data-complate="(\w*)"[^>]*value="([0-9A-Fa-f]+)"(.*?)</tr>', re.S
)
_HISTORY_SHEET = re.compile(r"nrmSite\('0',\s*'(\d+)',\s*'(\d+)'\)")
_FORM_FIELD = re.compile(r'<input[^>]*name=["\'](\w+)["\'][^>]*value=["\']([^"\']*)')
HISTORY_WAIT = 180
HISTORY_INTERVAL = 5


def history_rows(cookie):
    page = post_text(
        MAP_BASE + "/pd/purchs/userPurchsDtlsList2.do",
        {"listType": "1", "pageIndex": "1", "Numbox": "50", "searchType": "0"}, cookie,
    )
    if 'name="listForm"' not in page:
        raise NgiiLoginRequired("국토정보플랫폼 로그인이 풀렸습니다.")
    rows = []
    for complete, key, rest in _HISTORY_ROW.findall(page):
        sheet = _HISTORY_SHEET.search(rest)
        if sheet is None:
            continue
        ready = complete == "true" and f"fn_pd_download('download.do',true,'{key}'" in rest
        rows.append({"scale": sheet.group(1), "num": sheet.group(2), "key": key, "ready": ready})
    return rows


def history_files(cookie, key):
    page = post_text(
        MAP_BASE + "/pd/purchs/download.do",
        {"orderList": key, "unityOrderNo": "", "airmap": "", "oldmap": "", "rstctPrint": "", "prcCode": "0"},
        cookie,
    )
    fields = _FORM_FIELD.findall(page)
    if not fields:
        raise NgiiLoginRequired("국토정보플랫폼 로그인이 풀렸습니다.")
    listing = post_text(PD_BASE + "/innorixdownLoad.do", fields)
    return [
        {"name": html.unescape(name), "size": int(size or 0), "token": token}
        for name, size, token in _FILE_ROW.findall(listing)
    ]


def wait_history_files(cookie, sheets, cancel_event=None, progress=None,
                       wait_seconds=None, interval=None):
    wait_seconds = HISTORY_WAIT if wait_seconds is None else wait_seconds
    interval = HISTORY_INTERVAL if interval is None else interval
    wanted = [(str(item["scale"]), str(item["num"])) for item in sheets]
    waited = 0.0
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled()
        latest = {}
        for row in history_rows(cookie):
            latest.setdefault((row["scale"], row["num"]), row)
        rows = [latest.get(sheet) for sheet in wanted]
        waiting = [sheet for sheet, row in zip(wanted, rows) if row is None or not row["ready"]]
        if not waiting:
            files = []
            for row in rows:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled()
                files.extend(history_files(cookie, row["key"]))
            return files
        if waited >= wait_seconds:
            raise NgiiError(
                f"국토정보플랫폼이 자료를 준비하고 있습니다({len(waiting)}장, {int(waited)}초 기다림). "
                "신청은 접수됐으니 잠시 뒤 사이트 마이페이지 → 신청내역에서 받아 주세요."
            )
        if progress is not None:
            progress(len(wanted) - len(waiting), len(wanted), int(waited))
        if cancel_event is not None:
            if cancel_event.wait(interval):
                raise DownloadCancelled()
        else:
            time.sleep(interval)
        waited += interval


def file_url(file_info):
    return (
        PD_BASE + "/innorixDownLoad2.do?fileName=" + urllib.parse.quote(file_info["name"])
        + "&directory=" + file_info["token"]
    )


def download_file(file_info, target_path, cancel_event=None, progress=None):
    part_path = target_path + ".part"
    request = _request(file_url(file_info), ajax=False)
    received = 0
    try:
        with _open(request, 120) as response, open(part_path, "wb") as output:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled()
                chunk = response.read(512 * 1024)
                if not chunk:
                    break
                output.write(chunk)
                received += len(chunk)
                if progress is not None:
                    progress(received)
        expected = file_info.get("size") or 0
        if expected and received != expected:
            raise NgiiError(f"{file_info['name']} 크기가 맞지 않습니다({received}/{expected} 바이트).")
        if received == 0:
            raise NgiiError(f"{file_info['name']} 빈 파일이 왔습니다.")
        os.replace(part_path, target_path)
    except (DownloadCancelled, NgiiError):
        raise
    except Exception as error:
        raise NgiiError(f"{file_info['name']} 받기 실패: {error}") from error
    finally:
        if os.path.exists(part_path):
            os.remove(part_path)
    return target_path
