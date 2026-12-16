"""공통 유틸: HTTP 세션, 이름·날짜·회차·등급 정규화, PDF 텍스트 추출."""
from __future__ import annotations

import io
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

KST = timezone(timedelta(hours=9))
log = logging.getLogger("abs")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
REQUEST_GAP = 0.4  # 요청 사이 간격(초). 공시 사이트에 부담을 주지 않기 위함.


def use_os_trust() -> bool:
    """윈도우·맥의 인증서 저장소를 쓰도록 바꾼다(truststore 설치 시).

    회사 PC는 보안장비가 접속을 중계하면서 사내 인증서를 쓰는 경우가 많은데, 파이썬 기본 목록에는
    그 인증서가 없어 접속이 실패한다. OS 저장소에는 들어 있으므로 그쪽을 믿게 하면 해결된다.
    끄려면 환경변수 ABS_NO_TRUSTSTORE=1.
    """
    import os
    if os.environ.get("ABS_NO_TRUSTSTORE"):
        return False
    try:
        import truststore
        truststore.inject_into_ssl()
        return True
    except Exception as e:      # 미설치·미지원 환경이면 기본 목록 그대로
        log.info("OS 인증서 저장소 미사용(%s)", type(e).__name__)
        return False


def today_kst() -> date:
    return datetime.now(KST).date()


def now_kst_str() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M")


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5",
    })
    retry = Retry(total=2, backoff_factor=1.5, status_forcelist=(500, 502, 503, 504),
                  allowed_methods=("GET", "POST"))
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.mount("http://", HTTPAdapter(max_retries=retry))
    return s


class RateLimited(Exception):
    """사이트가 '요청이 너무 많다(429)'며 계속 거절할 때. 이번 실행에서는 그 사이트를 더 두드리지 않는다."""


# 사이트별 요청 간격(초). 한기평은 짧은 간격으로 많이 받으면 429로 막는다.
HOST_GAP = {"www.korearatings.com": 2.0}
RETRY_WAITS = (30, 60, 120)     # 429를 받았을 때 쉬는 시간(초). 서버가 Retry-After를 주면 그 값을 쓴다.
_last_by_host: dict[str, float] = {}


def polite(session: requests.Session, method: str, url: str, **kw) -> requests.Response:
    """사이트별 요청 간격을 지키며 호출한다. 429면 쉬었다 다시 시도하고, 그래도 막히면 RateLimited."""
    from urllib.parse import urlsplit
    host = urlsplit(url).netloc
    gap = HOST_GAP.get(host, REQUEST_GAP)
    kw.setdefault("timeout", 60)
    for attempt in range(len(RETRY_WAITS) + 1):
        wait = gap - (time.time() - _last_by_host.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        try:
            r = session.request(method, url, **kw)
        finally:
            _last_by_host[host] = time.time()
        if r.status_code != 429:
            r.raise_for_status()
            return r
        if attempt == len(RETRY_WAITS):
            break
        after = r.headers.get("Retry-After", "")
        delay = min(int(after), 300) if after.isdigit() else RETRY_WAITS[attempt]
        log.warning("%s: 요청이 많다는 응답(429) — %d초 쉬고 다시 시도합니다", host, delay)
        time.sleep(delay)
    raise RateLimited(f"{host} 요청 과다(429)로 일시 차단")


# ── 정규화 ────────────────────────────────────────────────────────────
_CORP_MARK = re.compile(r"㈜|\(\s*주\s*\)|\(\s*유\s*\)|주식회사|유한회사|유한책임회사")


def norm_name(s: str | None) -> str:
    """'국민넘버원제팔차(주)' → '국민넘버원제팔차' (출처 간 매칭용)."""
    if not s:
        return ""
    return re.sub(r"\s+", "", _CORP_MARK.sub("", s)).strip()


def norm_series(s: str | None) -> str:
    """'제4-3회', '제 6 - 1 회', '제1회차', '4-3' → '4-3' / '1'."""
    if not s:
        return ""
    m = re.search(r"(\d+)\s*(?:-\s*(\d+))?", s)
    if not m:
        return ""
    return m.group(1) + (f"-{m.group(2)}" if m.group(2) else "")


def norm_rating(s: str | None) -> str | None:
    """'A1 (sf)' → 'A1(sf)'. 빈 값은 None."""
    if not s:
        return None
    s = re.sub(r"\s+", "", s.replace("\xa0", ""))
    return s or None


def norm_date(s: str | None) -> str | None:
    """20261215 / 2026-12-15 / 2026.12.15 → '2026.12.15'."""
    if not s:
        return None
    m = re.search(r"(20\d{2})\D?(\d{2})\D?(\d{2})", s)
    return f"{m.group(1)}.{m.group(2)}.{m.group(3)}" if m else None


def to_date(s: str | None) -> date | None:
    s = norm_date(s)
    return datetime.strptime(s, "%Y.%m.%d").date() if s else None


def fmt_amount(v) -> str | None:
    """발행액(억원)을 '2,400' / '6.5' 형태 문자열로."""
    if v in (None, ""):
        return None
    try:
        f = float(str(v).replace(",", ""))
    except ValueError:
        return None
    if abs(f - round(f)) < 1e-9:
        return f"{int(round(f)):,}"
    return f"{f:,.2f}".rstrip("0").rstrip(".")


_holidays = None


def is_business_day(d: date) -> bool:
    """주말·공휴일이 아니면 영업일. 공휴일은 holidays 패키지(대체공휴일 포함)를 쓰고, 없으면 주말만 본다."""
    global _holidays
    if _holidays is None:
        try:
            import holidays
            _holidays = holidays.country_holidays("KR")
        except Exception:
            _holidays = ()
    return d.weekday() < 5 and d not in _holidays


def roll_forward(d: date) -> date:
    """휴일이면 다음 영업일로. 신평사 공시의 발행일·만기일이 휴일이면 실제로는 다음 영업일에 발행·상환된다."""
    while not is_business_day(d):
        d += timedelta(days=1)
    return d


def roll_backward(d: date) -> date:
    """휴일이면 직전 영업일로. 월말 만기 등은 다음 영업일이 아니라 앞당겨 상환되는 경우가 있다."""
    while not is_business_day(d):
        d -= timedelta(days=1)
    return d


def add_business_days(d: date, n: int) -> date:
    while n > 0:
        d += timedelta(days=1)
        if is_business_day(d):
            n -= 1
    return d


def business_days_between(a: date, b: date) -> int:
    n = 0
    while a < b:
        a += timedelta(days=1)
        if is_business_day(a):
            n += 1
    return n


def week_chunks(start: date, end: date, days: int = 7):
    """[start, end] 구간을 days일 단위로 나눠 (시작, 끝) 쌍을 낸다."""
    cur = start
    while cur <= end:
        nxt = min(cur + timedelta(days=days - 1), end)
        yield cur, nxt
        cur = nxt + timedelta(days=1)


def pdf_text(data: bytes, max_pages: int = 3) -> str:
    """PDF 앞쪽 몇 장의 텍스트. 평가의견서는 1~2쪽에 요약표가 있다."""
    import pdfplumber
    out = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages[:max_pages]:
            out.append(page.extract_text() or "")
    return "\n".join(out)
