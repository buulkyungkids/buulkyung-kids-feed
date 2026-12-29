#!/usr/bin/env python3
"""부울경 아이랑 알리미 — 1차 데이터 자동 수집기 프로토타입.

사용:
    python3 projects/buulkyung-kids/collector.py

수집 결과는 같은 폴더의 data/notices.json 에 저장된다.
공공데이터포털 API를 쓰려면 환경변수 DATA_GO_KR_API_KEY 에 서비스키를 넣는다.

설계 원칙
- 소스 하나가 네트워크 오류/타임아웃으로 실패해도 전체 수집기는 계속 실행된다.
  실패한 소스는 notices.json 의 "sources" 목록에 status/error 로 기록된다.
- 모든 소스는 표준 스키마(id, source_id, facility_name, region, category,
  title, published_at, url, summary, fetched_at)로 정규화된다.
- robots.txt 확인 결과는 README.md 참고.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_PATH = BASE_DIR / "data" / "notices.json"
SEASONS_PATH = BASE_DIR / "data" / "seasons.json"
OPEN_SPOTS_PATH = BASE_DIR / "data" / "opens.json"

KST = timezone(timedelta(hours=9))
TIMEOUT = float(os.environ.get("COLLECTOR_TIMEOUT", "10"))
MAX_DETAILS_PER_SOURCE = int(os.environ.get("COLLECTOR_MAX_DETAILS", "8"))
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

CATEGORY_SEASON = "눈썰매·시즌"
CATEGORY_RESERVE = "공공예약"
CATEGORY_EVENT = "행사·체험"
CATEGORY_DEAL = "시즌·할인"
CATEGORY_OPEN = "새단장·개방"


# --------------------------------------------------------------------------
# 공통 예외 / HTTP 유틸
# --------------------------------------------------------------------------
class SourceSkipped(Exception):
    """API 키 없음 등, 실행 조건이 안 맞아 건너뛴 소스."""

    def __init__(self, reason: str, kind: str = "no_api_key"):
        super().__init__(reason)
        self.kind = kind


class FetchError(Exception):
    def __init__(self, reason: str, kind: str = "network"):
        super().__init__(reason)
        self.kind = kind  # timeout | network | http | parse


def http_get(
    url: str,
    timeout: float | None = None,
    params: dict | None = None,
    headers: dict | None = None,
) -> bytes:
    if params:
        sep = "&" if "?" in url else "?"
        url = url + sep + urllib.parse.urlencode(params)
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/json,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout or TIMEOUT, context=ctx) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise FetchError(f"HTTP {e.code}", "http") from e
    except (socket.timeout, TimeoutError) as e:
        raise FetchError(f"timeout ({timeout or TIMEOUT:.0f}s)", "timeout") from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise FetchError(f"timeout ({timeout or TIMEOUT:.0f}s)", "timeout") from e
        raise FetchError(f"{type(reason).__name__}: {reason}", "network") from e
    except (ConnectionError, OSError) as e:
        raise FetchError(f"{type(e).__name__}: {e}", "network") from e


def decode_html(raw: bytes, default: str = "utf-8") -> str:
    head = raw[:4096].decode("ascii", "ignore").lower()
    m = re.search(r'charset=["\']?([\w-]+)', head)
    enc = m.group(1) if m else default
    if enc.lower() in ("ks_c_5601-1987", "euc_kr", "korean"):
        enc = "euc-kr"
    try:
        return raw.decode(enc, "replace")
    except LookupError:
        return raw.decode(default, "replace")


def decode_text(raw: bytes) -> str:
    for enc in ("utf-8", "euc-kr", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def clean_text(fragment: str) -> str:
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", fragment)
    s = re.sub(r"(?s)<!--.*?-->", " ", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    s = s.replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def truncate(text: str, limit: int = 220) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def extract_element_by_attr(html: str, attr: str, value: str, tag: str = "div") -> str:
    """id/class 가 일치하는 요소 하나의 내부 HTML을 태그 균형으로 잘라낸다."""
    pattern = re.compile(
        r"<%s\b[^>]*\b%s\s*=\s*[\"'](?:[^\"']*\s)?%s(?:\s[^\"']*)?[\"'][^>]*>"
        % (tag, attr, re.escape(value)),
        re.I | re.S,
    )
    m = pattern.search(html)
    if not m:
        return ""
    start = m.end()
    depth = 1
    token = re.compile(r"<(/?)%s\b[^>]*>" % tag, re.I)
    for t in token.finditer(html, start):
        if t.group(1) == "/":
            depth -= 1
            if depth == 0:
                return html[start : t.start()]
        else:
            depth += 1
    return html[start : start + 4000]


# --------------------------------------------------------------------------
# 날짜 / 분류 / 표준 스키마
# --------------------------------------------------------------------------
def now_kst() -> datetime:
    return datetime.now(KST)


def normalize_published(value: str | None, time_part: str | None = None) -> str:
    """다양한 표기의 날짜를 ISO8601 KST 문자열로 통일."""
    if not value:
        return ""
    v = str(value).strip()
    # 2026-12-23 / 2026.12.23 / 20261223
    m = re.match(r"^(\d{4})[-./](\d{1,2})[-./](\d{1,2})", v)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = re.match(r"^(\d{4})(\d{2})(\d{2})$", v)
        if m:
            y, mo, d = (int(x) for x in m.groups())
        else:
            # 26-12-14 / 12-14
            m = re.match(r"^(\d{2})-(\d{2})-(\d{2})", v)
            if m:
                y, mo, d = 2000 + int(m.group(1)), int(m.group(2)), int(m.group(3))
            else:
                m = re.match(r"^(\d{1,2})-(\d{1,2})$", v)
                if not m:
                    return ""
                mo, d = int(m.group(1)), int(m.group(2))
                today = now_kst().date()
                y = today.year
                try:
                    cand = date(y, mo, d)
                except ValueError:
                    return ""
                if cand > today + timedelta(days=31):
                    y -= 1
    try:
        dt = datetime(y, mo, d)
    except ValueError:
        return ""
    if time_part:
        tm = re.match(r"^(\d{1,2}):(\d{2})", time_part.strip())
        if tm:
            dt = dt.replace(hour=int(tm.group(1)), minute=int(tm.group(2)))
    return dt.replace(tzinfo=KST).isoformat()


def classify_category(title: str, default: str = CATEGORY_EVENT) -> str:
    t = title or ""
    season_words = (
        "눈썰매", "스노우", "스키", "시즌", "개장", "폐장", "휴장", "동절기",
        "미운영", "운행안내", "운영 일정", "운영일정", "빙상", "우천", "점검",
    )
    reserve_words = ("예약", "접수", "신청", "모집", "강좌", "교육", "프로그램", "체험")
    if any(w in t for w in season_words):
        return CATEGORY_SEASON
    if any(w in t for w in reserve_words):
        return CATEGORY_RESERVE
    return default


def make_id(source_id: str, key: str) -> str:
    return "bk_" + hashlib.sha1(f"{source_id}:{key}".encode("utf-8")).hexdigest()[:16]


def build_item(
    *,
    source_id: str,
    facility_name: str,
    region: str,
    category: str,
    title: str,
    published_at: str,
    url: str,
    summary: str = "",
    key: str | None = None,
    fetched_at: str | None = None,
    extra: dict | None = None,
) -> dict:
    title = re.sub(r"\s+", " ", title or "").strip()
    item = {
        "id": make_id(source_id, key or url or title),
        "source_id": source_id,
        "facility_name": facility_name,
        "region": region,
        "category": category,
        "title": title,
        "published_at": published_at or "",
        "url": url,
        "summary": truncate(summary) if summary else "",
        "fetched_at": fetched_at or now_kst().isoformat(timespec="seconds"),
    }
    if extra:
        item["extra"] = extra
    return item


def parallel_map(urls: list[str], fn, workers: int = 4) -> dict[str, object]:
    """상세 페이지를 소량 병렬로 가져온다. 실패한 URL은 None."""
    results: dict[str, object] = {}
    if not urls:
        return results

    def safe(u: str):
        try:
            return fn(u)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for u, r in zip(urls, ex.map(safe, urls)):
            results[u] = r
    return results


# --------------------------------------------------------------------------
# 1) 김해 가야랜드 — Gnuboard 정적 HTML
# --------------------------------------------------------------------------
GAYA_LAND_LIST = "http://www.gaya-land.com/bbs/board.php?bo_table=notice"


def _gaya_detail(url: str) -> dict:
    page = decode_html(http_get(url), "utf-8")
    date_m = re.search(
        r"작성일[\s\S]{0,140}?(\d{2})-(\d{2})-(\d{2})\s+(\d{2}:\d{2})", page
    )
    published = ""
    if date_m:
        yy, mo, dd, tm = date_m.groups()
        published = normalize_published(f"20{yy}-{mo}-{dd}", tm)
    body = clean_text(extract_element_by_attr(page, "id", "bo_v_con"))
    return {"published_at": published, "summary": body}


def collect_gaya_land() -> list[dict]:
    page = decode_html(http_get(GAYA_LAND_LIST), "utf-8")
    rows: list[dict] = []
    seen = set()
    anchor_re = re.compile(
        r'<a href="([^"]*board\.php\?bo_table=notice&amp;wr_id=(\d+))"[^>]*>(.*?)</a>',
        re.S,
    )
    for m in anchor_re.finditer(page):
        url = html_lib.unescape(m.group(1))
        wid = m.group(2)
        if wid in seen:
            continue
        seen.add(wid)
        title = clean_text(m.group(3))
        if not title:
            continue
        tail = page[m.end() : m.end() + 800]
        dm = re.search(r'<td class="td_date">\s*([\d-]+)\s*</td>', tail)
        rows.append(
            {
                "url": url,
                "key": f"notice:{wid}",
                "title": title,
                "published_at": normalize_published(dm.group(1)) if dm else "",
                "summary": "",
            }
        )
    details = parallel_map([r["url"] for r in rows[:MAX_DETAILS_PER_SOURCE]], _gaya_detail)
    for r in rows:
        d = details.get(r["url"])
        if d:
            if d.get("published_at"):
                r["published_at"] = d["published_at"]
            if d.get("summary"):
                r["summary"] = d["summary"]
    return [
        build_item(
            source_id="gaya_land",
            facility_name="김해 가야랜드",
            region="김해",
            category=classify_category(r["title"]),
            title=r["title"],
            published_at=r["published_at"],
            url=r["url"],
            summary=r["summary"],
            key=r["key"],
        )
        for r in rows
    ]


# --------------------------------------------------------------------------
# 2) 울산 자수정동굴나라 — Gnuboard 정적 HTML
# --------------------------------------------------------------------------
JSJ_LIST = "https://www.jsjland.co.kr/bbs/board.php?bo_table=id_notice"


def _jsj_detail(url: str) -> dict:
    page = decode_html(http_get(url), "utf-8")
    date_m = re.search(
        r"작성일[\s\S]{0,140}?(\d{2})-(\d{2})-(\d{2})\s+(\d{2}:\d{2})", page
    )
    published = ""
    if date_m:
        yy, mo, dd, tm = date_m.groups()
        published = normalize_published(f"20{yy}-{mo}-{dd}", tm)
    body = clean_text(extract_element_by_attr(page, "id", "bo_v_con"))
    return {"published_at": published, "summary": body}


def collect_jsjland() -> list[dict]:
    page = decode_html(http_get(JSJ_LIST), "utf-8")
    rows: list[dict] = []
    seen = set()
    anchor_re = re.compile(
        r'<a href="([^"]*board\.php\?bo_table=id_notice&amp;wr_id=(\d+))"[^>]*>(.*?)</a>',
        re.S,
    )
    for m in anchor_re.finditer(page):
        url = html_lib.unescape(m.group(1))
        wid = m.group(2)
        if wid in seen:
            continue
        seen.add(wid)
        title = clean_text(m.group(3))
        if not title:
            continue
        tail = page[m.end() : m.end() + 1200]
        dm = re.search(
            r"(?:td_datetime|td_date)[^>]*>\s*(?:[\w.]+\s*)?([\d]{4}[-.]\d{2}[-.]\d{2}|\d{2}-\d{2}-\d{2})",
            tail,
        )
        rows.append(
            {
                "url": url,
                "key": f"notice:{wid}",
                "title": title,
                "published_at": normalize_published(dm.group(1)) if dm else "",
                "summary": "",
            }
        )
    details = parallel_map([r["url"] for r in rows[:MAX_DETAILS_PER_SOURCE]], _jsj_detail)
    for r in rows:
        d = details.get(r["url"])
        if d:
            if d.get("published_at"):
                r["published_at"] = d["published_at"]
            if d.get("summary"):
                r["summary"] = d["summary"]
    return [
        build_item(
            source_id="jsjland",
            facility_name="울산 자수정동굴나라",
            region="울산",
            category=classify_category(r["title"]),
            title=r["title"],
            published_at=r["published_at"],
            url=r["url"],
            summary=r["summary"],
            key=r["key"],
        )
        for r in rows
    ]


# --------------------------------------------------------------------------
# 3) 양산 에덴밸리 — ASP 정적 HTML (EUC-KR)
# --------------------------------------------------------------------------
EDEN_LIST = "https://edenvalley.co.kr/Inc_board/Inc_List.asp?ConfigPID=1"
EDEN_BASE = "https://edenvalley.co.kr/Inc_board/"


def _eden_detail(url: str) -> dict:
    page = decode_text(http_get(url))
    dm = re.search(r"등록일[\s\S]{0,500}?(\d{4}-\d{2}-\d{2})", page)
    published = normalize_published(dm.group(1)) if dm else ""
    # 에덴밸리 공지 본문은 이미지(jpg)만 있는 게시글이 많아 텍스트 본문이 없을 수 있다.
    text = clean_text(page)
    body_m = re.search(
        r"본문[^가-힣]{0,40}(.{40,400}?)\s*(?:이전글|다음글|목록|$)", text
    )
    summary = body_m.group(1) if body_m else ""
    return {"published_at": published, "summary": summary}


def collect_edenvalley() -> list[dict]:
    page = decode_text(http_get(EDEN_LIST))
    rows: list[dict] = []
    seen = set()
    anchor_re = re.compile(r"<a href='(inc_content\.asp\?BoardPID=(\d+)[^']*)'><b>(.*?)</b>", re.S)
    for m in anchor_re.finditer(page):
        rel, pid, title = m.group(1), m.group(2), clean_text(m.group(3))
        if pid in seen or not title:
            continue
        seen.add(pid)
        rows.append(
            {
                "url": urllib.parse.urljoin(EDEN_BASE, html_lib.unescape(rel)),
                "key": f"notice:{pid}",
                "title": title,
                "published_at": "",
                "summary": "",
            }
        )
    details = parallel_map([r["url"] for r in rows[:MAX_DETAILS_PER_SOURCE]], _eden_detail)
    for r in rows:
        d = details.get(r["url"])
        if d:
            if d.get("published_at"):
                r["published_at"] = d["published_at"]
            if d.get("summary"):
                r["summary"] = d["summary"]
    return [
        build_item(
            source_id="edenvalley",
            facility_name="양산 에덴밸리",
            region="양산",
            category=classify_category(r["title"]),
            title=r["title"],
            published_at=r["published_at"],
            url=r["url"],
            summary=r["summary"],
            key=r["key"],
        )
        for r in rows
    ]


# --------------------------------------------------------------------------
# 4) 경주월드 — PHP CMS 서버 렌더링 HTML
# --------------------------------------------------------------------------
GJW_LIST = "https://www.gjw.co.kr/Contents/contents.php?cmsNo=DD0100"
GJW_BASE = "https://www.gjw.co.kr"


def _gjw_detail(url: str) -> dict:
    page = decode_html(http_get(url), "utf-8")
    dm = re.search(r"(\d{4})\.(\d{2})\.(\d{2})", page)
    published = normalize_published(f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}") if dm else ""
    body_html = extract_element_by_attr(page, "class", "bbs_view")
    return {"published_at": published, "summary": clean_text(body_html)}


def collect_gjw() -> list[dict]:
    page = decode_html(http_get(GJW_LIST), "utf-8")
    rows: list[dict] = []
    seen = set()
    row_re = re.compile(
        r"<li onclick=\"location\.href='([^']+)'\"[^>]*>.*?"
        r"<span class=\"title\"><a href='[^']+'>(.*?)</a></span>\s*"
        r"<span class=\"date\">(.*?)</span>",
        re.S,
    )
    for m in row_re.finditer(page):
        path, title, dtxt = m.group(1), clean_text(m.group(2)), clean_text(m.group(3))
        if path in seen or not title:
            continue
        seen.add(path)
        rows.append(
            {
                "url": urllib.parse.urljoin(GJW_BASE, html_lib.unescape(path)),
                "key": f"notice:{path}",
                "title": title,
                "published_at": normalize_published(dtxt),
                "summary": "",
            }
        )
    details = parallel_map([r["url"] for r in rows[:MAX_DETAILS_PER_SOURCE]], _gjw_detail)
    for r in rows:
        d = details.get(r["url"])
        if d:
            if d.get("published_at"):
                r["published_at"] = d["published_at"]
            if d.get("summary"):
                r["summary"] = d["summary"]
    return [
        build_item(
            source_id="gjw",
            facility_name="경주월드 스노우파크",
            region="경주",
            category=classify_category(r["title"]),
            title=r["title"],
            published_at=r["published_at"],
            url=r["url"],
            summary=r["summary"],
            key=r["key"],
        )
        for r in rows
    ]


# --------------------------------------------------------------------------
# 5) 렛츠런파크 부산경남 — 서버 렌더링 HTML
#    주의: kra.co.kr robots.txt 에 '/board' Disallow 가 있어 공지 상세 수집은
#    robots 정책상 허용되지 않는다. README 'robots.txt 주의' 참고.
# --------------------------------------------------------------------------
PARK_LIST = "https://park.kra.co.kr/visit/notice/busan"
PARK_BASE = "https://park.kra.co.kr"
PARK_PARAMS = {"gubun": "부산경남", "menuId": "park03_park032_park0323"}


def _park_detail(url: str) -> dict:
    page = decode_html(http_get(url), "utf-8")
    dm = re.search(r"작성일\s*:\s*</strong>\s*(\d{4}-\d{2}-\d{2})", page)
    if not dm:
        dm = re.search(r"작성일\s*:\s*(\d{4}-\d{2}-\d{2})", page)
    published = normalize_published(dm.group(1)) if dm else ""
    body_html = extract_element_by_attr(page, "class", "article__content")
    return {"published_at": published, "summary": clean_text(body_html)}


def collect_park_kra() -> list[dict]:
    page = decode_html(http_get(PARK_LIST, params=PARK_PARAMS), "utf-8")
    rows: list[dict] = []
    seen = set()
    anchor_re = re.compile(r"goBoardDetail\('([^']+)'\)\">(.*?)</a>", re.S)
    for m in anchor_re.finditer(page):
        path, title = html_lib.unescape(m.group(1)), clean_text(m.group(2))
        if path in seen or not title:
            continue
        seen.add(path)
        tail = page[m.end() : m.end() + 600]
        dm = re.search(r"(\d{4}-\d{2}-\d{2})", tail)
        rows.append(
            {
                "url": urllib.parse.urljoin(PARK_BASE, path),
                "key": f"notice:{path}",
                "title": title,
                "published_at": normalize_published(dm.group(1)) if dm else "",
                "summary": "",
            }
        )
    details = parallel_map([r["url"] for r in rows[:MAX_DETAILS_PER_SOURCE]], _park_detail)
    for r in rows:
        d = details.get(r["url"])
        if d:
            if d.get("published_at"):
                r["published_at"] = d["published_at"]
            if d.get("summary"):
                r["summary"] = d["summary"]
    return [
        build_item(
            source_id="park_kra",
            facility_name="렛츠런파크 부산경남",
            region="부산",
            category=classify_category(r["title"]),
            title=r["title"],
            published_at=r["published_at"],
            url=r["url"],
            summary=r["summary"],
            key=r["key"],
        )
        for r in rows
    ]


# --------------------------------------------------------------------------
# 6) 김해 가야테마파크 — Vue SPA + JSON API
#    (해외/셸 환경에서 타임아웃 실측 — 국내 서버나 프록시 실행 필요)
# --------------------------------------------------------------------------
GTP_LIST_URL = (
    "https://gtp.ghct.or.kr/board/commu01/list"
    "?reserveCk=&sorting=&showMainYn=N&siteid=&path=commu01"
    "&pageSize=20&pageIndex=1&searchBoardCategoryId="
    "&boardId=BOARD_000000010&role=gaya"
)


def collect_gtp_gaya() -> list[dict]:
    raw = http_get(GTP_LIST_URL, headers={"Accept": "application/json"})
    data = json.loads(raw.decode("utf-8", "replace"))
    data_list = data.get("dataList") or []
    items = []
    for row in data_list:
        idx = str(row.get("idx", ""))
        title = clean_text(str(row.get("title", "")))
        if not idx or not title:
            continue
        content = clean_text(str(row.get("content", "")))
        reg = row.get("regDttm") or row.get("regDt") or ""
        # 상세 URL 패턴은 브라우저에서 확인한 값이 아니라 추정치(타임아웃으로 미검증).
        detail_url = (
            f"https://gtp.ghct.or.kr/board/commu01/view"
            f"?boardId=BOARD_000000010&idx={idx}"
        )
        items.append(
            build_item(
                source_id="gtp_gaya",
                facility_name="김해 가야테마파크",
                region="김해",
                category=classify_category(title),
                title=title,
                published_at=normalize_published(str(reg)),
                url=detail_url,
                summary=content,
                key=f"board:{idx}",
            )
        )
    return items


# --------------------------------------------------------------------------
# 7) 김해시 공공예약포털 — 체험 프로그램 달력 JSON
#    (셸 환경에서 타임아웃 실측 — 국내 서버나 프록시 실행 필요)
# --------------------------------------------------------------------------
GIMHAE_CAL_URL = "https://www.gimhae.go.kr/yes/json/exp/program/calendar.do"
GIMHAE_HOME = "https://www.gimhae.go.kr/yes/main.web"


def collect_gimhae_yes() -> list[dict]:
    today = now_kst().date()
    months = [today.strftime("%Y-%m")]
    nxt = (today.replace(day=28) + timedelta(days=7)).strftime("%Y-%m")
    if nxt not in months:
        months.append(nxt)
    items = []
    for ym in months:
        raw = http_get(
            GIMHAE_CAL_URL,
            params={"yyyymm": ym, "section": "", "fcd": "T001"},
            headers={"Accept": "application/json"},
        )
        data = json.loads(raw.decode("utf-8", "replace"))
        for block in data if isinstance(data, list) else []:
            prog = block.get("program") or {}
            title = clean_text(str(prog.get("title", "")))
            if not title:
                continue
            sdate, edate = prog.get("sdate", ""), prog.get("edate", "")
            app_s, app_e = prog.get("app_sdate", ""), prog.get("app_edate", "")
            summary = (
                f"운영 {sdate}~{edate} / 신청 {app_s}~{app_e}"
                f" (정원 {prog.get('maxPerson', '')}명)".replace("  ", " ")
            )
            key = str(prog.get("psno") or prog.get("tsno") or f"{ym}:{title}")
            items.append(
                build_item(
                    source_id="gimhae_yes",
                    facility_name="김해시 공공예약포털",
                    region="김해",
                    category=CATEGORY_RESERVE,
                    title=title,
                    published_at=normalize_published(str(sdate)),
                    url=GIMHAE_HOME,
                    summary=summary.strip(),
                    key=f"program:{key}",
                )
            )
    return items


# --------------------------------------------------------------------------
# 8) 부산광역시 통합예약 — 서버 렌더링 HTML 목록 (10건/페이지, 첫 페이지만)
#    (실측: 셸에서도 urllib 요청은 200 응답. 브라우저 잔여석은 로그인 필요)
# --------------------------------------------------------------------------
BUSAN_RESERVE_HOME = "https://reserve.busan.go.kr"


def collect_busan_reserve() -> list[dict]:
    items = []
    for seg, label in (("exprn", "견학/체험"), ("lctre", "강좌/교육")):
        url = f"{BUSAN_RESERVE_HOME}/{seg}/list"
        page = decode_html(http_get(url), "utf-8")
        seen = set()
        # <a class="reserveItem" onclick="fn_viewProgrm('43','3965');return false;">
        link_re = re.compile(
            r'<a[^>]*class="reserveItem"[^>]*onclick="fn_viewProgrm\(([^)]*)\)[^"]*"[^>]*>(.*?)</a>',
            re.S,
        )
        for m in link_re.finditer(page):
            ids = re.findall(r"['\"]([^'\"]*)['\"]", m.group(1))
            if len(ids) < 2:
                continue
            group_sn, sn = ids[0], ids[1]
            if sn in seen:
                continue
            block = m.group(2)
            tm = re.search(r'<p class="tit"[^>]*>(.*?)</p>', block, re.S)
            title = clean_text(tm.group(1)) if tm else ""
            if not title:
                continue
            seen.add(sn)
            sm = re.search(r'<span class="statusMark[^"]*">(.*?)</span>', block, re.S)
            status = clean_text(sm.group(1)) if sm else ""
            fields: dict[str, str] = {}
            for dm in re.finditer(
                r"<dt>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", block, re.S
            ):
                fields[clean_text(dm.group(1))] = clean_text(dm.group(2))
            dates = fields.get("일자", "")
            app_m = re.search(r"\[신청\]\s*(\d{4}-\d{2}-\d{2})", dates)
            ev_m = re.search(r"\[행사\]\s*(\d{4}-\d{2}-\d{2})", dates)
            published = normalize_published(
                app_m.group(1) if app_m else (ev_m.group(1) if ev_m else "")
            )
            summary_bits = [
                fields.get("기관", ""),
                f"대상 {fields['대상']}" if fields.get("대상") else "",
                dates,
                f"상태 {status}" if status else "",
            ]
            items.append(
                build_item(
                    source_id="busan_reserve",
                    facility_name="부산광역시 통합예약",
                    region="부산",
                    category=CATEGORY_RESERVE,
                    title=title,
                    published_at=published,
                    url=(
                        f"{BUSAN_RESERVE_HOME}/{seg}/view.do"
                        f"?progrmSn={sn}&resveGroupSn={group_sn}"
                    ),
                    summary=" · ".join(b for b in summary_bits if b),
                    key=f"{seg}:{sn}",
                    extra={
                        "program_type": label,
                        "institution": fields.get("기관", ""),
                        "target": fields.get("대상", ""),
                        "place": fields.get("장소", ""),
                        "reception_status": status,
                        "dates": dates,
                        "method": fields.get("방법", ""),
                        "inquiry": fields.get("문의", ""),
                    },
                )
            )
    return items


# --------------------------------------------------------------------------
# 9) 공공데이터포털(data.go.kr) API 어댑터 골격
#    환경변수 DATA_GO_KR_API_KEY 가 있을 때만 동작.
#    응답 필드명은 포털 활용신청 문서의 실제 응답으로 최종 매핑 확인이 필요하다.
# --------------------------------------------------------------------------
API_KEY_ENV = "DATA_GO_KR_API_KEY"


def _api_key() -> str:
    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key:
        raise SourceSkipped(
            f"환경변수 {API_KEY_ENV} 미설정 — 공공데이터포털 활용신청 후 서비스키를 넣어 실행하세요."
        )
    return key


def _pick(row: dict, keys: tuple[str, ...]) -> str:
    lower = {str(k).lower(): v for k, v in row.items()}
    for k in keys:
        v = lower.get(k.lower())
        if v not in (None, ""):
            return str(v).strip()
    return ""


def _apidata_rows(raw: bytes) -> list[dict]:
    """JSON/XML 공공데이터 응답에서 item 목록을 최대한 관대하게 추출."""
    text = raw.decode("utf-8", "replace").strip()
    if text.startswith("{") or text.startswith("["):
        data = json.loads(text)
        items = _dig_items_json(data)
        return [x for x in items if isinstance(x, dict)]
    # XML
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise FetchError(f"API 응답 파싱 실패: {e}", "parse") from e
    rows: list[dict] = []
    for el in root.iter():
        tag = el.tag.split("}")[-1].lower()
        if tag == "item" and list(el):
            rows.append({c.tag.split("}")[-1]: (c.text or "").strip() for c in el})
    return rows


def _dig_items_json(data) -> list:
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    # response.body.items.item (표준) 또는 items.item
    body = data.get("response", data)
    if isinstance(body, dict):
        inner = body.get("body", body)
        if isinstance(inner, dict):
            items = inner.get("items")
            if isinstance(items, dict):
                item = items.get("item", items)
                if isinstance(item, list):
                    return item
                if isinstance(item, dict):
                    return [item]
            if isinstance(items, list):
                return items
    for key in ("items", "data", "dataList", "list"):
        v = data.get(key)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            sub = _dig_items_json(v)
            if sub:
                return sub
    return []


def _common_apidata_items(
    *,
    source_id: str,
    facility_name: str,
    region: str,
    category: str,
    rows: list[dict],
    title_keys: tuple[str, ...],
    date_keys: tuple[str, ...],
    body_keys: tuple[str, ...],
    url_keys: tuple[str, ...],
    fallback_url: str,
    extra_keys: tuple[str, ...] = (),
) -> list[dict]:
    items = []
    for row in rows:
        title = clean_text(_pick(row, title_keys))
        if not title:
            continue
        body = clean_text(_pick(row, body_keys))
        published = normalize_published(_pick(row, date_keys))
        url = _pick(row, url_keys) or fallback_url
        extra = {k: _pick(row, (k,)) for k in extra_keys if _pick(row, (k,))}
        items.append(
            build_item(
                source_id=source_id,
                facility_name=facility_name,
                region=region,
                category=category,
                title=title,
                published_at=published,
                url=url,
                summary=body,
                key=title + "|" + published,
                extra=extra or None,
            )
        )
    return items


def collect_busan_exprn_api() -> list[dict]:
    """부산광역시_견학/체험 정보 (공공데이터 15034070)."""
    key = _api_key()
    url = "https://apis.data.go.kr/6260000/BusanTourExprnInfoService/getTourExprnInfo"
    raw = http_get(
        url,
        params={"serviceKey": key, "pageNo": 1, "numOfRows": 50, "_type": "json"},
    )
    rows = _apidata_rows(raw)
    return _common_apidata_items(
        source_id="busan_exprn_api",
        facility_name="부산광역시 견학·체험 (공공데이터)",
        region="부산",
        category=CATEGORY_RESERVE,
        rows=rows,
        title_keys=("exprnNm", "exprnName", "title", "svcNm", "name"),
        date_keys=("opnDate", "opnBgnDate", "regDt", "sdate", "beginDe"),
        body_keys=("exprnCn", "exprnIntro", "summary", "content", "outline"),
        url_keys=("url", "link", "detailUrl"),
        fallback_url="https://reserve.busan.go.kr/exprn/list",
        extra_keys=("operInsttNm", "rcptSttusNm", "acptSttus", "suptFee"),
    )


def collect_busan_crs_api() -> list[dict]:
    """부산광역시_교육/강좌 정보 (공공데이터 15034069) — 잔여(residualCNT) 포함."""
    key = _api_key()
    url = "https://apis.data.go.kr/6260000/BusanCrsTrnngInfoService/getCrsTrnngInfo"
    raw = http_get(
        url,
        params={"serviceKey": key, "pageNo": 1, "numOfRows": 50, "_type": "json"},
    )
    rows = _apidata_rows(raw)
    return _common_apidata_items(
        source_id="busan_crs_api",
        facility_name="부산광역시 교육·강좌 (공공데이터)",
        region="부산",
        category=CATEGORY_RESERVE,
        rows=rows,
        title_keys=("crsNm", "crsName", "title", "svcNm", "name"),
        date_keys=("opnDate", "opnBgnDate", "regDt", "sdate", "beginDe"),
        body_keys=("crsCn", "crsIntro", "summary", "content", "outline"),
        url_keys=("url", "link", "detailUrl"),
        fallback_url="https://reserve.busan.go.kr/lctre/list",
        extra_keys=("residualCNT", "operInsttNm", "rcptSttusNm", "acptSttus"),
    )


def collect_busan_edu_api() -> list[dict]:
    """부산광역시교육청 통합예약포털 목록 조회 (공공데이터 15138179).

    포털 상세 페이지 기준 안내만 조사된 상태라 오퍼레이션 URL·필드명은
    활용신청 문서의 실제 명세로 확정해야 한다. 아래 상수만 채우면 동작한다.
    """
    _api_key()
    endpoint = os.environ.get("BUSAN_EDU_API_URL", "").strip()
    if not endpoint:
        raise SourceSkipped(
            "부산교육청 통합예약 API 엔드포인트 미확정 — 활용신청 문서 확인 후 "
            "환경변수 BUSAN_EDU_API_URL 에 요청 URL을 넣어 주세요.",
            "endpoint_unknown",
        )
    raw = http_get(
        endpoint,
        params={"serviceKey": _api_key(), "pageNo": 1, "numOfRows": 50, "_type": "json"},
    )
    rows = _apidata_rows(raw)
    return _common_apidata_items(
        source_id="busan_edu_api",
        facility_name="부산광역시교육청 통합예약포털 (공공데이터)",
        region="부산",
        category=CATEGORY_RESERVE,
        rows=rows,
        title_keys=("title", "prgrmNm", "progrmNm", "name"),
        date_keys=("regDt", "opnDate", "beginDe"),
        body_keys=("summary", "content", "prgrmCn"),
        url_keys=("url", "link"),
        fallback_url="https://home.pen.go.kr/yeyak",
        extra_keys=("residualSeat", "resveSttus", "rcptSttusNm"),
    )


def collect_cultureinfo_api() -> list[dict]:
    """한국문화정보원_한눈에보는문화정보조회서비스 (공공데이터 15138937), serviceTp=C 교육/체험."""
    key = _api_key()
    today = now_kst().date()
    url = "https://apis.data.go.kr/B553457/cultureinfo/period2"
    raw = http_get(
        url,
        params={
            "serviceKey": key,
            "from": today.strftime("%Y%m%d"),
            "to": (today + timedelta(days=30)).strftime("%Y%m%d"),
            "serviceTp": "C",
            "pageNo": 1,
            "numOfRows": 50,
        },
    )
    rows = _apidata_rows(raw)
    return _common_apidata_items(
        source_id="cultureinfo_api",
        facility_name="한국문화정보원 문화정보 (교육/체험)",
        region="부울경",
        category=CATEGORY_EVENT,
        rows=rows,
        title_keys=("title", "subTitle", "subject", "name"),
        date_keys=("regDate", "startDate", "fromDate"),
        body_keys=("desc", "description", "summary", "content"),
        url_keys=("url", "link", "detailUrl"),
        fallback_url="https://www.culture.go.kr",
    )


# --------------------------------------------------------------------------
# 0) 시즌·할인 특집 — 수동 큐레이션(data/seasons.json)
#    자동 수집기가 매번 notices.json 을 새로 쓰더라도, 크리스마스·어린이날 등
#    시즌 할인 특집이 지워지지 않고 목록 상단에 함께 실리도록 병합한다.
# --------------------------------------------------------------------------

def collect_seasons() -> list[dict]:
    """data/seasons.json 의 큐레이션 항목을 notices.json 표준 스키마로 변환한다.

    - 파일 형식: {"items": [...]} 또는 최상위 배열.
    - 각 항목은 notices.json 항목 스키마를 따르되, 없으면 category="시즌·할인",
      region="전국", source_id="season_picks" 로 채운다.
    - id 가 있으면 그대로 유지한다(앱의 즐겨찾기·새 공고 알림 기준선이 흔들리지 않게).
    - expires_at(ISO 8601)이 지난 항목은 자동으로 뺀다.
    - 파일이 없으면 SourceSkipped 로 기록하고 나머지 수집은 그대로 진행한다.
    """
    if not SEASONS_PATH.exists():
        raise SourceSkipped(
            f"{SEASONS_PATH.name} 파일이 없어 시즌·할인 특집을 건너뜁니다.", "missing_file"
        )
    try:
        raw = json.loads(SEASONS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise FetchError(f"seasons.json 읽기 실패: {e}", "parse") from e
    rows = raw.get("items", []) if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        raise FetchError("seasons.json 형식 오류: items 배열이 없습니다.", "parse")

    now = now_kst()
    items: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = re.sub(r"\s+", " ", str(row.get("title") or "")).strip()
        if not title:
            continue
        expires_at = str(row.get("expires_at") or "").strip()
        if expires_at:
            try:
                exp = datetime.fromisoformat(expires_at)
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=KST)
                if exp <= now:
                    continue
            except ValueError:
                pass  # 형식이 잘못된 expires_at 은 무시하고 포함한다.
        source_id = str(row.get("source_id") or "season_picks").strip()
        item = build_item(
            source_id=source_id,
            facility_name=str(row.get("facility_name") or "시즌·할인 특집").strip(),
            region=str(row.get("region") or "전국").strip(),
            category=str(row.get("category") or CATEGORY_DEAL).strip(),
            title=title,
            published_at=str(row.get("published_at") or "").strip(),
            url=str(row.get("url") or "").strip(),
            summary=str(row.get("summary") or "").strip(),
            key=str(row.get("key") or title),
            extra=row.get("extra") if isinstance(row.get("extra"), dict) else None,
        )
        if str(row.get("id") or "").strip():
            item["id"] = str(row["id"]).strip()
        if expires_at:
            item["expires_at"] = expires_at
        items.append(item)
    return items


# --------------------------------------------------------------------------
# 0-1) 공공시설 새단장·무료 놀이터 오픈 — 수동 큐레이션(data/opens.json)
#      collect_seasons()와 같은 형식·만료 처리로, 기관이 공개한 공지 내용을
#      짧은 요약 + 원문 링크로 큐레이션해 목록 상단에 병합한다.
# --------------------------------------------------------------------------

def collect_open_spots() -> list[dict]:
    """data/opens.json 의 큐레이션 항목을 notices.json 표준 스키마로 변환한다.

    - 파일 형식: {"items": [...]} 또는 최상위 배열.
    - 각 항목은 notices.json 항목 스키마를 따르되, 없으면 category="새단장·개방",
      facility_name="공공시설 새단장·개방", region="부울경", source_id="open_picks" 로 채운다.
    - id 가 있으면 그대로 유지한다(앱의 즐겨찾기·새 공고 알림 기준선이 흔들리지 않게).
    - expires_at(ISO 8601)이 지난 항목은 자동으로 뺀다.
    - 파일이 없으면 SourceSkipped 로 기록하고 나머지 수집은 그대로 진행한다.
    """
    if not OPEN_SPOTS_PATH.exists():
        raise SourceSkipped(
            f"{OPEN_SPOTS_PATH.name} 파일이 없어 새단장·개방 소식을 건너뜁니다.", "missing_file"
        )
    try:
        raw = json.loads(OPEN_SPOTS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise FetchError(f"opens.json 읽기 실패: {e}", "parse") from e
    rows = raw.get("items", []) if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        raise FetchError("opens.json 형식 오류: items 배열이 없습니다.", "parse")

    now = now_kst()
    items: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = re.sub(r"\s+", " ", str(row.get("title") or "")).strip()
        if not title:
            continue
        expires_at = str(row.get("expires_at") or "").strip()
        if expires_at:
            try:
                exp = datetime.fromisoformat(expires_at)
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=KST)
                if exp <= now:
                    continue
            except ValueError:
                pass  # 형식이 잘못된 expires_at 은 무시하고 포함한다.
        source_id = str(row.get("source_id") or "open_picks").strip()
        item = build_item(
            source_id=source_id,
            facility_name=str(row.get("facility_name") or "공공시설 새단장·개방").strip(),
            region=str(row.get("region") or "부울경").strip(),
            category=str(row.get("category") or CATEGORY_OPEN).strip(),
            title=title,
            published_at=str(row.get("published_at") or "").strip(),
            url=str(row.get("url") or "").strip(),
            summary=str(row.get("summary") or "").strip(),
            key=str(row.get("key") or title),
            extra=row.get("extra") if isinstance(row.get("extra"), dict) else None,
        )
        if str(row.get("id") or "").strip():
            item["id"] = str(row["id"]).strip()
        if expires_at:
            item["expires_at"] = expires_at
        items.append(item)
    return items


# --------------------------------------------------------------------------
# 실행기
# --------------------------------------------------------------------------
SOURCES = [
    {
        "source_id": "season_picks",
        "name": "시즌·할인 특집 (수동 큐레이션)",
        "region": "전국",
        "url": "https://raw.githubusercontent.com/buulkyungkids/buulkyung-kids-feed/main/data/seasons.json",
        "collect": collect_seasons,
    },
    {
        "source_id": "open_picks",
        "name": "공공시설 새단장·무료 개방 (수동 큐레이션)",
        "region": "부울경",
        "url": "https://raw.githubusercontent.com/buulkyungkids/buulkyung-kids-feed/main/data/opens.json",
        "collect": collect_open_spots,
    },
    {
        "source_id": "gaya_land",
        "name": "김해 가야랜드 공지사항",
        "region": "김해",
        "url": GAYA_LAND_LIST,
        "collect": collect_gaya_land,
    },
    {
        "source_id": "jsjland",
        "name": "울산 자수정동굴나라 공지사항",
        "region": "울산",
        "url": JSJ_LIST,
        "collect": collect_jsjland,
    },
    {
        "source_id": "edenvalley",
        "name": "양산 에덴밸리 공지사항",
        "region": "양산",
        "url": EDEN_LIST,
        "collect": collect_edenvalley,
    },
    {
        "source_id": "gjw",
        "name": "경주월드 공지사항",
        "region": "경주",
        "url": GJW_LIST,
        "collect": collect_gjw,
    },
    {
        "source_id": "park_kra",
        "name": "렛츠런파크 부산경남 공지사항",
        "region": "부산",
        "url": PARK_LIST,
        "collect": collect_park_kra,
    },
    {
        "source_id": "gtp_gaya",
        "name": "김해 가야테마파크 공지 JSON API",
        "region": "김해",
        "url": GTP_LIST_URL,
        "collect": collect_gtp_gaya,
    },
    {
        "source_id": "gimhae_yes",
        "name": "김해시 공공예약포털 체험 달력 JSON",
        "region": "김해",
        "url": GIMHAE_CAL_URL,
        "collect": collect_gimhae_yes,
    },
    {
        "source_id": "busan_reserve",
        "name": "부산광역시 통합예약 목록",
        "region": "부산",
        "url": BUSAN_RESERVE_HOME + "/exprn/list",
        "collect": collect_busan_reserve,
    },
    {
        "source_id": "busan_exprn_api",
        "name": "부산광역시_견학/체험 정보 (15034070)",
        "region": "부산",
        "url": "https://apis.data.go.kr/6260000/BusanTourExprnInfoService/getTourExprnInfo",
        "collect": collect_busan_exprn_api,
    },
    {
        "source_id": "busan_crs_api",
        "name": "부산광역시_교육/강좌 정보 (15034069)",
        "region": "부산",
        "url": "https://apis.data.go.kr/6260000/BusanCrsTrnngInfoService/getCrsTrnngInfo",
        "collect": collect_busan_crs_api,
    },
    {
        "source_id": "busan_edu_api",
        "name": "부산광역시교육청 통합예약포털 목록 (15138179)",
        "region": "부산",
        "url": "https://home.pen.go.kr/yeyak",
        "collect": collect_busan_edu_api,
    },
    {
        "source_id": "cultureinfo_api",
        "name": "한국문화정보원 한눈에보는문화정보 (15138937)",
        "region": "부울경",
        "url": "https://apis.data.go.kr/B553457/cultureinfo/period2",
        "collect": collect_cultureinfo_api,
    },
]


def classify_error(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, SourceSkipped):
        return f"skipped_{exc.kind}", str(exc)
    if isinstance(exc, FetchError):
        if exc.kind == "timeout":
            return "skipped_timeout", str(exc)
        if exc.kind == "network":
            return "skipped_network", str(exc)
        if exc.kind == "http":
            return "skipped_http", str(exc)
        return "failed_parse", str(exc)
    if isinstance(exc, json.JSONDecodeError):
        return "failed_parse", f"JSONDecodeError: {exc}"
    return "failed_error", f"{type(exc).__name__}: {exc}"


def run() -> dict:
    started = now_kst()
    all_items: list[dict] = []
    sources_report: list[dict] = []
    seen_ids: set[str] = set()

    for src in SOURCES:
        t0 = time.time()
        try:
            items = src["collect"]()
            # 같은 실행 내 중복 id 방지
            unique = []
            for it in items:
                if it["id"] in seen_ids:
                    continue
                seen_ids.add(it["id"])
                unique.append(it)
            all_items.extend(unique)
            status, error = "ok", ""
            n = len(unique)
        except Exception as exc:  # 소스 하나의 실패가 전체를 막지 않는다
            status, error = classify_error(exc)
            n = 0
        elapsed = round(time.time() - t0, 2)
        sources_report.append(
            {
                "source_id": src["source_id"],
                "name": src["name"],
                "region": src["region"],
                "url": src["url"],
                "status": status,
                "items_count": n,
                "elapsed_sec": elapsed,
                "error": error,
            }
        )

    # 수동 큐레이션(시즌·할인 특집 → 새단장·무료 개방)은 최신순 정렬과 별개로
    # 항상 목록 상단에 둔다. 각 묶음 안에서는 최신순.
    sort_key = lambda x: (x.get("published_at") or "", x.get("id") or "")
    season_curated = [x for x in all_items if x.get("source_id") == "season_picks"]
    open_curated = [x for x in all_items if x.get("source_id") == "open_picks"]
    curated_ids = {"season_picks", "open_picks"}
    collected = [x for x in all_items if x.get("source_id") not in curated_ids]
    season_curated.sort(key=sort_key, reverse=True)
    open_curated.sort(key=sort_key, reverse=True)
    collected.sort(key=sort_key, reverse=True)
    all_items = season_curated + open_curated + collected
    payload = {
        "schema_version": "1.0",
        "title": "부울경 아이랑 알리미 — 1차 수집 공고",
        "collected_at": started.isoformat(timespec="seconds"),
        "count": len(all_items),
        "sources": sources_report,
        "items": all_items,
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = OUTPUT_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(OUTPUT_PATH)
    return payload


def main() -> int:
    payload = run()
    print(f"[부울경 알리미 수집기] {payload['collected_at']} 실행 완료")
    print(f"저장: {OUTPUT_PATH}")
    print(f"총 {payload['count']}건\n")
    print(f"{'source_id':<18}{'status':<20}{'count':>6}  비고")
    print("-" * 78)
    for s in payload["sources"]:
        note = s["error"] if s["error"] else f"{s['elapsed_sec']}s"
        print(f"{s['source_id']:<18}{s['status']:<20}{s['items_count']:>6}  {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
