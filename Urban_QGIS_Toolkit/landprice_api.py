
import json
import math
import re
import urllib.parse
import urllib.request

from .owner_classification_file import normalize_pnu

LANDPRICE_URL = "https://api.vworld.kr/ned/data/getIndvdLandPriceAttr"
PAGE_SIZE = 1000
MAX_PAGES = 100
LATEST_LOOKBACK = 3
GROUP_DIGITS = 10


def _open(api_key, params, urlopen=None):
    urlopen = urlopen or urllib.request.urlopen
    query = dict(params, key=api_key, format="json")
    url = LANDPRICE_URL + "?" + urllib.parse.urlencode(query)
    try:
        with urlopen(url, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as error:
        safe_error = str(error).replace(api_key, "***")
        raise RuntimeError(f"VWorld 공시지가 요청 실패({params.get('pnu')}): {safe_error}") from error


def parse_response(payload):
    if not isinstance(payload, dict):
        raise RuntimeError("VWorld 공시지가 응답이 JSON 객체가 아닙니다.")
    root = payload.get("indvdLandPrices") or payload.get("response") or payload
    if not isinstance(root, dict):
        raise RuntimeError("VWorld 공시지가 응답 구조를 확인할 수 없습니다.")
    code = str(root.get("resultCode") or "").strip()
    if code and code.upper() not in {"0", "00", "OK", "SUCCESS"}:
        raise RuntimeError(f"{code}: {root.get('resultMsg') or 'VWorld 공시지가 조회에 실패했습니다.'}")
    records = root.get("field")
    if isinstance(records, dict):
        records = [records]
    elif not isinstance(records, list):
        records = []
    try:
        total = int(root.get("totalCount", len(records)))
    except (TypeError, ValueError):
        total = len(records)
    return records, max(total, 0)


def count_records(api_key, pnu_query, year, urlopen=None):
    params = {"pnu": pnu_query, "numOfRows": "1", "pageNo": "1"}
    if year:
        params["stdrYear"] = str(year)
    _records, total = parse_response(_open(api_key, params, urlopen))
    return total


def plan_queries(api_key, pnus, year=None, this_year=None, urlopen=None, progress=None):
    targets = sorted({normalize_pnu(pnu) for pnu in pnus} - {""})
    groups = {}
    for pnu in targets:
        groups.setdefault(pnu[:GROUP_DIGITS], []).append(pnu)

    queries, checks = [], 0
    for index, (dong, members) in enumerate(sorted(groups.items()), start=1):
        if progress:
            progress(index, len(groups))
        if len(members) == 1:
            queries.append((members[0], year))
            continue
        candidates = [year] if year else [this_year - step for step in range(LATEST_LOOKBACK)]
        found_year, total = None, 0
        for candidate in candidates:
            checks += 1
            total = count_records(api_key, dong, candidate, urlopen)
            if total:
                found_year = candidate
                break
        if not found_year:
            queries.extend((pnu, year) for pnu in members)
            continue
        pages = max(1, math.ceil(total / PAGE_SIZE))
        if pages < len(members):
            queries.append((dong, found_year))
        else:
            queries.extend((pnu, year) for pnu in members)
    return queries, checks


def fetch_records(api_key, queries, urlopen=None, progress=None):
    records, calls = [], 0
    for index, (pnu_query, year) in enumerate(queries, start=1):
        page, pages = 1, 1
        while page <= pages:
            params = {"pnu": pnu_query, "numOfRows": str(PAGE_SIZE), "pageNo": str(page)}
            if year:
                params["stdrYear"] = str(year)
            page_records, total = parse_response(_open(api_key, params, urlopen))
            calls += 1
            records.extend(page_records)
            pages = max(1, math.ceil(total / PAGE_SIZE))
            if pages > MAX_PAGES:
                raise RuntimeError(f"{pnu_query} 공시지가가 {total:,}건으로 너무 많습니다. 범위를 줄여 주세요.")
            if progress:
                progress(index, len(queries), page, pages, len(records))
            if not page_records:
                break
            page += 1
    return records, calls


def pick_prices(records, target_pnus, year=None):
    targets = {normalize_pnu(pnu) for pnu in target_pnus} - {""}
    best = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        pnu = normalize_pnu(record.get("pnu"))
        if pnu not in targets:
            continue
        record_year = str(record.get("stdrYear") or "").strip()
        if year and record_year != str(year):
            continue
        try:
            price = int(float(str(record.get("pblntfPclnd") or "").replace(",", "")))
        except ValueError:
            continue
        rank = (record_year, str(record.get("lastUpdtDt") or ""))
        if pnu not in best or rank > best[pnu][0]:
            best[pnu] = (rank, {
                "PNU": pnu,
                "공시지가": price,
                "기준연도": record_year,
                "공시일자": str(record.get("pblntfDe") or "").strip(),
                "표준지": "표준지" if str(record.get("stdLandAt") or "").upper() == "Y" else "",
            })
    return {pnu: row for pnu, (_rank, row) in best.items()}


AMOUNT_UNITS = {"억": 100_000_000, "천만": 10_000_000, "백만": 1_000_000, "만": 10_000, "천": 1_000}


def parse_amount(text):
    value = re.sub(r"[\s,원]", "", str(text or ""))
    if not value:
        return None
    total, rest = 0.0, value
    for unit, size in AMOUNT_UNITS.items():
        if unit in rest:
            head, rest = rest.split(unit, 1)
            try:
                total += float(head or 1) * size
            except ValueError:
                return None
    if rest:
        try:
            total += float(rest)
        except ValueError:
            return None
    return int(round(total))


def parse_breaks(text):
    plain = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", str(text or ""))
    plain = re.sub(r"(\d)\s+(원|만|억|천)", r"\1\2", plain)
    parts = [part for part in re.split(r"[\s,;/|]+", plain) if part.strip()]
    values = []
    for part in parts:
        amount = parse_amount(part)
        if amount is None or amount <= 0:
            raise ValueError(f"금액을 읽을 수 없습니다: '{part.strip()}' (예: 10만, 1.5억, 1,000,000)")
        values.append(amount)
    return sorted(set(values))


def round_won(value):
    if value >= 10_000:
        return int(round(value / 10_000)) * 10_000
    if value >= 1_000:
        return int(round(value / 1_000)) * 1_000
    return value


def quantile_breaks(values, classes):
    ordered = sorted(values)
    if not ordered or classes < 2:
        return []
    breaks = []
    for step in range(1, classes):
        cut = round_won(ordered[min(len(ordered) - 1, int(len(ordered) * step / classes))])
        if cut > ordered[0] and (not breaks or cut > breaks[-1]):
            breaks.append(cut)
    return breaks


def format_won(value):
    if value >= 10_000:
        man = int(round(value / 10_000))
        eok, rest = divmod(man, 10_000)
        if eok:
            return f"{eok:,}억" + (f"{rest:,}만" if rest else "")
        return f"{man:,}만"
    return f"{value:,.0f}"


def class_labels(breaks):
    if not breaks:
        return ["전체"]
    labels = [f"{format_won(breaks[0])} 미만"]
    labels += [f"{format_won(low)} ~ {format_won(high)}" for low, high in zip(breaks, breaks[1:])]
    labels.append(f"{format_won(breaks[-1])} 이상")
    return labels


RAMP = ((255, 255, 204), (255, 237, 160), (254, 178, 76), (240, 59, 32), (165, 0, 38))


def ramp_colors(count):
    if count <= 1:
        return [RAMP[-2]]
    colors = []
    for index in range(count):
        position = index / (count - 1) * (len(RAMP) - 1)
        low = int(math.floor(position))
        high = min(low + 1, len(RAMP) - 1)
        ratio = position - low
        colors.append(tuple(round(RAMP[low][c] + (RAMP[high][c] - RAMP[low][c]) * ratio) for c in range(3)))
    return colors
