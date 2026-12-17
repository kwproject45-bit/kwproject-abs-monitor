"""수집 → 병합 → 금리 매칭 → site/data.js 생성.

실행:  python -m collector.build            (평소: 최근 7일 공시만 다시 확인)
       python -m collector.build --backfill 60   (처음 한 번: 과거 60일치 채우기)
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from datetime import timedelta
from pathlib import Path

from . import kofia
from .agencies import ALL, Kr, Nice
from .common import (RateLimited, log, make_session, norm_name, now_kst_str, pdf_text, to_date,
                     today_kst, use_os_trust)
from .opinion import parse_opinion, tidy_supports

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "data" / "store.json"
DATA_JS = ROOT / "site" / "data.js"

RETAIN_DAYS = 180          # 이 기간이 지난 발행분은 저장소에서 지운다(화면의 '전체' 범위)
RECHECK_DAYS = 7           # 평소 실행 때 다시 훑는 공시 기간
MAX_OPINIONS_PER_RUN = 500  # 평소 한 번 실행에 내려받는 의견서 상한
MAX_OPINIONS_BACKFILL = 4000  # --backfill 실행 때의 상한(60일치면 1~2시간 걸릴 수 있음)
KOFIA_MAX_LAG_BD = 2        # ABSTB: 발행 후 몇 영업일까지의 "매출" 거래를 발행금리로 볼지
RATING_ORDER = ["A1", "A2+", "A2", "A2-", "A3+", "A3", "A3-", "B+", "B", "B-", "C", "D"]
AGENCY_ORDER = ["KIS", "KR", "NICE", "SCR"]


def load_store() -> dict:
    if STORE.exists():
        return json.loads(STORE.read_text(encoding="utf-8"))
    return {"records": {}, "opinions": {}, "sources": {}, "pending": {}, "spc": {}}


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 들여쓰기 없이 한 항목에 한 줄씩: 파일 크기를 줄이면서 줄 단위 비교는 가능하게 한다
    body = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    path.write_text(body, encoding="utf-8")


def rating_rank(r: str | None) -> int:
    base = (r or "").replace("(sf)", "").strip("↑↓ ")
    return RATING_ORDER.index(base) if base in RATING_ORDER else len(RATING_ORDER)


def rec_key(item: dict) -> str:
    return f"{norm_name(item['spc_name'])}|{item['sec_type']}|{item['series']}"


MAX_ATTEMPTS = 5            # 같은 의견서를 이만큼 시도해도 안 되면 포기(로그인 전용·서식 불량 등)


def new_run(max_opinions: int) -> dict:
    """한 번의 실행 동안 공유하는 상태: 남은 상한, 받은 건수, 이미 시도한 문서, 막힌 신평사."""
    return {"budget": max_opinions, "got": 0, "tried": set(), "blocked": set()}


def get_opinion(agency, item: dict, store: dict, run: dict) -> dict | None:
    """의견서 파싱 결과(캐시 우선). 못 받은 건은 store['pending']에 남겨 다음 실행에서 이어받는다."""
    doc_id = item.get("doc_id")
    if not doc_id:
        return None
    if doc_id in store["opinions"]:
        store["pending"].pop(doc_id, None)
        return store["opinions"][doc_id]
    pend = store["pending"].setdefault(doc_id, {"agency": agency.code, "item": item, "attempts": 0})
    if doc_id in run["tried"] or agency.code in run["blocked"] or run["budget"] <= 0:
        return None
    run["tried"].add(doc_id)
    run["budget"] -= 1
    pend["attempts"] += 1
    try:
        data = agency.fetch_opinion(item)
        if not data or data[:4] != b"%PDF":
            raise ValueError("PDF가 아닌 응답(로그인 전용이거나 파일 없음)")
        parsed = parse_opinion(pdf_text(data), item["spc_name"])
    except RateLimited as e:
        pend["attempts"] -= 1                 # 막힌 것은 시도 횟수로 치지 않는다
        run["blocked"].add(agency.code)
        log.error("%s — 이번 실행에서는 %s 의견서를 더 받지 않고, 남은 건은 다음 실행에서 이어받습니다", e, agency.name)
        return None
    except Exception as e:
        log.warning("%s 의견서 실패(%s %s회): %s", agency.code, item["spc_name"], item["series"], str(e)[:120])
        if pend["attempts"] >= MAX_ATTEMPTS:
            store["pending"].pop(doc_id, None)
        return None
    store["opinions"][doc_id] = parsed
    store["pending"].pop(doc_id, None)
    run["got"] += 1
    if run["got"] % 25 == 0:
        log.info("  … 의견서 %d건 받음 (진행 중: %s)", run["got"], agency.name)
    if run["got"] % 100 == 0:
        save_json(STORE, store)               # 중간 저장: 도중에 멈춰도 받은 만큼은 남는다
    return parsed


def resume_pending(agencies: dict, store: dict, run: dict) -> None:
    """지난 실행에서 못 받은 의견서부터 이어받는다(공시 조회 기간과 무관)."""
    todo = [(k, v) for k, v in list(store["pending"].items()) if v.get("agency") in agencies]
    if not todo:
        return
    log.info("지난 실행에서 못 받은 의견서 %d건을 이어받습니다", len(todo))
    for doc_id, pend in todo:
        agency = agencies[pend["agency"]]
        opinion = get_opinion(agency, pend["item"], store, run)
        if opinion:
            merge_item(store, agency, pend["item"], opinion, {})


def merge_item(store: dict, agency, item: dict, opinion: dict | None, kr_dates: dict) -> None:
    key = rec_key(item)
    rec = store["records"].setdefault(key, {
        "key_name": norm_name(item["spc_name"]), "spc_name": norm_name(item["spc_name"]),
        "sec_type": item["sec_type"], "series": item["series"], "by_agency": {},
        "issue_date": None, "maturity_date": None, "issue_amount": None,
        "arranger": None, "credit_supports": [], "detail_source": None,
        "kofia_rate": None, "kofia_rate_source": None, "kofia_rate_lag_days": None,
    })
    rec["by_agency"][agency.code] = {"rating": item["curr_rating"], "prev": item["prev_rating"],
                                     "eval_date": item["eval_date"]}
    tranche = None
    if opinion:
        same = [t for t in opinion["tranches"] if t["series"] == item["series"]]
        tranche = next((t for t in same if t["sec_type"] == item["sec_type"]), None) \
            or next((t for t in same if t["sec_type"] is None), None)
    # 목록에 날짜가 있으면(NICE) 그것을, 없으면 의견서 표를, 그래도 없으면 한기평 상세 화면을 쓴다
    cand = {
        "issue_date": item["issue_date"] or (tranche or {}).get("issue_date"),
        "maturity_date": item["maturity_date"] or (tranche or {}).get("maturity_date"),
        "issue_amount": item["amount"] or (tranche or {}).get("amount"),
    }
    if not cand["issue_date"] and (item["series"], item["sec_type"]) in kr_dates:
        cand["issue_date"], cand["maturity_date"] = kr_dates[(item["series"], item["sec_type"])]
    for k, v in cand.items():
        if v and not rec.get(k):
            rec[k] = v
    if opinion:
        if opinion.get("arranger") and not rec["arranger"]:
            rec["arranger"] = opinion["arranger"]
        if len(opinion.get("supports") or []) > len(rec["credit_supports"]):
            rec["credit_supports"] = opinion["supports"]
            rec["detail_source"] = agency.code


def note_spc(store: dict, agency, item: dict, opinion: dict | None) -> None:
    """SPC 단위 정보(기초자산 판단 근거)를 모아 둔다."""
    spc = store["spc"].setdefault(norm_name(item["spc_name"]), {})
    if item["doc"].get("cmpCd"):
        spc["nice_cd"] = item["doc"]["cmpCd"]
    if opinion and opinion.get("asset") and not spc.get("op_asset"):
        spc["op_asset"], spc["op_pf"] = opinion["asset"], bool(opinion.get("pf"))


PF_WORDS = re.compile(r"PF|프로젝트\s*(?:금융|파이낸싱)", re.I)


def classify(spc: dict | None) -> dict:
    """PF 여부와 기초자산 종류.

    근거는 KOFIA의 AB구분, NICE 기초자산, 의견서 문구 세 가지다. 어느 하나라도 PF라고 하면 PF로 본다
    (KOFIA는 'AB', NICE는 'PF대출채권'처럼 서로 엇갈리는 SPC가 있다). 엇갈린 경우는 근거에 함께 적는다.
    """
    spc = spc or {}
    div, k_asset, n_asset, o_asset = spc.get("kofia_div"), spc.get("kofia_asset"), spc.get("nice_asset"), spc.get("op_asset")
    is_pf_div = bool(div) and div.upper().startswith("PF")
    if k_asset and is_pf_div and "PF" not in k_asset.upper():
        k_asset = "PF" + k_asset                       # KOFIA는 'PF AB' + '대출채권'으로 나눠 적는다
    votes = {}                                         # 근거별 판단: True=PF, False=PF 아님
    if div:
        votes["KOFIA"] = is_pf_div
    if n_asset:
        votes["NICE"] = bool(PF_WORDS.search(n_asset))
    if o_asset:
        votes["의견서"] = bool(spc.get("op_pf") or PF_WORDS.search(o_asset))
    if not votes:
        pf, src = None, None
    elif any(votes.values()):
        pf, src = "PF", "·".join(k for k, v in votes.items() if v)
    else:
        pf, src = "Non-PF", "·".join(votes)
    labels = [a for a in (n_asset, k_asset, o_asset) if a]             # 표시 우선순위: NICE → KOFIA → 의견서
    if pf == "PF":
        labels.sort(key=lambda a: not PF_WORDS.search(a))              # PF로 판단했으면 PF가 드러나는 이름을 먼저
    notes = [f"{n}: {v}" for n, v in (("KOFIA", " · ".join(x for x in (div, spc.get("kofia_asset")) if x)),
                                      ("NICE", n_asset), ("의견서", o_asset)) if v]
    if len(set(votes.values())) > 1:
        notes.append("※ 근거가 엇갈려 PF로 분류: " + ", ".join(f"{k} {'PF' if v else 'PF 아님'}" for k, v in votes.items()))
    return {"pf": pf, "pf_source": src, "asset": labels[0] if labels else None, "asset_notes": notes}


def collect_nice_assets(session, store: dict, force: bool = False) -> None:
    """NICE의 유동화회사 목록에서 SPC별 기초자산을 한꺼번에 받아 온다(하루 한 번이면 충분)."""
    status = store["sources"].setdefault("NICE_SPC", {})
    today = today_kst().isoformat()
    if status.get("date") == today and not force:
        return
    try:
        table = Nice(session).fetch_spc_table()
    except Exception as e:
        log.warning("NICE 기초자산 목록 수집 실패: %s", str(e)[:150])
        return
    live = {r["key_name"] for r in store["records"].values()}
    hit = 0
    for row in table:
        name = norm_name(row["name"])
        if name in live or name in store["spc"]:
            store["spc"].setdefault(name, {})["nice_asset"] = row["asset"]
            hit += 1
    status.update(date=today, total=len(table), matched=hit)
    log.info("NICE 기초자산: 유동화회사 %d곳 중 우리 데이터의 SPC %d곳에 반영", len(table), hit)


def unclassified(store: dict, name: str) -> bool:
    spc = store["spc"].get(name) or {}
    return not (spc.get("kofia_div") or spc.get("nice_asset") or spc.get("op_asset"))


def collect_agencies(session, store: dict, start, end, max_opinions: int = MAX_OPINIONS_PER_RUN) -> None:
    store.setdefault("pending", {})
    store.setdefault("spc", {})
    run = new_run(max_opinions)
    agencies = {cls.code: cls(session) for cls in ALL}
    resume_pending(agencies, store, run)
    for agency in agencies.values():
        status = store["sources"].setdefault(agency.code, {})
        status["last_try"] = now_kst_str()
        try:
            items = agency.fetch_list(start, end)
        except Exception as e:
            log.error("%s 목록 수집 실패: %s", agency.code, e)
            status["ok"], status["error"] = False, str(e)[:200]
            continue
        new = [x for x in items if agency.is_new_rating(x) and x["series"] and x["curr_rating"]]
        log.info("%s: 공시 %d건 중 본평가 ABCP·ABSTB %d건", agency.code, len(items), len(new))
        kr_cache: dict[str, dict] = {}
        for item in new:
            existing = store["records"].get(rec_key(item), {})
            cached = store["opinions"].get(item.get("doc_id"))
            if cached is not None and "asset" not in cached and unclassified(store, norm_name(item["spc_name"])):
                del store["opinions"][item["doc_id"]]     # 기초자산을 읽기 전에 받아 둔 의견서 → 다시 받아 읽는다
                cached = None
            done = agency.code in existing.get("by_agency", {}) and existing.get("issue_date") \
                and (existing.get("arranger") or cached is not None) \
                and not (cached is None and unclassified(store, norm_name(item["spc_name"])) and item.get("doc_id"))
            opinion = store["opinions"].get(item.get("doc_id")) if done else \
                get_opinion(agency, item, store, run)
            kr_dates = {}
            needs_date = not item["issue_date"] and not existing.get("issue_date") and not (
                opinion and any(t["series"] == item["series"] for t in opinion["tranches"]))
            if isinstance(agency, Kr) and needs_date and agency.code not in run["blocked"]:
                cd = item["doc"].get("compCd")
                if cd and cd not in kr_cache:
                    try:
                        kr_cache[cd] = agency.fetch_dates(cd)
                    except RateLimited:
                        run["blocked"].add(agency.code)
                        kr_cache[cd] = {}
                    except Exception as e:
                        log.warning("KR 상세 화면 실패(%s): %s", item["spc_name"], str(e)[:120])
                        kr_cache[cd] = {}
                kr_dates = kr_cache.get(cd, {})
            merge_item(store, agency, item, opinion, kr_dates)
            note_spc(store, agency, item, opinion)
        waiting = sum(1 for v in store["pending"].values() if v.get("agency") == agency.code)
        status.update(ok=True, error=None, last_ok=now_kst_str(), count=len(new), pending=waiting)
        if waiting:
            log.warning("%s: 의견서 %d건을 아직 못 받음 — 다음 실행에서 이어받습니다", agency.name, waiting)
    if run["budget"] <= 0:
        log.warning("의견서 내려받기 상한(%d건)에 도달 — 남은 건은 다음 실행에서 이어받습니다", max_opinions)


def collect_kofia(session, store: dict, rates_from=None, redo: bool = False) -> None:
    status = store["sources"].setdefault("KOFIA", {})
    status["last_try"] = now_kst_str()
    records = list(store["records"].values())
    if rates_from:
        log.info("KOFIA: %s 이후 발행분 %d건을 다시 조회 대상으로 되돌림%s",
                 rates_from, kofia.reopen_from(records, rates_from, redo), " (기존 금리 포함)" if redo else "")
    stats = kofia.fill_rates(session, records, max_lag_bd=KOFIA_MAX_LAG_BD, preflight=True)
    ours = {r["key_name"] for r in records}
    for name, (div, asset) in stats.get("spc_meta", {}).items():       # ABSTB의 PF AB / AB 구분과 기초자산
        if name in ours:
            store.setdefault("spc", {}).setdefault(name, {}).update(kofia_div=div, kofia_asset=asset)
    status["pending"] = sum(1 for r in records if r.get("kofia_rate") is None and not r.get("kofia_done")
                            and r.get("issue_date") and to_date(r["issue_date"]) <= today_kst())
    log.info("KOFIA: 금리 조회 대상 %d건, 채움 %d건, 실패 %d회", stats["asked"], stats["filled"], len(stats["errors"]))
    if stats["errors"]:
        status["ok"], status["error"] = False, stats["errors"][0][:200]
    else:
        status.update(ok=True, error=None, last_ok=now_kst_str())
    status["filled"] = stats["filled"]


def prune(store: dict) -> None:
    cutoff = today_kst() - timedelta(days=RETAIN_DAYS)

    def ref_date(rec):
        ds = [rec.get("issue_date")] + [a.get("eval_date") for a in rec["by_agency"].values()]
        ds = [to_date(d) for d in ds if d]
        return max(ds) if ds else today_kst()

    store["records"] = {k: r for k, r in store["records"].items() if ref_date(r) >= cutoff}
    live = {r["key_name"] for r in store["records"].values()}
    store["spc"] = {n: s for n, s in store.get("spc", {}).items() if n in live}
    # 의견서 캐시는 문서 ID만으로는 날짜를 알 수 없어 건수로 제한한다
    if len(store["opinions"]) > 20000:
        for k in list(store["opinions"])[:-15000]:
            del store["opinions"][k]


def public_row(rec: dict, spc: dict | None = None) -> dict:
    """화면용 한 줄. 여러 신평사 등급이 다르면 가장 낮은 등급을 현재등급으로 쓴다."""
    agencies = sorted(rec["by_agency"], key=lambda a: AGENCY_ORDER.index(a) if a in AGENCY_ORDER else 9)
    worst = max(rec["by_agency"].values(), key=lambda a: rating_rank(a["rating"]))
    prev = next((a["prev"] for a in rec["by_agency"].values() if a.get("prev") and a["prev"] != worst["rating"]), None)
    issue, mat = to_date(rec.get("issue_date")), to_date(rec.get("maturity_date"))
    return {
        **classify(spc),
        "spc_name": rec["spc_name"], "sec_type": rec["sec_type"], "series": f"{rec['series']}회차",
        "curr_rating": worst["rating"], "prev_rating": prev,
        "ratings_by_agency": {a: rec["by_agency"][a]["rating"] for a in agencies},
        "issue_date": rec.get("issue_date"), "maturity_date": rec.get("maturity_date"),
        "holding_period_days": (mat - issue).days if issue and mat else None,
        "issue_amount": rec.get("issue_amount"), "arranger": rec.get("arranger"),
        "credit_supports": tidy_supports(rec.get("credit_supports") or []), "detail_source": rec.get("detail_source"),
        "agencies": agencies, "kofia_rate": rec.get("kofia_rate"),
        "kofia_rate_source": rec.get("kofia_rate_source"),
        "kofia_rate_lag_days": rec.get("kofia_rate_lag_days"),
        "kofia_rate_detail": rec.get("kofia_rate_detail"),  # 최저·가중평균·최대 거래량 거래의 금리·건수
        "kofia_maturity": rec.get("kofia_maturity"),      # 공시 만기와 다른 만기의 거래를 쓴 경우에만 값이 있음
    }


def write_site(store: dict) -> int:
    today = today_kst()
    spc = store.get("spc", {})
    rows = [public_row(r, spc.get(r["key_name"])) for r in store["records"].values()
            if r.get("issue_date") and to_date(r["issue_date"]) <= today]   # 아직 발행 전인 회차는 숨김
    rows.sort(key=lambda r: (r["issue_date"], r["spc_name"], r["series"]), reverse=True)
    meta = {"generated_at": now_kst_str(), "retain_days": RETAIN_DAYS, "sources": store["sources"]}
    DATA_JS.parent.mkdir(parents=True, exist_ok=True)
    DATA_JS.write_text(
        "window.ABS_META = " + json.dumps(meta, ensure_ascii=False) + ";\n"
        "window.ABS_DATA = " + json.dumps(rows, ensure_ascii=False, indent=0) + ";\n", encoding="utf-8")
    return len(rows)


def check_all() -> int:
    """다섯 출처 접속 점검. 실패하면 원인 설명과 오류 원문을 그대로 보여 준다."""
    import requests
    session, bad = make_session(), 0
    for cls in ALL:
        try:
            r = session.get(cls.BASE + "/", timeout=20)
            ok, msg = r.status_code < 400, f"HTTP {r.status_code}"
        except requests.RequestException as e:
            ok, msg = False, kofia.explain(e)
        (log.info if ok else log.error)("[%s] %s: %s", "정상" if ok else "실패", cls.name, msg)
        bad += not ok
    ok, msg = kofia.prepare(None)
    (log.info if ok else log.error)("[%s] KOFIA: %s", "정상" if ok else "실패", msg)
    return 0 if ok and not bad else 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="유동화증권(ABCP·ABSTB) 등급공시·금리 수집")
    ap.add_argument("--backfill", type=int, default=0, help="과거 N일치 공시부터 다시 수집(처음 한 번)")
    ap.add_argument("--rates-from", metavar="YYYY-MM-DD",
                    help="이 날짜 이후 발행분의 빈 금리를 다시 조회(예: 2026-11-27). 공시도 그 날짜부터 채움")
    ap.add_argument("--redo-rates", action="store_true",
                    help="--rates-from 과 함께: 이미 채운 금리도 지우고 새 규칙으로 전부 다시 계산")
    ap.add_argument("--check", action="store_true", help="다섯 출처에 접속되는지만 확인하고 끝냄")
    ap.add_argument("--check-kofia", action="store_true", help="--check 와 같음")
    ap.add_argument("--skip-kofia", action="store_true", help="금리 조회를 건너뜀")
    ap.add_argument("--skip-agencies", action="store_true", help="신평사 수집을 건너뛰고 금리만 채움")
    args = ap.parse_args(argv)
    # 화면과 logs/collect.log 양쪽에 남긴다(예약 실행은 화면을 볼 수 없으므로)
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%m-%d %H:%M:%S",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(log_dir / "collect.log", encoding="utf-8")])

    log.info("인증서 저장소: %s", "OS(윈도우·맥) 저장소" if use_os_trust() else "파이썬 기본 목록")
    if args.check_kofia or args.check:
        return check_all()

    store = load_store()
    session = make_session()
    end = today_kst()
    rates_from = to_date(args.rates_from) if args.rates_from else None
    days = args.backfill or (RECHECK_DAYS if store["records"] else 20)
    if rates_from:
        # 발행 며칠 전에 평가가 나오므로 한 주 앞에서부터 공시를 훑는다. 이미 받은 건은 건너뛴다.
        have = [to_date(r["issue_date"]) for r in store["records"].values() if r.get("issue_date")]
        if not have or min(have) > rates_from:
            days = max(days, (end - rates_from).days + 7)
            args.backfill = args.backfill or days
    start = end - timedelta(days=days)
    log.info("수집 기간: %s ~ %s", start, end)

    store.setdefault("spc", {})
    collect_nice_assets(session, store, force=bool(args.backfill))    # 목록 한 번(26쪽 안팎)이라 가볍다
    if not args.skip_agencies:
        collect_agencies(session, store, start, end,
                         MAX_OPINIONS_BACKFILL if args.backfill else MAX_OPINIONS_PER_RUN)
    if not args.skip_kofia:
        collect_kofia(session, store, rates_from, args.redo_rates)
    prune(store)
    save_json(STORE, store)
    n = write_site(store)
    log.info("화면 데이터 %d건 저장: %s", n, DATA_JS)

    failed = [k for k, v in store["sources"].items() if v.get("ok") is False]
    if failed:
        log.error("수집 실패 출처: %s — 화면 상단에도 표시됩니다", ", ".join(failed))
    return 0   # 일부 출처가 실패해도 나머지 결과는 게시한다


if __name__ == "__main__":
    sys.exit(main())
