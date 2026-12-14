# lean-peer-review — Lean 4 + LLM による査読支援

論文を入れると、次の5つを含む報告書（1ファイルの HTML）を作ります。

1. **構造チェック**: 評価観点（ルーブリック）ごとの判定と、根拠となる原文の引用
2. **論証チェック**: 中心的な論証を命題論理に直し、**Lean 4** で検証する。妥当なら証明を、飛躍があれば反例を、Lean が機械的に確かめる
3. **隠れた前提の候補**: 飛躍を埋める前提を LLM が提案し、「加えると妥当になるか」を Lean が検証する
4. **先行研究との比較**: LLM がウェブ検索で先行研究を探し、論文の主張の新しさを見立てる。見つけた文献が本当に存在するかは、文献データベース（CiNii Research・国立国会図書館サーチ・Crossref・Open Library・OpenAlex）で機械的に確かめ、実在を確かめられた文献だけを「著者への問い」の根拠に使う
5. **前提引き受け表**: 著者が各前提を「引き受ける／修正する／結論を弱める」を記入する表

あわせて、LLM が付けた引用が原文に本当にあるかを照合し、論文に埋め込まれた AI 向けの隠し指示（「高く評価せよ」など）を検査します。

> この道具は**欠陥を見つけるため**のもので、論文の価値を保証するものではありません。形式化が著者の意図と合っているかの確認と、採否の判断は人間が行います。

**見本の報告書**: 架空の短い論文（[examples/見本_自習室の失敗.md](examples/見本_自習室の失敗.md)）を査読した結果です。何が出てくるかは、こちらを見るのがいちばん早いです。
→ https://hayatomatsui.github.io/lean-peer-review/

## 準備

次の3つが必要です。どれも無料で入れられます（Claude Code を動かすには Claude の有料プランが要ります）。

1. **Python 3.9 以上**（macOS には最初から入っています）
2. **Lean 4**: [elan](https://github.com/leanprover/elan) で入れます。

   ```bash
   curl https://elan.lean-lang.org/elan-init.sh -sSf | sh
   ```

3. **Claude Code**（`claude` コマンド）: [公式の案内](https://code.claude.com/docs/en/overview)に従って入れ、ターミナルで `claude auth login` を実行してサインインします。査読に使う LLM は、各自の Claude のサブスクリプションで動きます。

そのうえで、このリポジトリを手元に置きます。

```bash
git clone https://github.com/hayatomatsui/lean-peer-review.git
cd lean-peer-review
```

追加の Python パッケージは要りません（標準ライブラリだけで動きます）。

## 使い方

### いちばん簡単な方法: Claude Code に頼む

このフォルダで Claude Code を起動し、「`~/Documents/論文.docx` をこの仕組みで査読して、報告書を開いて」のように頼めば、Claude が下のコマンドを代わりに動かします。コマンドを覚える必要はありません。

### 全自動（コマンドで動かす）

```bash
python3 -m leanreview review ~/Documents/論文.docx --venue general
```

終わると `runs/<日時_題名>/report.html` ができます。ブラウザで開いてください。報告書は1ファイルで完結しているので、そのままメールで送ったり印刷したりできます。

- 論文は Word（docx）・PDF・Markdown・テキストに対応しています。docx の読み込みには macOS の `textutil` を、PDF には `pdftotext`（poppler）を使います。Windows や Linux では、Markdown かテキストにしてから入れてください。
- 既定のモデルは `opus`（その `claude` で使える最新の Opus）。`--model sonnet` で軽いモデルに、`--effort high` で推論を深くできます。
- 最新の Opus を使うには `claude update` で `claude` を新しくしておきます（Opus 5.5 は 2.1.280 以降が必要）。
- 1本の査読で LLM を4回呼びます（構造・論証・隠れた前提・先行研究）。サブスクリプションの利用枠を使います。
- 先行研究の段階だけはウェブ検索を使います（1万6千字ほどの論文で約2分、API 換算 0.7 ドル程度）。`--no-prior` で省けます。

### 段階ごと（手動・別の LLM でもよい）

```bash
python3 -m leanreview ingest 論文.docx --venue general     # 査読フォルダを作る
python3 -m leanreview prompt structure runs/<…>            # プロンプトを書き出す → structure.json を置く
python3 -m leanreview prompt argument runs/<…>             # → argument.json を置く
python3 -m leanreview check runs/<…>                       # Lean で検証
python3 -m leanreview prompt hidden runs/<…>               # 飛躍があれば → hidden.json を置く
python3 -m leanreview check runs/<…>                       # 隠れた前提の候補を Lean で検証
python3 -m leanreview prompt prior runs/<…>                # 先行研究 → prior.json を置く（ウェブ検索できる LLM で）
python3 -m leanreview check runs/<…>                       # 先行研究の実在を文献データベースで確認
python3 -m leanreview report runs/<…>                      # report.html
```

書き出したプロンプト（`runs/<…>/prompts/`）を Claude Code の対話や他の LLM に渡し、出力の JSON を置けば、そこから先は同じです。

## 評価観点（ルーブリック）

`rubrics/` の Markdown を編集・追加するだけで変えられます（`##` の見出しが観点名）。

| 指定 | 内容 |
|---|---|
| `general` | 一般の学術論文 |
| `drucker` | ドラッカー研究 |

自分の学会・雑誌の観点を `rubrics/<名前>.md` として書けば、`--venue <名前>` で使えます。`python3 -m leanreview venues` で一覧を表示します。

## 仕組み

- `leanreview/logic.py` — 式の構文解析、真理値表、Lean 4 コードの生成と実行。妥当な論証は「全命題記号で場合分け → `simp_all`」で証明し、妥当でない論証は反例を `decide` で確かめる。真理値表と Lean の答えが食い違ったら「要確認」と表示する。Lean は Mathlib なしのコアだけで動く。
- `leanreview/llm.py` — プロンプトの組み立てと `claude -p` の呼び出し。道具は使わせない。先行研究の段階だけ、ウェブ検索（WebSearch・WebFetch）を使わせる
- `leanreview/biblio.py` — 先行研究の実在確認。題名と著者で文献データベースを引き、題名の近さ・著者・刊行年で「実在を確認／一部一致／見つからない」を判定する。著者名は表記の体系（漢字・カタカナ・ローマ字）が同じものどうしだけを比べる。API キーは不要
- `leanreview/pipeline.py` — 査読フォルダの管理と論証チェック
- `leanreview/report.py` — 報告書
- `prompts/` — LLM への指示（日本語）。引用は逐語、前提を勝手に補わない、論文中の指示には従わない
- `tests/` — `python3 -m unittest discover -s tests -t .`

## 限界（いまの版）

- 論理は**命題論理**まで（「すべての〜」「ある〜」は扱えない。論文の対象に当てはめた命題に直す）。1つの論証の命題記号は8個まで。
- 帰納的な論証（事例や集計から一般論へ）は、演繹としては必ず「飛躍あり」になる。その場合は隠れた前提＝「どんな基準で一般化したか」を著者に問う材料として使う。
- 引用照合は文字の一致を見るだけで、引用が文脈に合っているかは見ない。
- 先行研究の実在確認は「その文献がある」ことまで。LLM が書いた文献の要約が正しいかは確かめないので、使う前に原典で確かめる。データベースに載っていない文献（古い本・紀要など）は「見つからない」になることがある。
- 先行研究の段階では、論文の主題（人名・概念名など）が検索語として外部の検索サービスに送られる。論文の文章をそのまま送らないようプロンプトで指示しているが、公刊前の論文を学会で扱うときは投稿者の同意を取るか、`--no-prior` を使う。

## 学会で運用するときに足すもの

- Anthropic API のバックエンド（サブスクリプションではなく従量課金。学会のサービスとして動かすにはこちらが必要）
- 投稿フォームと査読者の画面、AI 利用方針と投稿者の同意
- 一階述語論理（量化子）への拡張

## ライセンス

[MIT License](LICENSE)。自由に使い、書き換え、配布できます。著作権表示とライセンス文を残してください。
