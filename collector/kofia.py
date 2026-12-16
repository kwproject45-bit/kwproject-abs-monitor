"""금융투자협회 채권정보센터(kofiabond.or.kr) 거래내역에서 발행금리를 찾는다.

  ABCP  : 'ABCP거래내역공시'  — 발행일 당일의 "직접매입(할인)" 거래 중 최고금리(없으면 당일 "매출")
  ABSTB : '전자단기사채정보'  — 발행일부터 N영업일 안에 처음 나오는 "매출" 거래일의 최고금리
같은 SPC·발행일·만기일인 거래만 본다(회차 구분). 다만
  - 공시의 발행일·만기일이 휴일이면 다음 영업일로 옮겨서도 맞춰 본다.
  - 그 회차의 거래가 전혀 없고, 같은 SPC·발행일에 만기만 다른 거래가 한 종류뿐이면 그 거래를 쓴다
    (등급공시는 약정 만기, 실제 발행은 더 짧은 만기인 경우). 이때는 '만기 상이' 표시를 남긴다.
"""
from __future__ import annotations

import re
from datetime import date

from .common import (add_business_days, business_days_between, log, norm_date, norm_name,
                     polite, roll_backward, roll_forward, to_date, today_kst)

import os
import ssl

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context

HOME = "https://www.kofiabond.or.kr/"
URL = HOME + "proframeWeb/XMLSERVICES/"

# KOFIA 서버는 오래된 방식의 보안 접속(TLS)만 받는 것으로 보여, 최신 파이썬 기본 설정으로는
# 접속 단계에서 끊길 수 있다(브라우저는 구형 방식도 함께 지원해 문제가 없다).
# 그래서 KOFIA 주소에 한해 호환 설정을 순서대로 시도한다. 인증서 검증은 어느 단계에서도 끄지 않는다.
TLS_PROFILES = [
    ("기본", None),
    ("호환", {"ciphers": "DEFAULT:@SECLEVEL=1"}),
    ("호환·TLS1.2", {"ciphers": "DEFAULT:@SECLEVEL=1", "max12": True}),
    ("구형", {"ciphers": "ALL:@SECLEVEL=0", "max12": True, "min10": True}),
]


class _TlsAdapter(HTTPAdapter):
    """KOFIA 전용: 구형 암호 방식·재협상·TLS 1.2 고정을 허용하는 접속 설정."""

    def __init__(self, opts: dict, **kw):
        self.opts = opts
        super().__init__(**kw)

    def _context(self):
        ctx = create_urllib3_context()
        ctx.set_ciphers(self.opts["ciphers"])
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        if self.opts.get("max12"):
            ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        if self.opts.get("min10"):
            try:
                ctx.minimum_version = ssl.TLSVersion.TLSv1
            except (ValueError, ssl.SSLError):
                pass
        ca = os.environ.get("KOFIA_CA_BUNDLE", "").strip()   # 사내 보안장비 인증서 등을 추가로 믿게 할 때
        if ca:
            ctx.load_verify_locations(ca)
        return ctx

    def init_poolmanager(self, *a, **kw):
        kw["ssl_context"] = self._context()
        return super().init_poolmanager(*a, **kw)

    def proxy_manager_for(self, *a, **kw):
        kw["ssl_context"] = self._context()
        return super().proxy_manager_for(*a, **kw)


def proxies() -> dict | None:
    """환경변수 KOFIA_PROXY(예: http://user:pw@host:3128)가 있으면 KOFIA 요청만 그 프록시로 보낸다."""
    p = os.environ.get("KOFIA_PROXY", "").strip()
    return {"http": p, "https": p} if p else None


def explain(e: Exception) -> str:
    """오류 원문에서 원인을 가려 한 줄로 설명한다(원문도 함께 남긴다)."""
    raw = " ".join(str(e).split())
    up = raw.upper()
    if "CERTIFICATE_VERIFY_FAILED" in up:
        why = "인증서 검증 실패 — 사내 보안장비가 접속을 중계하거나 서버 인증서 체인이 불완전함"
    elif any(k in up for k in ("HANDSHAKE_FAILURE", "NO_CIPHERS", "DH_KEY_TOO_SMALL", "LEGACY_RENEGOTIATION",
                               "UNSUPPORTED_PROTOCOL", "WRONG_VERSION", "EOF OCCURRED", "UNEXPECTED_EOF")):
        why = "보안 접속 방식 불일치 — 서버가 구형 TLS 방식만 지원"
    elif any(k in up for k in ("CONNECTION RESET", "CONNECTIONRESET", "10054", "REMOTEDISCONNECTED")):
        why = "서버가 연결을 끊음 — 접속 방식 불일치 또는 회선 차단"
    elif "TIMED OUT" in up or "TIMEOUT" in up:
        why = "응답 없음(시간 초과) — 회선 차단 가능성"
    else:
        why = type(e).__name__
    return f"{why} | 원문: {raw[-220:]}"


def prepare(session: requests.Session | None = None, timeout: int = 20) -> tuple[bool, str]:
    """접속되는 TLS 설정을 찾아 세션에 걸어 둔다. (성공 여부, 설명) — 단계별 결과는 로그로 남긴다."""
    last = ""
    for name, opts in TLS_PROFILES:
        probe = requests.Session()
        if opts:
            probe.mount(HOME, _TlsAdapter(opts))
        try:
            r = probe.get(HOME, timeout=timeout, proxies=proxies(),
                          headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "ko-KR,ko;q=0.9"})
        except requests.RequestException as e:
            last = explain(e)
            log.info("KOFIA 접속 시도[%s] 실패: %s", name, last)
            continue
        finally:
            probe.close()
        if r.status_code >= 400:
            last = f"HTTP {r.status_code}"
            log.info("KOFIA 접속 시도[%s] 실패: %s", name, last)
            continue
        if opts and session is not None:
            session.mount(HOME, _TlsAdapter(opts))
        return True, f"접속 정상 — '{name}' 설정 사용 (HTTP {r.status_code})"
    return False, f"모든 접속 설정 실패 — {last}"


def check() -> tuple[bool, str]:
    return prepare(None)


def reopen_from(records: list[dict], since: date, redo: bool = False) -> int:
    """since 이후 발행분 중 금리가 빈 건을 다시 조회 대상으로 되돌린다('없음'으로 확정된 건 포함).

    redo=True면 이미 채운 금리도 지우고 전부 다시 계산한다(매칭 규칙이 바뀌었을 때).
    """
    n = 0
    for r in records:
        if not r.get("issue_date") or to_date(r["issue_date"]) < since:
            continue
        if redo and r.get("kofia_rate") is not None:
            for k in ("kofia_rate", "kofia_rate_source", "kofia_rate_lag_days", "kofia_maturity", "kofia_rate_detail"):
                r[k] = None
            r.pop("kofia_done", None)
            n += 1
        elif r.get("kofia_rate") is None and r.pop("kofia_done", None):
            n += 1
    return n


ROW = re.compile(r"<BISComDspDatDTO>(.*?)</BISComDspDatDTO>", re.S)
VAL = re.compile(r"<val(\d+)>([^<]*)</val\d+>")


def _envelope(service: str, fields: list[tuple[str, str]]) -> str:
    body = "".join(f"    <{k}>{v}</{k}>\n" for k, v in fields)
    return ('<?xml version="1.0" encoding="utf-8"?>\n<message>\n  <proframeHeader>\n'
            "    <pfmAppName>BIS-KOFIABOND</pfmAppName>\n"
            f"    <pfmSvcName>{service}</pfmSvcName>\n    <pfmFnName>list</pfmFnName>\n"
            "  </proframeHeader>\n  <systemHeader></systemHeader>\n"
            f"    <BISComDspDatDTO>\n{body}</BISComDspDatDTO>\n</message>\n")


def parse_rows(xml: str) -> list[dict]:
    rows = []
    for m in ROW.finditer(xml):
        rows.append({int(k): v.strip() for k, v in VAL.findall(m.group(1))})
    return rows


def _post(session, service, fields) -> list[dict]:
    r = polite(session, "POST", URL, data=_envelope(service, fields).encode("utf-8"),
               headers={"Content-Type": "text/xml; charset=UTF-8",
                        "Referer": "https://www.kofiabond.or.kr/websquare/websquare.html"},
               timeout=120, proxies=proxies())
    r.encoding = "utf-8"
    if "<proframeHeader>" not in r.text:
        raise RuntimeError("KOFIA: 예상과 다른 응답 — 사이트 구조 변경 또는 접속 차단 가능성")
    return parse_rows(r.text)


def _rate(v: str):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_abcp_trades(session, d: date) -> list[dict]:
    """하루치 ABCP 거래. val: 1거래일 2발행기업 4거래구분 6발행일 7만기일 9금리."""
    ymd = d.strftime("%Y%m%d")
    rows = _post(session, "BISABCPTrdAnnSrchSO",
                 [("val23", "2"), ("val21", ymd), ("val22", ""), ("val24", ""), ("val25", ""), ("val26", "")])
    return [{"trade_date": norm_date(x.get(1)), "name": norm_name(x.get(2)), "kind": x.get(4),
             "issue_date": norm_date(x.get(6)), "maturity_date": norm_date(x.get(7)),
             "rate": _rate(x.get(9)), "amount": _rate((x.get(8) or "").replace(",", ""))} for x in rows]


def fetch_abstb_trades(session, d: date) -> list[dict]:
    """하루치 전자단기사채 거래. val: 1거래일 2AB구분 3회사명 5거래구분 7발행일 8만기일 9금리."""
    ymd = d.strftime("%Y%m%d")
    rows = _post(session, "BISITShortPMnyInfoSrchSO",
                 [("val1", ymd), ("val2", ymd), ("val3", "6")] + [(f"val{i}", "") for i in range(4, 10)])
    return [{"trade_date": norm_date(x.get(1)), "name": norm_name(x.get(3)), "kind": x.get(5),
             "issue_date": norm_date(x.get(7)), "maturity_date": norm_date(x.get(8)),
             "rate": _rate(x.get(9)), "amount": _rate((x.get(10) or "").replace(",", "")),
             "div": x.get(2), "asset": x.get(4)}
            for x in rows if x.get(2) != "일반"]


def _fmt(d: date) -> str:
    return d.strftime("%Y.%m.%d")


def _date_set(s: str | None) -> set[str]:
    """공시 날짜와, 휴일이면 다음 영업일로 옮긴 날짜."""
    if not s:
        return set()
    return {s, _fmt(roll_forward(to_date(s)))}


def _mat_set(s: str | None) -> set[str]:
    """공시 만기와, 휴일이면 다음 영업일·직전 영업일(둘 다 실제로 쓰인다)."""
    if not s:
        return set()
    return _date_set(s) | {_fmt(roll_backward(to_date(s)))}


def _of_issue(trade: dict, rec: dict) -> bool:
    return trade["name"] == rec["key_name"] and trade["issue_date"] in _date_set(rec["issue_date"])


def _same_tranche(trade: dict, rec: dict) -> bool:
    if not _of_issue(trade, rec):
        return False
    return not rec.get("maturity_date") or trade["maturity_date"] in _mat_set(rec["maturity_date"])


def _alt_maturity(rec: dict, siblings: list[dict], trades: list[dict], kinds: tuple[str, ...]) -> str | None:
    """이 회차의 거래가 전혀 없을 때, 같은 SPC·발행일의 '남는 만기'가 하나뿐이면 그 만기를 돌려준다.

    같은 SPC·발행일의 다른 회차가 이미 차지한 만기는 빼고, 짝 없는 회차와 남는 만기가
    각각 하나일 때만 짝짓는다(둘 이상이면 어느 회차인지 알 수 없어 포기).
    """
    mine = [t for t in trades if _of_issue(t, rec)]
    all_mats = {t["maturity_date"] for t in mine}
    if not all_mats or all_mats & _mat_set(rec.get("maturity_date")):
        return None                       # 이 회차의 거래가 있다(금리 없는 인수 거래뿐일 수 있음) → 대체하지 않음
    unmatched = [s for s in siblings if not (_mat_set(s.get("maturity_date")) & all_mats)]
    claimed = set()
    for s in siblings:
        claimed |= _mat_set(s.get("maturity_date"))
    free = {t["maturity_date"] for t in mine if t["kind"] in kinds and t["rate"] is not None} - claimed
    return next(iter(free)) if len(unmatched) == 1 and len(free) == 1 else None


def _best(trades: list[dict], kind: str, maturity_ok) -> dict | None:
    """조건에 맞는 거래들의 최고금리와 참고값(최저·가중평균·최대 거래량 거래의 금리·건수)."""
    hits = [t for t in trades if t["kind"] == kind and t["rate"] is not None and maturity_ok(t)]
    if not hits:
        return None
    rates = [t["rate"] for t in hits]
    out = {"rate": round(max(rates), 2), "min": round(min(rates), 2), "n": len(hits)}
    weights = [t.get("amount") or 0 for t in hits]
    if sum(weights) > 0:
        out["wavg"] = round(sum(r * w for r, w in zip(rates, weights)) / sum(weights), 2)
        out["top"] = round(max(hits, key=lambda t: t.get("amount") or 0)["rate"], 2)
    return out


def pick_abcp_rate(rec: dict, trades: list[dict], siblings: list[dict] | None = None, allow_alt: bool = True):
    """(금리 정보, 거래구분, 지연영업일, 실제만기 또는 None). 발행일 당일 거래만 본다."""
    day = [t for t in trades if _of_issue(t, rec) and t["trade_date"] == t["issue_date"]]
    for kind in ("직접매입(할인)", "매출"):
        r = _best(day, kind, lambda t: _same_tranche(t, rec))
        if r is not None:
            return r, kind, 0, None
    alt = allow_alt and _alt_maturity(rec, siblings or [rec], day, ("직접매입(할인)", "매출"))
    if alt:
        for kind in ("직접매입(할인)", "매출"):
            r = _best(day, kind, lambda t: t["maturity_date"] == alt)
            if r is not None:
                return r, kind, 0, alt
    return None


def pick_abstb_rate(rec: dict, trades_by_date: dict[str, list[dict]], siblings: list[dict] | None = None,
                    allow_alt: bool = True):
    issue = roll_forward(to_date(rec["issue_date"]))
    days = sorted(trades_by_date)
    for day in days:
        r = _best([t for t in trades_by_date[day] if _of_issue(t, rec)], "매출", lambda t: _same_tranche(t, rec))
        if r is not None:
            return r, "매출", business_days_between(issue, to_date(day)), None
    flat = [t for day in days for t in trades_by_date[day]]
    alt = allow_alt and _alt_maturity(rec, siblings or [rec], flat, ("매출",))
    if alt:
        for day in days:
            r = _best([t for t in trades_by_date[day] if _of_issue(t, rec)], "매출",
                      lambda t: t["maturity_date"] == alt)
            if r is not None:
                return r, "매출", business_days_between(issue, to_date(day)), alt
    return None


def fill_rates(session, records: list[dict], max_lag_bd: int = 2, preflight: bool = False) -> dict:
    """금리가 비어 있고 아직 확정(kofia_done)되지 않은 건만 조회한다.

    발행일+N영업일이 지난 뒤에도 거래가 없으면 '없음'으로 확정해 다시 묻지 않는다.
    조회가 실패한 날짜의 건은 확정하지 않으므로 다음 실행 때 다시 시도된다.
    """
    today = today_kst()
    todo = [r for r in records
            if r.get("kofia_rate") is None and not r.get("kofia_done")
            and r.get("issue_date") and to_date(r["issue_date"]) <= today]
    stats = {"asked": len(todo), "filled": 0, "errors": [], "spc_meta": {}}   # spc_meta: SPC명 → (AB구분, 기초자산)
    if todo and preflight:
        ok, msg = prepare(session)
        log.info("KOFIA %s", msg)
        if not ok:                      # 막힌 회선이면 건마다 두드리지 않고 바로 끝낸다
            log.error("KOFIA 사전 점검 실패: %s", msg)
            stats["errors"].append(msg)
            return stats
    groups: dict[tuple, list[dict]] = {}
    for r in records:                   # 같은 SPC·종류·발행일의 회차 묶음(만기 대체 판단용)
        groups.setdefault((r.get("key_name"), r.get("sec_type"), r.get("issue_date")), []).append(r)
    cache: dict[tuple[str, str], list[dict] | None] = {}

    def trades(kind: str, d: date):
        key = (kind, d.isoformat())
        if key not in cache:
            try:
                cache[key] = (fetch_abcp_trades if kind == "ABCP" else fetch_abstb_trades)(session, d)
            except Exception as e:  # 한 날짜가 실패해도 나머지는 계속
                log.warning("KOFIA %s %s 조회 실패: %s", kind, d, e)
                stats["errors"].append(f"{kind} {d}: {e}")
                cache[key] = None
            for t in cache[key] or []:
                if t.get("div"):
                    stats["spc_meta"][t["name"]] = (t["div"], t.get("asset"))
        return cache[key]

    for rec in todo:
        issue = roll_forward(to_date(rec["issue_date"]))      # 공시 발행일이 휴일이면 다음 영업일
        if issue > today:
            continue
        siblings = groups[(rec.get("key_name"), rec.get("sec_type"), rec.get("issue_date"))]
        if rec["sec_type"] == "ABCP":
            day = trades("ABCP", issue)
            if day is None:
                continue
            complete = today > issue
            hit = pick_abcp_rate(rec, day, siblings, allow_alt=complete)
        else:
            days, failed = {}, False
            for n in range(max_lag_bd + 1):
                d = add_business_days(issue, n) if n else issue
                if d > today:
                    break
                got = trades("ABSTB", d)
                if got is None:
                    failed = True
                    break
                days[_fmt(d)] = got
            if failed:
                continue
            complete = today > add_business_days(issue, max_lag_bd)
            hit = pick_abstb_rate(rec, days, siblings, allow_alt=complete)
        if hit:
            best, rec["kofia_rate_source"], rec["kofia_rate_lag_days"], alt = hit
            rec["kofia_rate"] = best["rate"]
            rec["kofia_rate_detail"] = {k: best[k] for k in ("min", "wavg", "top", "n") if k in best}
            rec["kofia_maturity"] = alt       # None이면 공시 만기와 같은 거래
            rec["kofia_done"] = True
            stats["filled"] += 1
        elif complete:
            rec["kofia_done"] = True      # 기한이 지났는데 거래 없음 → '-' 로 확정
        if len(stats["errors"]) >= 5:     # 연속 실패면 접속 자체가 막힌 것 — 더 두드리지 않는다
            break
    return stats
