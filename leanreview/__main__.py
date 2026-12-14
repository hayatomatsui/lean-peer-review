"""lean-peer-review のコマンド。

  python3 -m leanreview review 論文.docx --venue drucker      # 全段階を自動で実行
  python3 -m leanreview venues                                 # 使える評価観点の一覧

段階ごとに動かす (manual: プロンプトを書き出し、JSON を自分で置く):
  python3 -m leanreview ingest 論文.docx --venue drucker       # → runs/<日時_題名>/
  python3 -m leanreview prompt structure runs/<…>              # プロンプトを書き出す
  python3 -m leanreview llm structure runs/<…>                 # または claude で実行
  python3 -m leanreview llm prior runs/<…>                     # 先行研究との比較 (ウェブ検索)
  python3 -m leanreview check runs/<…>                         # Lean で検証、先行研究の実在確認
  python3 -m leanreview report runs/<…>                        # report.html を作る
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import llm, pipeline, report

ROOT = Path(__file__).resolve().parent.parent


def _backend(args: argparse.Namespace, run: pipeline.Run) -> llm.ClaudeCodeBackend:
    return llm.ClaudeCodeBackend(model=args.model, effort=args.effort, workdir=run.dir)


def _run_stage(run: pipeline.Run, stage: str, backend: llm.ClaudeCodeBackend) -> None:
    system, user, schema = run.prompt(stage)
    llm.write_prompt_files(stage, system, user, schema, run.path("prompts"))
    print("  LLM: %s …" % stage, flush=True)
    data, meta = backend.complete(system, user, schema, llm.STAGE_TOOLS.get(stage, ()))
    run.write_json("%s.json" % stage, data)
    run.log_stage(stage, dict(meta, effort=backend.effort))


def cmd_review(args: argparse.Namespace) -> int:
    run = pipeline.create_run(Path(args.paper), args.venue, Path(args.out), args.title)
    print("査読フォルダ: %s" % run.dir)
    backend = _backend(args, run)
    _run_stage(run, "structure", backend)
    _run_stage(run, "argument", backend)
    print("  Lean: 論証を検証 …", flush=True)
    pipeline.check(run)
    if pipeline.invalid_count(run):
        _run_stage(run, "hidden", backend)
        print("  Lean: 隠れた前提の候補を検証 …", flush=True)
        pipeline.check(run)
    if not args.no_prior:
        _prior(run, backend)
    path = report.build(run)
    print("レポート: %s" % path)
    return 0


def _prior(run: pipeline.Run, backend: llm.ClaudeCodeBackend) -> None:
    """先行研究の段階。失敗しても査読全体は止めない (報告書に失敗を書く)。"""
    try:
        _run_stage(run, "prior", backend)
        print("  文献データベース: 先行研究の実在を確認 …", flush=True)
        _print_prior(pipeline.check_prior(run))
        run.update_meta(prior_error=None)
    except llm.LLMError as e:
        print("  先行研究の段階は失敗しました（ほかの結果で報告書を作ります）: %s" % e, file=sys.stderr)
        run.update_meta(prior_error=str(e))


def _print_prior(data) -> None:
    for w in data["works"]:
        v = w["verify"]
        print("  %s: %s（%s）%s" % (w["id"], v["status"], v.get("source", "-"), w["title"][:40]))


def cmd_ingest(args: argparse.Namespace) -> int:
    run = pipeline.create_run(Path(args.paper), args.venue, Path(args.out), args.title)
    print(run.dir)
    return 0


def cmd_prompt(args: argparse.Namespace) -> int:
    run = pipeline.Run(Path(args.run))
    system, user, schema = run.prompt(args.stage)
    for p in llm.write_prompt_files(args.stage, system, user, schema, run.path("prompts")):
        print(p)
    print("→ 結果の JSON を %s に保存してください" % run.path("%s.json" % args.stage))
    return 0


def cmd_llm(args: argparse.Namespace) -> int:
    run = pipeline.Run(Path(args.run))
    _run_stage(run, args.stage, _backend(args, run))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    run = pipeline.Run(Path(args.run))
    if run.has("argument"):
        data = pipeline.check(run)
        for r in data["arguments"]:
            print("%s: %s" % (r["id"], r.get("status")))
            for i, h in enumerate(r.get("hidden", []), 1):
                print("  H%d: %s%s" % (i, h.get("status"), "（自明な補いの疑い）" if h.get("trivial") else ""))
    if run.has("prior"):
        print("先行研究の実在確認:")
        _print_prior(pipeline.check_prior(run))
    if not run.has("argument") and not run.has("prior"):
        raise ValueError("argument.json も prior.json もありません")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    run = pipeline.Run(Path(args.run))
    print(report.build(run))
    return 0


def cmd_venues(args: argparse.Namespace) -> int:
    for key, name in llm.venues().items():
        print("%-10s %s" % (key, name))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="leanreview", description="Lean 4 + LLM による査読支援")
    sub = p.add_subparsers(dest="cmd", required=True)

    def llm_opts(sp):
        sp.add_argument("--model", default="opus", help="claude のモデル (既定: opus = その CLI で使える最新の Opus。sonnet なども可)")
        sp.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], help="推論の深さ")

    sp = sub.add_parser("review", help="全段階を自動で実行 (claude -p を使う)")
    sp.add_argument("paper")
    sp.add_argument("--venue", default="general")
    sp.add_argument("--title")
    sp.add_argument("--out", default=str(ROOT / "runs"))
    sp.add_argument("--no-prior", action="store_true", help="先行研究の段階 (ウェブ検索) を行わない")
    llm_opts(sp)
    sp.set_defaults(func=cmd_review)

    sp = sub.add_parser("ingest", help="論文を読み込んで査読フォルダを作る")
    sp.add_argument("paper")
    sp.add_argument("--venue", default="general")
    sp.add_argument("--title")
    sp.add_argument("--out", default=str(ROOT / "runs"))
    sp.set_defaults(func=cmd_ingest)

    sp = sub.add_parser("prompt", help="LLM 段階のプロンプトを書き出す (manual)")
    sp.add_argument("stage", choices=llm.STAGES)
    sp.add_argument("run")
    sp.set_defaults(func=cmd_prompt)

    sp = sub.add_parser("llm", help="LLM 段階を claude -p で実行")
    sp.add_argument("stage", choices=llm.STAGES)
    sp.add_argument("run")
    llm_opts(sp)
    sp.set_defaults(func=cmd_llm)

    sp = sub.add_parser("check", help="論証を Lean で検証し、先行研究の実在を確かめる")
    sp.add_argument("run")
    sp.set_defaults(func=cmd_check)

    sp = sub.add_parser("report", help="report.html を作る")
    sp.add_argument("run")
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("venues", help="使える評価観点の一覧")
    sp.set_defaults(func=cmd_venues)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except (llm.LLMError, ValueError, FileNotFoundError) as e:
        print("エラー: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
