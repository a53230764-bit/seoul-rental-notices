"""서울 임대주택 모집공고 수집기.

하루 한 번 GitHub Actions에서 실행된다. 각 기관의 공개 공고 목록과 상세 페이지를
천천히(요청 사이 2초) 읽어 site/notices.json 으로 저장한다.
한 기관이 실패하면 그 기관은 이전 데이터를 그대로 유지한다.
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)
TODAY = NOW.date()
OUT = Path(__file__).resolve().parent.parent / "site" / "notices.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"})
DELAY = 2.0
EXCLUDE = re.compile(r"고령자|장애인|어린이집|상가|토지|채용|평가위원|당첨자|발표|결과|명단|안내문|계약 안내|기간 연장")


def _req(fn, *a, **kw):
    """연결이 끊기면 잠시 쉬었다가 두 번 더 시도한다."""
    for n in range(3):
        time.sleep(DELAY * (1 + 3 * n))
        try:
            r = fn(*a, timeout=30, **kw)
            r.raise_for_status()
            return r
        except (requests.ConnectionError, requests.Timeout):
            if n == 2:
                raise


def get(url, **kw):
    return _req(S.get, url, **kw)


def post(url, data, **kw):
    return _req(S.post, url, data=data, **kw)


def text_of(html):
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style"]):
        t.decompose()
    t = soup.get_text("\n")
    return re.sub(r"[ \t ]*\n\s*", "\n", t)


def who_from(title, typ):
    w = []
    if re.search(r"청년|대학생|기숙사|청년안심", title) or typ.startswith("청년안심"):
        w.append("청년")
    if re.search(r"신혼|신생아", title) or typ.startswith("청년안심"):
        w.append("신혼부부")
    if typ.startswith("행복주택") and not w:
        w = ["청년", "신혼부부"]
    return w or ["일반"]


def dot_date(s):
    """'2026.12.14 10:00' -> '2026-12-14T10:00' ('2026.12.14' -> '2026-12-14T23:59' for an end)."""
    m = re.search(r"(\d{4})\.(\d{1,2})\.(\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?", s or "")
    if not m:
        return None
    y, mo, d, hh, mm = m.groups()
    t = f"{int(hh):02d}:{mm}" if hh else None
    return f"{y}-{int(mo):02d}-{int(d):02d}", t


def iso(pair, default_time):
    if not pair:
        return None
    d, t = pair
    return f"{d}T{t or default_time}"


def after(text, label, stop=None):
    m = re.search(re.escape(label) + r"\s*:?\s*([^\n]*)", text)
    return m.group(1).strip() if m else ""


def between(text, a, b):
    i = text.find(a)
    if i < 0:
        return ""
    j = text.find(b, i + len(a)) if b else -1
    return text[i + len(a): j if j > 0 else i + len(a) + 800].strip()


# ---------------------------------------------------------------- LH
LH = "https://apply.lh.or.kr"
LH_TYPES = re.compile(r"행복주택|매입임대|통합공공임대|국민임대|장기전세|전세임대")


def lh():
    start = (TODAY - timedelta(days=60)).isoformat()
    data = {"mi": "1026", "currPage": "1", "srchY": "Y", "cnpCd": "11", "panSs": "", "schTy": "0",
            "startDt": start, "endDt": TODAY.isoformat(), "listCo": "100",
            "srchUppAisTpCd": "061339", "uppAisTpCd": "06", "panNm": "", "mvinQf": "0"}
    html = post(f"{LH}/lhapply/apply/wt/wrtanc/selectWrtancList.do", data).text
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for tr in soup.select("table tbody tr"):
        a = tr.select_one("a.wrtancInfoBtn")
        td = [c.get_text(" ", strip=True) for c in tr.select("td")]
        if not a or len(td) < 8:
            continue
        typ, title, region, posted, deadline, state = td[1], td[2], td[3], td[5], td[6], td[7]
        title = re.sub(r"\s*(\d+일전|NEW)\s*$", "", title).strip()
        title = re.sub(r"^\[서울지역본부\]\s*", "", title)
        if not LH_TYPES.search(typ) or EXCLUDE.search(title) or "서울" not in region + title:
            continue
        pid, sys_cd, upp, ais = (a.get(f"data-id{i}") for i in range(1, 5))
        url = (f"{LH}/lhapply/apply/wt/wrtanc/selectWrtancInfo.do?panId={pid}&ccrCnntSysDsCd={sys_cd}"
               f"&uppAisTpCd={upp}&aisTpCd={ais}&mi=1026")
        it = {"id": f"lh-{pid}", "src": "LH", "type": "행복주택" if typ.startswith("행복") else typ,
              "title": title, "posted": dot_date(posted)[0] if dot_date(posted) else None,
              "start": None, "end": iso(dot_date(deadline), "23:59"), "steps": [],
              "place": "서울", "supply": "공고문 참조", "rent": "공고문 참조", "term": "공고문 참조",
              "elig": [], "contact": "LH 콜센터 1600-1004", "apply": "LH청약플러스 (인터넷·모바일)", "url": url,
              "state": state}
        it["who"] = who_from(title, it["type"])
        try:
            lh_detail(it)
        except Exception as e:  # 상세가 실패해도 목록 정보는 남긴다
            print(f"  LH 상세 실패 {pid}: {e}", file=sys.stderr)
        items.append(it)
    # 정정공고가 있으면 원래 공고는 뺀다
    fixed = {re.sub(r"^(\[정정공고\])+", "", i["title"]) for i in items if i["title"].startswith("[정정공고]")}
    items = [i for i in items if i["title"].startswith("[정정공고]") or i["title"] not in fixed]
    for i in items:
        i["title"] = re.sub(r"^(\[정정공고\])+", "[정정] ", i["title"])
    return items


def lh_plans(html):
    """행복주택 공고 페이지의 주택형별 평면도·투시도. 페이지 스크립트의 wrtancFloorplan 데이터에서 읽는다."""
    m = re.search(r"^[ \t]*var\s+wrtancFloorplan\s*=\s*JSON\.parse\('(.*)'\);", html, re.M)
    if not m:
        return []
    try:
        groups = json.loads(m.group(1).replace("\\'", "'"))
    except Exception:
        return []
    out, seen = [], {}

    def path(sn, pth, phy):
        try:
            r = json.loads(post(f"{LH}/lhapply/getFilePath.do", {"cmnAhflSn": str(sn)}).text)
            return f"{LH}/upload{r['cmnAhflPth']}{r['cmnPhyAhflNm']}"
        except Exception:
            return f"{LH}/upload{(pth or '').replace('/Files/upload/', '/Files/upload_dec/')}{phy}"

    for g in groups:
        for e in g or []:
            for kind, sn, pth, phy in (("평면도", e.get("cmnAhflSn"), e.get("cmnAhflPth"), e.get("cmnPhyAhflNm")),
                                       ("투시도", e.get("persCmnAhflSn") if e.get("perspective") == "Y" else None,
                                        e.get("persCmnAhflPth"), e.get("persCmnPhyAhflNm"))):
                lab = e.get("htyNna", "")
                if sn in seen:
                    if lab and lab not in seen[sn]["label"]:
                        seen[sn]["label"] += ", " + lab
                    continue
                if not sn or len(out) >= 16:
                    continue
                seen[sn] = {"label": lab, "kind": kind, "src": path(sn, pth, phy)}
                out.append(seen[sn])
    return out


def lh_detail(it):
    html = get(it["url"]).text
    t = text_of(html)
    it["files"] = re.findall(r"fileDownLoad\(\s*'(\d+)'\s*\)[^>]*>\s*([^<]+?)\s*</a>", html)
    it["docs"] = [{"name": n, "url": f"{LH}/lhapply/lhFile.do?fileid={f}"} for f, n in it["files"] if "." in n]
    it["plans"] = lh_plans(html)
    region = after(t, "모집지역")
    loc = next((m.group(1).strip() for m in re.finditer(r"소재지\s*:\s*([^\n]+)", t) if "서울" in m.group(1)), "")
    region = re.sub(r"^서울특별시\s*\(?|\)$", "", region).strip()
    it["place"] = loc or (f"서울 {region}" if region else "서울")
    m = re.search(r"모집인원\n합계\n(\d[\d,]*)", t) or re.search(r"합계\n(\d[\d,]*)\n(\d[\d,]*)", t)
    if m:
        it["supply"] = (f"{m.group(1)}호, 모집인원 {m.group(2)}명" if m.lastindex == 2 else f"모집인원 {m.group(1)}명")
    mv = after(t, "입주예정월") or after(t, "입주예정일") or after(t, "입주시기")
    if re.search(r"\d", mv):
        it["movein"] = mv
    area = after(t, "전용면적(㎡)")
    hh = after(t, "총 세대수")
    if area or hh:
        it["supply"] = " · ".join(x for x in [f"총 {hh}세대" if hh else "", f"전용 {area}㎡" if area else ""] if x)
    rec = after(t, "접수기간")
    if "~" in rec:
        a, b = rec.split("~", 1)
        it["start"] = iso(dot_date(a), "00:00")
        it["end"] = iso(dot_date(b), "23:59") or it["end"]
    for label, name in [("서류제출대상자 발표일", "서류제출 대상자 발표"), ("서류접수기간", "서류 접수"),
                        ("당첨자발표일", "당첨자 발표"), ("계약기간", "계약")]:
        v = after(t, label)
        if re.search(r"\d", v):
            it["steps"].append([name, v.replace(".", "-")])
    term = between(t, "\n임대기간\n", "\n")
    cond = between(t, "\n임대조건\n", "\n")
    if term:
        it["term"] = term
    if cond:
        it["rent"] = cond
    q = between(t, "세부자격요건\n", "기타사항")
    if q:
        lines = [l.strip() for l in q.split("\n") if l.strip()]
        elig, cur, fresh = [], None, False
        for l in lines:
            if re.fullmatch(r"공통신청자격|[\d·,]+순위", l):
                cur, fresh = l, True
                continue
            elig.append(f"{cur}: {l}" if cur and fresh else l)
            fresh = False
        it["elig"] = elig[:12]
    if not it["elig"]:
        it["elig"] = ["대학생·청년·신혼부부·주거급여수급자 등 유형별 자격은 공고문 참조" if it["type"] == "행복주택"
                      else "세부 자격은 공고문 참조"]


# ---------------------------------------------------------------- 청년안심주택
SOCO = "https://soco.seoul.go.kr"


def parse_range(s, year_hint):
    s = re.sub(r"\([^)]*\)", " ", s or "")
    times = re.findall(r"(\d{1,2}):(\d{2})", s)
    s = re.sub(r"\d{1,2}:\d{2}", " ", s)
    dates = re.findall(r"(?:[‘'’](\d{2})\.\s*|(\d{4})\.\s*)?(\d{1,2})\.\s*(\d{1,2})\.?", s)
    dates = [(a or b, mo, d) for a, b, mo, d in dates if 1 <= int(mo) <= 12 and 1 <= int(d) <= 31]
    if not dates:
        return None, None
    y = year_hint
    out = []
    for yy, mo, d in dates:
        if yy:
            y = int(yy) + (2000 if len(yy) == 2 else 0)
        out.append([y, int(mo), int(d)])
    if len(out) > 1 and out[-1][1] < out[0][1]:
        out[-1][0] = out[0][0] + 1
    st, en = out[0], out[-1]
    t1 = f"{int(times[0][0]):02d}:{times[0][1]}" if times else "00:00"
    t2 = f"{int(times[-1][0]):02d}:{times[-1][1]}" if times else "23:59"
    return (f"{st[0]}-{st[1]:02d}-{st[2]:02d}T{t1}", f"{en[0]}-{en[1]:02d}-{en[2]:02d}T{t2}")


def soco():
    items = []
    for page in (1, 2, 3):
        j = post(f"{SOCO}/youth/pgm/home/yohome/bbsListJson.json",
                 {"bbsId": "BMSR00015", "pageIndex": str(page)}).json()
        for x in j.get("resultList", []):
            title = x.get("nttSj", "").strip()
            posted = x.get("optn1")
            body = text_of(x.get("content") or "")

            def g(keys):
                m = re.search(r"■\s*(?:" + keys + r")[^:：\n]*[:：]\s*([^\n■]+)", body)
                return m.group(1).strip() if m else ""
            public = "공공" in title.split("]")[0]
            typ = "청년안심(공공)" if public else "청년안심(민간)"
            start, end = parse_range(g("청약신청|청약접수|신청기간|접수기간"), int((posted or str(TODAY))[:4]))
            res = g("서류심사|당첨자 발표|당첨자발표")
            contract = g("계약체결|세대 확인 및 계약|원본서류 제출 및 계약|입주자 사전점검 및 계약")
            movein = g("입주지정|입주예정|입주기간|입주 가능|입주가능|입주일|입주시기")
            it = {"id": f"soco-{x['boardId']}", "src": "청년안심주택", "type": typ,
                  "title": re.sub(r"^\[[^\]]+\]\s*", "", title), "posted": posted,
                  "start": start, "end": end,
                  "steps": [x for x in (["서류심사 대상자 발표", res], ["계약", contract]) if x[1]],
                  "movein": movein or None,
                  "place": g("주택위치|위치|소재지") or "서울", "supply": g("공급호수|공급세대|모집호수") or "공고문 참조",
                  "rent": g("임대조건|임대료") or "공고문 첨부 참조", "term": "공고문 참조",
                  "elig": ["청년(19~39세 무주택)·신혼부부 대상 청년안심주택", "특별공급·일반공급 세부 자격은 공고문 첨부파일 참조"],
                  "contact": g("문의") or (x.get("optn3") or ""),
                  "apply": "SH 인터넷청약" if public else "사업자 청약 페이지 (공고 본문 링크)",
                  "url": f"{SOCO}/youth/bbs/BMSR00015/view.do?boardId={x['boardId']}&menuNo=400008"}
            it["who"] = ["청년", "신혼부부"]
            it["files"] = x.get("atchFileId")
            it["docs"] = [{"name": "공고문 첨부파일", "url": f"{SOCO}/coHouse/cmmn/file/fileDown.do?atchFileId={x.get('atchFileId')}&fileSn=1"}]
            items.append(it)
    return items


def norm(s):
    s = re.sub(r"\([^)]*\)", "", s or "")
    return re.sub(r"[\s·.\[\]_\-]|최초|추가|모집|공고|예정", "", s).lower()


def soco_homes(items, prev_items):
    """청년안심주택 '단지별 정보'에서 단지 페이지, 보증금·임대료 범위, 평면도 이미지를 붙인다."""
    old = {i["id"]: i.get("home") for i in prev_items if i.get("home")}
    j = post(f"{SOCO}/youth/pgm/home/yohome/yoHomeListJson.json",
             {"pageNum": "1", "rowCount": "300", "searchPresale": "", "searchTheme": "", "searchMovinHoman": "",
              "searchHouseType": "", "searchHouseForm": "", "searchAdresGu": "", "searchSil": "", "searchWrd": ""}).json()
    homes = [(norm(h.get("homeName")), h) for h in j.get("resultList", []) if h.get("homeName")]
    for it in items:
        if it["src"] != "청년안심주택":
            continue
        t = norm(it["title"])
        hit = max((h for k, h in homes if k and (k in t or t in k)), key=lambda h: len(h["homeName"]), default=None)
        if not hit:
            continue
        code = str(hit["homeCode"])
        url = f"{SOCO}/youth/pgm/home/yohome/view.do?menuNo=400002&homeCode={code}"
        home = {"code": code, "name": hit["homeName"], "url": url}
        for k in ("moneyDepositLow", "moneyRentalLow"):  # 원 단위
            if isinstance(hit.get(k), (int, float)):
                home[k] = hit[k]
        prev = old.get(it["id"])
        if prev and prev.get("code") == code and prev.get("plans") is not None:
            home["plans"] = prev["plans"]
        else:
            try:
                soup = BeautifulSoup(get(url).text, "html.parser")
                home["plans"] = [{"label": i.get("alt", ""), "kind": "평면도" if "평면" in i.get("alt", "") else "조감도",
                                  "src": SOCO + i["src"] if i["src"].startswith("/") else i["src"]}
                                 for i in soup.select("img[src*='fileDown']") if re.search(r"평면|조감", i.get("alt", ""))][:12]
            except Exception as e:
                print(f"  단지 페이지 실패 {code}: {e}", file=sys.stderr)
        it["home"] = home


def wide(s):
    return re.sub(r"[\s·.()\[\]_\-]|최초|추가|모집|공고|예정", "", s or "").lower()


def same_home(item, board_title):
    a, b = norm(item["title"]), norm(board_title)
    if a and b and (a in b or b in a):
        return True
    h = (item.get("home") or {}).get("name")
    if not h:
        return False
    st = norm(h.split()[0])
    rest = norm(h)[len(st):]
    w = wide(board_title)
    return bool(st and rest) and st in w and rest in w


def soco_first(items, prev_items):
    """추가모집 공고에 같은 단지의 최초 모집공고(게시판의 예전 글)를 찾아 붙인다."""
    old = {i["id"]: i.get("first") for i in prev_items if i.get("first")}
    need = []
    for it in items:
        if it["src"] != "청년안심주택" or "추가" not in it["title"]:
            continue
        if it["id"] in old:
            it["first"] = old[it["id"]]
        else:
            need.append(it)
    if need:
        find_first(need)
    for it in items:
        f = it.get("first")
        if f and f.get("url"):
            it.setdefault("docs", []).append({"name": f"최초 모집공고 ({f.get('posted') or ''})", "url": f["url"]})


def find_first(need):
    board = []
    for page in range(1, 120):
        rows = post(f"{SOCO}/youth/pgm/home/yohome/bbsListJson.json",
                    {"bbsId": "BMSR00015", "pageIndex": str(page)}).json().get("resultList", [])
        if not rows:
            break
        board += [x for x in rows if "최초" in x.get("nttSj", "")]
        if all(any(same_home(it, x["nttSj"]) and (x.get("optn1") or "") <= (it.get("posted") or "9") for x in board) for it in need):
            break
    for it in need:
        hits = [x for x in board if same_home(it, x["nttSj"]) and (x.get("optn1") or "") <= (it.get("posted") or "9")]
        if not hits:
            it["first"] = {"missing": True}
            print(f"  최초 모집공고 못 찾음 {it['id']} {it['title']}", file=sys.stderr)
            continue
        x = max(hits, key=lambda x: x.get("optn1") or "")
        it["first"] = {"title": re.sub(r"^\[[^\]]+\]\s*", "", x["nttSj"]).strip(), "posted": x.get("optn1"),
                       "atch": x.get("atchFileId"),
                       "url": f"{SOCO}/youth/bbs/BMSR00015/view.do?boardId={x['boardId']}&menuNo=400008"}
        print(f"  최초 모집공고 {it['id']} → {it['first']['title']} ({it['first']['posted']})")


# ---------------------------------------------------------------- 엘리스(롯데건설)
ELYES = "https://www.elyes.co.kr"


def elyes_range(title, year_hint):
    """제목의 접수 일정을 읽는다: '접수기간: 12/11~12/13', '접수일 '26.12.15', '접수일시: '26. 12.18(금) 10시~15시'."""
    i = title.find("접수")
    if i < 0:
        return None, None
    seg = title[i:]
    seg = re.sub(r"(\d{1,2})\s*/\s*(\d{1,2})", r"\1.\2.", seg)
    seg = re.sub(r"(\d{1,2})\s*시", r"\1:00", seg)
    return parse_range(seg, year_hint)


def elyes():
    """롯데건설 임대 사이트 '엘리스' 모집공고 게시판.

    민간 청년안심주택의 공실·재임대·추가모집 공고는 서울시 청년안심주택 게시판에 올라오지 않고
    사업자 사이트에만 올라오는 경우가 있다. 청년안심주택 '단지별 정보'에 있는 단지의 공고만 가져온다.
    """
    j = post(f"{SOCO}/youth/pgm/home/yohome/yoHomeListJson.json",
             {"pageNum": "1", "rowCount": "300", "searchPresale": "", "searchTheme": "", "searchMovinHoman": "",
              "searchHouseType": "", "searchHouseForm": "", "searchAdresGu": "", "searchSil": "", "searchWrd": ""}).json()
    homes = [(re.sub(r"\s", "", (h.get("homeName") or "") + (h.get("adresDetail") or "")), h)
             for h in j.get("resultList", []) if h.get("homeName")]
    items = []
    for page in (1, 2, 3):
        res = post(f"{ELYES}/post/data/recruit/list", {"i_iNowPageNo": str(page), "i_iPageSize": "10"}).json()
        for x in res.get("recruitList") or []:
            title = BeautifulSoup(x.get("nt_title") or "", "html.parser").get_text().strip()
            m = re.match(r"\[([^\]]+)\]\s*(.*)", title)
            if not m or EXCLUDE.search(title) or "현황" in title:
                continue
            name, rest = m.groups()
            keys = [re.sub(r"\s", "", k) for k in name.split() if k.strip()]
            hit = next((h for k, h in homes if all(t in k for t in keys)), None)
            if not hit:  # 청년안심주택이 아닌 단지(일반 민간임대·지방 단지 등)
                continue
            posted = (x.get("row_input_date") or "").replace(".", "-") or None
            start, end = elyes_range(title, int((posted or str(TODAY))[:4]))
            it = {"id": f"elyes-{x.get('nt_idx2')}", "src": "청년안심주택", "feed": "엘리스", "type": "청년안심(민간)",
                  "title": f"{hit['homeName']} {re.sub(r'[(（]\s*공고일[^)）]*[)）]|-*>.*$', '', rest)}".strip(), "posted": posted,
                  "start": start, "end": end, "steps": [], "movein": None,
                  "place": hit.get("adres") or "서울",
                  "supply": "공고문(이미지) 참조", "rent": "공고문(이미지) 참조", "term": "공고문 참조",
                  "elig": ["청년(19~39세 무주택)·신혼부부 대상 청년안심주택", "세부 자격·임대조건은 사업자 공고문 참조"],
                  "contact": "엘리스센터 02-3272-2997",
                  "apply": "엘리스 홈페이지(www.elyes.co.kr) → 단지정보 → 계약신청",
                  "url": f"{ELYES}/post/recruit/detail?i_sNtCode=BHCT&nt_idx={requests.utils.quote(x.get('nt_idx') or '', safe='')}",
                  "who": ["청년", "신혼부부"], "docs": []}
            items.append(it)
    return items


# ---------------------------------------------------------------- SH
SH = "https://www.i-sh.co.kr/main/lay2/program/S1T294C297/www/brd/m_247"


def sh():
    items = []
    for page in (1, 2, 3, 4, 5):
        soup = BeautifulSoup(get(f"{SH}/list.do", params={"page": page}).text, "html.parser")
        for tr in soup.select("table tbody tr"):
            td = [c.get_text(" ", strip=True) for c in tr.select("td")]
            a = tr.select_one("a")
            if len(td) < 4 or not a:
                continue
            title = re.sub(r"^NEW\s*", "", td[1]).strip()
            if not re.search(r"모집", title) or EXCLUDE.search(title):
                continue
            m = re.search(r"getDetailView\('(\d+)'\)", a.get("onclick", "") + a.get("href", ""))
            if not m:
                continue
            posted = td[3]
            typ = ("행복주택" if "행복" in title else "청년안심(공공)" if "청년안심" in title else
                   "매입임대" if "매입" in title else "장기전세" if "장기전세" in title else "기타 공공임대")
            it = {"id": f"sh-{m.group(1)}", "src": "SH", "type": typ, "title": title, "posted": posted,
                  "start": None, "end": None, "steps": [], "place": "서울", "supply": "공고문 참조",
                  "rent": "공고문 참조", "term": "공고문 참조", "elig": ["세부 자격은 공고문 첨부파일 참조"],
                  "contact": f"SH {td[2]} 1600-3456", "apply": "SH 인터넷청약 또는 공고문 안내",
                  "url": f"{SH}/view.do?seq={m.group(1)}"}
            g = re.search(r"\(([^)]*구)\)", title)
            if g:
                it["place"] = f"서울 {g.group(1)}"
            it["who"] = who_from(title, typ)
            items.append(it)
    return items


# ---------------------------------------------------------------- 청약홈 (공공지원)민간임대
AH = "https://www.applyhome.co.kr/ai/aia/selectOtherLttotPblancListView.do"


def applyhome():
    items = []
    b = (TODAY - timedelta(days=90)).strftime("%Y%m")
    e = (TODAY + timedelta(days=40)).strftime("%Y%m")
    for code, name in (("0303", "공공지원 민간임대"), ("0203", "민간임대")):
        params = {"beginPd": b, "endPd": e, "searchHouseSecd": code, "suplyAreaCode": "서울", "houseNm": ""}
        soup = BeautifulSoup(get(AH, params=params).text, "html.parser")
        for tr in soup.select("table tbody tr[data-pbno]"):
            td = [c.get_text(" ", strip=True) for c in tr.select("td")]
            if len(td) < 8:
                continue
            per = td[6].split("~")
            it = {"id": f"ah-{tr['data-pbno']}", "src": "청약홈", "type": "공공지원 민간임대",
                  "title": td[2], "posted": td[5],
                  "start": f"{per[0].strip()}T00:00" if per[0].strip() else None,
                  "end": f"{per[-1].strip()}T23:59" if per[-1].strip() else None,
                  "steps": [["당첨자 발표", td[7]]] if td[7] else [], "place": "서울",
                  "supply": "공고문 참조", "rent": "공고문 참조", "term": "공고문 참조",
                  "elig": [f"{name} (세부 자격은 청약홈 입주자모집공고 참조)"],
                  "contact": f"{td[3]} {td[4].replace('☎', '').strip()}", "apply": "청약홈",
                  "url": AH + "?" + "&".join(f"{k}={v}" for k, v in params.items()),
                  "who": ["청년", "신혼부부"]}
            items.append(it)
    return items


# ---------------------------------------------------------------- 힐스테이트 관악 뉴포레 예비임차인 모집
NF = "https://www.hillstatenewfore.co.kr"


def newfore():
    items = []
    soup = BeautifulSoup(get(f"{NF}/sub/sub05_01.php").text, "html.parser")
    for tr in soup.select("table tr"):
        a = tr.select_one("td.subject a")
        td = [c.get_text(" ", strip=True) for c in tr.select("td")]
        if not a or len(td) < 4:
            continue
        title = a.get_text(" ", strip=True)
        if not re.search(r"모집", title) or re.search(r"당첨|발표|결과|명단", title):
            continue
        m = re.search(r"idx=(\d+)", a.get("href", ""))
        if not m:
            continue
        posted = td[3][:10]
        url = f"{NF}/sub/sub05_01.php?boardid=notice&mode=view&idx={m.group(1)}"
        it = {"id": f"nf-{m.group(1)}", "src": "힐스테이트 관악 뉴포레", "type": "공공지원 민간임대",
              "title": f"[힐스테이트 관악 뉴포레] {title}", "posted": posted, "start": None, "end": None,
              "steps": [], "place": "서울특별시 관악구 조원로 25", "supply": "공고문 참조", "rent": "공고문 참조",
              "term": "공고문 참조",
              "elig": ["서울리츠 4호 공공지원민간임대 예비임차인 모집 (공실이 생기면 순서대로 입주)",
                       "세부 자격은 공고문 첨부파일 참조"],
              "contact": "02-853-6004", "apply": "임대공급 홈페이지 공지사항의 접수 링크", "url": url}
        try:
            v = BeautifulSoup(get(url).text, "html.parser")
            body = v.select_one(".board-view-cnt")
            text = body.get_text(" ", strip=True) if body else ""
            p = re.search(r"(?:청약|접수)기간[^0-9]{0,10}(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일\s*(?:\([^)]*\))?\s*(\d{1,2}:\d{2})?\s*~\s*(?:(\d{4})년\s*)?(\d{1,2})월\s*(\d{1,2})일\s*(?:\([^)]*\))?\s*(\d{1,2}:\d{2})?", text)
            if p:
                y1 = int(p.group(1))
                y2 = int(p.group(5) or y1)
                it["start"] = f"{y1}-{int(p.group(2)):02d}-{int(p.group(3)):02d}T{(p.group(4) or '00:00').zfill(5)}"
                it["end"] = f"{y2}-{int(p.group(6)):02d}-{int(p.group(7)):02d}T{(p.group(8) or '23:59').zfill(5)}"
            s = re.search(r"공급개요\s*[:：]\s*([^0-9]*\d+\s*[인세대호]+[^.]{0,80}?)(?=\s*\d\.\s|$)", text)
            if s:
                it["supply"] = re.sub(r"\s+", " ", s.group(1)).strip()
            docs = []
            for f in v.select(".fileLayer a[href^='javascript:download']"):
                q = re.findall(r"'([^']*)'", f.get("href", ""))
                if len(q) >= 3:
                    docs.append({"name": f.get("title") or "공고문",
                                 "url": f"{NF}/module/board/download.php?boardid={q[0]}&b_idx={q[1]}&idx={q[2]}"})
            if docs:
                it["docs"] = docs
            names = " ".join(d["name"] for d in docs)
            it["who"] = who_from(title + " " + names + " " + text[:600], "공공지원")
            if "일반" in text and "일반" not in it["who"]:
                it["who"].append("일반")
        except Exception as e:
            print(f"뉴포레 상세 건너뜀: {e}", file=sys.stderr)
            it["who"] = ["일반"]
        items.append(it)
    return items


# ---------------------------------------------------------------- 지도 좌표 (OpenStreetMap Nominatim, 주소당 한 번만 조회)
GEO = OUT.parent / "geo.json"


def clean_addr(place):
    a = (place or "").split("(")[0]
    if not a or "," in a or ("서울" not in a and not re.search(r"[가-힣]+구\s", a)):
        return None
    a = re.sub(r"일원|번지|외\s*\d+\s*필지|\s서울[가-힣]+\s*행복주택.*$", " ", a)
    a = re.sub(r"\s+", " ", a).strip()
    if not re.search(r"\d", a):  # 구 이름만 있으면 정확한 위치가 아니므로 건너뜀
        return None
    if not a.startswith("서울"):
        a = "서울특별시 " + a
    return a


def geocode(items):
    try:
        cache = json.loads(GEO.read_text("utf-8")) if GEO.exists() else {}
    except Exception:
        cache = {}
    asked = 0
    for it in items:
        a = clean_addr(it.get("place"))
        if not a:
            continue
        if a not in cache and asked < 40:
            asked += 1
            tries = [a, re.sub(r"\s*\d+(-\d+)?\s*$", "", a)]
            cache[a] = None
            for q in dict.fromkeys(tries):
                try:
                    time.sleep(1.2)
                    r = requests.get("https://nominatim.openstreetmap.org/search",
                                     params={"q": q, "format": "json", "limit": 1, "countrycodes": "kr"},
                                     headers={"User-Agent": "seoul-rental-notices-bot/1.0"}, timeout=20)
                    js = r.json()
                    if js:
                        cache[a] = [round(float(js[0]["lat"]), 6), round(float(js[0]["lon"]), 6), q == a]
                        break
                except Exception as e:
                    print(f"  좌표 실패 {q}: {e}", file=sys.stderr)
        if cache.get(a):
            lat, lon, exact = cache[a]
            it["geo"] = [lat, lon]
            it["geoApprox"] = not exact
    GEO.write_text(json.dumps(cache, ensure_ascii=False, indent=0), "utf-8")
    print(f"좌표: 새로 조회 {asked}건, 지도 표시 {sum(1 for i in items if i.get('geo'))}건")


# ---------------------------------------------------------------- 공고문 파일 읽기
MAX_NEW_DOCS = 40


def soco_pdf(atch):
    """청년안심주택 첨부파일 중 첫 PDF(공고문)를 찾는다."""
    for sn in (1, 2, 3):
        r = get(f"{SOCO}/coHouse/cmmn/file/fileDown.do?atchFileId={atch}&fileSn={sn}")
        if r.content[:4] == b"%PDF":
            return r.content, f"첨부 {sn}번 공고문(PDF)"
    return None, ""


def lh_docs(files):
    pdf = next(((f, n) for f, n in files if n.lower().endswith(".pdf") and "공고문" in n), None) \
        or next(((f, n) for f, n in files if n.lower().endswith(".pdf")), None)
    xls = next(((f, n) for f, n in files if n.lower().endswith((".xlsx", ".xlsm")) and "목록" in n), None)
    return pdf, xls


def merge_first(c, f, first):
    """추가모집 공고문에서 못 찾은 기준을 최초 모집공고 내용으로 채우고, 채운 항목을 기록한다."""
    import copy
    f = copy.deepcopy(f)
    filled = []
    for g in ("youth", "couple"):
        own, known = c.get(g) or [], [r for r in f.get(g) or [] if not r.get("unknown")]
        if not known:
            continue
        if not own or all(r.get("unknown") for r in own):
            c[g] = [dict(r, fromFirst=True) for r in f[g]]
            filled.append(g)
            continue
        for i, r in enumerate(own):
            m = r.get("unknown") and next((b for b in known if b.get("label") == r.get("label")), None)
            if m:
                own[i] = dict(m, fromFirst=True)
                if g not in filled:
                    filled.append(g)
    if not c.get("units") and f.get("units"):
        c["units"] = f["units"]
        filled.append("units")
    else:
        got = False
        for u in c.get("units") or []:
            if u.get("supply") or not u.get("excl"):
                continue
            m = next((x for x in f.get("units") or [] if x.get("supply") and x.get("excl")
                      and abs(float(x["excl"]) - float(u["excl"])) <= 0.06), None)
            if m:
                u["supply"], u["contract"], u["areaFrom"] = m.get("supply"), m.get("contract"), "first"
                got = True
        if got:
            filled.append("area")
    if not c.get("table") and f.get("table"):
        for k in ("table", "tableNote", "ranks", "basis"):
            c[k] = f.get(k)
        filled.append("table")
    if not c.get("method") and f.get("method"):
        c["method"] = f["method"]
        filled.append("method")
    lv = []
    for k, v in (f.get("living") or {}).items():
        if v and not (c.get("living") or {}).get(k):
            c.setdefault("living", {})[k] = v
            lv.append(k)
    if lv:
        c["livingFirst"] = lv
        filled.append("living")
    if not c.get("engaged") and f.get("engaged"):
        c["engaged"] = True
        filled.append("engaged")
    c["first"] = {"title": first["title"], "posted": first.get("posted"), "url": first["url"],
                  "noticeDate": f.get("noticeDate")}
    c["fromFirst"] = filled


def criteria(items, prev_items):
    """공고문 PDF(LH는 공급주택목록 엑셀도)를 읽어 it['crit'] 에 넣는다. 같은 파일은 다시 읽지 않는다."""
    import pdfparse
    old = {i["id"]: i.get("crit") for i in prev_items if i.get("crit")}
    new, first_cache = 0, {}
    for it in items:
        files = it.pop("files", None)
        if not files:
            if it["id"] in old:
                it["crit"] = old[it["id"]]
            continue
        key = files if isinstance(files, str) else ",".join(f for f, _ in files)
        if it.get("first", {}).get("atch"):
            key += "|" + it["first"]["atch"]
        if old.get(it["id"], {}).get("key") == key and old[it["id"]].get("v") == pdfparse.VERSION:
            it["crit"] = old[it["id"]]
            continue
        if it["id"] in old:  # 새로 읽기 전까지(또는 실패하면) 예전 내용을 유지한다
            it["crit"] = old[it["id"]]
        if new >= MAX_NEW_DOCS:
            continue
        new += 1
        try:
            youth = it["src"] != "LH" or "청년" in it["title"] or it["type"] == "행복주택"
            couple = it["src"] != "LH" or "신혼" in it["title"] or it["type"] == "행복주택"
            sheets = []
            if it["src"] == "LH":
                pdf, xls = lh_docs(files)
                if not pdf:
                    continue
                data, name = get(f"{LH}/lhapply/lhFile.do?fileid={pdf[0]}").content, pdf[1]
                if xls:
                    try:
                        sheets = pdfparse.read_xlsx(get(f"{LH}/lhapply/lhFile.do?fileid={xls[0]}").content)
                    except Exception as e:
                        print(f"  목록 엑셀 실패 {it['id']}: {e}", file=sys.stderr)
            else:
                data, name = soco_pdf(files)
                sn = re.search(r"(\d+)번", name or "")
                if sn:
                    it["docs"] = [{"name": "공고문 (PDF)", "url": f"{SOCO}/coHouse/cmmn/file/fileDown.do?atchFileId={files}&fileSn={sn.group(1)}"}]
            if not data or data[:4] != b"%PDF":
                continue
            text, tables = pdfparse.read_pdf(data)
            if os.environ.get("CRIT_DUMP"):  # 점검용: 읽은 글자와 표를 파일로 남긴다
                Path(os.environ["CRIT_DUMP"]).mkdir(exist_ok=True)
                Path(os.environ["CRIT_DUMP"], f"{it['id']}.txt").write_text(
                    text + "\n" + "\n".join("TABLE " + json.dumps(t, ensure_ascii=False) for t in tables), "utf-8")
            c = pdfparse.parse(text, tables, it["src"], youth, couple)
            if not c["units"]:
                for rows in sheets:
                    c["units"] = pdfparse.units_from_sheet(rows)
                    if c["units"]:
                        c["unitsFrom"] = xls[1]
                        break
            if it.get("first", {}).get("atch"):
                try:
                    fa = it["first"]["atch"]
                    if fa not in first_cache:
                        fdata, _ = soco_pdf(fa)
                        first_cache[fa] = pdfparse.parse(*pdfparse.read_pdf(fdata), it["src"], youth, couple) \
                            if fdata and fdata[:4] == b"%PDF" else None
                    if first_cache[fa]:
                        merge_first(c, first_cache[fa], it["first"])
                    else:
                        key = key.split("|")[0]  # 다음 실행에서 다시 시도
                except Exception as e:
                    first_cache[it["first"]["atch"]] = None
                    key = key.split("|")[0]
                    print(f"  최초 공고문 읽기 실패 {it['id']}: {e}", file=sys.stderr)
            grp = "청년" if youth and not couple else "신혼부부" if couple and not youth else ""
            for u in c["units"]:
                u["group"] = u["group"] or grp
            c["unitTotal"] = len(c["units"])
            c["units"] = pdfparse.summarize_units(c["units"])
            c["file"], c["key"] = name, key
            it["crit"] = c
            print(f"  공고문 {it['id']}: 주택형 {len(c['units'])}, 청년 규칙 {len(c['youth'])}, 신혼 규칙 {len(c['couple'])}")
        except Exception as e:
            print(f"  공고문 읽기 실패 {it['id']}: {e}", file=sys.stderr)
    latest_table(items)


def latest_table(items):
    """청년안심 공고문에 월평균소득 금액표가 없으면(또는 최초 공고의 예전 표뿐이면) 가장 최근 공고의 표를 쓴다."""
    own = [i for i in items if i["src"] == "청년안심주택" and (i.get("crit") or {}).get("table")
           and "table" not in (i["crit"].get("fromFirst") or []) and not i["crit"].get("tableFrom")]
    if not own:
        return
    best = max(own, key=lambda i: (i["crit"].get("noticeDate") or "", i.get("posted") or ""))
    b = best["crit"]
    for it in items:
        c = it.get("crit")
        if it["src"] != "청년안심주택" or not c or it is best:
            continue
        if c.get("table") and "table" not in (c.get("fromFirst") or []) and not c.get("tableFrom"):
            continue
        c["table"], c["tableNote"], c["basis"] = b["table"], b.get("tableNote"), b.get("basis")
        c["tableFrom"] = {"title": best["title"], "date": b.get("noticeDate") or best.get("posted")}
        if "table" in (c.get("fromFirst") or []):
            c["fromFirst"].remove("table")


# ---------------------------------------------------------------- 합치기
def keep(it):
    def d(s):
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").date() if s else None
        except ValueError:
            return None
    end, posted = d(it.get("end")), d(it.get("posted"))
    if end:
        return end >= TODAY - timedelta(days=14)
    return posted is None or posted >= TODAY - timedelta(days=45)


def main():
    prev = {}
    if OUT.exists():
        try:
            prev = json.loads(OUT.read_text("utf-8"))
        except Exception:
            prev = {}
    prev_items = prev.get("items", [])
    items, status = [], {}
    for name, fn in (("LH", lh), ("청년안심주택", soco), ("엘리스", elyes), ("SH", sh), ("청약홈", applyhome),
                     ("힐스테이트 관악 뉴포레", newfore)):
        try:
            got = fn()
            status[name] = {"ok": True, "count": len(got)}
            print(f"{name}: {len(got)}건")
        except Exception as e:
            got = [i for i in prev_items if i.get("feed", i.get("src")) == name]
            status[name] = {"ok": False, "error": str(e)[:200], "kept": len(got)}
            print(f"{name}: 실패, 이전 데이터 {len(got)}건 유지 ({e})", file=sys.stderr)
        items += got
    seen, uniq = set(), []
    for it in items:
        if it["id"] not in seen and keep(it):
            seen.add(it["id"])
            uniq.append(it)
    found = {i["id"]: i.get("found") for i in prev_items}
    for it in uniq:
        it["found"] = found.get(it["id"]) or (TODAY.isoformat() if prev_items else None)
    try:
        soco_homes(uniq, prev_items)
    except Exception as e:
        print(f"단지 정보 단계 건너뜀: {e}", file=sys.stderr)
    try:
        soco_first(uniq, prev_items)
    except Exception as e:
        print(f"최초 모집공고 단계 건너뜀: {e}", file=sys.stderr)
    try:
        criteria(uniq, prev_items)
    except Exception as e:
        print(f"공고문 단계 건너뜀: {e}", file=sys.stderr)
    for it in uniq:
        it.pop("files", None)
    try:
        geocode(uniq)
    except Exception as e:
        print(f"좌표 단계 건너뜀: {e}", file=sys.stderr)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"updated": NOW.strftime("%Y-%m-%dT%H:%M"), "sources": status, "items": uniq},
                              ensure_ascii=False, indent=1), "utf-8")
    print(f"저장: {len(uniq)}건 -> {OUT}")
    if not any(s["ok"] for s in status.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
