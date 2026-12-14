"""報告書 (1ファイルで完結する HTML) を作る。"""
from __future__ import annotations

import html
from pathlib import Path
from typing import Any, Dict, List, Optional

from .llm import venues
from .pipeline import Run

STATUS = {
    "valid": ("妥当", "Lean で証明済み: 書かれた前提から結論が導けます", "ok"),
    "invalid": ("飛躍あり", "Lean で反例を確認: 書かれた前提だけでは結論が導けません", "warn"),
    "inconsistent": ("前提が矛盾", "Lean で証明済み: 前提どうしが両立しません", "bad"),
    "lean_disagrees": ("要確認", "Lean の検証が通りませんでした（下の出力を確認してください）", "bad"),
    "error": ("形式化に誤り", "式を読めませんでした", "muted"),
}
HIDDEN_STATUS = {
    "makes_valid": ("加えると妥当", "Lean で証明済み", "ok"),
    "insufficient": ("まだ飛躍が残る", "Lean で反例を確認", "warn"),
    "contradicts": ("既存の前提と矛盾", "Lean で証明済み", "bad"),
    "lean_disagrees": ("要確認", "Lean の検証が通りませんでした", "bad"),
    "error": ("式に誤り", "", "muted"),
}
RATING_CLASS = {"十分": "ok", "一部不足": "warn", "不足": "bad", "判断できない": "muted"}
NOVELTY_CLASS = {"新しさが明確": "ok", "違いの説明が要る": "warn", "すでに述べられている可能性": "bad", "判断できない": "muted"}
RELATION_CLASS = {"同じ主張": "warn", "反対・緊張": "warn", "支持・補強": "ok", "方法の先例": "muted", "背景": "muted"}
VERIFY_STATUS = {
    "found": ("実在を確認", "ok"),
    "partial": ("一部一致", "warn"),
    "not_found": ("見つからない", "bad"),
    "error": ("確認できず", "muted"),
}

CSS = """
:root{--ink:#1d2330;--sub:#5b6475;--line:#e3e6ec;--bg:#f7f8fa;--ok:#1f7a4d;--okbg:#e6f4ec;--warn:#9a5b00;--warnbg:#fdf1dc;--bad:#b3261e;--badbg:#fbe7e5;--muted:#5b6475;--mutedbg:#eef0f3;--accent:#2f4b7c}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.8 "Hiragino Sans","Hiragino Kaku Gothic ProN","Noto Sans JP",system-ui,sans-serif}
main{max-width:980px;margin:0 auto;padding:40px 24px 80px}
h1{font-size:26px;line-height:1.4;margin:0 0 6px}
h2{font-size:19px;margin:44px 0 14px;padding-bottom:6px;border-bottom:2px solid var(--ink)}
h3{font-size:16px;margin:0 0 8px}
.meta{color:var(--sub);font-size:13px}
.card{background:#fff;border:1px solid var(--line);border-radius:10px;padding:18px 20px;margin:14px 0}
.note{background:#fff;border-left:4px solid var(--accent);padding:14px 18px;border-radius:6px;margin:20px 0}
.note ul{margin:6px 0 0;padding-left:20px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:16px 0}
.stat{background:#fff;border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.stat b{display:block;font-size:24px;line-height:1.3}
.stat span{color:var(--sub);font-size:13px}
.badge{display:inline-block;font-size:12.5px;font-weight:600;padding:2px 10px;border-radius:999px;white-space:nowrap}
.ok{color:var(--ok);background:var(--okbg)}.warn{color:var(--warn);background:var(--warnbg)}.bad{color:var(--bad);background:var(--badbg)}.muted{color:var(--muted);background:var(--mutedbg)}
table{width:100%;border-collapse:collapse;background:#fff;font-size:14px}
th,td{border:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}
th{background:#f0f2f5;font-weight:600;white-space:nowrap}
code,.f{font-family:"SFMono-Regular",Menlo,Consolas,monospace;font-size:13.5px}
.f{white-space:nowrap}
blockquote{margin:6px 0;padding:4px 12px;border-left:3px solid var(--line);color:#3a4150;font-size:14px}
.q-ok{color:var(--ok);font-size:12px}.q-ng{color:var(--bad);font-size:12px;font-weight:600}
details{margin-top:10px}
summary{cursor:pointer;color:var(--accent);font-size:13.5px}
pre{background:#11151c;color:#e6e9ef;padding:14px;border-radius:8px;overflow:auto;font-size:12.5px;line-height:1.55}
.box{display:inline-block;width:13px;height:13px;border:1.5px solid var(--sub);border-radius:2px;margin:0 4px 0 0;vertical-align:-2px}
ol,ul{padding-left:22px}
.small{font-size:13px;color:var(--sub)}
@media print{body{background:#fff}main{padding:0}.card,.stat{break-inside:avoid}details{display:none}}
"""


def _e(text: Any) -> str:
    return html.escape("" if text is None else str(text))


def _badge(label: str, cls: str) -> str:
    return '<span class="badge %s">%s</span>' % (cls, _e(label))


def _quote(quote: str, found: Optional[bool]) -> str:
    if not quote:
        return '<span class="small">（引用なし）</span>'
    mark = ""
    if found is True:
        mark = '<div class="q-ok">✓ 原文と一致</div>'
    elif found is False:
        mark = '<div class="q-ng">✗ 原文に見つかりません（要確認）</div>'
    return "<blockquote>%s</blockquote>%s" % (_e(quote), mark)


def _lean_details(lean: Optional[Dict[str, Any]], label: str = "Lean のコード") -> str:
    if not lean:
        return ""
    out = "<details><summary>%s</summary><pre>%s</pre>" % (_e(label), _e(lean.get("source", "")))
    if lean.get("output"):
        out += "<div class=\"small\">Lean の出力:</div><pre>%s</pre>" % _e(lean["output"])
    return out + "</details>"


def _argument_card(r: Dict[str, Any]) -> str:
    label, desc, cls = STATUS.get(r.get("status", "error"), STATUS["error"])
    parts = ['<div class="card">']
    parts.append('<h3>%s %s　%s</h3>' % (_e(r["id"]), _e(r["title"]), _badge(label, cls)))
    parts.append('<div class="small">%s</div>' % _e(desc))
    for err in r.get("errors", []):
        parts.append('<p class="q-ng">%s</p>' % _e(err))
    if r.get("atoms"):
        parts.append("<p><b>命題記号</b></p><table><tr><th>記号</th><th>意味</th></tr>")
        parts += ["<tr><td class=\"f\">%s</td><td>%s</td></tr>" % (_e(a["id"]), _e(a["gloss"])) for a in r["atoms"]]
        parts.append("</table>")
    if r.get("premises") is not None:
        parts.append("<p><b>前提と結論</b></p><table><tr><th></th><th>式</th><th>内容</th><th>原文</th></tr>")
        for p in r["premises"]:
            parts.append("<tr><td>%s</td><td class=\"f\">%s</td><td>%s</td><td>%s</td></tr>" % (
                _e(p["id"]), _e(p["formula"]), _e(p["gloss"]), _quote(p["quote"], p["quote_found"])))
        c = r["conclusion"]
        parts.append("<tr><td style=\"white-space:nowrap\"><b>結論</b></td><td class=\"f\"><b>%s</b></td><td><b>%s</b></td><td>%s</td></tr></table>" % (
            _e(c["formula"]), _e(c["gloss"]), _quote(c["quote"], c["quote_found"])))
    findings = []
    if r.get("status") == "invalid" and r.get("countermodel_text"):
        findings.append("<b>反例</b>: %s のとき、前提はすべて成り立つのに結論は成り立ちません。結論を導くには、何かもう一つ前提が要ります。" % _e(r["countermodel_text"]))
    if r.get("status") == "inconsistent":
        findings.append("<b>前提の矛盾</b>: 前提をすべて同時に真にすることはできません。矛盾した前提からはどんな結論でも導けてしまうので、まず前提を見直す必要があります。")
    if r.get("redundant"):
        findings.append("<b>なくても成り立つ前提</b>: %s。結論を導くのに論理的には使われていません（修辞上の役割はありえます）。" % _e("、".join(r["redundant"])))
    if r.get("circular"):
        findings.append("<b>循環の疑い</b>: %s は結論と同じ形です。結論を前提に含めていないか確認してください。" % _e("、".join(r["circular"])))
    if r.get("conclusion_tautology"):
        findings.append("<b>注意</b>: この形式化では結論が前提なしに常に成り立ちます。形式化が粗すぎる可能性があります。")
    if findings:
        parts.append("<ul>%s</ul>" % "".join("<li>%s</li>" % f for f in findings))
    if r.get("caveats"):
        parts.append("<p><b>形式化で失われたもの・解釈の分かれ目</b>（著者による確認が必要）</p><ul>%s</ul>" % "".join("<li>%s</li>" % _e(c) for c in r["caveats"]))
    parts.append(_lean_details(r.get("lean")))
    for i, h in enumerate(r.get("hidden", []), 1):
        hl, hd, hc = HIDDEN_STATUS.get(h.get("status", "error"), HIDDEN_STATUS["error"])
        parts.append('<div class="card" style="background:#fbfbfc"><h3>隠れた前提の候補 H%d　%s</h3>' % (i, _badge(hl, hc)))
        parts.append('<p class="f">%s</p><p>%s</p>' % (_e(h["formula"]), _e(h["gloss"])))
        if h.get("new_atoms"):
            parts.append('<p class="small">新しい命題記号: %s</p>' % _e("、".join("%s（%s）" % (a["id"], a["gloss"]) for a in h["new_atoms"])))
        parts.append('<p class="small">%s</p>' % _e(hd))
        if h.get("trivial"):
            parts.append('<p class="q-ng">注意: この前提だけで結論が出てしまいます。論証を補うというより、結論を言い換えている可能性があります。</p>')
        if h.get("countermodel_text"):
            parts.append('<p class="small">残る反例: %s</p>' % _e(h["countermodel_text"]))
        parts.append("<p><b>なぜ著者がこれを前提していると考えられるか</b><br>%s</p>" % _e(h["rationale"]))
        if h.get("quote"):
            parts.append(_quote(h["quote"], h.get("quote_found")))
        if h.get("error"):
            parts.append('<p class="q-ng">%s</p>' % _e(h["error"]))
        parts.append(_lean_details(h.get("lean")))
        parts.append("</div>")
    parts.append("</div>")
    return "".join(parts)


def _commitment_table(check: Dict[str, Any]) -> str:
    rows = []
    for r in check["arguments"]:
        for p in r.get("premises", []) or []:
            rows.append((r["id"], p["id"], p["gloss"], p["formula"], "論文に明示"))
        for i, h in enumerate(r.get("hidden", []), 1):
            if h.get("status") == "makes_valid":
                rows.append((r["id"], "H%d" % i, h["gloss"], h["formula"], "隠れた前提（候補）"))
    if not rows:
        return "<p class=\"small\">表にできる前提がありません。</p>"
    out = ["<table><tr><th>論証</th><th></th><th>前提</th><th>種別</th><th>著者の応答</th><th>備考</th></tr>"]
    for arg_id, pid, gloss, formula, kind in rows:
        out.append("<tr><td>%s</td><td>%s</td><td>%s<div class=\"small f\">%s</div></td><td>%s</td>"
                   "<td style=\"white-space:nowrap\"><span class=\"box\"></span>引き受ける<br><span class=\"box\"></span>修正する<br><span class=\"box\"></span>結論を弱める</td><td style=\"min-width:120px\"></td></tr>"
                   % (_e(arg_id), _e(pid), _e(gloss), _e(formula), _e(kind)))
    out.append("</table>")
    return "".join(out)


def _citation(w: Dict[str, Any]) -> str:
    year = "（%s）" % _e(w["year"]) if w.get("year") else ""
    title = "『%s』" % _e(w["title"]) if w.get("title") else ""
    if w.get("url"):
        title = '<a href="%s" target="_blank" rel="noopener noreferrer">%s</a>' % (_e(w["url"]), title)
    out = "%s%s%s" % (_e(w.get("authors", "")), year, title)
    if w.get("container"):
        out += '<div class="small">%s</div>' % _e(w["container"])
    return out


def _short_cite(w: Dict[str, Any]) -> str:
    return "%s（%s）『%s』" % (w.get("authors", ""), w.get("year", "") or "年不明", w.get("title", ""))


def _verify_cell(v: Dict[str, Any]) -> str:
    label, cls = VERIFY_STATUS.get(v.get("status", "error"), VERIFY_STATUS["error"])
    out = [_badge(label, cls)]
    rec = v.get("record") or {}
    if v.get("source"):
        src = _e(v["source"])
        if rec.get("url"):
            src = '<a href="%s" target="_blank" rel="noopener noreferrer">%s</a>' % (_e(rec["url"]), src)
        out.append('<div class="small">照合先: %s</div>' % src)
    if v.get("status") == "partial" and rec.get("title"):
        out.append('<div class="small">データベースの記録: %s（%s）</div>' % (_e(rec["title"]), _e(rec.get("year") or "年不明")))
    for n in v.get("notes", []) + v.get("errors", []):
        out.append('<div class="small">%s</div>' % _e(n))
    if v.get("status") in ("not_found", "error") and v.get("tried"):
        out.append('<div class="small">調べた先: %s</div>' % _e("、".join(v["tried"])))
    return "".join(out)


def _prior_section(prior: Optional[Dict[str, Any]], error: Optional[str]) -> str:
    o = ['<p class="small">論文の主張について、LLM がウェブ検索で先行研究を探し、見つかった文献が本当に存在するかを、文献データベース（CiNii Research・国立国会図書館サーチ・Crossref・Open Library・OpenAlex）で機械的に確かめました。'
         '確かめたのは<b>文献が存在すること</b>までです。文献が何を述べているかの要約は LLM の読みなので、使う前に原典で確かめてください。</p>']
    if error:
        o.append('<p class="q-ng">先行研究の段階は失敗しました: %s</p>' % _e(error))
    if not prior:
        if not error:
            o.append('<p class="small">先行研究との比較は実行されていません。</p>')
        return "".join(o)
    if prior["claims"]:
        o.append("<p><b>論文の主張と、新しさの見立て</b></p><table><tr><th></th><th>主張</th><th>見立て</th><th>理由</th><th>原文</th></tr>")
        for c in prior["claims"]:
            o.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                _e(c["id"]), _e(c["claim"]), _badge(c["novelty"], NOVELTY_CLASS.get(c["novelty"], "muted")),
                _e(c["comment"]), _quote(c["quote"], c.get("quote_found"))))
        o.append("</table>")
    good = [w for w in prior["works"] if w["verify"]["status"] in ("found", "partial")]
    bad = [w for w in prior["works"] if w["verify"]["status"] not in ("found", "partial")]
    if good:
        o.append("<p><b>実在を確かめた先行研究</b></p><table><tr><th></th><th>文献</th><th>関係</th><th>何を述べ、論文とどう関わるか（LLM の読み）</th><th>論文での言及</th><th>実在の確認</th></tr>")
        for w in good:
            if w.get("paper_quote"):
                mention = _quote(w["paper_quote"], w.get("paper_quote_found"))
            else:
                mention = '<span class="small">言及なし</span>'
            o.append("<tr><td>%s<div class=\"small\">%s</div></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                _e(w["id"]), _e("、".join(w["claim_ids"])), _citation(w),
                _badge(w["relation"], RELATION_CLASS.get(w["relation"], "muted")), _e(w["relevance"]), mention, _verify_cell(w["verify"])))
        o.append("</table>")
    if bad:
        o.append('<div class="card" style="border-color:#f1c4bf"><b>実在を確かめられなかった文献</b>'
                 '<p class="small">文献データベースで見つかりませんでした。LLM が作り出した文献である可能性があります。題名の表記の違いや、データベースに載っていない文献のこともあるので、使う前に必ず原典を探して確かめてください。これらの文献に基づく問いは「著者への問い」に載せていません。</p><ul>')
        for w in bad:
            o.append("<li>%s %s<div class=\"small\">%s</div>%s</li>" % (_e(w["id"]), _citation(w), _e(w["relevance"]), _verify_cell(w["verify"])))
        o.append("</ul></div>")
    if prior.get("search_queries"):
        o.append('<details><summary>LLM が使った検索語</summary><ul>%s</ul></details>' % "".join("<li>%s</li>" % _e(q) for q in prior["search_queries"]))
    return "".join(o)


def build(run: Run) -> str:
    meta = run.meta
    structure = run.load_stage("structure") if run.has("structure") else None
    check = run.read_json("check.json") if run.has("check") else {"arguments": []}
    safety = run.read_json("safety.json") if run.path("safety.json").exists() else {"findings": []}
    venue_name = venues().get(meta["venue"], meta["venue"])

    args = check["arguments"]
    count = {k: sum(1 for r in args if r.get("status") == k) for k in STATUS}
    quotes = [p["quote_found"] for r in args for p in (r.get("premises") or [])] + [r["conclusion"]["quote_found"] for r in args if r.get("conclusion")]
    crit = structure["criteria"] if structure else []
    hidden_ok = sum(1 for r in args for h in r.get("hidden", []) if h.get("status") == "makes_valid")
    prior = run.read_json("prior_check.json") if run.path("prior_check.json").exists() else None
    prior_error = meta.get("prior_error")
    sec = [0]

    def h2(title: str) -> str:
        sec[0] += 1
        return "<h2>%d. %s</h2>" % (sec[0], title)

    o: List[str] = []
    o.append("<!DOCTYPE html><html lang=\"ja\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">")
    o.append("<title>査読支援レポート｜%s</title><style>%s</style></head><body><main>" % (_e(meta["title"]), CSS))
    o.append("<div class=\"meta\">査読支援レポート（Lean 4 + LLM）</div><h1>%s</h1>" % _e(meta["title"]))
    o.append("<div class=\"meta\">評価観点: %s ／ 作成: %s ／ %s ／ 本文 %s 字</div>" % (
        _e(venue_name), _e(meta.get("created_at", "")), _e(check.get("lean_version", meta.get("lean_version", ""))), _e(meta.get("characters", ""))))

    o.append("<div class=\"note\"><b>このレポートの読み方</b><ul>"
             "<li>これは論文の<b>欠陥を見つけるための道具</b>です。論文の価値を保証するものではありません。</li>"
             "<li>「Lean で証明済み」は、<b>書かれた前提から結論が導けるか（導けないか）</b>が機械的に確かめられたという意味です。前提そのものが正しいかは別の問題です。</li>"
             "<li>論文の文章を論理式に直した部分（形式化）が著者の意図と合っているかは、<b>人間が確認</b>してください。ここがいちばん間違いやすい箇所です。</li>"
             "<li>要約・構造の評価・隠れた前提の候補・先行研究の要約は LLM の読みです。採否は人間の査読者と編集委員会が決めます。</li>"
             "<li>先行研究は、LLM がウェブで探した文献のうち、文献データベースで<b>実在を確かめられたもの</b>だけを根拠に使っています。</li></ul></div>")

    o.append("<div class=\"grid\">")
    o.append("<div class=\"stat\"><b>%d</b><span>形式化した論証</span></div>" % len(args))
    o.append("<div class=\"stat\"><b>%d ／ %d ／ %d</b><span>妥当 ／ 飛躍あり ／ 前提が矛盾</span></div>" % (count["valid"], count["invalid"], count["inconsistent"]))
    o.append("<div class=\"stat\"><b>%d</b><span>Lean で確かめた隠れた前提の候補</span></div>" % hidden_ok)
    o.append("<div class=\"stat\"><b>%d ／ %d</b><span>原文と一致した引用</span></div>" % (sum(1 for q in quotes if q), len(quotes)))
    if prior:
        found = sum(1 for w in prior["works"] if w["verify"]["status"] in ("found", "partial"))
        o.append("<div class=\"stat\"><b>%d ／ %d</b><span>実在を確かめた先行研究</span></div>" % (found, len(prior["works"])))
    o.append("<div class=\"stat\"><b>%s</b><span>埋め込まれた指示の検査</span></div>" % ("要確認 %d 件" % len(safety["findings"]) if safety["findings"] else "問題なし"))
    o.append("</div>")

    if structure:
        o.append(h2("論文の要旨") + "<div class=\"card\">")
        o.append("<p><b>中心的な問い</b><br>%s</p><p><b>中心的な主張</b><br>%s</p><p><b>要約</b><br>%s</p></div>" % (
            _e(structure["main_question"]), _e(structure["main_claim"]), _e(structure["summary"])))
        o.append(h2("構造チェック") + "<table><tr><th>観点</th><th>判定</th><th>理由と提案</th><th>根拠となる原文</th></tr>")
        norm_text = None
        from . import ingest
        norm_text = ingest.normalize(run.paper_text)
        for c in crit:
            found = ingest.quote_found(c["quote"], norm_text) if c["quote"] else None
            o.append("<tr><td><b>%s</b></td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                _e(c["name"]), _badge(c["rating"], RATING_CLASS.get(c["rating"], "muted")), _e(c["comment"]), _quote(c["quote"], found)))
        o.append("</table>")

    o.append(h2("論証チェック（Lean 4）"))
    o.append("<p class=\"small\">論文の中心的な論証を命題論理に直し、Lean 4 で検証しました。妥当なら証明を、飛躍があれば反例を、Lean が機械的に確かめています。</p>")
    if not args:
        o.append("<p class=\"small\">論証チェックはまだ実行されていません。</p>")
    o += [_argument_card(r) for r in args]

    if prior or prior_error or "prior" in meta.get("stages", {}):
        o.append(h2("先行研究との比較"))
        o.append(_prior_section(prior, prior_error))

    o.append(h2("前提引き受け表"))
    o.append("<p class=\"small\">結論を支える前提を、著者が自分の名前で引き受けるかどうかを記入する表です。隠れた前提の候補は、Lean で「加えると論証が妥当になる」と確かめられたものだけを載せています。</p>")
    o.append(_commitment_table(check))

    grounded = [q for q in (prior or {}).get("questions", []) if q.get("grounded")]
    if structure or grounded:
        o.append(h2("著者への問い"))
    if structure:
        o.append("<div class=\"card\"><ol>%s</ol></div>" % "".join("<li>%s</li>" % _e(q) for q in structure["questions_for_author"]))
    if prior:
        works = {w["id"]: w for w in prior["works"]}
        o.append("<div class=\"card\"><b>先行研究についての問い</b>")
        if grounded:
            o.append("<ol>")
            for q in grounded:
                basis = "、".join(_short_cite(works[i]) for i in q["work_ids"] if i in works)
                o.append("<li>%s<div class=\"small\">根拠: %s</div></li>" % (_e(q["question"]), _e(basis)))
            o.append("</ol>")
        else:
            o.append("<p class=\"small\">実在を確かめられた文献に基づく問いはありません。</p>")
        dropped = len(prior.get("questions", [])) - len(grounded)
        if dropped:
            o.append("<p class=\"small\">実在を確かめられなかった文献に基づく問い %d 件は載せていません。</p>" % dropped)
        o.append("</div>")
    if structure:
        o.append("<div class=\"card\"><b>懸念点</b><ol>%s</ol><b>優れている点</b><ul>%s</ul></div>" % (
            "".join("<li>%s</li>" % _e(q) for q in structure["concerns"]),
            "".join("<li>%s</li>" % _e(q) for q in structure["strengths"])))

    o.append(h2("入力の安全確認") + "<div class=\"card\">")
    o.append("<p class=\"small\">論文の中に、AI や査読者に向けた隠し指示（例: 「高く評価せよ」）が埋め込まれていないかを調べました。見つかったものは不正とは限りません。人が文脈を確認してください。</p>")
    items = [(f["kind"], f["context"]) for f in safety["findings"]]
    if structure:
        items += [("LLM が報告した文言", s) for s in structure["instructions_found_in_paper"]]
    if items:
        o.append("<ul>%s</ul>" % "".join("<li><b>%s</b>: %s</li>" % (_e(k), _e(c)) for k, c in items))
    else:
        o.append("<p>見つかりませんでした。</p>")
    o.append("</div>")

    o.append("<h2>付録: 実行の記録</h2><table><tr><th>段階</th><th>実行</th><th>終了</th></tr>")
    logged = meta.get("stages", {})
    for stage, info in logged.items():
        detail = "、".join("%s: %s" % (k, v) for k, v in info.items() if k in ("backend", "model", "effort", "tools", "retried"))
        o.append("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (_e(stage), _e(detail), _e(info.get("finished_at", ""))))
    for stage in ("structure", "argument", "hidden", "prior"):
        if run.has(stage) and stage not in logged:
            o.append("<tr><td>%s</td><td>manual（書き出したプロンプトに従い、手動または対話で作成）</td><td></td></tr>" % _e(stage))
    if check.get("checked_at"):
        o.append("<tr><td>check</td><td>Lean 4 + 真理値表</td><td>%s</td></tr>" % _e(check["checked_at"]))
    if prior:
        o.append("<tr><td>prior check</td><td>文献データベースで実在確認（CiNii Research・国立国会図書館サーチ・Crossref・Open Library・OpenAlex）</td><td>%s</td></tr>" % _e(prior["checked_at"]))
    # 報告書は人に渡すものなので、手元のフォルダ構成 (ユーザ名など) が出ないようファイル名だけを書く
    o.append("</table><p class=\"small\">論文ファイル: %s</p>" % _e(Path(meta.get("paper_path", "")).name))
    o.append("</main></body></html>")
    html_text = "".join(o)
    run.path("report.html").write_text(html_text, encoding="utf-8")
    return str(run.path("report.html"))
