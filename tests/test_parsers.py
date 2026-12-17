"""파서·금리 매칭 점검. 실행: python -m unittest discover tests

KOFIA 표본은 2026-12-15 실제 거래내역에서 몇 줄을 옮긴 것이다.
"""
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collector import kofia  # noqa: E402
from collector.common import norm_name, norm_series  # noqa: E402
from collector.opinion import parse_opinion  # noqa: E402

# (거래일, 발행기업, 거래구분, 발행일, 만기일, 금리)
ABCP = [
    ("20261215", "국민넘버원제팔차(주)", "매출", "20261215", "20270520", "4.03"),
    ("20261215", "국민넘버원제팔차(주)", "직접매입(할인)", "20261215", "20270520", "4.035"),
    ("20261215", "국민넘버원제팔차(주)", "직접매입(할인)", "20261215", "20271101", "4.5"),
    ("20261215", "농협사랑제5차(주)", "매출", "20261215", "20271210", "4.05"),
    ("20261215", "농협사랑제5차(주)", "직접매입(할인)", "20261215", "20271210", "4.06"),
    ("20261215", "봉개동제육차(주)", "직접매입(할인)", "20261215", "20271214", "4.75"),
    ("20261215", "봉개동제육차(주)", "직접매입(할인)", "20261215", "20270615", "4.6"),
    ("20261125", "우리대신제일차(주)", "매출", "20261125", "20261228", "3.81"),
    ("20261125", "우리대신제일차(주)", "직접매입(할인)", "20261125", "20261228", "3.84"),
    ("20261204", "와이케이포레제일차(주)", "매출", "20261204", "20270604", "4.99"),
    ("20261204", "와이케이포레제일차(주)", "유통물매입", "20261204", "20270604", "5"),
]
# (거래일, AB구분, 회사명, 거래구분, 발행일, 만기일, 금리)
ABSTB = [
    ("20261215", "AB", "디비로아제사차(주)", "직접매입(할인)", "20261215", "20270315", "-"),
    ("20261215", "AB", "디비로아제사차(주)", "매출", "20261215", "20270315", "5.0"),
    ("20261215", "AB", "디비로아제사차(주)", "매출", "20261215", "20270315", "5.5"),
    ("20261215", "PF AB", "마운트메디슨(주)", "유통물매입", "20261215", "20270108", "4.25"),
    ("20261215", "PF AB", "마운트메디슨(주)", "매출", "20261215", "20270108", "4.25"),
    ("20261215", "PF AB", "하나부성제일차(주)", "매출", "20261215", "20270115", "4.2"),
    ("20261216", "AB", "키스비케이제십오차(주)", "매출", "20261215", "20270315", "4.4"),
    ("20261123", "AB", "비케이히어로즈제일차(주)", "직접매입(할인)", "20261123", "20270222", "-"),
    ("20261123", "AB", "비케이히어로즈제일차(주)", "매출", "20261123", "20270222", "4.3"),
    ("20261123", "AB", "비케이히어로즈제일차(주)", "매출", "20261123", "20270222", "4.32"),
    ("20261126", "PF AB", "디벨롭남산(주)", "직접매입(할인)", "20261126", "20270126", "-"),
    ("20261126", "PF AB", "디벨롭남산(주)", "매출", "20261126", "20270126", "4.15"),
    ("20261126", "PF AB", "디벨롭남산(주)", "매출", "20261126", "20270126", "4.06"),
    ("20261126", "PF AB", "모니모힐튼제일차(주)", "매출", "20261126", "20261224", "3.75"),
    ("20261126", "PF AB", "모니모힐튼제일차(주)", "매출", "20261126", "20270126", "4.08"),
    ("20261127", "AB", "하나에이아이씨제일차(주)", "직접매입(할인)", "20261127", "20270226", "-"),
    ("20261130", "AB", "트리플에스엘피디제이차(주)", "매출", "20261130", "20270226", "4.1"),
    ("20261130", "PF AB", "케이피송현제오차(주)", "매출", "20261130", "20270129", "4.27", "1291"),
    ("20261130", "PF AB", "케이피송현제오차(주)", "매출", "20261130", "20270129", "4.55", "26798"),
    ("20261130", "PF AB", "케이피송현제오차(주)", "매출", "20261130", "20270129", "4.65", "19847"),
    ("20261130", "PF AB", "케이피송현제오차(주)", "유통물매입", "20261130", "20270129", "4.65", "19847"),
]


def xml(rows, cols):
    body = ""
    for r in rows:
        body += "<BISComDspDatDTO>\n" + "".join(f"<val{c}>{v}</val{c}>\n" for c, v in zip(cols, r)) \
                + "<val40 />\n</BISComDspDatDTO>\n"
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\"?><root><message><proframeHeader>\n</proframeHeader>\n"
            "<BISComDspDatListDTO>\n" + body + "</BISComDspDatListDTO></message></root>")


def fake_polite(session, method, url, data=None, **kw):
    req = data.decode("utf-8")
    resp = mock.Mock()
    if "BISABCPTrdAnnSrchSO" in req:
        day = req.split("<val21>")[1][:8]
        resp.text = xml([r for r in ABCP if r[0] == day], [1, 2, 4, 6, 7, 9])
    else:
        day = req.split("<val1>")[1][:8]
        resp.text = xml([r for r in ABSTB if r[0] == day], [1, 2, 3, 5, 7, 8, 9, 10])
    return resp


def rec(name, typ, issue, mat):
    return {"key_name": norm_name(name), "sec_type": typ, "issue_date": issue, "maturity_date": mat,
            "kofia_rate": None}


class KofiaTest(unittest.TestCase):
    def run_fill(self, records, today):
        with mock.patch.object(kofia, "polite", fake_polite), \
                mock.patch.object(kofia, "today_kst", lambda: today):
            return kofia.fill_rates(None, records)

    def test_rates(self):
        recs = [
            rec("국민넘버원제팔차", "ABCP", "2026.12.15", "2027.05.20"),   # 직접매입(할인) 4.035 → 4.04 (매출 4.03은 무시)
            rec("국민넘버원제팔차", "ABCP", "2026.12.15", "2027.11.01"),   # 만기가 다른 회차는 따로
            rec("농협사랑제5차", "ABCP", "2026.12.15", "2027.12.10"),
            rec("디비로아제사차", "ABSTB", "2026.12.15", "2027.03.15"),   # 매출 최고 5.5, 할인의 '-'는 무시
            rec("마운트메디슨", "ABSTB", "2026.12.15", "2027.01.08"),     # 유통물매입은 제외
            rec("세아디비제팔차", "ABSTB", "2026.12.15", "2027.03.15"),   # 거래 자체가 없음 → 없음
            rec("키스비케이제십오차", "ABSTB", "2026.12.15", "2027.03.15"),  # 발행 다음 영업일 매출
        ]
        stats = self.run_fill(recs, date(2026, 12, 18))
        got = [(r["kofia_rate"], r.get("kofia_rate_source"), r.get("kofia_rate_lag_days")) for r in recs]
        self.assertEqual(got, [
            (4.04, "직접매입(할인)", 0), (4.5, "직접매입(할인)", 0), (4.06, "직접매입(할인)", 0),
            (5.5, "매출", 0), (4.25, "매출", 0), (None, None, None), (4.4, "매출", 1),
        ])
        self.assertEqual(stats["filled"], 6)
        self.assertTrue(recs[5]["kofia_done"])       # 기한이 지나 '없음'으로 확정

    def test_holiday_and_alt_maturity(self):
        """2026년 11~12월 실제 사례: 휴일 보정, 만기만 다른 거래, ABCP 매출 대체, 참고값."""
        recs = [
            rec("우리대신제일차", "ABCP", "2026.11.25", "2026.12.25"),      # 만기가 성탄절 → 12.28 거래와 맞춤
            rec("비케이히어로즈제일차", "ABSTB", "2026.11.21", "2027.02.21"),  # 발행·만기가 주말 → 11.23~02.22
            rec("와이케이포레제일차", "ABCP", "2026.12.04", "2027.06.04"),   # 직접매입(할인) 없음 → 당일 매출
            rec("디벨롭남산", "ABSTB", "2026.11.26", "2027.02.26"),        # 만기만 다른 거래 1종 → 그 거래(표시)
            rec("모니모힐튼제일차", "ABSTB", "2026.11.26", "2027.02.26"),   # 다른 만기가 2종 → 어느 것인지 몰라 포기
            rec("하나에이아이씨제일차", "ABSTB", "2026.11.27", "2027.11.26"),  # 다른 만기는 금리 없는 인수뿐 → 없음
            rec("케이피송현제오차", "ABSTB", "2026.11.30", "2027.01.29"),   # 최고금리 4.65, 참고값 함께
            rec("트리플에스엘피디제이차", "ABSTB", "2026.11.30", "2027.02.28"),  # 만기가 일요일 → 직전 영업일 02.26
        ]
        self.run_fill(recs, date(2026, 12, 18))
        got = [(r["kofia_rate"], r.get("kofia_rate_source"), r.get("kofia_maturity")) for r in recs]
        self.assertEqual(got, [
            (3.84, "직접매입(할인)", None), (4.32, "매출", None), (4.99, "매출", None),
            (4.15, "매출", "2027.01.26"), (None, None, None), (None, None, None), (4.65, "매출", None),
            (4.1, "매출", None),
        ])
        self.assertEqual(recs[6]["kofia_rate_detail"], {"min": 4.27, "wavg": 4.58, "top": 4.55, "n": 3})

    def test_sibling_claims_maturity(self):
        """같은 SPC·발행일의 다른 회차가 이미 그 만기를 쓰고 있으면 대체하지 않는다."""
        a = rec("모니모힐튼제일차", "ABSTB", "2026.11.26", "2026.12.24")
        b = rec("모니모힐튼제일차", "ABSTB", "2026.11.26", "2027.02.26")
        self.run_fill([a, b], date(2026, 12, 18))
        self.assertEqual((a["kofia_rate"], a.get("kofia_maturity")), (3.75, None))
        self.assertEqual((b["kofia_rate"], b.get("kofia_maturity")), (4.08, "2027.01.26"))

    def test_not_final_before_deadline(self):
        r = rec("하나부성제일차", "ABSTB", "2026.12.15", "2027.03.15")
        self.run_fill([r], date(2026, 12, 16))        # 아직 2영업일이 안 지남 → 만기 대체도 미루고 다시 조회
        self.assertFalse(r.get("kofia_done"))
        self.run_fill([r], date(2026, 12, 18))        # 기한이 지나면 만기만 다른 거래(01.15)를 표시와 함께 사용
        self.assertEqual((r["kofia_rate"], r["kofia_maturity"]), (4.2, "2027.01.15"))

    def test_failure_keeps_pending(self):
        r = rec("농협사랑제5차", "ABCP", "2026.12.15", "2027.12.10")

        def boom(*a, **k):
            raise ConnectionError("reset")
        with mock.patch.object(kofia, "polite", boom), \
                mock.patch.object(kofia, "today_kst", lambda: date(2026, 12, 18)):
            stats = kofia.fill_rates(None, [r])
        self.assertIsNone(r["kofia_rate"])
        self.assertFalse(r.get("kofia_done"))         # 접속 실패는 '없음'으로 확정하지 않는다
        self.assertTrue(stats["errors"])


    def test_blocked_line_stops_early(self):
        r = rec("농협사랑제5차", "ABCP", "2026.12.15", "2027.12.10")
        with mock.patch.object(kofia, "prepare", lambda s: (False, "차단")), \
                mock.patch.object(kofia, "polite", side_effect=AssertionError("막힌 회선에서는 조회하지 않아야 함")), \
                mock.patch.object(kofia, "today_kst", lambda: date(2026, 12, 18)):
            stats = kofia.fill_rates(None, [r], preflight=True)
        self.assertEqual(stats["errors"], ["차단"])
        self.assertFalse(r.get("kofia_done"))

    def test_reopen_from(self):
        old = dict(rec("가", "ABCP", "2026.11.26", "2027.01.26"), kofia_done=True)
        gap = dict(rec("나", "ABSTB", "2026.11.30", "2027.02.26"), kofia_done=True)
        got = dict(rec("다", "ABCP", "2026.12.01", "2027.03.02"), kofia_done=True, kofia_rate=4.1)
        self.assertEqual(kofia.reopen_from([old, gap, got], date(2026, 11, 27)), 1)
        self.assertTrue(old["kofia_done"] and got["kofia_done"])
        self.assertNotIn("kofia_done", gap)
        self.assertEqual(kofia.reopen_from([old, gap, got], date(2026, 11, 27), redo=True), 1)   # 채운 금리도 다시
        self.assertIsNone(got["kofia_rate"])


class OpinionTest(unittest.TestCase):
    def test_nice_layout(self):
        text = (Path(__file__).parent / "nice_sample.txt").read_text(encoding="utf-8")
        op = parse_opinion(text, "국민넘버원제팔차㈜")
        t = {x["series"]: x for x in op["tranches"]}
        self.assertEqual((t["6-1"]["sec_type"], t["6-1"]["amount"], t["6-1"]["issue_date"], t["6-1"]["maturity_date"]),
                         ("ABCP", "2,400", "2026.12.15", "2027.05.20"))
        self.assertEqual(t["6-2"]["amount"], "6.5")
        self.assertEqual(op["arranger"], "유진투자증권")
        self.assertEqual([s["company"] for s in op["supports"]], ["국민은행"])

    def test_kr_layout(self):
        text = """신용등급
구분 발행금액 발행일 만기일 신용등급
제3회 ABSTB 250 억원 . 2026.12.15 2027.03.15 A3(sf)
요약정보
주관회사 DB증권(주)
차주 글로벌세아㈜
주) 정보제공자: 주관회사
평정논거(Key Rating Rationale)
 유동화자산 채무자인 글로벌세아㈜의 신용도
주요평정요인
 세아상역㈜의 자금보충의무
■ 유동화 개요
디비로아제사차㈜(이하 'SPC')는 DB증권㈜에 업무를 위탁하였다."""
        op = parse_opinion(text, "디비로아제사차(주)")
        self.assertEqual(op["tranches"][0]["amount"], "250")
        self.assertEqual(op["arranger"], "DB증권")
        self.assertEqual([s["company"] for s in op["supports"]], ["글로벌세아", "세아상역"])

    def test_tidy_supports(self):
        from collector.opinion import clean_company, tidy_supports
        got = tidy_supports([
            {"company": "한화오션", "detail": "카드이용대금 지급의무를 부담하는 한화오션㈜의 신용도"},
            {"company": "롯데카드", "detail": "하자담보책임을 부담하는 롯데카드㈜의 신용도 수준으로 통제"},
            {"company": "카드", "detail": "카드㈜의 신용도 수준으로 통제"},          # '롯데 / 카드㈜'로 줄이 갈린 조각
        ])
        self.assertEqual([x["company"] for x in got], ["한화오션", "롯데카드"])
        self.assertIn("카드㈜의 신용도 수준으로 통제", got[1]["detail"])
        self.assertEqual(tidy_supports([{"company": "BNK투자증권이", "detail": "a"}])[0]["company"], "BNK투자증권")
        self.assertEqual(tidy_supports([{"company": "우리은행과", "detail": "a"}])[0]["company"], "우리은행")
        for keep in ("한화", "대동", "효성", "엘지디스플레이", "현대카드"):     # 온전한 이름은 건드리지 않는다
            self.assertEqual(tidy_supports([{"company": keep, "detail": "a"}])[0]["company"], keep)
        self.assertEqual(clean_company("(주)우리은행과의"), "우리은행")
        self.assertEqual(clean_company("㈜BNK투자증권이"), "BNK투자증권")

    def test_normalizers(self):
        self.assertEqual(norm_series("제 6 - 1 회"), "6-1")
        self.assertEqual(norm_series("제1회차"), "1")
        self.assertEqual(norm_name("국민넘버원제팔차(주)"), norm_name("국민넘버원제팔차㈜"))


class AssetTest(unittest.TestCase):
    """PF 구분과 기초자산: KOFIA AB구분 → NICE 기초자산 → 의견서 문구 순."""

    def test_classify(self):
        from collector.build import classify
        self.assertEqual(classify({"kofia_div": "PF AB", "kofia_asset": "대출채권"})["asset"], "PF대출채권")
        self.assertEqual(classify({"kofia_div": "PF AB", "kofia_asset": "대출채권"})["pf"], "PF")
        c = classify({"kofia_div": "AB", "kofia_asset": "매출채권", "nice_asset": "기업구매대금채권"})
        self.assertEqual((c["pf"], c["pf_source"], c["asset"]), ("Non-PF", "KOFIA·NICE", "기업구매대금채권"))
        self.assertEqual(classify({"nice_asset": "PF대출채권"})["pf"], "PF")
        # 근거가 엇갈리면(어느 하나라도 PF) PF로 분류하고, 표시 이름도 PF가 드러나는 쪽을 쓴다
        c = classify({"kofia_div": "AB", "kofia_asset": "대출채권", "nice_asset": "PF대출채권"})
        self.assertEqual((c["pf"], c["pf_source"], c["asset"]), ("PF", "NICE", "PF대출채권"))
        self.assertTrue(any("엇갈려" in n for n in c["asset_notes"]))
        c = classify({"kofia_div": "PF AB", "kofia_asset": "대출채권", "nice_asset": "대출채권"})
        self.assertEqual((c["pf"], c["pf_source"], c["asset"]), ("PF", "KOFIA", "PF대출채권"))
        c = classify({"kofia_div": "PF AB", "kofia_asset": "대출채권", "nice_asset": "PF대출채권"})
        self.assertEqual((c["pf"], c["pf_source"]), ("PF", "KOFIA·NICE"))
        self.assertFalse(any("엇갈려" in n for n in c["asset_notes"]))
        self.assertEqual(classify({"nice_asset": "정기예금(원화)"})["pf"], "Non-PF")
        self.assertEqual(classify({"op_asset": "정기예금", "op_pf": False})["pf_source"], "의견서")
        self.assertEqual(classify({})["pf"], None)
        self.assertEqual(classify(None)["asset"], None)

    def test_nice_spc_table(self):
        """NICE 유동화회사 목록(100곳씩)을 끝까지 넘겨 받아 우리 SPC에 기초자산을 붙인다."""
        from collector import agencies, build
        page1 = [{"cmpNm": f"(주)시험{i}차", "assetTypes": "정기예금(원화)", "superviseCmps": "가증권(주)"} for i in range(99)]
        page1.append({"cmpNm": "(주)에이치와이케이제일차", "assetTypes": "PF대출채권", "constructCmps": "두산에너빌리티(주)"})
        page2 = [{"cmpNm": "마운트메디슨(주)", "assetTypes": "PF대출채권"}, {"cmpNm": "(유)엘오지제삼차", "assetTypes": ""}]
        calls = []

        def fake(session, method, url, params=None, **kw):
            calls.append(params["pageNo"])
            return mock.Mock(json=lambda: page1 if params["pageNo"] == 0 else page2)
        store = {"records": {"k": {"key_name": "마운트메디슨"}, "k2": {"key_name": "에이치와이케이제일차"}},
                 "spc": {}, "sources": {}}
        with mock.patch.object(agencies, "polite", fake):
            build.collect_nice_assets(None, store)
            build.collect_nice_assets(None, store)                 # 같은 날 두 번째는 다시 받지 않는다
        self.assertEqual(calls, [0, 100])
        self.assertEqual(store["spc"]["마운트메디슨"]["nice_asset"], "PF대출채권")
        self.assertEqual(build.classify(store["spc"]["에이치와이케이제일차"])["pf"], "PF")
        self.assertNotIn("시험1차", store["spc"])                    # 우리 데이터에 없는 SPC는 담지 않는다

    def test_opinion_asset(self):
        from collector.opinion import parse_asset
        self.assertEqual(parse_asset("기초자산\n기초자산 특정금전신탁 수익권\n운용대상 정기예금"), ("정기예금", False))
        self.assertEqual(parse_asset("자산유형 MMT수익권\n유동화자산 원금 100억원"), ("MMT수익권", False))
        self.assertEqual(parse_asset("유동화구조 부동산 PF Loan 유동화\n기초자산 ㈜가나개발에 대한 대출채권"),
                         ("가나개발에 대한 대출채권", True))

    def test_kofia_division_collected(self):
        r = rec("디벨롭남산", "ABSTB", "2026.11.26", "2027.02.26")
        with mock.patch.object(kofia, "polite", fake_polite), mock.patch.object(kofia, "today_kst", lambda: date(2026, 12, 18)):
            stats = kofia.fill_rates(None, [r])
        self.assertEqual(stats["spc_meta"]["디벨롭남산"][0], "PF AB")


class RateLimitTest(unittest.TestCase):
    """한기평처럼 429(요청 과다)로 막는 사이트: 쉬었다 재시도 → 그래도 막히면 중단하고 다음 실행에서 이어받기."""

    def test_polite_waits_then_gives_up(self):
        from collector import common
        resp = lambda code: mock.Mock(status_code=code, headers={}, raise_for_status=lambda: None)
        sess, naps = mock.Mock(), []
        with mock.patch.object(common.time, "sleep", naps.append):
            sess.request.side_effect = [resp(429), resp(200)]
            self.assertEqual(common.polite(sess, "GET", "https://a.test/x").status_code, 200)
            self.assertIn(30, naps)
            sess.request.side_effect = [resp(429)] * 4
            with self.assertRaises(common.RateLimited):
                common.polite(sess, "GET", "https://a.test/x")

    def test_blocked_agency_resumes_next_run(self):
        from collector import build
        from collector.common import RateLimited
        pdf = b"%PDF-fake"
        op = {"tranches": [{"series": "1", "sec_type": "ABSTB", "amount": "100", "issue_date": "2026.12.01",
                            "maturity_date": "2027.03.02", "rating": "A1(sf)"}], "arranger": "가증권", "supports": []}
        item = lambda n: {"agency": "KR", "spc_name": f"시험{n}차(주)", "sec_type": "ABSTB", "series": "1",
                          "eval_type": "본", "prev_rating": None, "curr_rating": "A1(sf)", "eval_date": "2026.11.30",
                          "issue_date": None, "maturity_date": None, "amount": "100", "doc_id": f"KR:{n}", "doc": {}}
        agency = mock.Mock(code="KR")
        agency.name = "한국기업평가"
        store = {"records": {}, "opinions": {}, "sources": {}, "pending": {}}
        with mock.patch.object(build, "pdf_text", lambda b: ""), mock.patch.object(build, "parse_opinion", lambda t, n: op), \
                mock.patch.object(build, "save_json", lambda *a: None):
            run = build.new_run(100)
            agency.fetch_opinion.side_effect = [pdf, RateLimited("막힘"), AssertionError("막힌 뒤에는 요청하지 않아야 함")]
            got = [build.get_opinion(agency, item(n), store, run) for n in (1, 2, 3)]
            self.assertEqual([bool(g) for g in got], [True, False, False])
            self.assertEqual(sorted(store["pending"]), ["KR:2", "KR:3"])      # 못 받은 건은 대기열에
            self.assertEqual(agency.fetch_opinion.call_count, 2)
            # 다음 실행: 공시 조회 기간과 무관하게 대기열부터 이어받아 표에 채운다
            agency.fetch_opinion.side_effect = [pdf, pdf]
            build.resume_pending({"KR": agency}, store, build.new_run(100))
        self.assertEqual(store["pending"], {})
        self.assertEqual(store["records"]["시험2차|ABSTB|1"]["issue_date"], "2026.12.01")


if __name__ == "__main__":
    unittest.main()
