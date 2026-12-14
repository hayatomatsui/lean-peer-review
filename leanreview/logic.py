"""命題論理: 構文解析・真理値表による分析・Lean 4 コード生成と実行。

論文から取り出した論証 (前提と結論) を命題論理の式で受け取り、

- 真理値表で「妥当か」「反例」「前提どうしの矛盾」「なくても成り立つ前提」を調べ、
- 同じ結論を Lean 4 に証明させる (妥当でない場合は反例を Lean に確認させる)。

真理値表と Lean の二つが独立に同じ答えを出したときだけ「検証済み」とする。
Lean は Mathlib なしのコア言語だけで動く。
"""
from __future__ import annotations

import itertools
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

MAX_ATOMS = 8  # 1つの論証で使える命題記号の上限 (Lean の場合分けが 2^n 通りになるため)

# Lean の予約語や、生成コードで使う名前と衝突する記号名は使わせない
RESERVED = {
    "True", "False", "Prop", "Type", "Sort", "fun", "by", "theorem", "example", "have",
    "show", "from", "at", "with", "if", "then", "else", "do", "let", "in", "match", "end",
    "def", "open", "variable", "section", "namespace", "where", "and", "or", "not", "Not",
    "And", "Or", "Iff", "decide", "simp", "simp_all", "intro", "exact", "calc", "sorry",
    "instance", "structure", "class", "private", "protected", "noncomputable", "universe",
}
RESERVED_PREFIXES = ("hc_", "hp_", "hh_")


@dataclass(frozen=True)
class Atom:
    name: str


@dataclass(frozen=True)
class Not:
    arg: "Formula"


@dataclass(frozen=True)
class Bin:
    op: str  # "and" | "or" | "imp" | "iff"
    left: "Formula"
    right: "Formula"


Formula = Union[Atom, Not, Bin]


class FormulaError(ValueError):
    """式が読めない・規則に反するときのエラー (メッセージは日本語)。"""


# ---------------------------------------------------------------- 構文解析

_TOKENS = [
    ("WS", r"\s+"),
    ("IFF", r"↔|<->|<=>"),
    ("IMP", r"→|->|=>"),
    ("AND", r"∧|&&|&|/\\"),
    ("OR", r"∨|\|\||\||\\/"),
    ("NOT", r"¬|~|!"),
    ("LP", r"[(（]"),
    ("RP", r"[)）]"),
    ("ATOM", r"[A-Za-z][A-Za-z0-9_]*"),
]
_TOKEN_RE = re.compile("|".join("(?P<%s>%s)" % (n, p) for n, p in _TOKENS))


def check_atom_name(name: str) -> None:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
        raise FormulaError("命題記号は英字で始まる英数字にしてください: %r" % name)
    if name in RESERVED or name.startswith(RESERVED_PREFIXES):
        raise FormulaError("命題記号 %r は予約語と重なるので使えません" % name)


def _tokenize(src: str) -> List[Tuple[str, str]]:
    pos, out = 0, []
    while pos < len(src):
        m = _TOKEN_RE.match(src, pos)
        if not m:
            raise FormulaError("解釈できない文字があります: %r" % src[pos:pos + 12])
        if m.lastgroup != "WS":
            out.append((m.lastgroup, m.group()))
        pos = m.end()
    return out


class _Parser:
    def __init__(self, tokens: List[Tuple[str, str]]):
        self.t = tokens
        self.i = 0

    def _peek(self) -> Optional[str]:
        return self.t[self.i][0] if self.i < len(self.t) else None

    def parse(self) -> Formula:
        if not self.t:
            raise FormulaError("式が空です")
        f = self._iff()
        if self.i != len(self.t):
            raise FormulaError("式の終わりに余分な記号があります: %r" % self.t[self.i][1])
        return f

    def _iff(self) -> Formula:
        left = self._imp()
        if self._peek() == "IFF":
            self.i += 1
            right = self._imp()
            if self._peek() == "IFF":
                raise FormulaError("↔ を続けて使うときは括弧で区切ってください")
            return Bin("iff", left, right)
        return left

    def _imp(self) -> Formula:  # 右結合
        left = self._or()
        if self._peek() == "IMP":
            self.i += 1
            return Bin("imp", left, self._imp())
        return left

    def _or(self) -> Formula:
        f = self._and()
        while self._peek() == "OR":
            self.i += 1
            f = Bin("or", f, self._and())
        return f

    def _and(self) -> Formula:
        f = self._unary()
        while self._peek() == "AND":
            self.i += 1
            f = Bin("and", f, self._unary())
        return f

    def _unary(self) -> Formula:
        kind = self._peek()
        if kind == "NOT":
            self.i += 1
            return Not(self._unary())
        if kind == "LP":
            self.i += 1
            f = self._iff()
            if self._peek() != "RP":
                raise FormulaError("閉じ括弧が足りません")
            self.i += 1
            return f
        if kind == "ATOM":
            name = self.t[self.i][1]
            self.i += 1
            check_atom_name(name)
            return Atom(name)
        if kind is None:
            raise FormulaError("式が途中で終わっています")
        raise FormulaError("命題記号か括弧が必要な位置に %r があります" % self.t[self.i][1])


def parse(src: str) -> Formula:
    """'A ∧ B → ¬C' のような式を構文木にする。ASCII 記法 (& | -> <-> ~) も使える。"""
    return _Parser(_tokenize(src)).parse()


# ---------------------------------------------------------------- 意味と表示

def atoms_of(f: Formula) -> set:
    if isinstance(f, Atom):
        return {f.name}
    if isinstance(f, Not):
        return atoms_of(f.arg)
    return atoms_of(f.left) | atoms_of(f.right)


def evaluate(f: Formula, env: Dict[str, bool]) -> bool:
    if isinstance(f, Atom):
        return env[f.name]
    if isinstance(f, Not):
        return not evaluate(f.arg, env)
    a, b = evaluate(f.left, env), evaluate(f.right, env)
    if f.op == "and":
        return a and b
    if f.op == "or":
        return a or b
    if f.op == "imp":
        return (not a) or b
    return a == b  # iff


_SYM = {"and": "∧", "or": "∨", "imp": "→", "iff": "↔"}
_PREC = {"iff": 1, "imp": 2, "or": 3, "and": 4}


def _prec(f: Formula) -> int:
    if isinstance(f, Atom):
        return 6
    if isinstance(f, Not):
        return 5
    return _PREC[f.op]


def show(f: Formula) -> str:
    """人が読むための表示 (必要な括弧だけ付ける)。"""
    if isinstance(f, Atom):
        return f.name
    if isinstance(f, Not):
        inner = show(f.arg)
        return "¬" + (inner if _prec(f.arg) >= 5 else "(%s)" % inner)
    p = _PREC[f.op]
    left, right = show(f.left), show(f.right)
    if f.op == "imp":  # 右結合
        need_l, need_r = _prec(f.left) <= p, _prec(f.right) < p
    elif f.op == "iff":
        need_l, need_r = _prec(f.left) <= p, _prec(f.right) <= p
    else:  # 左結合
        need_l, need_r = _prec(f.left) < p, _prec(f.right) <= p
    if need_l:
        left = "(%s)" % left
    if need_r:
        right = "(%s)" % right
    return "%s %s %s" % (left, _SYM[f.op], right)


def to_lean(f: Formula, subst: Optional[Dict[str, bool]] = None) -> str:
    """Lean 4 の式 (常に括弧付き)。subst を渡すと命題記号を True/False に置き換える。"""
    if isinstance(f, Atom):
        if subst is not None:
            return "True" if subst[f.name] else "False"
        return f.name
    if isinstance(f, Not):
        return "¬" + to_lean(f.arg, subst)
    return "(%s %s %s)" % (to_lean(f.left, subst), _SYM[f.op], to_lean(f.right, subst))


# ---------------------------------------------------------------- 真理値表による分析

@dataclass
class Analysis:
    atoms: List[str]
    consistent: bool                       # 前提をすべて同時に満たす割り当てがあるか
    valid: bool                            # 前提がすべて真なら結論も必ず真か
    countermodel: Optional[Dict[str, bool]]  # 前提が真で結論が偽になる割り当て
    redundant: List[str] = field(default_factory=list)  # 取り除いても妥当なままの前提
    circular: List[str] = field(default_factory=list)   # 結論と同じ形の前提 (循環)
    conclusion_tautology: bool = False     # 結論が前提なしに常に真


def _rows(names: Sequence[str]):
    for values in itertools.product([True, False], repeat=len(names)):
        yield dict(zip(names, values))


def _valid(premises: Sequence[Formula], conclusion: Formula, names: Sequence[str]) -> Tuple[bool, Optional[Dict[str, bool]]]:
    for env in _rows(names):
        if all(evaluate(p, env) for p in premises) and not evaluate(conclusion, env):
            return False, env
    return True, None


def collect_atoms(formulas: Sequence[Formula]) -> List[str]:
    names = set()
    for f in formulas:
        names |= atoms_of(f)
    if len(names) > MAX_ATOMS:
        raise FormulaError("命題記号が %d 個あります。1つの論証は %d 個までにしてください" % (len(names), MAX_ATOMS))
    return sorted(names)


def analyze(premises: Sequence[Tuple[str, Formula]], conclusion: Formula) -> Analysis:
    forms = [f for _, f in premises]
    names = collect_atoms(forms + [conclusion])
    consistent = any(all(evaluate(p, env) for p in forms) for env in _rows(names))
    valid, counter = _valid(forms, conclusion, names)
    result = Analysis(atoms=names, consistent=consistent, valid=valid, countermodel=counter)
    result.conclusion_tautology = all(evaluate(conclusion, env) for env in _rows(names))
    result.circular = [pid for pid, f in premises if f == conclusion]
    if valid and consistent and not result.conclusion_tautology:
        for i, (pid, _) in enumerate(premises):
            rest = forms[:i] + forms[i + 1:]
            if _valid(rest, conclusion, names)[0]:
                result.redundant.append(pid)
    return result


# ---------------------------------------------------------------- Lean 4 コード生成

LEAN_HEADER = "set_option linter.unusedVariables false\n\n"


def _oneline(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def lean_ident(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]", "_", text)
    return "t_" + s


def lean_entailment_source(
    theorem: str,
    atoms: Sequence[str],
    glosses: Dict[str, str],
    premises: Sequence[Tuple[str, Formula, str]],
    conclusion: Optional[Formula],
    title: str = "",
) -> str:
    """前提から結論 (conclusion=None なら False=矛盾) を導く定理と、その証明。

    証明は「すべての命題記号で場合分けし、各場合を simp_all で閉じる」。
    命題論理ではこれで妥当な論証は必ず証明できる (完全な決定手続き)。
    """
    lines = [LEAN_HEADER.rstrip("\n"), ""]
    lines.append("/-")
    lines.append("  自動生成: lean-peer-review")
    if title:
        lines.append("  論証: " + _oneline(title).replace("-/", "- /"))
    lines.append("  命題記号:")
    for a in atoms:
        lines.append("    %s : %s" % (a, _oneline(glosses.get(a, "")).replace("-/", "- /")))
    lines.append("-/")
    lines.append("theorem %s (%s : Prop)" % (theorem, " ".join(atoms)))
    for i, (label, f, gloss) in enumerate(premises, 1):
        lines.append("    (hp_%d : %s)  -- %s: %s" % (i, to_lean(f), label, _oneline(gloss)))
    goal = "False" if conclusion is None else to_lean(conclusion)
    lines.append("    : %s := by" % goal)
    cases = " <;> ".join("by_cases hc_%s : %s" % (a, a) for a in atoms)
    lines.append("  %s <;> simp_all" % cases)
    return "\n".join(lines) + "\n"


def lean_countermodel_source(
    theorem: str,
    glosses: Dict[str, str],
    premises: Sequence[Tuple[str, Formula, str]],
    conclusion: Formula,
    model: Dict[str, bool],
    title: str = "",
) -> str:
    """反例: この割り当てでは前提がすべて真で、結論が偽であることを Lean に計算で確かめさせる。"""
    lines = [LEAN_HEADER.rstrip("\n"), ""]
    lines.append("/-")
    lines.append("  自動生成: lean-peer-review (反例の確認)")
    if title:
        lines.append("  論証: " + _oneline(title).replace("-/", "- /"))
    lines.append("  次の割り当てでは、前提はすべて成り立つが結論は成り立たない:")
    for a in sorted(model):
        lines.append("    %s = %s  (%s)" % (a, "True" if model[a] else "False", _oneline(glosses.get(a, "")).replace("-/", "- /")))
    lines.append("-/")
    parts = ["(%s)" % to_lean(f, model) for _, f, _ in premises]
    parts.append("¬(%s)" % to_lean(conclusion, model))
    lines.append("theorem %s :" % theorem)
    lines.append("    " + " ∧\n    ".join(parts) + " := by")
    lines.append("  decide")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- Lean の実行

def lean_executable() -> Optional[str]:
    for cand in (shutil.which("lean"), str(Path.home() / ".elan" / "bin" / "lean")):
        if cand and Path(cand).exists():
            return cand
    return None


def lean_version() -> str:
    exe = lean_executable()
    if not exe:
        return "(lean が見つかりません)"
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "(lean のバージョンを取得できません)"
    m = re.search(r"version\s+([0-9][^,\s]*)", out)
    return "Lean %s" % m.group(1) if m else (out.strip().splitlines()[0] if out.strip() else "(不明)")


def _clean_output(text: str) -> str:
    keep = [ln for ln in text.splitlines() if "could not canonicalize path" not in ln]
    return "\n".join(keep).strip()


def run_lean(source: str, path: Path, timeout: int = 300) -> Dict[str, object]:
    """Lean ファイルを書き出して検査する。エラーがなく sorry もなければ ok。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    exe = lean_executable()
    if not exe:
        return {"ok": False, "output": "lean が見つかりません (elan で Lean 4 を入れてください)", "file": str(path)}
    try:
        proc = subprocess.run([exe, str(path)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "Lean の検査が %d 秒で終わりませんでした" % timeout, "file": str(path)}
    output = _clean_output(proc.stdout + "\n" + proc.stderr)
    ok = proc.returncode == 0 and "error" not in output.lower() and "sorry" not in output
    return {"ok": ok, "output": output, "file": str(path)}
