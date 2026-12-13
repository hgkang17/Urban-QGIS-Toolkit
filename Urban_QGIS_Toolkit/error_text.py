
import re

HTTP_MEANINGS = {
    400: "요청 형식이 잘못됐습니다(입력값·범위 확인)",
    401: "로그인·인증이 필요합니다(로그인이 풀렸거나 인증키 확인)",
    403: "접근이 거부됐습니다(인증키 권한·서비스 URL 등록·활용신청 확인)",
    404: "주소나 자료를 찾지 못했습니다(자료가 없거나 사이트 주소가 바뀜)",
    405: "허용되지 않는 요청 방식입니다(사이트가 바뀌었을 수 있음)",
    408: "서버가 요청을 기다리다 시간 초과됐습니다(잠시 뒤 다시)",
    413: "한 번에 보낸 요청이 너무 큽니다(범위를 줄여 다시)",
    429: "짧은 시간에 너무 많이 요청했습니다(잠시 뒤 다시)",
    500: "서버 내부 오류입니다(사이트 쪽 문제 — 잠시 뒤 다시)",
    502: "서버 중계 오류입니다(사이트 일시 장애 — 잠시 뒤 다시)",
    503: "서버가 점검 중이거나 너무 바쁩니다(잠시 뒤 다시)",
    504: "서버 응답 시간이 초과됐습니다(사이트가 느림 — 잠시 뒤 다시)",
}

RULES = (
    (r"SERVICE_KEY_IS_NOT_REGISTERED|INVALID_KEY|INCORRECT_KEY|UNREGISTERED_KEY|등록되지 않은 (?:서비스|인증)키",
     "인증키가 맞지 않거나 등록되지 않았습니다(설정 탭 인증키 확인 · 막 발급받았으면 1~2시간 뒤에 됨)"),
    (r"UNAVAILABLE_KEY|DEADLINE_HAS_EXPIRED|EXPIRED_KEY", "인증키 사용 기간이 끝났거나 쓸 수 없는 키입니다(재발급·연장)"),
    (r"INCORRECT_DOMAIN|INVALID_DOMAIN", "인증키에 등록한 서비스 URL 과 맞지 않습니다(VWorld 인증키 관리에서 URL 확인)"),
    (r"OVER_REQUEST_LIMIT|LIMITED_NUMBER_OF_SERVICE_REQUESTS|REQUEST_LIMIT|LIMIT_EXCEEDED",
     "하루 요청 한도를 넘었습니다(내일 다시 · 또는 한도 늘리기 신청)"),
    (r"SERVICE_ACCESS_DENIED|ACCESS_DENIED|NO_OPENAPI_SERVICE|UNAUTHORIZED",
     "이 API 를 쓸 권한이 없습니다(공공데이터포털·VWorld 활용신청 승인 확인)"),
    (r"APPLICATION_ERROR|SERVICE_TIMEOUT_ERROR|HTTP_ERROR|DB_ERROR", "API 서버 쪽 오류입니다(잠시 뒤 다시)"),
    (r"NODATA_ERROR|NOT_FOUND|NO_DATA", "조회 결과가 없습니다(그 범위·필지에 자료가 없음)"),
    (r"Executable doesn't exist|playwright install|BrowserType\.launch",
     "크롬 자동 제어 프로그램(Playwright 브라우저)이 설치되지 않았습니다(플러그인 안내에 따라 설치)"),
    (r"Target (?:page, context or browser|closed)|has been closed|Browser closed|Connection closed",
     "자동 제어 크롬 창이 닫혔습니다(설정 탭에서 브이월드 로그인을 다시 하면 됨)"),
    (r"waiting for (?:selector|locator)|locator\.\w+: Timeout|strict mode violation|element is not (?:visible|attached)",
     "브이월드 화면에서 눌러야 할 단추·칸을 찾지 못했습니다(사이트 화면이 바뀌었거나 아직 뜨지 않음 — 다시 시도)"),
    (r"Download is starting|download\.save_as|canceled|cancelled|Download failed",
     "파일 받기가 중간에 끊겼습니다(다시 받기)"),
    (r"ERR_INTERNET_DISCONNECTED|Network is unreachable|WinError 10051|WinError 10065|No route to host",
     "인터넷에 연결돼 있지 않습니다(인터넷·회사망 확인)"),
    (r"getaddrinfo failed|Name or service not known|ERR_NAME_NOT_RESOLVED|nodename nor servname|WinError 11001|Errno 11001",
     "사이트 주소를 찾지 못했습니다(인터넷 연결·DNS 확인)"),
    (r"CERTIFICATE_VERIFY_FAILED|SSL|certificate", "보안 인증서(SSL) 확인에 실패했습니다(회사 보안 프로그램·PC 날짜 확인)"),
    (r"ProxyError|Proxy Authentication|\b407\b", "프록시(회사망 중계 서버) 인증이 필요합니다"),
    (r"timed out|Timeout \d+ ?ms exceeded|ReadTimeout|ConnectTimeout|ERR_TIMED_OUT|WinError 10060|TimeoutError",
     "서버 응답이 너무 늦어 시간 초과됐습니다(서버가 바쁘거나 인터넷이 느림 — 잠시 뒤 다시)"),
    (r"Connection refused|WinError 10061|ERR_CONNECTION_REFUSED", "서버가 연결을 거부했습니다(서버 점검 중이거나 주소 문제)"),
    (r"Connection reset|Connection aborted|RemoteDisconnected|WinError 10054|WinError 10053|ERR_CONNECTION_RESET|"
     r"IncompleteRead|EOF occurred",
     "서버가 도중에 연결을 끊었습니다(일시적 — 다시 시도)"),
    (r"Expecting value|JSONDecodeError|Unterminated string|Extra data|not well-formed|ParseError",
     "서버가 알아볼 수 없는 응답을 보냈습니다(점검 중이거나 오류 화면이 옴 — 잠시 뒤 다시)"),
    (r"BadZipFile|File is not a zip file", "받은 압축 파일이 깨졌습니다(지우고 다시 받기)"),
    (r"No space left|WinError 112|Errno 28|disk full", "디스크 공간이 부족합니다(저장 폴더 드라이브 정리)"),
    (r"being used by another process|WinError 32", "파일이 다른 프로그램에서 열려 있습니다(QGIS 레이어·탐색기·압축 프로그램 닫기)"),
    (r"PermissionError|Permission denied|WinError 5|Access is denied|Errno 13",
     "파일·폴더에 쓸 권한이 없습니다(다른 폴더를 고르거나 읽기 전용 해제)"),
    (r"FileNotFoundError|No such file|WinError 2|WinError 3|cannot find the (?:file|path)",
     "파일이나 폴더를 찾지 못했습니다(옮겼거나 지웠는지 확인)"),
    (r"MemoryError|out of memory|bad_alloc", "메모리가 부족합니다(다른 프로그램을 닫거나 범위를 줄이기)"),
)
_HTTP = re.compile(r"(?:HTTP(?: Error)?|status(?: code)?|상태 ?코드)[\s:=]*([1-5]\d\d)\b", re.IGNORECASE)
_COMPILED = [(re.compile(pattern, re.IGNORECASE), meaning) for pattern, meaning in RULES]


def _text(error):
    if isinstance(error, BaseException):
        name = type(error).__name__
        text = str(error)
        return f"{name}: {text}" if text else name
    return str(error or "")


def explain(error):
    text = _text(error)
    if not text:
        return None
    match = _HTTP.search(text)
    if match and int(match.group(1)) in HTTP_MEANINGS:
        code = int(match.group(1))
        return f"{HTTP_MEANINGS[code]} (HTTP {code})"
    for pattern, meaning in _COMPILED:
        if pattern.search(text):
            return meaning
    return None


def _english_start(text):
    match = re.search(r"[A-Za-z]", text)
    if not match:
        return 0
    start = match.start()
    while start > 0 and text[start - 1] in "<[(":
        start -= 1
    return start


FAILURE_WORDS = re.compile(r"실패|오류|못 ?(?:했|합|받|읽|찾|만들|불러)|error|exception|failed|traceback", re.IGNORECASE)


def humanize_status(text, limit=600):
    text = str(text or "")
    if not FAILURE_WORDS.search(text) or explain(text) is None:
        return text
    return humanize(text, limit)


def humanize(error, limit=160):
    text = " ".join(_text(error).split())
    meaning = explain(text)
    if meaning:
        start = _english_start(text)
        prefix = text[:start].rstrip(" :-—(") if start else ""
        text = f"{prefix}: {meaning}" if prefix else meaning
    return text if len(text) <= limit else text[:limit] + "…"
