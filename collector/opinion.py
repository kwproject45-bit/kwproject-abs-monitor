"""평가의견서(PDF 텍스트)에서 회차별 발행조건·주관회사·신용보강을 뽑는다.

신평사마다 서식이 달라 표 위치 대신 '줄 단위 패턴'으로 읽는다.
  - 회차 줄: 날짜 2개(발행일·만기일) + 회차 + 등급이 한 줄에 있는 줄
  - 주관회사 줄: '주관회사  ○○증권(주)'
  - 신용보강: 요약표의 통제방안 줄 / 주요 평가요소 글머리표 / 예금기관 같은 표 항목
"""
from __future__ import annotations

import re

from .common import fmt_amount, norm_name, norm_rating

DATE = re.compile(r"(20\d{2})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})")
SERIES = re.compile(r"제\s*(\d+)\s*(?:-\s*(\d+))?\s*회")
RATING = re.compile(r"(AAA|AA[+-]?|BBB[+-]?|BB[+-]?|A[123]?[+-]?|B[+-]?|C|D)\s*\(\s*sf\s*\)")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
TYPE_WORDS = [("ABSTB", "ABSTB"), ("ABCP", "ABCP"), ("유동화전자단기사채", "ABSTB"),
              ("유동화단기사채", "ABSTB"), ("유동화기업어음", "ABCP"),
              ("사모사채", "ABS"), ("ABL", "ABL"), ("ABS", "ABS")]

# 회사명: '㈜국민은행', '(주)아이엠증권', '농협은행(주)', '미래에셋증권㈜'
_MARK = r"(?:㈜|\(주\)|\(유\))"
_WORD = r"[가-힣A-Za-z0-9&·]+"
COMPANY = re.compile(rf"{_WORD}{_MARK}|{_MARK}{_WORD}")
_PARTICLES = ("과의", "와의", "에게", "으로", "이며", "의", "에", "을", "를", "은", "는", "와", "과", "가")
# 회사 이름이 흔히 끝나는 말. '○○증권이', '○○은행과' 처럼 이 말 뒤에 붙은 한 글자 조사는 떼어도 안전하다.
_CORP_END = re.compile(r"(증권|은행|카드|캐피탈|건설|보험|생명|화재|공사|금고|조합|산업|개발|물산|전자|화학|에너지|에너지스|중공업|"
                       r"엔지니어링|이앤씨|디앤씨|홀딩스|자산운용|신탁|리츠|투자|금융|지주|해운|항공|제철|제강|통신|텔레콤|"
                       r"모터스|오션|솔루션|디스플레이|이노베이션|글로벌|상사|상역|알미늄|백화점|쇼핑|리테일|렌터카|렌탈)$")
_LOOSE_PARTICLES = ("이", "가", "과", "와", "은", "는", "을", "를", "의", "에", "로")
_AGENCIES = {"한국신용평가", "NICE신용평가", "나이스신용평가", "한국기업평가", "서울신용평가"}

# '항목명  값' 꼴로 신용보강 주체가 적히는 표 항목
SUPPORT_LABELS = ["신용공여기관", "신용보강기관", "신용보강", "유동성공여기관", "매입보장기관",
                  "매입약정기관", "매입확약기관", "자금보충인", "자금보충기관", "연대보증인",
                  "지급보증기관", "채무인수인", "책임준공기관", "예금기관", "정기예금 가입기관",
                  "정기예금 예치기관", "운용대상", "사모사채 인수기관", "신용공여자"]
_LABEL_RE = re.compile(r"^\s*(" + "|".join(re.escape(x) for x in SUPPORT_LABELS) + r")\s+(.+)$")


def _doc_type(text: str) -> str | None:
    head = text[:600]
    for word, t in TYPE_WORDS:
        if word in head:
            return t
    return None


def _line_type(line: str) -> str | None:
    for word, t in TYPE_WORDS:
        if word in line:
            return t
    return None


def parse_tranches(text: str) -> list[dict]:
    """의견서에 나온 회차별 (종류, 회차, 금액, 발행일, 만기일, 등급). 먼저 나온 줄이 우선."""
    default_type = _doc_type(text)
    seen, out = set(), []
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        dates = list(DATE.finditer(line))
        if len(dates) < 2:
            continue
        sm, rm = SERIES.search(line), RATING.search(line)
        if not sm or not rm:
            continue
        series = sm.group(1) + (f"-{sm.group(2)}" if sm.group(2) else "")
        sec_type = _line_type(line) or default_type
        key = (series, sec_type)
        if key in seen:
            continue
        seen.add(key)
        # 금액: 회차 표기와 등급을 지운 뒤, 첫 날짜 앞에 남은 마지막 숫자
        before = line[:dates[0].start()]
        before = before.replace(sm.group(0), " ")
        before = RATING.sub(" ", before)
        nums = NUMBER.findall(before)
        fmt = lambda m: f"{m.group(1)}.{int(m.group(2)):02d}.{int(m.group(3)):02d}"
        out.append({
            "series": series, "sec_type": sec_type,
            "amount": fmt_amount(nums[-1]) if nums else None,
            "issue_date": fmt(dates[0]), "maturity_date": fmt(dates[1]),
            "rating": norm_rating(rm.group(0)),
        })
    return out


def strip_particle(name: str) -> str:
    """'BNK투자증권이' → 'BNK투자증권', '우리은행과' → '우리은행'. 회사다운 끝말이 남을 때만 뗀다."""
    for p in _LOOSE_PARTICLES:
        if name.endswith(p) and _CORP_END.search(name[: -len(p)]):
            return name[: -len(p)]
    return name


def clean_company(s: str) -> str:
    s = re.sub(_MARK, "", s).strip()
    for _ in range(2):                      # '○○은행과의' 처럼 조사가 겹친 경우까지
        for p in _PARTICLES:
            if s.endswith(p) and len(s) - len(p) >= 2:
                s = s[: -len(p)]
                break
        else:
            break
    return strip_particle(s.strip(" ,."))


def tidy_supports(supports: list[dict]) -> list[dict]:
    """신용보강 회사 목록 다듬기: 조사 떼기, 같은 회사 합치기, 줄바꿈으로 잘린 조각 이름 합치기.

    의견서 표에서 '롯데 / 카드㈜'처럼 회사 이름이 두 줄에 걸치면 뒤 조각('카드')만 따로 잡힌다.
    같은 건에 그 조각으로 끝나는 온전한 이름('롯데카드')이 있으면 조각은 그 회사로 합친다.
    """
    merged: dict[str, list[str]] = {}
    for sp in supports or []:
        name = strip_particle((sp.get("company") or "").strip())
        if not name:
            continue
        merged.setdefault(name, [])
        for d in (sp.get("detail") or "").split(" / "):
            if d and d not in merged[name]:
                merged[name].append(d)
    for frag in [n for n in merged if any(o != n and o.endswith(n) for o in merged)]:
        whole = max((o for o in merged if o != frag and o.endswith(frag)), key=len)
        for d in merged.pop(frag):
            if d not in merged[whole]:
                merged[whole].append(d)
    return [{"company": c, "detail": " / ".join(d)} for c, d in merged.items()]


def find_companies(text: str, exclude: set[str]) -> list[str]:
    out = []
    for m in COMPANY.finditer(text):
        marked_first = re.match(_MARK, m.group(0)) is not None
        name = re.sub(_MARK, "", m.group(0)).strip()
        if marked_first:           # '㈜국민은행의' 처럼 뒤에 조사가 붙는 꼴만 조사 제거
            name = clean_company(name)
        if len(name) < 2 or norm_name(name) in exclude or name in _AGENCIES:
            continue
        if name not in out:
            out.append(name)
    return out


def parse_arranger(text: str) -> str | None:
    m = re.search(r"^\s*주\s*관\s*회\s*사\s+(.+)$", text, re.M)
    if not m:
        return None
    val = m.group(1).strip()
    if val in ("-", "–", "해당사항 없음"):
        return None
    parts = [re.sub(_MARK, "", p).strip() for p in re.split(r"[,/]|\s및\s", val)]
    parts = [p for p in parts if p and p != "-"]
    return ", ".join(parts) or None


def _key_factor_lines(lines: list[str]) -> list[str]:
    """요약부의 '주요 평가요소 / 통제방안 / 평정논거' 줄들."""
    found: list[str] = []
    strip_mark = lambda x: re.sub(r"^[^0-9A-Za-z가-힣㈜(]+", "", x).strip()

    # NICE식 요약표: '주요 위험요소 및 통제방안' 바로 아래 몇 줄
    for i, ln in enumerate(lines):
        if re.fullmatch(r"주요\s*위험요소\s*및\s*통제방안", ln):
            for nxt in lines[i + 1:i + 8]:
                if not nxt or re.match(r"주\s*\d*\s*\)", nxt) or nxt in ("유동화구조", "유동화 구조"):
                    break
                # '기초자산 신용위험 ○○의 신용도 수준으로 통제' → 위험명 떼기
                found.append(re.sub(r"^[가-힣\s/·]*?위험\s+", "", nxt))
            break

    # 한신평식: '주요 평가요소' 뒤 글머리표
    for i, ln in enumerate(lines):
        if re.fullmatch(r"주요\s*평가\s*요소", ln):
            for nxt in lines[i + 1:i + 25]:
                if re.match(r"[•▪◼·\-]\s*\S", nxt):
                    found.append(strip_mark(nxt))
            break

    # 한기평식: '평정논거(Key Rating Rationale)' ~ 다음 '■' 사이, '주요평정요인' 표제는 떼고 읽는다
    for i, ln in enumerate(lines):
        if ln.startswith("평정논거"):
            for nxt in lines[i + 1:i + 10]:
                if nxt.startswith("■"):
                    break
                nxt = strip_mark(re.sub(r"주요\s*평정\s*요인", "", nxt))
                if nxt:
                    found.append(nxt)
            break
    return found


def _label_lines(lines: list[str]) -> list[tuple[str, str]]:
    """표 항목: '예금기관 ㈜하나은행', '운용대상 미래에셋증권(주) 환매조건부채권' … → (항목, 값)"""
    out = []
    for ln in lines:
        m = _LABEL_RE.match(ln)
        if m and m.group(2).strip() not in ("-", "–"):
            out.append((m.group(1), m.group(2).strip()))
    return out


def parse_supports(text: str, spc_name: str) -> list[dict]:
    """[{company, detail}] — 회사별로 근거 문장을 묶는다. 회사를 못 찾으면 빈 목록.

    요약부의 핵심 평가요소에서 회사를 찾고, 거기서 못 찾았을 때만 표 항목(예금기관 등)을 쓴다.
    """
    exclude = {norm_name(spc_name)}
    lines = [re.sub(r"\s+", " ", x).strip() for x in text.splitlines()]
    by_company: dict[str, list[str]] = {}

    def add(company: str, detail: str):
        by_company.setdefault(company, [])
        if detail not in by_company[company]:
            by_company[company].append(detail)

    for ln in _key_factor_lines(lines):
        for c in find_companies(ln, exclude):
            add(c, ln)
    if not by_company:
        for label, value in _label_lines(lines):
            found = find_companies(value, exclude)
            if not found and label not in ("운용대상", "신용보강") and len(value) <= 40:
                found = [value]            # '예금기관 Qatar National Bank' 처럼 법인 표기가 없는 경우
            for c in found:
                add(c, f"{label} {value}")
    return tidy_supports([{"company": c, "detail": " / ".join(d)} for c, d in by_company.items()])


PF_WORDS = re.compile(r"PF|프로젝트\s*(?:금융|파이낸싱)", re.I)


def parse_asset(text: str) -> tuple[str | None, bool]:
    """(기초자산 설명, PF 표현이 있는지). 신평사마다 항목명이 달라 자산유형·기초자산·유동화구조 순으로 찾는다."""
    lines = [re.sub(r"\s+", " ", x).strip() for x in text.splitlines()[:80]]
    found = {}
    for ln in lines:
        m = re.match(r"(자산유형|기초자산|유동화구조|유동화자산|운용대상)\s+(\S.*)$", ln)
        if m and m.group(1) not in found and m.group(2) not in ("-", "–"):
            found[m.group(1)] = m.group(2)
    asset = found.get("자산유형") or found.get("기초자산") or found.get("유동화구조") or found.get("유동화자산")
    if asset and "신탁" in asset and found.get("운용대상"):
        asset = found["운용대상"]            # '특정금전신탁 수익권'보다 그 안의 운용대상(정기예금 등)이 알기 쉽다
    if asset:
        asset = re.sub(_MARK, "", asset)[:30].strip()
    return asset or None, bool(PF_WORDS.search(" ".join(found.values())))


def parse_opinion(text: str, spc_name: str) -> dict:
    asset, pf = parse_asset(text)
    return {
        "tranches": parse_tranches(text),
        "arranger": parse_arranger(text),
        "supports": parse_supports(text, spc_name),
        "asset": asset, "pf": pf,
    }
