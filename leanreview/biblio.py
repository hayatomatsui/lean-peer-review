"""先行研究の実在確認: LLM が挙げた文献を、公開の文献データベースと照合する。

照合先 (どれも API キー不要):
- Crossref        DOI のある論文・本の章 (DOI があれば最優先)
- CiNii Research  日本の論文・本
- 国立国会図書館サーチ  日本の本
- Open Library    英語の本
- OpenAlex        論文全般 (キーなしでは1日の利用枠が小さい)

確かめるのは「その題名・著者の文献が存在するか」まで。LLM が書いた内容の要約が正しいかは確かめない。
送るのは文献の題名と著者名だけで、査読中の論文の本文は送らない。
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Optional, Tuple

USER_AGENT = "lean-peer-review/0.1 (bibliographic existence check)"
TIMEOUT = 15
PAUSE = 0.3  # 照合先に負荷をかけないための間隔 (秒)

Getter = Callable[[str], Tuple[int, str]]

STATUS_ORDER = {"found": 3, "partial": 2, "not_found": 1, "error": 0}


def http_get(url: str) -> Tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, application/xml;q=0.9, */*;q=0.5"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            return res.status, res.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, ""


# ---------------------------------------------------------------- 文字列の比較

def norm(text: str) -> str:
    """比較用: 全角半角・大文字小文字・記号・空白の違いを消す。"""
    t = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[\W_]+", "", t, flags=re.U)


def _main_title(text: str) -> str:
    return re.split(r"\s*[:：―—]\s*|\s+-\s+|\s*[（(〔]", text or "", maxsplit=1)[0]


def title_score(a: str, b: str) -> float:
    """題名の近さ (0〜1)。副題の有無の違いは許す。"""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    best = SequenceMatcher(None, na, nb).ratio()
    ma, mb = norm(_main_title(a)), norm(_main_title(b))
    if ma and mb:
        best = max(best, SequenceMatcher(None, ma, mb).ratio() * 0.98)
    short, long_ = sorted((na, nb), key=len)
    if len(short) >= (4 if has_cjk(short) else 8) and short in long_:
        best = max(best, 0.92)
    return best


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[぀-ヿ㐀-鿿]", text or ""))


def _name_keys(authors: str) -> List[str]:
    """著者欄から、照合に使う名前のかけら (姓など) を取り出す。"""
    keys = []
    for name in re.split(r"\s*(?:[、,;；/／]|\band\b|&|ほか|他)\s*", authors or ""):
        name = re.sub(r"\(.*?\)|（.*?）|\d{3,4}-?\d{0,4}", "", name).strip()
        if not name:
            continue
        if has_cjk(name):
            if "・" in name or "=" in name or "＝" in name:  # ピーター・F・ドラッカー → ドラッカー
                key = re.split(r"[・=＝]", name)[-1]
            else:  # 日本語の名前は姓が先: 「中島 隆博」→ 中島
                key = name.replace("　", " ").split()[0]
            stripped = re.sub(r"[A-Za-z.．]+", "", key)  # P.F.ドラッカー → ドラッカー
            keys.append(norm(stripped if len(norm(stripped)) >= 2 else key))
        else:
            parts = [p for p in re.split(r"[\s.]+", name) if len(p) > 1]
            if parts:
                keys.append(norm(parts[-1]))
    return [k for k in keys if len(k) >= 2][:4]


def _script(text: str) -> str:
    if re.search(r"[\u3400-\u9fff\u3040-\u309f]", text):
        return "kanji"
    if re.search(r"[\u30a0-\u30ff]", text):
        return "kana"  # カタカナ表記の外国人名
    return "latin"


def author_match(claimed: str, found: List[str]) -> Optional[bool]:
    """著者が一致するか。比べられる著者名がなければ None。

    表記の体系 (漢字／カタカナ／ローマ字) が同じ名前どうしだけを比べる。
    「ドラッカー」と「Drucker, Peter」は比べられないので、一致とも不一致ともしない。
    """
    keys = _name_keys(claimed)
    found_n = [norm(f) for f in found if f]
    compared = False
    for k in keys:
        for f in found_n:
            if _script(k) != _script(f):
                continue
            compared = True
            if k in f or (len(f) >= 2 and f in k):
                return True
    return False if compared else None


def _year(text: Any) -> Optional[int]:
    m = re.search(r"(1[5-9]|20)\d{2}", str(text or ""))
    return int(m.group()) if m else None


# ---------------------------------------------------------------- 照合先

def _q(text: str) -> str:
    return urllib.parse.quote(text, safe="")


def _json(get: Getter, url: str) -> Optional[Any]:
    status, body = get(url)
    if status == 0:
        raise ConnectionError(url)
    if status != 200 or not body:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return None


def _crossref_item(it: Dict[str, Any]) -> Dict[str, Any]:
    authors = ["%s %s" % (a.get("given", ""), a.get("family", "")) if a.get("family") else a.get("name", "") for a in it.get("author", [])]
    year = None
    for key in ("issued", "published-print", "published-online", "created"):
        parts = (it.get(key) or {}).get("date-parts") or [[None]]
        if parts and parts[0] and parts[0][0]:
            year = parts[0][0]
            break
    title = " ".join(it.get("title") or [])
    if it.get("subtitle"):
        title += ": " + " ".join(it["subtitle"])
    title = re.sub(r"<[^>]+>", "", title)  # Crossref の題名に混じる <i> などのタグ
    return {"title": title, "authors": authors, "year": year, "url": "https://doi.org/%s" % it.get("DOI", "") if it.get("DOI") else ""}


def crossref_doi(get: Getter, doi: str) -> List[Dict[str, Any]]:
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi.strip(), flags=re.I)
    data = _json(get, "https://api.crossref.org/works/%s" % _q(doi))
    return [_crossref_item(data["message"])] if data and data.get("message") else []


def crossref_search(get: Getter, title: str, authors: str) -> List[Dict[str, Any]]:
    q = (title + " " + " ".join(_name_keys(authors)[:1])).strip()
    data = _json(get, "https://api.crossref.org/works?rows=5&select=title,subtitle,author,issued,published-print,created,DOI&query.bibliographic=%s" % _q(q))
    return [_crossref_item(it) for it in ((data or {}).get("message") or {}).get("items", [])]


def cinii(get: Getter, title: str, authors: str) -> List[Dict[str, Any]]:
    data = _json(get, "https://cir.nii.ac.jp/opensearch/all?format=json&count=5&title=%s" % _q(title))
    out = []
    for it in (data or {}).get("items", []) or []:
        creators = it.get("dc:creator") or []
        if isinstance(creators, str):
            creators = [creators]
        out.append({"title": it.get("title", ""), "authors": [c if isinstance(c, str) else str(c.get("@value", "")) for c in creators],
                    "year": _year(it.get("prism:publicationDate") or it.get("dc:date")), "url": (it.get("link") or {}).get("@id", it.get("@id", ""))})
    return out


def ndl(get: Getter, title: str, authors: str) -> List[Dict[str, Any]]:
    status, body = get("https://ndlsearch.ndl.go.jp/api/opensearch?cnt=5&title=%s" % _q(title))
    if status == 0:
        raise ConnectionError("ndl")
    if status != 200 or not body:
        return []
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []
    ns = {"dc": "http://purl.org/dc/elements/1.1/", "dcterms": "http://purl.org/dc/terms/"}
    out = []
    for item in root.iter("item"):
        out.append({
            "title": (item.findtext("title") or "").strip(),
            "authors": [(c.text or "").strip() for c in item.findall("dc:creator", ns)] + [(c.text or "").strip() for c in item.findall("author")],
            "year": _year(item.findtext("dcterms:issued", namespaces=ns) or item.findtext("dc:date", namespaces=ns) or item.findtext("pubDate")),
            "url": (item.findtext("link") or "").strip(),
        })
    return out


def openlibrary(get: Getter, title: str, authors: str) -> List[Dict[str, Any]]:
    url = "https://openlibrary.org/search.json?limit=5&fields=title,subtitle,author_name,first_publish_year,key&title=%s" % _q(title)
    keys = _name_keys(authors)
    if keys:
        url += "&author=%s" % _q(keys[0])
    data = _json(get, url)
    out = []
    for d in (data or {}).get("docs", []):
        t = d.get("title", "") + (": " + d["subtitle"] if d.get("subtitle") else "")
        out.append({"title": t, "authors": d.get("author_name") or [], "year": d.get("first_publish_year"),
                    "url": "https://openlibrary.org%s" % d.get("key", "")})
    return out


def openalex(get: Getter, title: str, authors: str) -> List[Dict[str, Any]]:
    data = _json(get, "https://api.openalex.org/works?per-page=5&select=display_name,publication_year,authorships,doi,id&search=%s" % _q(title))
    out = []
    for w in (data or {}).get("results", []):
        out.append({"title": w.get("display_name") or "", "year": w.get("publication_year"),
                    "authors": [((a.get("author") or {}).get("display_name") or "") for a in w.get("authorships", [])],
                    "url": w.get("doi") or w.get("id") or ""})
    return out


SOURCES = {
    "crossref": ("Crossref", crossref_search),
    "cinii": ("CiNii Research", cinii),
    "ndl": ("国立国会図書館サーチ", ndl),
    "openlibrary": ("Open Library", openlibrary),
    "openalex": ("OpenAlex", openalex),
}


def _judge(work: Dict[str, Any], rec: Dict[str, Any]) -> Tuple[str, float, List[str]]:
    score = title_score(work.get("title", ""), rec.get("title", ""))
    am = author_match(work.get("authors", ""), rec.get("authors", []))
    notes = []
    if am is None and _name_keys(work.get("authors", "")) and rec.get("authors"):
        notes.append("著者名の表記が違うため、著者は照合できませんでした")
    if score >= 0.88 and am is not False:
        status = "found"
    elif score >= 0.75 or (score >= 0.88 and am is False):
        status = "partial"
        if score < 0.88:
            notes.append("題名が少し違います")
        if am is False:
            notes.append("著者が一致しません")
    else:
        return "not_found", score, []
    y1, y2 = _year(work.get("year")), _year(rec.get("year"))
    if y1 and y2 and abs(y1 - y2) > 1:
        notes.append("刊行年が違います（記載 %d／データベース %d。版・翻訳・早期公開の違いの可能性）" % (y1, y2))
    return status, score, notes


def verify_work(work: Dict[str, Any], get: Getter = http_get, pause: float = PAUSE) -> Dict[str, Any]:
    """1件の文献を照合する。いちばんよく一致した記録を返す。"""
    title = (work.get("title") or "").strip()
    authors = work.get("authors") or ""
    tried: List[str] = []
    errors: List[str] = []
    best: Dict[str, Any] = {"status": "not_found", "score": 0.0}

    def rank(status: str, score: float, notes: List[str]) -> Tuple[int, int, float]:
        return (STATUS_ORDER[status], 0 if notes else 1, score)  # 同じ判定なら、注記のない記録を優先

    def consider(source: str, recs: List[Dict[str, Any]]) -> None:
        nonlocal best
        for rec in recs:
            status, score, notes = _judge(work, rec)
            if rank(status, score, notes) > rank(best["status"], best["score"], best.get("notes", [])):
                best = {"status": status, "score": round(score, 3), "source": source, "record": rec, "notes": notes}

    def settled() -> bool:
        return best["status"] == "found" and not best.get("notes")

    if work.get("doi"):
        tried.append("Crossref (DOI)")
        try:
            recs = crossref_doi(get, work["doi"])
            consider("Crossref (DOI)", recs)
            if not recs:
                errors.append("DOI %s は Crossref に登録がありません" % work["doi"])
        except ConnectionError:
            errors.append("Crossref に接続できません")
    if title and not settled():
        order = ["cinii", "ndl", "crossref", "openalex"] if has_cjk(title) else ["crossref", "openlibrary", "openalex", "cinii"]
        for key in order:
            name, fn = SOURCES[key]
            tried.append(name)
            try:
                consider(name, fn(get, title, authors))
            except ConnectionError:
                errors.append("%s に接続できません" % name)
            if settled():
                break
            if pause:
                time.sleep(pause)
    if best["status"] == "not_found" and errors and len(errors) >= len(tried):
        best["status"] = "error"
    best["tried"] = tried
    best["errors"] = errors
    return best
