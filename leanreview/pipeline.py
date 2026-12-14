"""査読の実行単位 (run フォルダ) と、Lean による論証チェック。

run フォルダの中身:
  meta.json            論文・会場・日時・各段階の実行記録
  paper.txt            取り出した本文
  paper_numbered.txt   段落番号付きの本文 (LLM に渡すもの)
  safety.json          埋め込まれた指示の検査結果
  structure.json       LLM: 構造チェック
  argument.json        LLM: 論証の形式化
  check.json           Lean と真理値表による検証結果
  hidden.json          LLM: 隠れた前提の候補
  prior.json           LLM: 先行研究との比較 (ウェブ検索を使う)
  prior_check.json     先行研究の実在確認 (文献データベースと照合)
  lean/*.lean          検証に使った Lean ファイル
  report.html          報告書
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import biblio, ingest, logic, schemas
from .llm import build_prompt, rubric_text


def _slug(text: str) -> str:
    s = re.sub(r"[^\w\-]+", "_", text, flags=re.U).strip("_")
    return s[:40] or "paper"


class Run:
    def __init__(self, path: Path):
        self.dir = Path(path)
        if not (self.dir / "meta.json").exists():
            raise FileNotFoundError("%s は査読フォルダではありません (meta.json がない)" % self.dir)

    # --- 読み書き
    def path(self, name: str) -> Path:
        return self.dir / name

    def has(self, stage: str) -> bool:
        return self.path("%s.json" % stage).exists()

    def read_json(self, name: str) -> Any:
        return json.loads(self.path(name).read_text(encoding="utf-8"))

    def write_json(self, name: str, data: Any) -> None:
        self.path(name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @property
    def meta(self) -> Dict[str, Any]:
        return self.read_json("meta.json")

    def update_meta(self, **items: Any) -> None:
        m = self.meta
        m.update(items)
        self.write_json("meta.json", m)

    def log_stage(self, stage: str, info: Dict[str, Any]) -> None:
        m = self.meta
        m.setdefault("stages", {})[stage] = dict(info, finished_at=_now())
        self.write_json("meta.json", m)

    @property
    def paper_text(self) -> str:
        return self.path("paper.txt").read_text(encoding="utf-8")

    @property
    def numbered_text(self) -> str:
        return self.path("paper_numbered.txt").read_text(encoding="utf-8")

    def load_stage(self, stage: str) -> Any:
        """LLM 段階の出力を読み、形を検査する。"""
        data = self.read_json("%s.json" % stage)
        errors = schemas.validate(schemas.SCHEMAS[stage], data)
        if errors:
            raise ValueError("%s.json の形が正しくありません: %s" % (stage, "; ".join(errors[:10])))
        return data

    def prompt(self, stage: str) -> Tuple[str, str, Dict[str, Any]]:
        args_text = describe_invalid(self) if stage == "hidden" else describe_claims(self) if stage == "prior" else ""
        return build_prompt(stage, self.numbered_text, self.meta["venue"], args_text)


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def create_run(paper: Path, venue: str, out_root: Path, title: Optional[str] = None) -> Run:
    rubric_text(venue)  # 会場名の確認
    paper = paper.expanduser().resolve()
    text = ingest.extract_text(paper)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = out_root / ("%s_%s" % (stamp, _slug(title or paper.stem)))
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "paper.txt").write_text(text, encoding="utf-8")
    (run_dir / "paper_numbered.txt").write_text(ingest.number_paragraphs(text), encoding="utf-8")
    meta = {
        "paper_path": str(paper),
        "title": title or paper.stem,
        "venue": venue,
        "created_at": _now(),
        "characters": len(text),
        "lean_version": logic.lean_version(),
        "stages": {},
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    run = Run(run_dir)
    run.write_json("safety.json", {"findings": ingest.injection_scan(text)})
    return run


# ---------------------------------------------------------------- 論証チェック

def _premise_triples(items: List[Dict[str, Any]]) -> List[Tuple[str, logic.Formula, str]]:
    return [(p["id"], logic.parse(p["formula"]), p.get("gloss", "")) for p in items]


def _describe_model(model: Dict[str, bool], glosses: Dict[str, str]) -> str:
    parts = []
    for a in sorted(model):
        parts.append("%s（%s）が%s" % (a, glosses.get(a, ""), "真" if model[a] else "偽"))
    return "、".join(parts)


def _check_argument(run: Run, arg: Dict[str, Any], text_norm: str, hidden: List[Dict[str, Any]]) -> Dict[str, Any]:
    res: Dict[str, Any] = {"id": arg["id"], "title": arg["title"], "errors": [], "caveats": arg.get("caveats", [])}
    glosses = {a["id"]: a["gloss"] for a in arg["atoms"]}
    res["atoms"] = [{"id": a["id"], "gloss": a["gloss"]} for a in arg["atoms"]]
    try:
        for a in glosses:
            logic.check_atom_name(a)
        prem = _premise_triples(arg["premises"])
        concl = logic.parse(arg["conclusion"]["formula"])
    except logic.FormulaError as e:
        res["status"] = "error"
        res["errors"].append("式を読めません: %s" % e)
        return res
    used = set()
    for _, f, _ in prem:
        used |= logic.atoms_of(f)
    used |= logic.atoms_of(concl)
    undeclared = sorted(used - set(glosses))
    if undeclared:
        res["errors"].append("説明のない命題記号があります: %s" % ", ".join(undeclared))

    res["premises"] = [{
        "id": p["id"], "formula": logic.show(f), "gloss": p["gloss"], "quote": p["quote"],
        "quote_found": ingest.quote_found(p["quote"], text_norm),
    } for p, (_, f, _) in zip(arg["premises"], prem)]
    res["conclusion"] = {
        "formula": logic.show(concl), "gloss": arg["conclusion"]["gloss"], "quote": arg["conclusion"]["quote"],
        "quote_found": ingest.quote_found(arg["conclusion"]["quote"], text_norm),
    }
    try:
        an = logic.analyze([(pid, f) for pid, f, _ in prem], concl)
    except logic.FormulaError as e:
        res["status"] = "error"
        res["errors"].append(str(e))
        return res
    res.update({
        "consistent": an.consistent, "valid": an.valid, "redundant": an.redundant,
        "circular": an.circular, "conclusion_tautology": an.conclusion_tautology,
        "countermodel": an.countermodel,
        "countermodel_text": _describe_model(an.countermodel, glosses) if an.countermodel else "",
    })
    stem = re.sub(r"[^A-Za-z0-9_]", "_", arg["id"])
    thm = logic.lean_ident(arg["id"])
    lean_dir = run.path("lean")
    if not an.consistent:
        src = logic.lean_entailment_source(thm + "_inconsistent", an.atoms, glosses, prem, None, arg["title"])
        lean = logic.run_lean(src, lean_dir / ("%s_inconsistent.lean" % stem))
        expected = "inconsistent"
    elif an.valid:
        src = logic.lean_entailment_source(thm + "_valid", an.atoms, glosses, prem, concl, arg["title"])
        lean = logic.run_lean(src, lean_dir / ("%s_valid.lean" % stem))
        expected = "valid"
    else:
        src = logic.lean_countermodel_source(thm + "_countermodel", glosses, prem, concl, an.countermodel, arg["title"])
        lean = logic.run_lean(src, lean_dir / ("%s_countermodel.lean" % stem))
        expected = "invalid"
    lean["source"] = src
    res["lean"] = lean
    res["status"] = expected if lean["ok"] else "lean_disagrees"

    # 隠れた前提の候補を検証
    res["hidden"] = []
    for i, cand in enumerate([c for c in hidden if c["argument_id"] == arg["id"]], 1):
        res["hidden"].append(_check_hidden(run, arg, prem, concl, glosses, cand, i, text_norm))
    return res


def _check_hidden(run: Run, arg: Dict[str, Any], prem, concl, glosses: Dict[str, str],
                  cand: Dict[str, Any], index: int, text_norm: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "formula": cand["formula"], "gloss": cand["gloss"], "rationale": cand["rationale"],
        "quote": cand["quote"], "quote_found": ingest.quote_found(cand["quote"], text_norm) if cand["quote"] else None,
        "new_atoms": cand["new_atoms"], "trivial": False,
    }
    g2 = dict(glosses)
    g2.update({a["id"]: a["gloss"] for a in cand["new_atoms"]})
    try:
        for a in cand["new_atoms"]:
            logic.check_atom_name(a["id"])
        h = logic.parse(cand["formula"])
        out["formula"] = logic.show(h)
        label = "隠れた前提H%d" % index
        prem2 = list(prem) + [(label, h, cand["gloss"])]
        an = logic.analyze([(pid, f) for pid, f, _ in prem2], concl)
        out["trivial"] = logic.analyze([(label, h)], concl).valid
    except logic.FormulaError as e:
        out.update(status="error", error=str(e))
        return out
    stem = "%s_H%d" % (re.sub(r"[^A-Za-z0-9_]", "_", arg["id"]), index)
    thm = logic.lean_ident(stem)
    if not an.consistent:
        src = logic.lean_entailment_source(thm + "_inconsistent", an.atoms, g2, prem2, None, arg["title"])
        expected = "contradicts"
    elif an.valid:
        src = logic.lean_entailment_source(thm + "_valid", an.atoms, g2, prem2, concl, arg["title"])
        expected = "makes_valid"
    else:
        src = logic.lean_countermodel_source(thm + "_countermodel", g2, prem2, concl, an.countermodel, arg["title"])
        expected = "insufficient"
        out["countermodel_text"] = _describe_model(an.countermodel, g2)
    lean = logic.run_lean(src, run.path("lean") / ("%s.lean" % stem))
    lean["source"] = src
    out["lean"] = lean
    out["status"] = expected if lean["ok"] else "lean_disagrees"
    return out


def check(run: Run) -> Dict[str, Any]:
    args = run.load_stage("argument")
    hidden = run.load_stage("hidden")["candidates"] if run.has("hidden") else []
    text_norm = ingest.normalize(run.paper_text)
    results = [_check_argument(run, a, text_norm, hidden) for a in args["arguments"]]
    data = {"checked_at": _now(), "lean_version": logic.lean_version(), "arguments": results}
    run.write_json("check.json", data)
    return data


def describe_invalid(run: Run) -> str:
    """hidden 段階のプロンプトに渡す「妥当でなかった論証」の説明。"""
    if not run.has("check"):
        raise ValueError("先に check を実行してください")
    chk = run.read_json("check.json")
    blocks = []
    for r in chk["arguments"]:
        if r.get("status") != "invalid":
            continue
        lines = ["## %s: %s" % (r["id"], r["title"]), "原子命題:"]
        lines += ["- %s: %s" % (a["id"], a["gloss"]) for a in r["atoms"]]
        lines.append("前提:")
        lines += ["- %s: %s （%s）" % (p["id"], p["formula"], p["gloss"]) for p in r["premises"]]
        lines.append("結論: %s （%s）" % (r["conclusion"]["formula"], r["conclusion"]["gloss"]))
        lines.append("反例: %s のとき、前提はすべて成り立つが結論は成り立たない。" % r["countermodel_text"])
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def invalid_count(run: Run) -> int:
    if not run.has("check"):
        return 0
    return sum(1 for r in run.read_json("check.json")["arguments"] if r.get("status") == "invalid")


# ---------------------------------------------------------------- 先行研究

def describe_claims(run: Run) -> str:
    """prior 段階のプロンプトに渡す、ここまでに読み取った主張 (なければ空)。"""
    lines = []
    if run.has("structure"):
        st = run.read_json("structure.json")
        lines.append("中心的な問い: %s" % st.get("main_question", ""))
        lines.append("中心的な主張: %s" % st.get("main_claim", ""))
    if run.has("argument"):
        for a in run.read_json("argument.json").get("arguments", []):
            lines.append("論証 %s の結論: %s" % (a.get("id", ""), (a.get("conclusion") or {}).get("gloss", "")))
    return "\n".join(lines)


def check_prior(run: Run, get: Optional[biblio.Getter] = None, pause: Optional[float] = None) -> Dict[str, Any]:
    """prior.json の文献を文献データベースと照合し、引用を原文と照合する。"""
    prior = run.load_stage("prior")
    text_norm = ingest.normalize(run.paper_text)
    kwargs: Dict[str, Any] = {}
    if get is not None:
        kwargs["get"] = get
    if pause is not None:
        kwargs["pause"] = pause
    works = []
    for w in prior["works"]:
        out = dict(w)
        out["paper_quote_found"] = ingest.quote_found(w["paper_quote"], text_norm) if w["paper_quote"] else None
        out["verify"] = biblio.verify_work(w, **kwargs)
        works.append(out)
    status = {w["id"]: w["verify"]["status"] for w in works}
    questions = []
    for q in prior["questions_for_author"]:
        ok = bool(q["work_ids"]) and all(status.get(i) in ("found", "partial") for i in q["work_ids"])
        questions.append(dict(q, grounded=ok))
    claims = [dict(c, quote_found=ingest.quote_found(c["quote"], text_norm) if c["quote"] else None) for c in prior["claims"]]
    data = {"checked_at": _now(), "claims": claims, "works": works, "questions": questions,
            "search_queries": prior["search_queries"]}
    run.write_json("prior_check.json", data)
    return data
