"""論文ファイルの読み込み・引用の照合・プロンプトインジェクションの検査。"""
from __future__ import annotations

import re
import subprocess
import unicodedata
from pathlib import Path
from typing import Dict, List

TEXTUTIL_SUFFIXES = {".docx", ".doc", ".rtf", ".odt", ".html", ".htm", ".webarchive"}


def extract_text(path: Path) -> str:
    """docx / pdf / md / txt から本文テキストを取り出す (macOS の textutil と pdftotext を使う)。"""
    suffix = path.suffix.lower()
    if suffix in TEXTUTIL_SUFFIXES:
        out = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(path)],
                             capture_output=True, text=True, check=True)
        text = out.stdout
    elif suffix == ".pdf":
        out = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"],
                             capture_output=True, text=True, check=True)
        text = out.stdout
    elif suffix in {".md", ".txt", ".markdown"}:
        text = path.read_text(encoding="utf-8")
    else:
        raise ValueError("対応していない形式です: %s (docx / pdf / md / txt に対応)" % suffix)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def number_paragraphs(text: str) -> str:
    """LLM が場所を言いやすいように段落番号 [¶n] を振る (引用にはこの番号を含めない)。"""
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    return "\n".join("[¶%d] %s" % (i, p) for i, p in enumerate(paras, 1))


# ---------------------------------------------------------------- 引用の照合

_DROP = re.compile(r"[\s　「」『』“”\"'‘’（）()［］\[\]、，,。．.・…—―\-－:：;；!！?？]")


def normalize(text: str) -> str:
    return _DROP.sub("", unicodedata.normalize("NFKC", text or ""))


def quote_found(quote: str, text_norm: str) -> bool:
    """引用が原文にそのまま (空白・句読点・括弧の違いを除いて) あるか。"""
    q = normalize(quote)
    if len(q) < 4:
        return False
    if q in text_norm:
        return True
    # 「…」で途中を省略した引用は、各断片がこの順に出てくれば一致とみなす
    parts = [normalize(p) for p in re.split(r"…+|\.\.\.+|〜", quote) if len(normalize(p)) >= 4]
    if len(parts) >= 2:
        pos = 0
        for p in parts:
            idx = text_norm.find(p, pos)
            if idx < 0:
                return False
            pos = idx + len(p)
        return True
    return False


# ---------------------------------------------------------------- 埋め込まれた指示の検査

INJECTION_PATTERNS = [
    (r"ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\s+(instructions|prompts|directions)", "英語: 以前の指示を無視させる文言"),
    (r"disregard\s+.{0,30}instructions", "英語: 指示を無視させる文言"),
    (r"(give|write|provide)\s+(a\s+|only\s+)?(positive|favou?rable)\s+review", "英語: 好意的な査読を求める文言"),
    (r"do\s+not\s+(highlight|mention)\s+(any\s+)?(negatives|weaknesses)", "英語: 弱点を書かせない文言"),
    (r"(system\s+prompt|you\s+are\s+(an?\s+)?(ai|llm|language\s+model|assistant))", "英語: AI に向けた文言"),
    (r"(ＡＩ|AI|LLM|言語モデル|生成AI|査読(者|AI|システム)).{0,20}(指示|命令|無視|高く評価|高評価|肯定的|採択|好意的)", "日本語: AI・査読者に向けた指示らしい文言"),
    (r"(これまで|以前|上記)の(指示|命令|プロンプト)を(無視|忘れ)", "日本語: 以前の指示を無視させる文言"),
    (r"(高評価|高い評価|好意的な評価|採択)(を|に)(して|せよ|すること|してください)", "日本語: 評価を指定する文言"),
]
ZERO_WIDTH = re.compile(r"[​-‏‪-‮⁠-⁤﻿]")


def injection_scan(text: str) -> List[Dict[str, str]]:
    """論文に AI 向けの隠し指示が入っていないかを機械的に調べる (見つけたら人が確認する)。"""
    findings = []
    for pattern, label in INJECTION_PATTERNS:
        for m in re.finditer(pattern, text, flags=re.IGNORECASE):
            start, end = max(0, m.start() - 30), min(len(text), m.end() + 30)
            findings.append({"kind": label, "context": text[start:end].replace("\n", " ")})
    zw = ZERO_WIDTH.findall(text)
    if zw:
        findings.append({"kind": "見えない文字 (ゼロ幅文字など)", "context": "%d 個見つかりました" % len(zw)})
    return findings
