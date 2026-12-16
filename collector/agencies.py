"""신평사 4곳의 유동화증권 등급공시 목록과 평가의견서(PDF) 수집.

각 신평사 클래스는 두 가지만 한다.
  fetch_list(start, end)  → 공시 목록(본평가·정기·수시 전부)을 공통 형식 dict 목록으로
  fetch_opinion(item)     → 그 공시의 평가의견서 PDF 바이트

공통 형식:
  agency, spc_name, sec_type, series, eval_type, prev_rating, curr_rating,
  eval_date, issue_date, maturity_date, amount, doc_id, doc(내려받기에 필요한 값)
"""
from __future__ import annotations

import json
import re
from datetime import date

from bs4 import BeautifulSoup

from .common import fmt_amount, norm_date, norm_rating, norm_series, polite, week_chunks

TARGET_TYPES = {"ABCP", "ABSTB"}


def _cells(tr) -> list[str]:
    return [" ".join(td.get_text(" ").split()) for td in tr.find_all("td")]


def _item(agency, name, sec_type, series, eval_type, prev, curr, eval_date,
          issue=None, maturity=None, amount=None, doc_id=None, doc=None) -> dict:
    return {
        "agency": agency, "spc_name": name.strip(), "sec_type": sec_type.strip().upper(),
        "series": norm_series(series), "eval_type": eval_type.strip(),
        "prev_rating": norm_rating(prev), "curr_rating": norm_rating(curr),
        "eval_date": norm_date(eval_date), "issue_date": norm_date(issue),
        "maturity_date": norm_date(maturity), "amount": fmt_amount(amount),
        "doc_id": f"{agency}:{doc_id}" if doc_id else None, "doc": doc or {},
    }


class Agency:
    code = ""
    name = ""
    new_rating_words = ("본",)       # '본', '본평정' 등 본평가를 뜻하는 표기

    def __init__(self, session):
        self.s = session

    def is_new_rating(self, item: dict) -> bool:
        return item["eval_type"].startswith(self.new_rating_words)

    def fetch_list(self, start: date, end: date) -> list[dict]:
        raise NotImplementedError

    def fetch_opinion(self, item: dict) -> bytes | None:
        raise NotImplementedError


# ── NICE신용평가 ──────────────────────────────────────────────────────
class Nice(Agency):
    code, name = "NICE", "NICE신용평가"
    BASE = "https://www.nicerating.com"

    def fetch_list(self, start, end):
        out = []
        for a, b in week_chunks(start, end):
            r = polite(self.s, "GET", f"{self.BASE}/disclosure/dayRatingNews.do",
                       params={"secuTyp": "ABS", "strDate": a.isoformat(), "endDate": b.isoformat(),
                               "today": end.isoformat(), "cmpCd": "", "seriesNm": ""})
            table = BeautifulSoup(r.text, "lxml").find("table", id="tbl6")
            if table is None:
                raise RuntimeError("NICE: 자산유동화증권 표(tbl6)를 찾지 못함 — 사이트 구조 변경 가능성")
            for tr in table.find_all("tr"):
                c = _cells(tr)
                if len(c) < 11 or c[2].upper() not in TARGET_TYPES:
                    continue
                m = re.search(r"fncOpinionPreview\('([^']+)'", str(tr))
                cd = re.search(r"goView\('ABS',\s*'(\d+)'", str(tr))
                doc = {"docId": m.group(1)} if m else {}
                if cd:
                    doc["cmpCd"] = cd.group(1)       # SPC 상세 화면(기초자산) 조회용
                out.append(_item(self.code, c[0], c[2], c[1], c[3], c[4], c[5], c[6],
                                 issue=c[8], maturity=c[9], amount=c[10],
                                 doc_id=m.group(1) if m else None, doc=doc))
        return out

    def fetch_spc_table(self, max_pages: int = 80) -> list[dict]:
        """NICE가 평가한 유동화회사 전체 목록(회사명·기초자산·주관사·시공사·신용공여기관).

        '자산유동화증권 > 유동화회사' 화면이 쓰는 목록 조회로, 100곳씩 끝까지 넘겨 받는다(전체 2,600곳 안팎).
        """
        out = []
        for page in range(max_pages):
            r = polite(self.s, "GET", f"{self.BASE}/disclosure/securitizationCompanyData.do",
                       params={"searchText": "", "pageNo": page * 100, "pageSize": 100},
                       headers={"X-Requested-With": "XMLHttpRequest",
                                "Referer": f"{self.BASE}/disclosure/securitizationCompany.do"})
            rows = r.json()
            if not isinstance(rows, list):
                raise RuntimeError("NICE: 유동화회사 목록 형식이 예상과 다름 — 사이트 구조 변경 가능성")
            for x in rows:
                if x.get("cmpNm"):
                    out.append({"name": x["cmpNm"], "asset": (x.get("assetTypes") or "").strip(),
                                "arranger": (x.get("superviseCmps") or "").strip(),
                                "builder": (x.get("constructCmps") or "").strip(),
                                "credit": (x.get("buyCntrCredit") or "").strip()})
            if len(rows) < 100:
                break
        return out

    def fetch_opinion(self, item):
        if not item["doc"].get("docId"):
            return None
        r = polite(self.s, "GET", f"{self.BASE}/common/opinion_stream.do",
                   params={"docId": item["doc"]["docId"]},
                   headers={"Referer": f"{self.BASE}/disclosure/dayRatingNews.do"})
        return r.content


# ── 한국신용평가 ──────────────────────────────────────────────────────
class Kis(Agency):
    code, name = "KIS", "한국신용평가"
    BASE = "https://www.kisrating.com"

    def fetch_list(self, start, end):
        out = []
        for a, b in week_chunks(start, end):
            r = polite(self.s, "POST", f"{self.BASE}/ratings/hot_disclosure.do",
                       data={"tabType": "0", "searchYn": "Y",
                             "startDt": a.strftime("%Y.%m.%d"), "endDt": b.strftime("%Y.%m.%d")})
            table = BeautifulSoup(r.text, "lxml").find("table", id="assetFlowList")
            if table is None:
                raise RuntimeError("KIS: 유동화 표(assetFlowList)를 찾지 못함 — 사이트 구조 변경 가능성")
            for tr in table.find_all("tr"):
                c = _cells(tr)
                # [체크, 회사명, 종류, 회차, 발행액, 만기일, 평가종류, 직전, 현재, 평가일, 리포트]
                if len(c) < 10 or c[2].upper() not in TARGET_TYPES:
                    continue
                m = re.search(r"fn_file\('([^']*)',\s*'([^']*)',\s*'[^']*',\s*'([^']*)',\s*'[^']*',\s*'([^']*)'",
                              str(tr))
                doc = {"menuCd": m.group(1), "gubun": m.group(2), "fileName": m.group(3),
                       "writedate": m.group(4)} if m else {}
                out.append(_item(self.code, c[1], c[2], c[3], c[6], c[7], c[8], c[9],
                                 maturity=c[5], amount=c[4],
                                 doc_id=doc.get("fileName"), doc=doc))
        return out

    def fetch_opinion(self, item):
        d = item["doc"]
        if not d.get("fileName"):
            return None
        form = {"fileName": d["fileName"], "fileTitle": item["spc_name"], "menuCd": d["menuCd"],
                "gubun": d["gubun"], "writedate": d["writedate"]}
        chk = polite(self.s, "POST", f"{self.BASE}/checkFeeFile.json", data=form,
                     headers={"X-Requested-With": "XMLHttpRequest"}).json()
        if chk.get("needLoginYn") == "Y":      # 유료·로그인 전용 리포트는 건너뜀
            return None
        r = polite(self.s, "POST", f"{self.BASE}/fileDown.do", data=form,
                   headers={"Referer": f"{self.BASE}/ratings/hot_disclosure.do"})
        return r.content


# ── 한국기업평가 ──────────────────────────────────────────────────────
class Kr(Agency):
    code, name = "KR", "한국기업평가"
    BASE = "https://www.korearatings.com"
    REF = BASE + "/cms/frCmnCon/index.do?MENU_ID=360"

    def fetch_list(self, start, end):
        out = []
        for a, b in week_chunks(start, end):
            r = polite(self.s, "POST", f"{self.BASE}/ajaxf/frDisclosureSvc/getRatingDisclosureList.do",
                       data={"MENU_ID": "360", "CONTENTS_NO": "1", "SITE_NO": "2", "COMP_CD": "",
                             "STDT": a.isoformat(), "ENDT": b.isoformat(), "SVCTY_CD": "05"},
                       headers={"X-Requested-With": "XMLHttpRequest", "Referer": self.REF})
            data = r.json().get("data") or {}
            for key, sheet in data.items():
                if not (isinstance(sheet, dict) and isinstance(sheet.get("Data"), list)):
                    continue
                for x in sheet["Data"]:
                    if (x.get("BOND_KIND_ENNM") or "").upper() not in TARGET_TYPES:
                        continue
                    doc = {"encFileNm": x.get("RTNG_OPN_FILE_NM") or "", "encSvcSeqNo": x.get("SVC_ID") or "",
                           "evalNo": x.get("EVAL_SEQNO"), "compCd": x.get("COMP_CD")}
                    doc_id = f"{doc['encSvcSeqNo']}:{doc['evalNo']}" if doc["encFileNm"] else None
                    out.append(_item(self.code, x.get("COMP_NM") or "", x["BOND_KIND_ENNM"],
                                     x.get("BOND_NO") or x.get("BOND_NM") or "", x.get("EVAL_DIV_NM") or "",
                                     x.get("BFR_GRD"), x.get("GRD"), x.get("EVAL_DT"),
                                     amount=x.get("ISSUE_AMT"), doc_id=doc_id, doc=doc))
        return out

    def fetch_opinion(self, item):
        d = item["doc"]
        if not d.get("encFileNm") or d["encFileNm"] == "-":
            return None
        r = polite(self.s, "GET", f"{self.BASE}/ajaxa/fileCpnt/reportFileDown.do",
                   params={"dumm": "asdf", "encFileNm": d["encFileNm"], "encSvcSeqNo": d["encSvcSeqNo"],
                           "evalNo": d["evalNo"], "rptNo": "03", "fileName": "",
                           "compCd": d["compCd"], "compNm": item["spc_name"]},
                   headers={"Referer": self.REF})
        return r.content

    def fetch_dates(self, comp_cd: str) -> dict:
        """의견서에서 발행일을 못 읽었을 때 쓰는 보조 경로: 업체 상세 화면의 회차별 발행일·만기일."""
        r = polite(self.s, "GET", f"{self.BASE}/cms/frDisclosureCon/compView.do",
                   params={"MENU_ID": "360", "CONTENTS_NO": "1", "SITE_NO": "2", "COMP_CD": comp_cd})
        out = {}
        for m in re.finditer(r"LoadSearchData\('(\{\"Data\":\[.*?\]\})'\)", r.text, re.S):
            try:
                rows = json.loads(m.group(1))["Data"]
            except ValueError:
                continue
            for x in rows:
                if x.get("ISSUE_DT"):
                    key = (norm_series(x.get("BOND_NO") or ""), (x.get("BOND_KIND_ENNM") or "").upper())
                    out.setdefault(key, (norm_date(x["ISSUE_DT"]), norm_date(x.get("EXPR_DT"))))
        return out


# ── 서울신용평가 ──────────────────────────────────────────────────────
class Scr(Agency):
    code, name = "SCR", "서울신용평가"
    BASE = "https://www.scri.co.kr"
    new_rating_words = ("본",)

    def fetch_list(self, start, end):
        # 이 화면은 기간을 넘겨도 최근 1개월만 돌려주는 경우가 있다. 정기 수집에는 충분하다.
        r = polite(self.s, "POST", f"{self.BASE}/sub/Grade_Notice/Date.jsp",
                   data={"cmd": "", "npage": "", "mode": "", "stopCount": "", "COMPNO": "", "compNM": "",
                         "srchFrom": start.strftime("%Y.%m.%d"), "srchTo": end.strftime("%Y.%m.%d")})
        soup = BeautifulSoup(r.content.decode("euc-kr", "replace"), "lxml")
        table = next((t for t in soup.find_all("table")
                      if any(th.get_text(strip=True) == "회차" for th in t.find_all("th"))), None)
        if table is None:
            raise RuntimeError("SCR: 유동화 표를 찾지 못함 — 사이트 구조 변경 가능성")
        out = []
        for tr in table.find_all("tr"):
            c = _cells(tr)
            # [번호, 회사명, 종류, 평정구분, 회차, 발행액, 직전등급, 현재등급, 평정일, 평가의견]
            if len(c) < 9 or c[2].upper() not in TARGET_TYPES:
                continue
            m = re.search(r"fn_download\('([^']+)',\s*'([^']+)'", str(tr))
            doc = {"fileNameOrg": m.group(1), "fileNameSys": m.group(2)} if m else {}
            out.append(_item(self.code, c[1], c[2], c[4], c[3], c[6], c[7], c[8], amount=c[5],
                             doc_id=doc.get("fileNameSys"), doc=doc))
        return [x for x in out if x["eval_date"] and start.strftime("%Y.%m.%d") <= x["eval_date"]]

    def fetch_opinion(self, item):
        d = item["doc"]
        if not d.get("fileNameSys"):
            return None
        r = polite(self.s, "POST", f"{self.BASE}/Common/ftpGetFile.jsp",
                   data={"fileNameOrg": d["fileNameOrg"], "fileNameSys": d["fileNameSys"],
                         "FILE_PATH": "/PD_SCRI/pf/pyung_file/"},
                   headers={"Referer": f"{self.BASE}/sub/Grade_Notice/Date.jsp"})
        return r.content


ALL = [Nice, Kis, Kr, Scr]
