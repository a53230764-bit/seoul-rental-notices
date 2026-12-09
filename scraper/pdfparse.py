"""공고문(PDF·엑셀)에서 소득 기준, 소득 산정 방식, 주택형 면적을 뽑는다.

여기서 뽑은 값만 사이트에서 판정에 쓴다. 공고문에서 찾지 못한 항목은 비워 두고,
사이트는 그 공고를 '추가 확인 필요'로 표시한다. 기준을 짐작해서 채우지 않는다.
"""
import io
import re

AMT = r"\d{1,3}(?:,\d{3})+"


def num(s):
    return int(s.replace(",", ""))


def _plumb(data):
    import pdfplumber
    text, tables = [], []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for p in pdf.pages:
            text.append(p.extract_text() or "")
            try:
                tables += p.extract_tables()
            except Exception:
                pass
    return "\n".join(text), tables


def read_pdf(data):
    """pdfplumber로 읽고, 구조가 조금 깨진 PDF는 pdfium으로 다시 저장해 한 번 더 읽는다."""
    try:
        return _plumb(data)
    except Exception as first:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(data)
        try:
            buf = io.BytesIO()
            doc.save(buf)
            try:
                return _plumb(buf.getvalue())
            except Exception:
                pass
            # 마지막 수단: 표 없이 글자만
            return "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc))), []
        except Exception:
            raise first
        finally:
            doc.close()


def read_xlsx(data):
    """엑셀(공급주택목록)의 모든 시트를 표 목록으로 돌려준다."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = [[None if c is None else str(c) for c in r] for r in ws.iter_rows(values_only=True)]
        out.append([r for r in rows if any(r)])
    return out


# ---------------------------------------------------------------- 소득 표
def income_table(text):
    """'120% 4,576,036 7,039,524 …' 같은 줄을 {퍼센트: [1인, 2인, …]} 로 모은다."""
    table = {}
    for line in text.split("\n"):
        m = re.match(r"\s*(?:\d순위\s*)?(\d{2,3})%\s+((?:" + AMT + r"\s*원?\s*){2,})$", line.strip())
        if not m:
            continue
        vals = [num(v) for v in re.findall(AMT, m.group(2))]
        if vals[0] < 1_000_000:  # 임대료·자산 표 등 다른 숫자 표는 건너뛴다
            continue
        table.setdefault(m.group(1), vals)
    note = ""
    m = re.search(r"1인\s*가구는\s*(\d+)\s*%p[^\n]*", text)
    if m:
        note = m.group(0).strip(" *※")
    return table, note


def ranks(text):
    """'1순위 : 기준소득 100% 이하' 또는 '1순위 100% …' 형식의 소득 순위."""
    out = {}
    for m in re.finditer(r"(\d)순위\s*[:：]?\s*(?:기준소득\s*)?(\d{2,3})%", text):
        out.setdefault(m.group(1), int(m.group(2)))
    return out


# ---------------------------------------------------------------- 신청자격 구간
def block(text, start, stops):
    i = text.find(start)
    if i < 0:
        return ""
    j = min([k for k in (text.find(s, i + len(start)) for s in stops) if k > 0] or [len(text)])
    return text[i:j]


def clean(line):
    return re.sub(r"\s+", " ", line).strip(" -※*·")


def rule_from(sec, label, kind, size):
    """한 신청자격 구간(예: 특별공급 청년 계층)에서 소득 규칙 하나를 만든다."""
    r = {"label": label, "kind": kind}
    lines = [clean(l) for l in sec.split("\n") if "소득" in l or "부모" in l]
    if re.search(r"소득[^\n]{0,15}요건\s*없음|소득\s*기준\s*없음|소득\s*제한\s*없음", sec):
        r["noLimit"] = True
        r["text"] = [l for l in lines if "없음" in l][:2]
        return r
    m = re.search(r"(\d{2,3})%\s*이하", sec)
    if m:
        r["pct"] = int(m.group(1))
    m = re.search(r"모두\s*소득이\s*있는\s*경우\s*(\d{2,3})%", sec)
    if m:
        r["dualPct"] = int(m.group(1))
    extra = [clean(l) for l in sec.split("\n") if re.search(r"부모|단독\s*세대주|“?해당\s*세대”?\s*(월평균|모두)", l)]
    if extra:
        r["parents"] = " / ".join(extra[:4])
    r["text"] = lines[:6]
    if "pct" not in r:
        r["unknown"] = True
    r["size"] = size
    return r


def soco_rules(text, rk):
    """청년안심주택 민간 공고문: ■ 특별공급 신청자격 / ■ 일반공급 신청자격 아래 (1) 청년 (2) (예비)신혼부부."""
    youth, couple = [], []
    for title, kind in (("특별공급 신청자격", "special"), ("일반공급 신청자격", "general")):
        stops = ["■ 제출서류", "■ 공급 유형별 제출서류"] + (["일반공급 신청자격"] if kind == "special" else [])
        sec = block(text, "■ " + title, stops)
        if not sec:
            continue
        y = block(sec, "(1) 청년", ["(2)"])
        c = block(sec, "(2) (예비)신혼부부", ["(3)", "■"])
        name = "특별공급" if kind == "special" else "일반공급"
        if y:
            youth.append(rule_from(y, name, kind, 1))
        if c:
            couple.append(rule_from(c, name, kind, 2))
    if youth or couple:
        return general_free(text, youth, couple)
    # 추가모집 공고: 자격 구간 없이 '그 외 신청자격은 최초 모집공고를 따름'과 소득 순위표만 있는 경우가 많다
    follow = (re.search(r"그\s*외\s*신청\s*자격[^\n]*", text)
              or re.search(r"[^\n]*최초\s*모집\s*공고[^\n]*따름[^\n]*", text))
    note = clean(follow.group(0))[:120] if follow else ""
    if rk and "특별공급" in text:
        top = max(rk.values())
        for lst, size in ((youth, 1), (couple, 2)):
            lst.append({"label": "특별공급", "kind": "special", "pct": top, "size": size,
                        "text": [f"소득 순위표 최고 구간 {top}% 이하 (공고문의 1~{len(rk)}순위 표)"]})
    if "일반공급" in text:
        for lst in (youth, couple):
            lst.append({"label": "일반공급", "kind": "general", "unknown": True,
                        "text": [note or "일반공급 소득 기준을 공고문에서 찾지 못함"]})
    return general_free(text, youth, couple)


GEN_FREE = [r"[“\"]?일반\s*공급[”\"]?\s*은[^.。]{0,120}?소득\s*[·ㆍ,]?\s*(?:및\s*자산\s*,?\s*)?지역\s*요건\s*없",
            r"일반\s*공급\s*신청\s*자격.{0,700}?소득\s*및\s*자산\s*,?\s*지역\s*요건\s*없음"]


def general_free(text, youth, couple):
    """예전 형식 공고문: '일반공급은 ... 소득·지역요건 없으며' 또는 일반공급 신청자격의 '④ 소득 및 자산, 지역 요건 없음'."""
    flat = re.sub(r"\s+", " ", text)
    m = next((m for p in GEN_FREE for m in [re.search(p, flat)] if m), None)
    if not m:
        return youth, couple
    q = clean(m.group(0))
    q = q if len(q) <= 160 else q[:60] + " … " + q[-80:]
    for lst in (youth, couple):
        for i, r in enumerate(lst):
            if r.get("kind") == "general" and r.get("unknown"):
                lst[i] = {"label": "일반공급", "kind": "general", "noLimit": True, "size": r.get("size"), "text": [q]}
    return youth, couple


def lh_rules(text, is_youth, is_couple):
    """LH 공고문: ■ 소득·자산 기준 표. 청년은 순위별 (1인) 금액, 신혼부부는 130%(맞벌이 200%) 형식."""
    youth, couple = [], []
    if re.search(r"\d-\d\.\s*청년\s*계층", text):
        return happy_rules(text, is_youth, is_couple)
    m = re.search(r"■\s*소득\s*\S?\s*(?:자산\s*)?기준", text)
    sec = block(text, m.group(0), ["\n■", "신청 후 순위 변경"]) if m else ""
    if not sec:
        return youth, couple
    lines = sec.split("\n")
    if is_youth:
        last = -1
        for i, l in enumerate(lines):
            if "(1인)" not in l:
                continue
            ctx = "\n".join(lines[max(last + 1, i - 3): i + 1])
            last = i
            amt = re.search(r"\(1인\)\s*(" + AMT + ")", l)
            rk = re.findall(r"(\d)순위", ctx)
            pct = re.findall(r"(\d{2,3})%", ctx)
            with_parents = "부모" in ctx
            label = f"{rk[-1]}순위" if rk else "청년"
            r = {"label": label + (" (본인+부모 소득)" if with_parents else " (본인 소득)"), "kind": "all", "size": 1,
                 "amount": num(amt.group(1)) if amt else None, "pct": int(pct[-1]) if pct else None,
                 "text": [clean(x) for x in ctx.split("\n") if "소득" in x or "(1인)" in x][:4]}
            if with_parents:
                amounts = {k: num(v) for k, v in re.findall(r"\((\d)인\)\s*(" + AMT + ")", l)}
                r["parents"] = "본인과 부모의 월평균소득 합산 (가구원수 기준)"
                r["amounts"] = amounts
            youth.append(r)
        if not youth:
            m = re.search(r"(\d{2,3})%\s*이하", sec)
            youth.append({"label": "청년", "kind": "all", "size": 1, "pct": int(m.group(1)) if m else None,
                          "unknown": not m, "text": [clean(x) for x in lines if "소득" in x][:4]})
    if is_couple:
        m = re.search(r"월평균소득의\s*(\d{2,3})%\s*이하", sec)
        d = re.search(r"모두\s*소득이\s*있는\s*경우\s*(\d{2,3})%", sec)
        r = {"label": "신혼부부", "kind": "all", "size": 2, "text": [clean(x) for x in lines if "소득" in x][:4]}
        if m:
            r["pct"] = int(m.group(1))
        else:
            r["unknown"] = True
        if d:
            r["dualPct"] = int(d.group(1))
        couple.append(r)
    return youth, couple


def section(text, head):
    m = re.search(r"\n\d-\d\.\s*" + head, text)
    if not m:
        return ""
    n = re.search(r"\n\d-\d\.\s", text[m.end():])
    return text[m.start(): m.end() + (n.start() if n else len(text))]


def happy_rules(text, is_youth, is_couple):
    """LH 행복주택 공고문: '3-2. 청년 계층', '3-3. 신혼부부·한부모가족 계층' 아래 가구원수별 금액표."""
    youth, couple = [], []
    y = section(text, r"청년\s*계층")
    if is_youth and y:
        m = re.search(r"1인\s+(" + AMT + r")원\s*이하\s*(\d{2,3})%", y)
        r = {"label": "청년", "kind": "all", "size": 1,
             "text": [clean(l) for l in y.split("\n") if re.search(r"월평균소득|퍼센트", l)][:4]}
        if m:
            r["amount"], r["pct"] = num(m.group(1)), int(m.group(2))
        else:
            r["unknown"] = True
        extra = [clean(l) for l in y.split("\n") if re.search(r"해당\s*세대의?\s*\(|세대원인 경우|부모", l)]
        if extra:
            r["parents"] = " / ".join(extra[:2])
        youth.append(r)
    c = section(text, r"신혼부부")
    if is_couple and c:
        m = re.search(r"\n2인\s+(" + AMT + r")원\s*이하\s*(\d{2,3})%(?:\s+(" + AMT + r")원\s*이하\s*(\d{2,3})%)?", c)
        r = {"label": "신혼부부", "kind": "all", "size": 2,
             "text": [clean(l) for l in c.split("\n") if re.search(r"월평균소득|퍼센트", l)][:4]}
        if m:
            r["amount2"], r["pct"] = num(m.group(1)), int(m.group(2))
            if m.group(3):
                r["dualAmount2"], r["dualPct"] = num(m.group(3)), int(m.group(4))
        else:
            r["unknown"] = True
        couple.append(r)
    return youth, couple


# ---------------------------------------------------------------- 소득 산정 방식
METHODS = [
    (r"사회보장정보시스템", "사회보장정보시스템으로 공적 소득자료 조회"),
    (r"보수월액", "건강보험 보수월액 등 공적 소득"),
    (r"건강보험\s*자격\s*득실", "건강보험 자격득실 확인서 제출"),
    (r"원천징수", "근로소득 원천징수영수증 제출 (전년도, 신규취업자는 금년도)"),
    (r"소득금액증명", "소득금액증명원 (사업자)"),
    (r"월평균\s*소득현황\s*확인서", "월평균 소득현황 확인서 작성"),
    (r"사실증명\s*\(?\s*신고사실\s*없음", "무소득자는 사실증명(신고사실없음)"),
]


def methods(text):
    out = [label for pat, label in METHODS if re.search(pat, text)]
    m = re.search(r"(?:전년도|\d{4}년(?:도)?)\s*도시근로자[^\n]{0,30}월평균\s*소득", text)
    basis = clean(m.group(0)) if m else ""
    return out, basis


# ---------------------------------------------------------------- 주택형 면적
def fnum(s):
    m = re.search(r"\d+(?:\.\d+)?", (s or "").replace(",", ""))
    return round(float(m.group(0)), 2) if m else None


def grp_of(s):
    s = (s or "").replace("\n", "")
    if "청년" in s and "신혼" in s:
        return ""
    return "청년" if "청년" in s else "신혼부부" if "신혼" in s else s


# '41.21㎡(52타입)' 또는 '18.13(18A TYPE)' 처럼 면적과 타입이 함께 적힌 칸 (날짜 '12.3(목)'은 제외)
AREA = re.compile(r"(\d+\.\d+)\s*(?:(?:㎡|m2)\s*\(([^)]+)\)|\(([^)]*(?:TYPE|type|타입|형)[^)]*)\))")


def units_from_tables(tables):
    units = []
    for t in tables:
        if not t or len(t) < 2:
            continue
        head = [" ".join(filter(None, col)) for col in zip(*[[(c or "").replace("\n", "") for c in r] for r in t[:2]])]
        ix = lambda pat: next((i for i, h in enumerate(head) if re.search(pat, h)), None)
        ex, co = ix(r"주거\s*전용|전용\s*면적|^전용"), ix(r"주거\s*공용|공용\s*면적")
        tot = ix(r"합계")
        tot = tot if tot is not None else next((i for i, h in enumerate(head) if "계약" in h and "전용" not in h), None)
        if ex is None or (co is None and tot is None):
            continue
        g, ty, sp, ge = ix(r"공급\s*유형|공급\s*대상|구\s*분"), ix(r"타입|주택형|형별"), ix(r"특별"), ix(r"일반")
        group, mine = None, []
        for r in t[2:]:
            r = [(c or "").replace("\n", " ").strip() for c in r] + [""] * len(head)
            if any(re.match(r"(합|소)\s*계", c) for c in r[:3]):
                continue
            if g is not None and r[g]:
                group = r[g]
            e = fnum(r[ex])
            if not e or e > 200:
                # 같은 주택형의 다른 공급대상 줄(면적 칸이 비어 있음)
                if g is not None and r[g] and mine and not (ty is not None and r[ty]):
                    u = dict(mine[-1], group=grp_of(r[g]))
                    mine.append(u)
                    units.append(u)
                continue
            u = {"group": grp_of(group), "type": r[ty] if ty is not None else "", "excl": e}
            if co is not None and fnum(r[co]):
                u["supply"] = round(e + fnum(r[co]), 2)
            if tot is not None and fnum(r[tot]):
                u["contract"] = fnum(r[tot])
            for k, i in (("special", sp), ("general", ge)):
                if i is not None:
                    u[k] = int(fnum(r[i]) or 0)
            mine.append(u)
            units.append(u)
    if units:
        return units
    # 면적 표가 없으면 '41.21㎡ (52타입)' 칸이 있는 표(임대조건 표 등)에서 전용면적만 모은다
    seen = set()
    for t in tables:
        grp, kind = "", ""
        for r in t or []:
            cells = [(c or "").replace("\n", "") for c in r]
            if cells and re.match(r"\s*(합|소)\s*계", cells[0]):
                continue
            grp = next((c for c in cells[:2] if re.search(r"청년|신혼", c)), grp)
            area = next((m for m in (AREA.match(c) for c in cells) if m), None)
            if not area:
                continue
            kind = next((("특별" if "특별" in c else "일반") for c in cells if re.fullmatch(r"(청년|신혼부부|청년또는신혼부부)?(특별|일반)(공급)?", c)), kind if not cells[0] else "")
            key = (area.group(2) or area.group(3), kind)
            if key in seen:
                continue
            seen.add(key)
            u = {"group": grp_of(grp), "type": area.group(2) or area.group(3),
                 "excl": float(area.group(1))}
            if kind:
                u["special" if kind.startswith("특별") else "general"] = 1
            units.append(u)
    return units


def units_from_sheet(rows):
    """LH 공급주택목록 엑셀: 머리글에 '전용'이 있는 줄을 찾아 아래 줄을 읽는다."""
    for hi, row in enumerate(rows[:15]):
        head = [(c or "").replace("\n", "").replace(" ", "") for c in row]
        ex = next((i for i, h in enumerate(head) if "전용" in h), None)
        if ex is None:
            continue
        co = next((i for i, h in enumerate(head) if "공용" in h and "기타" not in h), None)
        sup = next((i for i, h in enumerate(head) if re.search(r"공급면적", h)), None)
        tot = next((i for i, h in enumerate(head) if re.search(r"계약면적|합계", h)), None)
        ty = next((i for i, h in enumerate(head) if re.search(r"주택형|타입|형별|유형", h)), None)
        units = []
        for r in rows[hi + 1:]:
            e = fnum(r[ex]) if ex < len(r) else None
            if not e or e > 200:
                continue
            u = {"group": "", "type": (r[ty] or "") if ty is not None and ty < len(r) else "", "excl": e}
            if co is not None and co < len(r) and fnum(r[co]):
                u["supply"] = round(e + fnum(r[co]), 2)
            elif sup is not None and sup < len(r) and fnum(r[sup]):
                u["supply"] = fnum(r[sup])
            if tot is not None and tot < len(r) and fnum(r[tot]):
                u["contract"] = fnum(r[tot])
            units.append(u)
        if units:
            return units
    return []


def summarize_units(units, cap=40):
    """주택이 수백 호인 매입임대 목록은 면적이 같은 것끼리 묶는다."""
    if len(units) <= cap:
        return units
    agg = {}
    for u in units:
        k = (u["group"], u["excl"], u.get("supply"), u.get("contract"))
        if k not in agg:
            agg[k] = dict(u, type=u.get("type") or "", count=0)
        agg[k]["count"] += 1
    out = sorted(agg.values(), key=lambda u: -u["excl"])
    return out[:cap]


# ---------------------------------------------------------------- 청년 거주·혼인 조건 문장
LIVING = [
    ("solo", "1인 거주 제한", r"1인에\s*한하여|본인\s*\(?1인\)?\s*만|1인\s*거주|단독\s*거주|1인\s*가구만"),
    ("cohabit", "동거인 거주", r"동거"),
    ("marry", "입주 후 혼인신고·자격 유지", r"입주\s*후[^.]{0,20}혼인|혼인\s*신고|거주\s*중[^.]{0,40}(혼인|신혼부부)"),
    ("spouse", "혼인 후 배우자 전입", r"배우자[^.]{0,30}(전입|입주|동거)|(전입|동거)[^.]{0,30}배우자"),
    ("renew", "재계약 시 소득 재심사", r"(재계약|갱신\s*계약)[^.]{0,80}(소득|합산|배우자|혼인)|(소득|혼인)[^.]{0,80}(재계약|갱신\s*계약)"),
    ("single", "미혼 자격 기준 시점", r"미혼|혼인\s*중이\s*아닐|공고일\s*(?:\([^)]*\))?\s*현재[^.]{0,40}(요건|미혼)"),
]
NOISE = re.compile(r"다운로드|발급|증명서\s*\(|제출\s*必|원상복구|반려동물|서약서|O\s*1통")


def living(text):
    """청년으로 입주할 때 궁금한 거주·혼인 조건을 공고문 문장 그대로 모은다. 없으면 빈 목록."""
    flat = re.sub(r"\s*\n\s*", " ", text)
    sents = [x.strip(" -•※*") for x in re.split(
        r"(?<=다\.)\s+|\s(?=[※•])|\s(?=-\s)|\s(?=[①-⑳])|(?<=니다)\s", flat)]
    out = {}
    for key, _, pat in LIVING:
        hits = []
        for x in sents:
            if 4 <= len(x) <= 220 and re.search(pat, x) and not NOISE.search(x) and x not in hits:
                hits.append(x)
        hits.sort(key=lambda x: (0 if re.search(r"청년|입주자|입주\s*후|거주", x) else 1))
        out[key] = hits[:3]
    return out


# ---------------------------------------------------------------- 임대조건·입주 시기·임대 기간
def sentences(text):
    flat = re.sub(r"\s*\n\s*", " ", text)
    return [x.strip(" -•※*◯○") for x in re.split(
        r"(?<=다\.)\s+|\s(?=[※•■◯○])|\s(?=-\s)|\s(?=[①-⑳])|(?<=니다)\s", flat)]


def terms(text, tables):
    """공고문에서 입주 시기, 임대 기간 문장과 임대조건(보증금·임대료) 표를 그대로 뽑는다."""
    sents = sentences(text)
    pick = lambda pat, n: list(dict.fromkeys(x for x in sents if 6 <= len(x) <= 200 and re.search(pat, x)))[:n]
    out = {
        "movein": pick(r"입주\s*지정\s*기간\s*(\(예정\))?\s*[:：]|입주\s*(예정|개시)\s*(일|시기)?\s*[:：]|\(입주지정기간\)", 2),
        "term": pick(r"임대차\s*계약\s*기간은|최장\s*\d+\s*년|최대\s*거주\s*기간은", 3),
        "rentTables": [],
    }
    for t in tables:
        if not t or len(t) < 3:
            continue
        head = " ".join((c or "") for r in t[:2] for c in r)
        if "보증금" in head and ("임대료" in head or "월" in head) and len(t[0]) <= 20:
            rows = [[(c or "").replace("\n", " ").strip() for c in r] for r in t]
            if any(re.search(r"\d{1,3},\d{3}", c) for r in rows[2:] for c in r):
                out["rentTables"].append(rows[:16])
        if len(out["rentTables"]) >= 3:
            break
    flat = re.sub(r"\s+", " ", text)
    m = re.search(r"(?:보증금|임대료|임대조건)[^.]{0,60}?단위\s*[:：]\s*(천원|만원|원)\b", flat)
    if m and out["rentTables"]:
        out["unit"] = m.group(1)
    return out


# ---------------------------------------------------------------- 전체
VERSION = 5  # 읽는 항목이 늘면 올린다: 이전에 읽은 공고문도 다시 읽는다


def parse(text, tables, src, is_youth=True, is_couple=True):
    table, note = income_table(text)
    rk = ranks(text)
    if src == "LH":
        youth, couple = lh_rules(text, is_youth, is_couple)
    else:
        youth, couple = soco_rules(text, rk)
    meth, basis = methods(text)
    c = {"v": VERSION, "table": table, "tableNote": note, "ranks": rk, "youth": youth, "couple": couple,
         "method": meth, "basis": basis, "units": units_from_tables(tables)}
    c["living"] = living(text)
    c["terms"] = terms(text, tables)
    c["single"] = bool(re.search(r"미혼", text))
    c["engaged"] = bool(re.search(r"예비\s*신혼부부", text))
    m = re.search(r"모집\s*공고일[^\n]{0,8}?\(?(\d{4}\.\s*\d{1,2}\.\s*\d{1,2})", text)
    if m:
        c["noticeDate"] = re.sub(r"\s", "", m.group(1))
    return c
