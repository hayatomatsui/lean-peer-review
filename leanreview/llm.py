"""LLM の段階: プロンプトの組み立てと、呼び出し先 (バックエンド)。

バックエンド:
- claude-cli: Claude Code の `claude -p` を使う。Claude のサブスクリプションで動き、API キーは不要。
- manual: プロンプトをファイルに書き出すだけ。別の LLM や Claude Code の対話で JSON を作って置く。
(学会で運用するときは、ここに Anthropic API のバックエンドを足す。)
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import schemas

ROOT = Path(__file__).resolve().parent.parent
PROMPTS = ROOT / "prompts"
RUBRICS = ROOT / "rubrics"
STAGES = ("structure", "argument", "hidden", "prior")
# 段階ごとに使わせる道具。prior (先行研究) だけがウェブ検索を使う。ほかは道具なし。
STAGE_TOOLS = {"prior": ("WebSearch", "WebFetch")}


class LLMError(RuntimeError):
    pass


def venues() -> Dict[str, str]:
    """rubrics/*.md の一覧 (ファイル名 → 1行目の見出し)。"""
    out = {}
    for p in sorted(RUBRICS.glob("*.md")):
        first = p.read_text(encoding="utf-8").strip().splitlines()[0]
        out[p.stem] = first.lstrip("# ").strip()
    return out


def rubric_text(venue: str) -> str:
    path = RUBRICS / ("%s.md" % venue)
    if not path.exists():
        raise LLMError("ルーブリック %s がありません。使えるもの: %s" % (venue, ", ".join(venues())))
    text = path.read_text(encoding="utf-8")
    return re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()


def _fence_paper(text: str) -> str:
    # 論文の中に <paper> タグを書いてデータの枠を抜け出す細工を防ぐ
    return re.sub(r"</?\s*(paper|rubric|arguments|claims)\s*>", lambda m: m.group().replace("<", "＜").replace(">", "＞"), text, flags=re.I)


def build_prompt(stage: str, paper_numbered: str, venue: str, arguments_text: str = "") -> Tuple[str, str, Dict[str, Any]]:
    if stage not in STAGES:
        raise LLMError("段階は %s のどれかです" % "/".join(STAGES))
    schema = schemas.SCHEMAS[stage]
    system = (PROMPTS / "system.md").read_text(encoding="utf-8").strip()
    user = (PROMPTS / ("%s.md" % stage)).read_text(encoding="utf-8")
    user = user.replace("{{RUBRIC}}", rubric_text(venue))
    user = user.replace("{{ARGUMENTS}}", arguments_text)
    user = user.replace("{{CLAIMS}}", _fence_paper(arguments_text) or "（まだありません。論文から読み取ってください）")
    user = user.replace("{{PAPER}}", _fence_paper(paper_numbered))
    user += "\n\n出力は次の JSON スキーマに従う JSON オブジェクト1つだけにしてください:\n```json\n%s\n```\n" % json.dumps(schema, ensure_ascii=False, indent=1)
    return system, user, schema


def extract_json(text: str) -> Any:
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if m:
        text = m.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise LLMError("出力に JSON が見つかりません")
    return json.loads(text[start:end + 1])


class ClaudeCodeBackend:
    """`claude -p` (Claude Code のヘッドレス実行) で LLM を呼ぶ。

    道具は、段階ごとに指定されたもの (STAGE_TOOLS) しか使わせない。既定は道具なし。
    """

    name = "claude-cli"

    def __init__(self, model: Optional[str] = None, effort: Optional[str] = None, timeout: int = 1800, workdir: Optional[Path] = None):
        self.model, self.effort, self.timeout, self.workdir = model, effort, timeout, workdir

    def _call(self, system: str, user: str, schema: Dict[str, Any], tools: Tuple[str, ...] = ()) -> Tuple[Any, Dict[str, Any]]:
        exe = shutil.which("claude")
        if not exe:
            raise LLMError("claude コマンドが見つかりません (Claude Code をインストールしてください)")
        cmd = [exe, "-p", "--system-prompt", system, "--tools", ",".join(tools), "--strict-mcp-config",
               "--setting-sources", "", "--no-session-persistence", "--output-format", "json",
               "--json-schema", json.dumps(schema, ensure_ascii=False)]
        if tools:  # 指定した道具だけを、確認なしで使わせる (それ以外は拒否)
            cmd += ["--allowedTools", ",".join(tools), "--permission-mode", "dontAsk"]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        try:
            proc = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=self.timeout,
                                  cwd=str(self.workdir) if self.workdir else None)
        except subprocess.TimeoutExpired:
            raise LLMError("claude が %d 秒で終わりませんでした" % self.timeout)
        try:
            obj = json.loads(proc.stdout)
        except ValueError:
            raise LLMError("claude の出力を読めません: %s" % (proc.stderr or proc.stdout)[-600:])
        if obj.get("is_error"):
            msg = str(obj.get("result", ""))[:600]
            if obj.get("api_error_status") == 401 or "authenticate" in msg.lower():
                msg += "\n→ ターミナルで `claude auth login` を実行してサインインし直してから、もう一度実行してください。"
            raise LLMError("claude がエラーを返しました: " + msg)
        data = obj.get("structured_output")
        if data is None:
            data = extract_json(obj.get("result", ""))
        meta = {
            "backend": self.name,
            "model": ", ".join(obj.get("modelUsage") or {}) or self.model or "(既定)",
            "duration_ms": obj.get("duration_ms"),
            "usage": obj.get("usage"),
            "cost_usd_equivalent": obj.get("total_cost_usd"),
        }
        if tools:
            meta["tools"] = ", ".join(tools)
        return data, meta

    def complete(self, system: str, user: str, schema: Dict[str, Any], tools: Tuple[str, ...] = ()) -> Tuple[Any, Dict[str, Any]]:
        data, meta = self._call(system, user, schema, tools)
        errors = schemas.validate(schema, data)
        if errors:  # 形が崩れていたら、問題点を添えて1回だけやり直す
            retry = user + "\n\n前回の出力には次の問題がありました。直して出力し直してください:\n- " + "\n- ".join(errors[:20])
            data, meta = self._call(system, retry, schema, tools)
            errors = schemas.validate(schema, data)
            if errors:
                raise LLMError("LLM の出力がスキーマに合いません: " + "; ".join(errors[:10]))
            meta["retried"] = True
        return data, meta


def write_prompt_files(stage: str, system: str, user: str, schema: Dict[str, Any], outdir: Path) -> List[Path]:
    """manual バックエンド用: プロンプトを書き出す。"""
    outdir.mkdir(parents=True, exist_ok=True)
    paths = [outdir / ("%s.system.md" % stage), outdir / ("%s.user.md" % stage), outdir / ("%s.schema.json" % stage)]
    paths[0].write_text(system + "\n", encoding="utf-8")
    paths[1].write_text(user, encoding="utf-8")
    paths[2].write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return paths
