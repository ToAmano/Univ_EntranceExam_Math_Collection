import argparse
import hashlib
import os
import sys
import re
import subprocess
import shutil
import tempfile
import time
from html import escape
from xml.etree import ElementTree
import pypandoc
import yaml
from concurrent.futures import ProcessPoolExecutor, as_completed
from TexSoup import TexSoup

TOPIC_TAGS_PATH = "data/topic_tags.yaml"
SVG_DVISVGM_THRESHOLD_BYTES = 5_000_000
TIKZ_CACHE_VERSION = "1"
TIKZ_SVG_ROOT = os.path.join("web", "public", "images", "tikz")
TIKZ_CACHE_ROOT = os.path.join("scratch", ".tikz_cache")

UNIV_JA = {"titech": "東京工業大学", "utokyo": "東京大学", "ukyoto": "京都大学"}
CATEGORY_JA = {"zenki": "前期", "kouki": "後期"}
TYPE_JA = {"problem": "問題", "solution": "解答解説"}


def build_title(uni, category, year, q_num, type_str):
    """Web側の解答ページ見出し（web/src/pages/solutions/[...slug].astro の
    pageTitle フォールバック）と表記を揃えた、自然な日本語タイトルを組み立てる。"""
    univ_ja = UNIV_JA.get(uni, uni)
    cat_ja = CATEGORY_JA.get(category, category)
    if q_num == "0" or type_str == "summary":
        return f"{univ_ja} {cat_ja} {year}年 数学 全体サマリ"
    type_ja = TYPE_JA.get(type_str, type_str)
    return f"{univ_ja} {cat_ja} {year}年 数学 第{q_num}問 ({type_ja})"


def load_topic_tags():
    """data/topic_tags.yaml を読み込み、'uni/category/year/question' キーで
    タグ配列を引けるようにする。ファイルが無い/壊れている場合はタグなし
    として扱い、変換自体は止めない。"""
    if not os.path.exists(TOPIC_TAGS_PATH):
        return {}
    with open(TOPIC_TAGS_PATH, encoding='utf-8') as f:
        data = yaml.safe_load(f)
    return data or {}


# pifont (Zapf Dingbats) の丸数字・記号と Unicode の対応表
_PIFONT_DINGBATS = {
    # 172-181 (0xAC-0xB5): ①-⑩ (serif/sans-serif circled digits)
    172: '①', 173: '②', 174: '③', 175: '④', 176: '⑤',
    177: '⑥', 178: '⑦', 179: '⑧', 180: '⑨', 181: '⑩',
    # 182-191 (0xB6-0xBF): ❶-❿ (white-on-black circled digits)
    182: '❶', 183: '❷', 184: '❸', 185: '❹', 186: '❺',
    187: '❻', 188: '❼', 189: '❽', 190: '❾', 191: '❿',
    # 192-201 (0xC0-0xC9): ①-⑩ (sans-serif circled digits)
    192: '①', 193: '②', 194: '③', 195: '④', 196: '⑤',
    197: '⑥', 198: '⑦', 199: '⑧', 200: '⑨', 201: '⑩',
    # 202-211 (0xCA-0xD3): ❶-❿ (sans-serif white-on-black circled digits)
    202: '❶', 203: '❷', 204: '❸', 205: '❹', 206: '❺',
    207: '❻', 208: '❼', 209: '❽', 210: '❾', 211: '❿',
    # 51-56: チェックマーク・バツ印
    51: '✓', 52: '✔', 55: '✗', 56: '✘',
}

_DING_RE = re.compile(r'\\ding\s*\{([^}]+)\}(?:\{\})?')


def _parse_dingbat_code(arg: str):
    """\\ding{...} の引数文字列を解釈して整数文字コードを返す。
    TeX 16進記法 (\"AC, “AC, 0xAC)、TeX 8進記法 ('254)、10進記法 (172) に対応。
    """
    s = arg.strip()
    if not s:
        return None
    # 16進プレフィックス: "AC, “AC, ”AC, 0xAC, 0XAC
    if s.startswith(('"', '“', '”', '0x', '0X')):
        clean = re.sub(r'^(?:"|“|”|0x|0X)+', '', s)
        clean = re.sub(r'["“”\s]+$', '', clean)
        try:
            return int(clean, 16)
        except ValueError:
            return None
    # 8進プレフィックス: '254
    if s.startswith("'"):
        clean = s.lstrip("'").rstrip("' ")
        try:
            return int(clean, 8)
        except ValueError:
            return None
    # 10進数
    if s.isdigit():
        return int(s, 10)
    # プレフィックスなしの 16進数（AC, AD など）
    try:
        return int(s, 16)
    except ValueError:
        return None


def convert_pifont_dingbats(text: str) -> str:
    """pifont パッケージの \\ding{"AC} 等の文字コード指定を Unicode 文字（①, ②等）に変換する。"""
    def _replace(match):
        code = _parse_dingbat_code(match.group(1))
        if code is not None and code in _PIFONT_DINGBATS:
            return _PIFONT_DINGBATS[code]
        return match.group(0)

    return _DING_RE.sub(_replace, text)


def _extract_braced(text, start):
    """text[start] は '{' である前提。対応する閉じ '}' までを中括弧の
    ネストを数えながら走査し、(全体の文字列, 閉じ括弧直後のインデックス) を返す。
    \\newcommand の本体は複数行・ネスト中括弧を含みうるため、単純な正規表現では
    正しく切り出せない。"""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        c = text[i]
        if c == '\\' and i + 1 < n:
            i += 2
            continue
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return text[start:i + 1], i + 1
        i += 1
    return text[start:], n


def _math_spans(text):
    """$...$ と $$...$$ の範囲 (開始, 終了) を返す。\\$ はエスケープとして無視する。"""
    spans = []
    i = 0
    n = len(text)
    start = None
    display = False
    while i < n:
        c = text[i]
        if c == '\\':
            i += 2
            continue
        if c == '$':
            is_double = text.startswith('$$', i)
            if start is None:
                start, display = i, is_double
            elif display == is_double:
                i += 2 if is_double else 1
                spans.append((start, i))
                start = None
                continue
            i += 2 if is_double else 1
            continue
        i += 1
    return spans


def _convert_text_command(text, command, wrap):
    """数式の外にある \\command{...} を、ネストした {} を含めて切り出し
    wrap(中身) に置き換える。数式中のものは MathJax が描画するので残す。"""
    pattern = re.compile(r'\\' + command + r'\s*\{')
    spans = _math_spans(text)
    out = []
    i = 0
    for m in pattern.finditer(text):
        if m.start() < i or any(a <= m.start() < b for a, b in spans):
            continue
        braced, end = _extract_braced(text, m.end() - 1)
        if not braced.endswith('}'):
            continue
        out.append(text[i:m.start()])
        out.append(wrap(braced[1:-1]))
        i = end
    out.append(text[i:])
    return ''.join(out)


def _convert_bf_groups(text, wrap):
    """数式の外にある {\\bf ...}・{\\bfseries ...} を、ネストした {} を含めて切り出し
    wrap(中身) に置き換える。見出しの {\\bf [解答]} などは先に見出しへ変換しておくこと
    （#1489。実例: 京大前期1962-3 の \\item {\\bf 方べきの定理：}）。"""
    pattern = re.compile(r'\{\s*\\bf(?:series)?(?![A-Za-z])\s*')
    spans = _math_spans(text)
    out = []
    i = 0
    for m in pattern.finditer(text):
        if m.start() < i or any(a <= m.start() < b for a, b in spans):
            continue
        braced, end = _extract_braced(text, m.start())
        if not braced.endswith('}'):
            continue
        out.append(text[i:m.start()])
        out.append(wrap(text[m.end():end - 1].strip()))
        i = end
    out.append(text[i:])
    return ''.join(out)


_LIST_ENVS = ('enumerate', 'description', 'itemize')
_LIST_ENV_TOKEN_RE = re.compile(r'\\(begin|end)\{(' + '|'.join(_LIST_ENVS) + r')\}')
_ITEM_RE = re.compile(r'\\item(?![A-Za-z])\s*')


def _find_balanced_list_env(text, start):
    """text[start:] が \\begin{enumerate|description|itemize} で始まっている
    前提で、入れ子になった同種環境の深さを数えながら対応する \\end{...} を
    見つけ、(body_start, body_end, env終了直後のインデックス) を返す。
    深さを数えずに非貪欲な正規表現で最初の \\end{...} に飛びつくと、入れ子の
    内側の \\end で止まってしまい、外側の残りが生の LaTeX としてページに
    漏れる（実例: utokyo zenki 1981/6 の `3条件 -> (イ)(ロ)(ハ)` のネスト）。"""
    m = _LIST_ENV_TOKEN_RE.match(text, start)
    depth = 1
    pos = m.end()
    body_start = pos
    while depth > 0:
        m2 = _LIST_ENV_TOKEN_RE.search(text, pos)
        if not m2:
            raise ValueError('unbalanced list environment')
        depth += 1 if m2.group(1) == 'begin' else -1
        pos = m2.end()
    return body_start, m2.start(), pos


def _split_top_level_list_items(body):
    """body (ある1つのリスト環境の中身) を \\item で分割するが、入れ子になった
    リスト環境の内部にある \\item は外側の項目区切りとしてカウントしない。"""
    items = []
    buf = []
    i = 0
    n = len(body)
    depth = 0
    while i < n:
        tok = _LIST_ENV_TOKEN_RE.match(body, i)
        if tok:
            depth += 1 if tok.group(1) == 'begin' else -1
            buf.append(body[i:tok.end()])
            i = tok.end()
            continue
        if depth == 0:
            m = _ITEM_RE.match(body, i)
            if m:
                items.append(''.join(buf))
                buf = []
                i = m.end()
                continue
        buf.append(body[i])
        i += 1
    items.append(''.join(buf))
    return items


_DOLLAR_DOLLAR_RE = re.compile(r'\$\$')
_MATH_BLOCK_RE = re.compile(
    r'^([ \t]*)\$\$[ \t]*\n((?:(?!^[ \t]*\$\$[ \t]*$)[^\n]*\n)*)\1\$\$[ \t]*(?=\n|$)',
    flags=re.MULTILINE,
)


def _next_begin_list_env(text, pos):
    """text[pos:] 以降で次に現れる \\begin{enumerate|description|itemize} を探す。
    \\end{...} の迷子（壊れた入力）に当たっても無限ループしないよう、
    'begin' が見つかるまで読み飛ばす。"""
    while True:
        m = _LIST_ENV_TOKEN_RE.search(text, pos)
        if not m:
            return None
        if m.group(1) == 'begin':
            return m
        pos = m.end()


def _reindent_all_lines(text, indent):
    """text の全ての行に indent を付与する。空行はそのまま空行として残す。
    （各行の既存の先頭空白は、LaTeX ソース側の折り返し位置による単なる
    偶然の産物でしかないため、まず lstrip してから indent を付け直す。
    さもないと元の折り返しインデントの上に二重に indent が乗ってしまう。）"""
    return '\n'.join(indent + line.lstrip() if line.strip() else '' for line in text.split('\n'))


def _extract_block_pieces(text, depth):
    """1項目分の本文 text を、素のテキスト片と「ブロック片」（既に正しく
    字下げ済みの文字列）のリストに分解する。ブロック片として扱うのは
    (a) ネストしたリスト環境（再帰的に Markdown 化）と
    (b) `$$ ... $$` 形式の数式ブロック（align/gather 等を内包する）。
    どちらも、リスト項目の『継続行』としてインデント無しでそのまま
    出力すると、CommonMark 的に字下げ不足でリスト項目から抜けてしまい、
    以降の行が（4 スペース以上の字下げにより）意図しないコードブロックとして
    解釈されてしまう（実例: utokyo zenki 2011/6 の、入れ子の enumerate
    項目内に align* を含むケース）。"""
    content_indent = '    ' * (depth + 1)
    pieces = []
    buf = []
    pos = 0
    n = len(text)
    while pos < n:
        m_list = _next_begin_list_env(text, pos)
        m_math = _DOLLAR_DOLLAR_RE.search(text, pos)
        candidates = [c for c in ((m_list.start(), 'list', m_list) if m_list else None,
                                   (m_math.start(), 'math', m_math) if m_math else None) if c]
        if not candidates:
            buf.append(text[pos:])
            break
        start, kind, m = min(candidates, key=lambda c: c[0])
        buf.append(text[pos:start])
        if kind == 'list':
            body_start, body_end, end_pos = _find_balanced_list_env(text, start)
            block_text = _render_list_items(text[body_start:body_end], depth + 1).strip('\n')
        else:
            end_m = _DOLLAR_DOLLAR_RE.search(text, m.end())
            if not end_m:
                # 閉じる $$ が見つからない壊れた入力はそのまま残す
                buf.append(text[start:])
                pos = n
                continue
            end_pos = end_m.end()
            block_text = _reindent_all_lines(text[start:end_pos].strip('\n'), content_indent)
        if buf:
            pieces.append(('text', ''.join(buf)))
            buf = []
        pieces.append(('block', block_text))
        pos = end_pos
    if buf:
        pieces.append(('text', ''.join(buf)))
    return pieces


def _render_list_items(body, depth):
    """\\begin{enumerate|description|itemize}...\\end{...} の中身 body を
    Markdown の番号付きリストへ変換する。ネストしたリスト環境や $$ 数式
    ブロックがあれば、親項目の下に正しく字下げして差し込む
    （CommonMark がネストしたリスト/継続行と認識するよう、マーカー幅
    `N.  ` に合わせて depth * 4 スペースで字下げする）。"""
    items = _split_top_level_list_items(body)[1:]  # 先頭要素は最初の \item より前の空文字列
    indent = '    ' * depth
    content_indent = '    ' * (depth + 1)
    rendered = []
    for raw in items:
        raw = raw.strip('\n')
        if not raw.strip():
            continue
        pieces = _extract_block_pieces(raw, depth)
        chunks = []
        started = False
        has_label = False
        starts_with_block = False
        for kind, val in pieces:
            if kind == 'text':
                val = val.strip('\n')
                if not started:
                    # 項目オプションラベル [(イ)] や [(＊)] 等は、後続の地の文
                    # から「条件(イ)，(ロ)，(ハ)をみたす」のように名前で
                    # 参照されることがあるため、削除せず太字プレフィックスとして
                    # 残す（実例: utokyo zenki 1981/6, 2009/3 等）。
                    label_m = re.match(r'^\s*\[([^\]]*)\]\s*', val.lstrip('\n'))
                    if label_m:
                        raw_label = label_m.group(1).strip()
                        if raw_label.startswith('{') and raw_label.endswith('}'):
                            raw_label = raw_label[1:-1].strip()
                        label_text = convert_pifont_dingbats(raw_label)
                        rest = val.lstrip('\n')[label_m.end():]
                        # 未対応の \ding 等、解決できなかった生のコマンド文字列は
                        # 太字化しても改善にならないため、黙って取り除く。
                        if not label_text or label_text.startswith('\\ding'):
                            val = rest
                        else:
                            val = f'**{label_text}**　{rest}'
                            has_label = True
                    else:
                        val = val.lstrip('\n')
                if not val.strip():
                    continue
                if not started:
                    # 先頭のテキスト片は旧来通りそのまま（内部の折り返しは
                    # 元の LaTeX ソースの改行位置そのままで、既存の大多数の
                    # 単純な項目（ネスト無し）の見た目を変えないため）。
                    chunks.append(val.strip())
                    started = True
                else:
                    # ブロック片の直後に続くテキストは、字下げしないと
                    # リスト項目から抜けてしまうため全行に indent を付与する。
                    chunks.append(_reindent_all_lines(val.strip(), content_indent))
            else:
                if not started:
                    starts_with_block = True
                    started = True
                chunks.append(val)
        text_block = '\n\n'.join(c for c in chunks if c.strip())
        if not text_block:
            continue
        rendered.append((text_block, has_label, starts_with_block))

    # 全項目が \item[(1)] や \item[$1^\circ$] のような独自ラベルを持つ場合、
    # 番号付きリストにするとラベルと自動番号が「1. 1°」のように二重に出る
    # (Issue #1304, #1305)。番号なしリストにし、行頭記号は .labeled-list の
    # CSS で消す。マーカー `-   ` は `N.  ` と同じ4桁幅なので、ネストした
    # ブロックの字下げはそのまま使える。
    labeled = bool(rendered) and all(has_label for _, has_label, _ in rendered)
    if labeled:
        res = [f"{indent}-   {text_block}" for text_block, _, _ in rendered]
        return (f'\n\n{indent}<div class="labeled-list">\n\n'
                + "\n\n".join(res)
                + f'\n\n{indent}</div>\n\n')
    res = [f"{indent}{count}.  " + ('\n' if starts_with_block else '') + text_block
           for count, (text_block, _, starts_with_block) in enumerate(rendered, 1)]
    return "\n\n" + "\n\n".join(res) + "\n\n"


def _convert_all_list_envs(text):
    """text 中のトップレベルの \\begin{enumerate|description|itemize} を
    すべて見つけて Markdown リストに変換する（ネストは _render_list_items が
    再帰的に処理する）。"""
    out = []
    pos = 0
    previous_was_list = False
    while True:
        m = _LIST_ENV_TOKEN_RE.search(text, pos)
        if not m or m.group(1) != 'begin':
            out.append(text[pos:])
            break
        between = text[pos:m.start()]
        out.append(between)
        if previous_was_list and not between.strip():
            # CommonMark joins adjacent ordered lists despite both starting
            # with 1. An invisible HTML block keeps their numbering separate.
            out.append('\n\n<!-- -->\n\n')
        body_start, body_end, end_pos = _find_balanced_list_env(text, m.start())
        out.append(_render_list_items(text[body_start:body_end], 0))
        pos = end_pos
        previous_was_list = True
    return ''.join(out)


def _split_top_level_rows(content):
    """align/gather 系環境の中身を、トップレベルの \\\\ でのみ行分割する。
    \\begin{cases}/\\begin{split}/\\begin{pmatrix} などネストした環境内部の \\\\ は
    その環境自身の行区切りであって、外側の align にとっての行区切りではない
    ため、ネスト深度を数えて無視する（split の中身は丸ごと 1 行として扱われる）。
    また波括弧 {...} 内部の \\\\ も TeX のグループ内であるため外側の行区切りから除外する。
    """
    begin_re = re.compile(r'\\begin\{[a-zA-Z*]+\}')
    end_re = re.compile(r'\\end\{[a-zA-Z*]+\}')
    rows = []
    buf = []
    env_depth = 0
    brace_depth = 0
    i = 0
    n = len(content)
    while i < n:
        if content[i] == '\\' and i + 1 < n:
            m = begin_re.match(content, i)
            if m:
                env_depth += 1
                buf.append(m.group(0))
                i = m.end()
                continue
            m = end_re.match(content, i)
            if m:
                env_depth = max(0, env_depth - 1)
                buf.append(m.group(0))
                i = m.end()
                continue
            if content[i:i + 2] == '\\\\' and env_depth == 0 and brace_depth == 0:
                rows.append(''.join(buf))
                buf = []
                i += 2
                continue
            buf.append(content[i:i + 2])
            i += 2
            continue
        if content[i] == '{':
            brace_depth += 1
        elif content[i] == '}':
            brace_depth = max(0, brace_depth - 1)
        buf.append(content[i])
        i += 1
    if ''.join(buf).strip():
        rows.append(''.join(buf))
    return rows


_EQ_NUMBER_ENV_RE = re.compile(r'\\begin\{(align|gather|eqnarray|equation)(\*?)\}')
_EQ_NUMBER_LABEL_RE = re.compile(r'\\label\{([^}]+)\}')


def build_fig_alt_text(caption_text, fig_count):
    """<img alt="..."> 用のテキストを作る。SEO上、意味の無い「図 1」のような
    連番だけより、キャプションの内容を使った方が画像検索・クローラーへの
    文脈提供として有効なため、キャプションがあればそれを優先する。
    HTML属性値として安全に埋め込めるよう最低限のエスケープのみ行う
    （LaTeXコマンドそのものは除去しない。完全なプレーンテキスト化は
    markdownToPlainText 相当の仕事であり、alt はそこまでの労力をかける
    対象ではないため）。"""
    base = caption_text.strip() if caption_text else f"図 {fig_count}"
    return (
        base.replace('&', '&amp;')
        .replace('"', '&quot;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
    )


def compute_eq_numbers(raw_tex):
    """MathJax (tags:'ams') の数式自動採番を模倣し、\\label{...} が実際に画面上
    表示される番号を計算して {ラベル名: 番号} の辞書として返す。

    \\cref/\\eqref の表示テキストをラベル名 (例 "eq:2" の "2") からそのまま
    生成すると、align は「ブロック単位」ではなく「\\\\ で区切られた行単位」で
    採番されるため、1つの align に複数行あるとラベルが指す実際の番号とずれる
    （\\begin{split} で包まれた行は 1 行分としてまとめて数える）。

    numcases/subnumcases (cases パッケージ) は意図的に対象外: このサイトでは
    $$...$$ にラップされる際に無採番の \\begin{cases} へ変換されて表示される
    ため（tags:'ams' は素の $$...$$ を採番しない）、実際には画面上に番号が
    一切表示されない。ここでカウンタを進めてしまうと、同じファイル内で後に
    続く本物の align ブロックの番号が実際の表示より大きくずれてしまう。
    """
    # physics パッケージ \mqty マクロの展開（行区切り \\ を内部環境に変換するため）
    tex_clean = re.sub(r'\\mqty\((.*?)\)', r'\\begin{pmatrix}\1\\end{pmatrix}', raw_tex, flags=re.DOTALL)
    tex_clean = re.sub(r'\\mqty\[(.*?)\]', r'\\begin{bmatrix}\1\\end{bmatrix}', tex_clean, flags=re.DOTALL)
    tex_clean = re.sub(r'\\mqty\{(.*?)\}', r'\\begin{matrix}\1\\end{matrix}', tex_clean, flags=re.DOTALL)

    numbers = {}
    counter = 0
    pos = 0
    while True:
        m = _EQ_NUMBER_ENV_RE.search(tex_clean, pos)
        if not m:
            break
        env, star = m.group(1), m.group(2)
        end_re = re.compile(r'\\end\{' + re.escape(env + star) + r'\}')
        end_m = end_re.search(tex_clean, m.end())
        if not end_m:
            pos = m.end()
            continue
        block = tex_clean[m.end():end_m.start()]
        pos = end_m.end()

        if star:
            continue  # 星付き環境は無採番なのでカウンタを進めない

        rows = [block] if env == 'equation' else _split_top_level_rows(block)
        for row in rows:
            if not row.strip():
                continue
            has_notag = bool(re.search(r'\\(notag|nonumber)(?![a-zA-Z])', row))
            labels = _EQ_NUMBER_LABEL_RE.findall(row)
            if not has_notag:
                counter += 1
                for lbl in labels:
                    numbers[lbl] = counter
    return numbers


def extract_global_macro_defs(raw_tex):
    """図を単体で（別ドキュメントとして）コンパイルする際に必要な、外部で定義された
    マクロ／設定だけを、出現順を保ったまま抽出する。

    tikzpicture 本体の内側で定義されている \\def / \\pgfmathsetmacro は対象外とする：
    \\foreach \\i in {...}{ \\pgfmathsetmacro{\\angle}{\\i * ...} } や
    \\pgfplotsinvokeforeach{...}{ \\pgfmathsetmacro{...}{...#1...} } のようにループ変数
    （\\i, #1 等）に依存する行がそのまま拾われると、ループの外（プリアンブル）では
    その変数が未定義でエラーになる。また、tikzpicture 内の行は元々その figure の
    tikz_code に含まれているため、外側へ複製する必要自体がない
    （実例: utokyo 後期2006年第2問、utokyo 後期1999年第3問で発生）。

    \\pgfmathsetmacro{\\foo}{...}; のように文末に踏襲された `;` がプリアンブルへ
    そのままハイストされると、`;` が地の文字としてタイプセットされ
    "Missing \\begin{document}" エラーになる（実例: titech 後期2006年第1問、
    utokyo 後期1992年第1問）。これも上記の「tikzpicture 内側は対象外」ルールで
    合わせて回避される。

    \\newcommand / \\renewcommand は本体が複数行・ネスト中括弧を含みうるため、
    _extract_braced() でブレース対応を追跡しながら抽出する
    （実例: utokyo 後期1990年第3問の \\recursiveTriangleQTwo）。
    \\pgfmathdeclarefunction・\\tikzset・\\def の本体も同じく中括弧を追跡して拾う
    （実例: utokyo 後期2001年第1問の \\pgfmathdeclarefunction{gfunc} が拾われず、
    図2〜4が "Unknown function gfunc" で SVG にならなかった）。
    定義の範囲の探し方は _global_def_spans() と共通。
    """
    # figure 環境の中で呼んだ \tdplotsetmaincoords はその図だけの視点（TeX でも
    # figure のグループ内に局所化される）。全図共通のプリアンブルへ持ち上げると
    # 最後に呼んだ視点が全ての図に効いてしまうので、ここでは除外し、
    # figure_tdplot_views() で図ごとに渡す。
    fig_spans = [(m.start(), m.end()) for m in _FIGURE_ENV_RE.finditer(raw_tex)]
    seen = set()
    ordered = []
    for start, end in _global_def_spans(raw_tex):
        snippet = raw_tex[start:end]
        if _TDPLOT_VIEW_RE.match(snippet) and any(a <= start < b for a, b in fig_spans):
            continue
        if snippet not in seen:
            seen.add(snippet)
            ordered.append(snippet)
    return "\n".join(ordered)


# 図のための定義コマンド。引数の形ごとに読み取り方を変える（_global_def_spans() 参照）。
_GLOBAL_DEF_START_RE = re.compile(
    r'\\(?P<cmd>newcommand|renewcommand|providecommand|pgfmathdeclarefunction|tikzset'
    r'|pgfmathsetmacro|def|tdplot[A-Za-z]*)(?![A-Za-z])\*?')


def _skip_braced_args(text, j, count):
    """text[j:] から空白をはさんで並ぶ {...} を count 個読み飛ばし、直後の位置を返す。
    途中で '{' が見つからなければ None を返す。"""
    for _ in range(count):
        m_ws = re.match(r'\s*', text[j:])
        j += m_ws.end()
        if j >= len(text) or text[j] != '{':
            return None
        _, j = _extract_braced(text, j)
    return j


def _global_def_spans(raw_tex):
    """tikzpicture の外にある、図のための定義（\\newcommand 系・\\pgfmathdeclarefunction・
    \\tikzset・\\pgfmathsetmacro・\\def・\\tdplot...）の範囲 (開始, 終了) を文書順に返す。

    tikzpicture の中の定義は、その図の tikz_code に含まれるので対象外
    （ループ変数に依存する定義を外へ出すとエラーになる。extract_global_macro_defs() 参照）。
    本体は複数行・ネスト中括弧を含みうるため、_extract_braced() で対応を追跡する。
    """
    tikz_spans = [(m.start(), m.end()) for m in _TIKZ_ENV_RE.finditer(raw_tex)]
    spans = []
    pos = 0
    while True:
        m = _GLOBAL_DEF_START_RE.search(raw_tex, pos)
        if not m:
            break
        start, j, cmd = m.start(), m.end(), m.group('cmd')
        inside = next((b for a, b in tikz_spans if a <= start < b), None)
        if inside is not None:
            pos = inside
            continue
        end = None
        if cmd in ('newcommand', 'renewcommand', 'providecommand'):
            m_name = re.match(r'\s*(?:\{\\[A-Za-z@]+\}|\\[A-Za-z@]+)', raw_tex[j:])
            if m_name:
                j += m_name.end()
                while True:
                    m_opt = re.match(r'\s*\[[^\]]*\]', raw_tex[j:])
                    if not m_opt:
                        break
                    j += m_opt.end()
                end = _skip_braced_args(raw_tex, j, 1)
        elif cmd == 'pgfmathdeclarefunction':
            end = _skip_braced_args(raw_tex, j, 3)
        elif cmd == 'tikzset':
            end = _skip_braced_args(raw_tex, j, 1)
        elif cmd == 'pgfmathsetmacro':
            # 名前は {\\a} と \\a の両方の書き方がある（実例: utokyo 後期2001年第1問）
            m_name = re.match(r'\s*(?:\{\\[A-Za-z@]+\}|\\[A-Za-z@]+)', raw_tex[j:])
            if m_name:
                end = _skip_braced_args(raw_tex, j + m_name.end(), 1)
        elif cmd == 'def':
            # \def\name#1#2{...}：パラメータ部を読み飛ばして本体の {...} を取る
            m_name = re.match(r'\s*\\[A-Za-z@]+[^{\n]*', raw_tex[j:])
            if m_name:
                end = _skip_braced_args(raw_tex, j + m_name.end(), 1)
        else:
            # \tdplotsetmaincoords{..}{..} などは行末まで（従来どおり）
            end = raw_tex.find('\n', j)
            end = len(raw_tex) if end < 0 else end
        if end is None:
            pos = m.end()
            continue
        spans.append((start, end))
        pos = end
    return spans


def strip_global_macro_defs(raw_tex):
    """本文（figure・tikzpicture の外）に書かれた図のための定義を取り除く。

    定義は extract_global_macro_defs() で図のコンパイル用に集めてあり、本文に残すと
    Web ページに TeX のソースがそのまま表示される（#1489。実例: utokyo 後期1990年
    第3問の \\newcommand{\\drawTriangle}）。figure の中は図ごとの処理に任せる。
    """
    fig_spans = [(m.start(), m.end()) for m in _FIGURE_ENV_RE.finditer(raw_tex)]
    out, last = [], 0
    for start, end in _global_def_spans(raw_tex):
        if any(a <= start < b for a, b in fig_spans):
            continue
        out.append(raw_tex[last:start])
        last = end
    out.append(raw_tex[last:])
    return ''.join(out)


_TDPLOT_VIEW_RE = re.compile(r'\\tdplotsetmaincoords\s*\{[^{}]*\}\s*\{[^{}]*\}')
_FIGURE_ENV_RE = re.compile(r'\\begin\{figure\}.*?\\end\{figure\}', re.DOTALL)
_TIKZ_ENV_RE = re.compile(r'\\begin\{tikzpicture\}.*?\\end\{tikzpicture\}', re.DOTALL)
_INLINE_TIKZ_RE = re.compile(
    r'\\mathord\s*\{\s*\\vcenter\s*\{\s*\\hbox\s*\{\s*(?P<t1>\\begin\{tikzpicture\}.*?\\end\{tikzpicture\})\s*\}\s*\}\s*\}'
    r'|\\text\s*\{\s*(?P<t2>\\begin\{tikzpicture\}.*?\\end\{tikzpicture\})\s*\}'
    r'|(?P<t3>\\begin\{tikzpicture\}.*?\\end\{tikzpicture\})',
    re.DOTALL,
)


def _svg_dimensions_em(svg_path):
    """Return (width_em, height_em) from a generated SVG, or (2.0, 2.0) fallback."""
    def _to_em(raw):
        if not raw:
            return None
        m = re.match(r'^\s*([0-9]+(?:\.[0-9]+)?)\s*(pt|px|em)?\s*$', str(raw))
        if not m:
            return None
        val = float(m.group(1))
        unit = m.group(2) or 'pt'
        if unit == 'em':
            em = val
        elif unit == 'px':
            em = val / 13.333
        else:
            em = val / 10.0
        return max(0.8, round(em, 2))

    try:
        root = ElementTree.parse(svg_path).getroot()
        w_em = _to_em(root.attrib.get('width'))
        h_em = _to_em(root.attrib.get('height'))
        if (w_em is None or h_em is None) and root.attrib.get('viewBox'):
            parts = root.attrib['viewBox'].replace(',', ' ').split()
            if len(parts) == 4:
                w_em = w_em if w_em is not None else max(0.8, round(float(parts[2]) / 10.0, 2))
                h_em = h_em if h_em is not None else max(0.8, round(float(parts[3]) / 10.0, 2))
        if w_em is not None and h_em is not None:
            return w_em, h_em
    except Exception:
        pass
    return 2.0, 2.0
# compile_tikz_to_svg() のプリアンブルが呼ぶ既定の視点（generate_main_tex.py と同じ）
_TDPLOT_DEFAULT_VIEW = r'\tdplotsetmaincoords{70}{110}'


def figure_tdplot_views(raw_tex):
    """figure 環境ごとに、その図で有効な \\tdplotsetmaincoords の呼び出しを返す。

    TeX では figure 環境がグループになるため、figure の中（最初の tikzpicture より前）
    で呼んだ視点はその図だけに効き、figure の外で呼んだ視点はそれ以降の図すべてに効く。
    図を単体でコンパイルするときも同じ規則で視点を決め、図ごとに渡す。
    以前は全ての呼び出しをプリアンブルにまとめていたため、ファイル内で最後に呼んだ
    視点が全ての図に適用されていた（実例: 京大後期1992年第6問の SVG で視点がずれた）。

    戻り値は文書順の figure ごとのリスト（_FIGURE_ENV_RE の一致順）。
    ファイルが \\tdplotsetmaincoords を使わない場合は空リストを返す。
    複数の tikzpicture を並べる figure（複合図）では、2枚目以降の視点は
    figure_layout_parts() が保持する本文側の呼び出しがそのまま効く。
    """
    if not _TDPLOT_VIEW_RE.search(raw_tex):
        return []
    tikz_spans = [(m.start(), m.end()) for m in _TIKZ_ENV_RE.finditer(raw_tex)]
    fig_spans = [(m.start(), m.end()) for m in _FIGURE_ENV_RE.finditer(raw_tex)]
    calls = [m for m in _TDPLOT_VIEW_RE.finditer(raw_tex)
             if not any(a <= m.start() < b for a, b in tikz_spans)]
    views = []
    for fig_start, fig_end in fig_spans:
        first_tikz = next((a for a, _ in tikz_spans if fig_start <= a < fig_end), fig_end)
        view = _TDPLOT_DEFAULT_VIEW
        for m in calls:
            pos = m.start()
            outside_figures = not any(a <= pos < b for a, b in fig_spans)
            if (pos < fig_start and outside_figures) or (fig_start <= pos < first_tikz):
                view = m.group(0)
        views.append(view)
    return views


def _macro_defs_for_figure(macro_defs, fig_views, index):
    """図ごとの視点をプリアンブルの末尾に足す（後の呼び出しが既定値を上書きする）。"""
    if 0 <= index < len(fig_views):
        return f"{macro_defs}\n{fig_views[index]}" if macro_defs else fig_views[index]
    return macro_defs


class FigureCompilationError(RuntimeError):
    """A figure failed to render; parsing fallback must not hide this failure."""


def figure_layout_parts(figure_code):
    """Keep panel layout and subcaptions; move only the outer caption to HTML."""
    body = re.sub(r'^\\begin\{figure\}(?:\[[^]]*\])?', '', figure_code.strip())
    body = re.sub(r'\\end\{figure\}\s*$', '', body)
    sub_depth = 0
    caption = label = ''
    cuts = []
    sublabels = []
    consumed = 0
    tikz_spans = [(m.start(), m.end()) for m in re.finditer(
        r'\\begin\{tikzpicture\}.*?\\end\{tikzpicture\}', body, re.DOTALL)]
    tokens = re.finditer(
        r'\\(begin|end)\{([^}]+)\}|\\(caption\*?|label)(?![A-Za-z])', body)
    for m in tokens:
        if m.start() < consumed or any(a <= m.start() < b for a, b in tikz_spans):
            continue
        if m.group(1):
            if m.group(2) in ('subfigure', 'subcaptionblock', 'subcaptiongroup', 'minipage'):
                sub_depth += 1 if m.group(1) == 'begin' else -1
            continue
        pos = m.end()
        optional = re.match(r'\s*(?:\[[^]]*\])?\s*', body[pos:])
        pos += optional.end()
        if pos >= len(body) or body[pos] != '{':
            continue
        arg, end = _extract_braced(body, pos)
        consumed = end
        if sub_depth:
            if m.group(3) == 'label':
                sublabels.append(arg[1:-1])
            continue
        if m.group(3).startswith('caption'):
            caption = arg[1:-1]
        else:
            label = arg[1:-1]
        cuts.append((m.start(), end))
    for start, end in reversed(cuts):
        body = body[:start] + body[end:]
    return body, caption, label, sublabels


def _run_subprocess(cmd, timeout=60, **kwargs):
    """Run a subprocess with a timeout to avoid hangs."""
    try:
        return subprocess.run(cmd, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired as exc:
        cmd_str = ' '.join(str(c) for c in cmd) if isinstance(cmd, (list, tuple)) else str(cmd)
        print(f"[tex_to_md] Subprocess timed out after {timeout}s: {cmd_str}")
        return subprocess.CompletedProcess(cmd, returncode=124, stdout="", stderr=f"Timeout expired after {timeout}s")


def _replace_oversized_svg_with_dvisvgm(pdf_path, svg_path):
    """Use dvisvgm for large SVGs only when it produces a smaller valid output file.

    Keep the pdftocairo image in place until the alternate conversion succeeds.
    The temporary file is on the destination filesystem for an atomic replace.
    """
    if os.path.getsize(svg_path) <= SVG_DVISVGM_THRESHOLD_BYTES:
        return False

    dvisvgm_bin = shutil.which('dvisvgm')
    if not dvisvgm_bin:
        print(f'[tex_to_md] dvisvgm unavailable; keeping large SVG: {svg_path}')
        return False

    original_size = os.path.getsize(svg_path)
    try:
        with tempfile.TemporaryDirectory(prefix='dvisvgm_', dir=os.path.dirname(svg_path) or '.') as temp_dir:
            candidate = os.path.join(temp_dir, 'figure.svg')
            result = _run_subprocess(
                [dvisvgm_bin, '--pdf', '--no-fonts', '-o', candidate, pdf_path],
                timeout=60, capture_output=True, text=True)
            if result.returncode != 0 or not os.path.isfile(candidate):
                print(f'[tex_to_md] dvisvgm failed; keeping large SVG: {svg_path} '
                      f'(exit code {result.returncode}): {(result.stderr or "")[-500:]}')
                return False
            candidate_size = os.path.getsize(candidate)
            if not 0 < candidate_size < original_size:
                print(f'[tex_to_md] dvisvgm did not shrink SVG; keeping original: {svg_path}')
                return False
            try:
                root = ElementTree.parse(candidate).getroot()
                if root.tag.rsplit('}', 1)[-1] != 'svg':
                    raise ElementTree.ParseError('root element is not svg')
            except ElementTree.ParseError as exc:
                print(f'[tex_to_md] dvisvgm produced invalid SVG; keeping original: {svg_path}: {exc}')
                return False
            os.replace(candidate, svg_path)
            print(f'[tex_to_md] dvisvgm shrank {svg_path}: {original_size} -> {candidate_size} bytes')
            return True
    except OSError as exc:
        print(f'[tex_to_md] dvisvgm replacement failed; keeping large SVG: {svg_path}: {exc}')
        return False


def _tikz_cache_root():
    return os.environ.get("TEX_TO_MD_TIKZ_CACHE_DIR") or TIKZ_CACHE_ROOT


def _tikz_cache_path(output_svg_path):
    """Return the sidecar .sha256 path for a compiled TikZ SVG.

    Outputs under web/public/images/tikz keep metadata in scratch/.tikz_cache so
    Astro never copies .sha256 files into web/dist. Outputs elsewhere (such as
    temporary directories in unit tests) store sidecars beside the SVG.
    """
    abs_svg = os.path.abspath(output_svg_path)
    abs_svg_root = os.path.abspath(TIKZ_SVG_ROOT)
    if abs_svg == abs_svg_root or abs_svg.startswith(abs_svg_root + os.sep):
        rel = os.path.relpath(abs_svg, abs_svg_root)
        return os.path.join(_tikz_cache_root(), rel + ".sha256")
    return f"{output_svg_path}.sha256"


def _tikz_cache_digest(full_tex):
    payload = f"v{TIKZ_CACHE_VERSION}:dvisvgm={SVG_DVISVGM_THRESHOLD_BYTES}\0{full_tex}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_tikz_cache_hit(output_svg_path, cache_path, digest):
    if not (os.path.isfile(output_svg_path) and os.path.getsize(output_svg_path) > 0):
        return False
    if not os.path.isfile(cache_path):
        return False
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            return f.read().strip() == digest
    except OSError:
        return False


def _write_tikz_cache(cache_path, digest):
    parent = os.path.dirname(cache_path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".sha_", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(digest + "\n")
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, cache_path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def _remove_tikz_cache(cache_path):
    try:
        os.remove(cache_path)
    except OSError:
        pass


def _cleanup_stale_svgs(output_svg_dir, fig_prefix, inline_prefix, produced_svg_names):
    """Remove stale generated TikZ SVGs owned by this .tex file and their cache entries."""
    if not os.path.isdir(output_svg_dir):
        return
    owned_re = re.compile(rf"^(?:{re.escape(fig_prefix)}|{re.escape(inline_prefix)})\d+\.svg$")
    for fname in os.listdir(output_svg_dir):
        if owned_re.match(fname) and fname not in produced_svg_names:
            svg_path = os.path.join(output_svg_dir, fname)
            try:
                os.remove(svg_path)
            except OSError:
                pass
            _remove_tikz_cache(_tikz_cache_path(svg_path))


def _prune_orphan_tikz_outputs(expected_svg_dirs):
    """Remove SVG directories for deleted questions and orphaned .sha256 sidecars."""
    abs_svg_root = os.path.abspath(TIKZ_SVG_ROOT)
    expected_abs = {os.path.abspath(p) for p in expected_svg_dirs}
    if os.path.isdir(abs_svg_root):
        for uni in os.listdir(abs_svg_root):
            uni_dir = os.path.join(abs_svg_root, uni)
            if not os.path.isdir(uni_dir):
                continue
            for cat in os.listdir(uni_dir):
                cat_dir = os.path.join(uni_dir, cat)
                if not os.path.isdir(cat_dir):
                    continue
                for year in os.listdir(cat_dir):
                    year_dir = os.path.join(cat_dir, year)
                    if not os.path.isdir(year_dir):
                        continue
                    for q_num in os.listdir(year_dir):
                        q_dir = os.path.join(year_dir, q_num)
                        if os.path.isdir(q_dir) and q_dir not in expected_abs:
                            shutil.rmtree(q_dir, ignore_errors=True)

    abs_cache_root = os.path.abspath(_tikz_cache_root())
    if os.path.isdir(abs_cache_root):
        for root, _, files in os.walk(abs_cache_root, topdown=False):
            for fname in files:
                if not fname.endswith(".sha256"):
                    _remove_tikz_cache(os.path.join(root, fname))
                    continue
                cache_file = os.path.join(root, fname)
                rel_svg = os.path.relpath(cache_file[:-len(".sha256")], abs_cache_root)
                svg_file = os.path.join(abs_svg_root, rel_svg)
                if not (os.path.isfile(svg_file) and os.path.getsize(svg_file) > 0):
                    _remove_tikz_cache(cache_file)
            if root != abs_cache_root:
                try:
                    if not os.listdir(root):
                        os.rmdir(root)
                except OSError:
                    pass


def compile_tikz_to_svg(tikz_code, output_svg_path, macro_defs="", figure_layout=False, force=None):
    """
    TikZコードと大問レベルのマクロ定義を組み合わせてスタンドアロンSVG画像を生成する
    pdftocairo (Poppler) を優先し、5 MB を超えた場合だけ dvisvgm で小さくする
    入力となる完全なTeXソース（プリアンブル・マクロ・図コード）のハッシュが一致し、
    既存のSVGファイルが存在する場合はコンパイルをスキップする（force=True または
    環境変数 TEX_TO_MD_FORCE_TIKZ=1 で強制再生成可能）。

    図ごとに独立した一時ディレクトリを使い、コンパイラの終了コードを必ず確認する。
    以前は固定パス scratch/tikz_build/fig.pdf を使い回し、かつ os.path.exists() のみで
    成否判定していたため、ある図のコンパイルが失敗しても直前の図の fig.pdf が
    残っていれば「成功」と誤判定され、その古い画像が使い回されてしまう不具合があった
    （CI環境で全ての図が同一画像になる原因になっていた）。
    """
    # The master document has a 180mm text area. A single boxed figure preserves
    # minipage widths, hfill, paragraph breaks and subcaption layout at that width.
    # Leave room for ink outside minipage boxes (negative caption margins and
    # overfull diagrams); crop to actual ink afterwards, without reflowing it.
    standalone_options = 'border=180mm' if figure_layout else 'tikz,border=2pt'
    if figure_layout:
        tikz_code = (r'\begin{minipage}{180mm}\captionsetup{type=figure}' + '\n'
                     + tikz_code + '\n' + r'\end{minipage}')
    caption_package = r'\usepackage{subcaption}\renewcommand{\figurename}{図}' if figure_layout else ''
    full_tex = f"""\\documentclass[{standalone_options}]{{standalone}}
\\usepackage{{amsmath,amssymb,amsfonts,amsthm}}
\\usepackage{{fancybox}}
\\usepackage{{luatexja}}
\\usepackage[haranoaji]{{luatexja-preset}}
\\usepackage{{tikz,pgfplots}}
\\usepackage{{tikz-3dplot}}
{caption_package}
\\usetikzlibrary{{arrows.meta,calc,intersections,patterns,patterns.meta,angles,quotes,through,positioning,decorations.pathmorphing,decorations.markings,math,3d,perspective,shapes.geometric,backgrounds}}
\\usepgfplotslibrary{{fillbetween,colormaps,groupplots}}
\\pgfplotsset{{compat=1.18}}
% ここから下は generate_main_tex.py の PREAMBLE と同じフォールバック・略記マクロ群。
% 図を単体でコンパイルする際、全体ビルドでは定義済みの前提で書かれている図
% （\\tikzmath や \\R 等）が単体コンパイルだけ失敗するのを防ぐため、
% 実質的に同じプリアンブルを維持する。
% tdplot_main_coords スタイルを使う figure が \\tdplotsetmaincoords を
% 自前で呼んでいない場合、ここで呼んでおかないと
% "I do not know the key '/tikz/tdplot_main_coords'" で単体コンパイルが失敗する
% （各 figure 側で呼んでいれば tikz_code 側の呼び出しで上書きされる）。
\\tdplotsetmaincoords{{70}}{{110}}
\\newcommand{{\\R}}{{\\mathbb{{R}}}}
\\newcommand{{\\C}}{{\\mathbb{{C}}}}
\\newcommand{{\\N}}{{\\mathbb{{N}}}}
\\newcommand{{\\Z}}{{\\mathbb{{Z}}}}
\\newcommand{{\\Q}}{{\\mathbb{{Q}}}}
\\providecommand{{\\roundedArrowDR}}{{\\searrow}}
\\providecommand{{\\carrowDecreaseConvex}}{{\\tikz[scale=0.22,baseline=-0.2ex]{{\\draw[->,>=stealth,thick] (0,1) to[bend right=40] (1.2,0);}}}}
\\providecommand{{\\carrowDecreaseConcave}}{{\\tikz[scale=0.22,baseline=-0.2ex]{{\\draw[->,>=stealth,thick] (0,1) to[bend left=40] (1.2,0);}}}}
\\providecommand{{\\carrowIncreaseConvex}}{{\\tikz[scale=0.22,baseline=-0.2ex]{{\\draw[->,>=stealth,thick] (0,0) to[bend right=40] (1.2,1);}}}}
\\providecommand{{\\carrowIncreaseConcave}}{{\\tikz[scale=0.22,baseline=-0.2ex]{{\\draw[->,>=stealth,thick] (0,0) to[bend left=40] (1.2,1);}}}}

{macro_defs}

\\begin{{document}}
{tikz_code}
\\end{{document}}
"""

    cache_path = _tikz_cache_path(output_svg_path)
    digest = _tikz_cache_digest(full_tex)
    use_force = (os.environ.get("TEX_TO_MD_FORCE_TIKZ") == "1") if force is None else bool(force)
    if not use_force and _is_tikz_cache_hit(output_svg_path, cache_path, digest):
        return True

    os.makedirs("scratch", exist_ok=True)
    temp_dir = tempfile.mkdtemp(prefix="tikz_build_", dir="scratch")
    tex_filename = os.path.join(temp_dir, "fig.tex")
    pdf_filename = os.path.join(temp_dir, "fig.pdf")
    log_filename = os.path.join(temp_dir, "fig.log")
    wrote_cache = False

    with open(tex_filename, 'w', encoding='utf-8') as f:
        f.write(full_tex)

    def _log_tail(result):
        if os.path.exists(log_filename):
            return open(log_filename, encoding='utf-8', errors='ignore').read()[-2000:]
        return ((result.stdout or "") + (result.stderr or ""))[-2000:]

    try:
        # 1. LuaLaTeX で高品質 PDF の作成。失敗したら pdflatex にフォールバック。
        #    どちらも終了コードと pdf_filename の存在を両方確認する
        #    （終了コードだけ／存在だけの片方の確認では不十分）。
        cmd_compile_pdf = ["lualatex", "-interaction=nonstopmode", "-halt-on-error",
                            "-output-directory=" + temp_dir, tex_filename]
        result = _run_subprocess(cmd_compile_pdf, timeout=90, capture_output=True, text=True)

        if result.returncode != 0 or not os.path.exists(pdf_filename):
            print(f"[tex_to_md] LuaLaTeX failed for {output_svg_path} "
                  f"(exit code {result.returncode}); log before pdfLaTeX fallback:\n{_log_tail(result)}")
            cmd_pdflatex = ["pdflatex", "-interaction=nonstopmode", "-halt-on-error",
                             "-output-directory=" + temp_dir, tex_filename]
            result = _run_subprocess(cmd_pdflatex, timeout=90, capture_output=True, text=True)

        if result.returncode != 0 or not os.path.exists(pdf_filename):
            print(f"[tex_to_md] Failed to produce PDF for TikZ figure at {output_svg_path} "
                  f"(exit code {result.returncode})")
            print(f"[tex_to_md]   log tail:\n{_log_tail(result)}")
            return False

        if figure_layout:
            pdfcrop_bin = shutil.which('pdfcrop')
            if not pdfcrop_bin:
                print('[tex_to_md] Composite figures require pdfcrop (texlive-extra-utils and Ghostscript).')
                return False
            cropped_pdf = os.path.join(temp_dir, 'fig-cropped.pdf')
            cropped = _run_subprocess(
                [pdfcrop_bin, '--hires', '--margins', '2', pdf_filename, cropped_pdf],
                timeout=60, capture_output=True, text=True)
            if cropped.returncode != 0 or not os.path.exists(cropped_pdf):
                print(f'[tex_to_md] Composite figure cropping failed: {cropped.stderr or cropped.stdout}')
                return False
            pdf_filename = cropped_pdf

        # 2. pdftocairo (Poppler) による完璧な SVG 変換
        svg_ok = False
        pdftocairo_bin = shutil.which("pdftocairo") or "/opt/homebrew/bin/pdftocairo"
        if pdftocairo_bin and os.path.exists(pdftocairo_bin):
            cmd_svg = [pdftocairo_bin, "-svg", pdf_filename, output_svg_path]
            r = _run_subprocess(cmd_svg, timeout=60, capture_output=True, text=True)
            svg_ok = r.returncode == 0 and os.path.exists(output_svg_path)
            if svg_ok:
                _replace_oversized_svg_with_dvisvgm(pdf_filename, output_svg_path)
            if not svg_ok:
                print(f"[tex_to_md] pdftocairo failed for {output_svg_path} "
                      f"(exit code {r.returncode}): {(r.stderr or '')[-500:]}")

        # 3. pdf2svg フォールバック
        if not svg_ok and shutil.which("pdf2svg"):
            cmd_svg = ["pdf2svg", pdf_filename, output_svg_path]
            r = _run_subprocess(cmd_svg, timeout=60, capture_output=True, text=True)
            svg_ok = r.returncode == 0 and os.path.exists(output_svg_path)
            if not svg_ok:
                print(f"[tex_to_md] pdf2svg failed for {output_svg_path} "
                      f"(exit code {r.returncode}): {(r.stderr or '')[-500:]}")

        # 4. dvisvgm フォールバック
        if not svg_ok and shutil.which("dvisvgm"):
            cmd_svg = ["dvisvgm", "--pdf", "--no-fonts", "-o", output_svg_path, pdf_filename]
            r = _run_subprocess(cmd_svg, timeout=60, capture_output=True, text=True)
            svg_ok = r.returncode == 0 and os.path.exists(output_svg_path)
            if not svg_ok:
                print(f"[tex_to_md] dvisvgm failed for {output_svg_path} "
                      f"(exit code {r.returncode}): {(r.stderr or '')[-500:]}")

        if not svg_ok:
            print(f"[tex_to_md] Failed to convert PDF to SVG for {output_svg_path} "
                  f"(no SVG backend succeeded)")

        if svg_ok and os.path.isfile(output_svg_path) and os.path.getsize(output_svg_path) > 0:
            _write_tikz_cache(cache_path, digest)
            wrote_cache = True

        return svg_ok
    except Exception as e:
        print(f"[tex_to_md] Error compiling TikZ to SVG for {output_svg_path}: {e}")
        return False
    finally:
        if not wrote_cache:
            _remove_tikz_cache(cache_path)
        shutil.rmtree(temp_dir, ignore_errors=True)


_MATH_ENV_NAMES = {
    'theorem': '定理',
    'lemma': '補題',
    'proposition': '命題',
    'corollary': '系',
    'definition': '定義',
    'proof': '証明',
}

_MATH_ENV_PATTERN = re.compile(
    r'\\begin\{(?P<env>(?:theorem|lemma|proposition|corollary|definition|proof)\*?)\}'
    r'(?:\s*\[(?P<opt>[^\]]*)\])?'
    r'(?P<body>.*?)'
    r'\\end\{(?P=env)\}',
    re.DOTALL
)

# 証明・解答の終わりの記号。PDF のプリアンブル（generate_main_tex.py の \\qedsymbol）と揃える。
QED_SYMBOL = '■'
QED_INLINE_HTML = f'<span class="qed-symbol qed-inline">{QED_SYMBOL}</span>'


def convert_text_qed(text):
    """本文の文末の \\qed を、行の右端に寄せた記号にする（amsthm の \\qed と同じ見た目）。
    数式の中は対象外（lint で禁止している）。proof 環境の末尾の \\qed は
    convert_math_environments() がカードの記号に置き換えるので、その後に呼ぶ。"""
    spans = _math_spans(text)
    out, last = [], 0
    for m in re.finditer(r'[ \t]*\\qed(?![A-Za-z])', text):
        if any(a <= m.start() < b for a, b in spans):
            continue
        out.append(text[last:m.start()] + QED_INLINE_HTML)
        last = m.end()
    out.append(text[last:])
    return ''.join(out)


_PROSE_LINEBREAK_RE = re.compile(r'[ \t]*(?<!\\)\\\\(?:\s*\[[^\]]*\])?[ \t]*')
_HTML_TAG_RE = re.compile(r'</?(?:figure|figcaption|img|div|span|p|br|hr|a|u|em|strong|blockquote|ul|ol|li|table|thead|tbody|tr|th|td|mark|code|pre)\b(?:"[^"]*"|\'[^\']*\'|[^>"\'])*>')
_BLOCK_BOUNDARY_AFTER_LB_RE = re.compile(
    r'^(?:[ \t]*\r?\n|[ \t]*(?:#{1,6}\s|[-*+]\s|\d+\.\s|\$\$|<(?:/?(?:div|figure|figcaption|blockquote|table|ul|ol|p)|hr\b)))'
)


def convert_text_linebreaks(text):
    """数式と HTML タグの外（地の文）にある LaTeX の強制改行 \\\\ を HTML 改行 <br /> に変換する。
    空行・見出し・リスト項目・数式ブロック等の境界直前の不要な \\\\ は単に除去する。"""
    math_spans = _math_spans(text)
    tag_spans = [
        (m.start(), m.end())
        for m in _HTML_TAG_RE.finditer(text)
        if not any(a <= m.start() < b for a, b in math_spans)
    ]
    protected = math_spans + tag_spans
    out, last = [], 0
    n = len(text)
    for m in _PROSE_LINEBREAK_RE.finditer(text):
        # Skip if the backslashes themselves lie inside math or an HTML tag.
        slash_pos = text.find('\\\\', m.start(), m.end())
        if any(a <= slash_pos < b for a, b in protected):
            continue
        out.append(text[last:m.start()])
        line_start = text.rfind('\n', 0, m.start()) + 1
        is_standalone_line = (line_start == 0 or text[line_start - 1] == '\n') and m.start() == line_start
        end = m.end()
        if end < n and text[end] == '\r':
            end += 1
        if end < n and text[end] == '\n':
            next_part = text[end + 1:]
            if is_standalone_line:
                # Standalone `\\` line: remove the whole line including its newline.
                last = end + 1
            elif next_part == '' or _BLOCK_BOUNDARY_AFTER_LB_RE.match(next_part):
                # Trailing `\\` right before a blank line, EOF, list item, heading, or block.
                last = m.end()
            else:
                out.append('<br />')
                last = m.end()
        else:
            if end == n:
                last = end
            else:
                out.append('<br />')
                last = m.end()
    out.append(text[last:])
    return ''.join(out)


_QED_TRAILING_PATTERN = re.compile(
    r'\s*(?:\$(?:\\square|\\blacksquare|\\qed|\\qedsymbol)\$|\\(?:square|blacksquare|qed|qedsymbol)|[□■])\s*$',
    re.DOTALL
)


def convert_math_environments(text: str) -> str:
    """theorem, lemma, proposition, corollary, definition, proof 環境を
    Web向けのカード風 HTML ブロック (<div class="math-card ...">) に変換する。
    """
    def _replace_env(match):
        raw_env = match.group('env')
        base_env = raw_env.rstrip('*')
        opt = match.group('opt')
        body = match.group('body')

        env_ja = _MATH_ENV_NAMES.get(base_env, base_env)
        if opt:
            opt = opt.strip()
            if any(opt.startswith(prefix) for prefix in ('定理', '補題', '命題', '系', '定義', '証明', '略証', '別証', '解')):
                header_text = opt
            else:
                header_text = f"{env_ja}（{opt}）"
        else:
            header_text = env_ja

        is_proof = (base_env == 'proof')
        clean_body = body.strip()
        if is_proof:
            clean_body = _QED_TRAILING_PATTERN.sub('', clean_body).rstrip()

        # トップレベルの \label{...}（数式ブロック外）を抽出してカード手前のアンカーに昇格
        top_labels = []
        non_math_chunks = re.split(r'\$\$.*?\$\$|\$.*?\$', clean_body, flags=re.DOTALL)
        for chunk in non_math_chunks:
            for lbl in re.findall(r'\\label\{([^}]+)\}', chunk):
                top_labels.append(lbl)
                clean_body = re.sub(r'\\label\{' + re.escape(lbl) + r'\}', '', clean_body)

        label_anchors = ''.join(f'<span id="{lbl}"></span>\n' for lbl in top_labels)
        card_class = f"math-card {base_env}"
        qed_html = f'\n\n<div class="qed-symbol">{QED_SYMBOL}</div>' if is_proof else ''

        return (
            f'\n\n{label_anchors}'
            f'<div class="{card_class}">\n'
            f'<div class="math-card-header">{header_text}</div>\n'
            f'<div class="math-card-body">\n\n'
            f'{clean_body}'
            f'{qed_html}\n\n'
            f'</div>\n'
            f'</div>\n\n'
        )

    return _MATH_ENV_PATTERN.sub(_replace_env, text)


def convert_tex_clean(tex_path, output_md_path, frontmatter, public_img_dir_rel, output_svg_dir):
    with open(tex_path, 'r', encoding='utf-8') as f:
        raw_tex = f.read()

    # 1. 冒頭・末尾のドキュメント構造・不要コマンドの削除
    if '\\begin{document}' in raw_tex:
        m = re.search(r'\\begin\{document\}(.*?)\\end\{document\}', raw_tex, re.DOTALL)
        if m:
            raw_tex = m.group(1)

    # % コメント行の削除
    clean_lines = []
    # 図のための定義（extract_global_macro_defs）用には、行末の % だけを残した版も作る。
    # \pgfmathdeclarefunction{f}{1}{% のような行末の % を消すと本体に空白が入り、
    # pgfplots の曲線やラベルが描かれなくなる（実例: utokyo 後期2001年第1問の gfunc）。
    def_lines = []
    for line in raw_tex.splitlines():
        line_s = line.strip()
        if line_s.startswith('%'):
            continue
        line_clean = re.sub(r'(?<!\\)%.*', '', line)
        clean_lines.append(line_clean)
        def_lines.append(re.sub(r'(?<!\\)%.*', '%', line))
    raw_tex = "\n".join(clean_lines)
    defs_tex = "\n".join(def_lines)

    # 旧問題文の外部画像を、TikZ 図と同じ公開ディレクトリへ配置する。
    # TeX の原稿と画像は同じディレクトリに置く。
    raw_tex = re.sub(r'\\usepackage(?:\[[^\]]*\])?\{graphicx\}', '', raw_tex)

    def replace_included_image(match):
        filename = match.group(1)
        if os.path.basename(filename) != filename:
            raise ValueError(f"Image must be beside TeX source: {filename}")
        source = os.path.join(os.path.dirname(tex_path), filename)
        if not os.path.isfile(source):
            raise FileNotFoundError(source)
        os.makedirs(output_svg_dir, exist_ok=True)
        shutil.copy2(source, os.path.join(output_svg_dir, filename))
        image_url = f"{public_img_dir_rel}/{filename}"
        return f'\n\n<figure><img src="{escape(image_url, quote=True)}" alt="問題の図" loading="lazy" /></figure>\n\n'

    raw_tex = re.sub(r'\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}', replace_included_image, raw_tex)

    # pifont パッケージの \ding{...} を Unicode 文字（①, ②等）に変換
    raw_tex = convert_pifont_dingbats(raw_tex)

    # \cref/\eqref の表示番号を、ラベル名にある数字ではなく実際の自動採番位置
    # から求めるための対応表。後段の replace_ref_links で使用する。
    eq_numbers = compute_eq_numbers(raw_tex)

    # 図を単体で（別ドキュメントとして）コンパイルする際に必要な、外部で定義された
    # マクロ／設定だけを拾う（詳細は extract_global_macro_defs() のdocstring参照）。
    macro_defs = extract_global_macro_defs(convert_pifont_dingbats(defs_tex))
    # 3D 図の視点（\tdplotsetmaincoords）は図ごとに決まるので、figure の順に求めておく。
    # TexSoup 経路・フォールバック経路とも、文書中の figure の順番でこのリストを引く。
    # figure の外の呼び出しは次の行で本文から消すので、その前に求める。
    fig_views = figure_tdplot_views(raw_tex)
    # 集めた定義は本文に残すと Web にソースが表示されるので取り除く（#1489）。
    raw_tex = strip_global_macro_defs(raw_tex)

    # 数式（align 等）中の図形アイコン（figure 環境外の tikzpicture）を個別 SVG 化し、
    # MathJax CHTML がレイアウト寸法を計算できるプレースホルダーへ置換する（#586）。
    figure_spans = [(m.start(), m.end()) for m in _FIGURE_ENV_RE.finditer(raw_tex)]
    inline_prefix = 'inline_problem_' if frontmatter.get('type') == 'problem' else 'inline_'
    inline_cache = {}
    inline_count = 1
    produced_svg_names = set()

    def _replace_inline_tikz(match):
        nonlocal inline_count
        start = match.start()
        if any(a <= start < b for a, b in figure_spans):
            return match.group(0)
        tikz_code = match.group('t1') or match.group('t2') or match.group('t3')
        if tikz_code in inline_cache:
            web_img_src, w_em, h_em = inline_cache[tikz_code]
        else:
            svg_filename = f"{inline_prefix}{inline_count}.svg"
            svg_dest_path = os.path.join(output_svg_dir, svg_filename)
            os.makedirs(output_svg_dir, exist_ok=True)
            if not compile_tikz_to_svg(tikz_code, svg_dest_path, macro_defs):
                raise FigureCompilationError(f'Inline TikZ compilation failed: {svg_dest_path}')
            produced_svg_names.add(svg_filename)
            w_em, h_em = _svg_dimensions_em(svg_dest_path)
            web_img_src = f"{public_img_dir_rel}/{svg_filename}"
            inline_cache[tikz_code] = (web_img_src, w_em, h_em)
            inline_count += 1
        return f"\\class{{mjx-inline-tikz}}{{\\style{{background-image:url({web_img_src});}}{{\\vcenter{{\\hbox{{\\rule{{{w_em}em}}{{{h_em}em}}}}}}}}}}"

    raw_tex = _INLINE_TIKZ_RE.sub(_replace_inline_tikz, raw_tex)

    # 不要なレイアウトマクロの削除
    raw_tex = re.sub(r'\\rhead\{[^}]*\}', '', raw_tex)
    raw_tex = re.sub(r'\\setcounter\{[^}]*\}\{[^}]*\}', '', raw_tex)
    # 解答ページの先頭で読み込んでいる問題文は、問題ページ（problem.tex から生成）と重複するので除く。
    # 移行前の \input{problem.tex} と、現行の \subfile{problem} の両方に対応する（#1472）。
    raw_tex = re.sub(r'\\begin\{oframed\}\s*\\(?:input|subfile)\{[^}]+\}\s*\\end\{oframed\}', '', raw_tex)
    raw_tex = re.sub(r'\\setlength\{[^}]*\}\{[^}]*\}', '', raw_tex)
    raw_tex = re.sub(r'\\begin\{multicols\}\{\d+\}', '', raw_tex)
    raw_tex = re.sub(r'\\end\{multicols\}', '', raw_tex)
    raw_tex = re.sub(r'\\newpage', '', raw_tex)
    raw_tex = re.sub(r'\\vspace\{[^}]*\}', '', raw_tex)
    raw_tex = re.sub(r'\\noindent', '', raw_tex)
    # {\fontsize{A}{B}\selectfont CONTENT} のような、フォントサイズ変更の
    # スコープを示すためだけの外側の {} をまとめて取り除く。CONTENT 自体に
    # \textbf{...} 等のネストした {} が含まれることが多く、単純な
    # \fontsize{...}{...} / \selectfont だけを消す従来のやり方だと、外側の
    # '{' と対応する '}' が孤立したまま出力に残ってしまう
    # （実例: titech kouki の年度サマリーページの見出しに孤立した "{"/"}"
    # がそのまま表示されていた）。
    def _unwrap_fontsize_group(text):
        pattern = re.compile(r'\\fontsize\{[^}]*\}\{[^}]*\}\\selectfont\s*')
        out = []
        i = 0
        while True:
            m = pattern.search(text, i)
            if not m:
                out.append(text[i:])
                break
            brace_pos = m.start() - 1
            if brace_pos >= 0 and text[brace_pos] == '{':
                out.append(text[i:brace_pos])
                snippet, end = _extract_braced(text, brace_pos)
                out.append(snippet[1:-1][len(m.group(0)):])
                i = end
            else:
                out.append(text[i:m.start()])
                i = m.end()
        return ''.join(out)

    raw_tex = _unwrap_fontsize_group(raw_tex)
    raw_tex = re.sub(r'\\selectfont', '', raw_tex)
    raw_tex = re.sub(r'\\centerline', '', raw_tex)

    # 手書き解答の自動文字起こしファイルなどにある
    # \begin{flushright}\footnotesize\textit{...}\end{flushright} 形式の
    # 注記（「自動文字起こし・要確認」等）を、そのまま出すと生の LaTeX が
    # 漏れて見えてしまうため、警告バナー風の HTML に変換する。
    def _convert_editorial_note(m):
        note = m.group(1).strip()
        return f'\n\n<div class="editorial-note">{note}</div>\n\n'

    raw_tex = re.sub(
        r'\\begin\{flushright\}\s*\\footnotesize\\textit\{(.*?)\}\s*\\end\{flushright\}',
        _convert_editorial_note,
        raw_tex,
        flags=re.DOTALL,
    )

    _CARROW_SVGS = {
        'carrowIncreaseConvex': (
            '<svg class="carrow" viewBox="0 0 22 20" width="1.15em" height="1.05em" '
            'role="img" aria-label="下に凸で増加">'
            '<path d="M 3 16 Q 14 15 18 4" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>'
            '<path d="M 13.7 7.6 L 18 4 L 19.0 9.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>'
            '</svg>'
        ),
        'carrowIncreaseConcave': (
            '<svg class="carrow" viewBox="0 0 22 20" width="1.15em" height="1.05em" '
            'role="img" aria-label="上に凸で増加">'
            '<path d="M 3 16 Q 7 5 18 4" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>'
            '<path d="M 13.0 1.7 L 18 4 L 13.5 7.2" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>'
            '</svg>'
        ),
        'carrowDecreaseConvex': (
            '<svg class="carrow" viewBox="0 0 22 20" width="1.15em" height="1.05em" '
            'role="img" aria-label="下に凸で減少">'
            '<path d="M 3 4 Q 7 15 18 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>'
            '<path d="M 13.0 18.3 L 18 16 L 13.5 12.8" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>'
            '</svg>'
        ),
        'carrowDecreaseConcave': (
            '<svg class="carrow" viewBox="0 0 22 20" width="1.15em" height="1.05em" '
            'role="img" aria-label="上に凸で減少">'
            '<path d="M 3 4 Q 14 5 18 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>'
            '<path d="M 13.7 12.4 L 18 16 L 19.0 10.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>'
            '</svg>'
        ),
    }
    _CARROW_RE = re.compile(
        r'(?:\$\s*)?\\(carrow(?:Increase|Decrease)(?:Convex|Concave))(?![A-Za-z])(?:\s*\$)?'
    )

    # 3. tabular 環境の pypandoc による完全自動 Markdown 表変換
    def convert_tabular_block(tab_input):
        tab_str = tab_input.group(0) if hasattr(tab_input, 'group') else str(tab_input)
        # Pandoc が HTML <table> にエスケープする原因となる multirow / multicolumn マクロの展開
        tab_clean = re.sub(r'\\multirow\{[^}]*\}\{[^}]*\}', '', tab_str)
        tab_clean = re.sub(r'\\multicolumn\{[^}]*\}\{[^}]*\}', '', tab_clean)
        # \cline{2-3} が除去されずに残ると、pandoc がその引数 "2-3" を独立した
        # テーブル行のセル内容として誤って拾ってしまう（実例: titech kouki
        # 1990年サマリーの解答表で "2-3" という意味不明な行が公開ページに
        # 表示されていた）。\hline 同様に見た目に影響しないため単純に除去する。
        tab_clean = re.sub(r'\\cline\{[^}]*\}', '', tab_clean)
        # 増減表の凹凸矢印マクロは Pandoc 変換前にプレースホルダーへ退避し、
        # Markdown テーブル生成後にインライン SVG へ復元する（Web でも凹凸を描画する）。
        protected_carrows = {}

        def _protect_carrow(m):
            token = f'CARROWCELLPLACEHOLDER{len(protected_carrows)}Z'
            protected_carrows[token] = _CARROW_SVGS[m.group(1)]
            return token

        tab_clean = _CARROW_RE.sub(_protect_carrow, tab_clean)
        # 数式（$...$）内の "|" は Pandoc の GFM テーブル書き出し時にエスケープされず
        # 列区切りと誤認されてしまう（実例: $|\vec a|=1$ のような絶対値記号を含む
        # セルが崩れる）。"\|" へのエスケープは MathJax 上では別記号（二重バー／
        # ノルム）に化けてしまうため使えない。かわりに絶対値の開き・閉じを表す
        # \lvert / \rvert に機械的に置き換える（"|" の文字自体が消えるので
        # テーブル分割問題も同時に解消する）。
        def _protect_math_pipes(m):
            body = m.group(1)
            parts = body.split('|')
            if len(parts) == 1:
                return '$' + body + '$'
            rebuilt = parts[0]
            for i, part in enumerate(parts[1:]):
                rebuilt += (r'\lvert ' if i % 2 == 0 else r'\rvert ') + part
            return '$' + rebuilt + '$'

        tab_clean = re.sub(r'\$([^$]*)\$', _protect_math_pipes, tab_clean)
        # Pandoc can emit an inline math span containing cases/dcases over
        # several physical lines. The GFM table reader below keeps only lines
        # starting with '|', which silently drops the rest of that cell.
        # Hide multiline math from Pandoc, then restore it on one table line.
        protected_math = {}

        def _protect_multiline_math(m):
            math = m.group(0)
            if '\n' not in math:
                return math
            token = f'MATHCELLPLACEHOLDER{len(protected_math)}Z'
            protected_math[token] = re.sub(r'\s*\n\s*', ' ', math)
            return token

        tab_clean = re.sub(r'\$[^$]*\$', _protect_multiline_math, tab_clean, flags=re.DOTALL)
        # standalone tabular 文脈を構築して Pandoc に入力
        wrapped_tex = f"\\documentclass{{article}}\n\\begin{{document}}\n{tab_clean}\n\\end{{document}}"
        try:
            md_table = pypandoc.convert_text(wrapped_tex, 'gfm', format='latex')
            clean_table_lines = []
            for line in md_table.splitlines():
                if line.strip().startswith('|'):
                    # $`math`$ 形式を通常の $math$ に変換
                    line_clean = re.sub(r'\$`([^`]+)`\$', r'$\1$', line)
                    for token, math in protected_math.items():
                        line_clean = line_clean.replace(token, math)
                    for token, svg in protected_carrows.items():
                        line_clean = line_clean.replace(token, svg)
                    clean_table_lines.append(line_clean)
            if clean_table_lines:
                return "\n\n" + "\n".join(clean_table_lines).strip() + "\n\n"
            return "\n\n" + tab_str + "\n\n"
        except Exception as e:
            print(f"Pandoc table conversion warning: {e}")
            return tab_str

    fig_count = 1
    fig_map = {}
    # 問題と解答は同じ画像ディレクトリを使うため、問題図だけ名前を分ける。
    # 一括・単体変換の両方がこの関数を通る。解答の既存URLは維持する。
    problem_figures = frontmatter.get('type') == 'problem'
    fig_prefix = 'fig_problem_' if problem_figures else 'fig_'
    fig_anchors = {}
    tab_count = 1
    tab_map = {}

    try:
        # TikZ can use commands such as \label as local loop variables.
        # Parsing their contents as document commands corrupts braces and may
        # swallow subsequent figures; retain each picture as opaque source.
        soup = TexSoup(raw_tex, tolerance=1, skip_envs=('tikzpicture',))

        # 4. table 環境の HTML/Markdown ノード置換
        tables = list(soup.find_all('table'))
        for tbl in tables:
            caption_node = tbl.find('caption')
            label_node = tbl.find('label')

            caption_text = str(caption_node.args[0]).strip('{}') if caption_node and caption_node.args else ''
            label_id = str(label_node.args[0]).strip('{}') if label_node and label_node.args else f'tab_{tab_count}'

            tab_map[label_id] = tab_count

            tbl_str = str(tbl)
            tabular_blocks = re.findall(r'\\begin\{tabular\}.*?\\end\{tabular\}', tbl_str, re.DOTALL)
            converted_tables = [convert_tabular_block(block) for block in tabular_blocks]
            if len(converted_tables) > 1:
                tabular_html = (
                    '\n\n<div class="table-panels">\n\n'
                    + '\n\n'.join(converted_tables)
                    + '\n\n</div>\n\n'
                )
            else:
                tabular_html = converted_tables[0] if converted_tables else ""

            if caption_text:
                caption_label = f"表 {tab_count}" + (f": {caption_text}" if caption_text else "")
                # <figcaption> の開始・終了タグと本文を空行で分離する。
                # remark/CommonMark は生 HTML ブロックの中身を丸ごと1つの
                # 不透明な文字列として扱い、markdown/remark-math によるインライン
                # 解析（$...$ の数式変換）を一切行わない。タグと空行で区切ることで
                # 本文だけを通常の段落として認識させ、キャプション中の数式
                # （例: $h(t)$）が正しくレンダリングされるようにする（Issue #4）。
                tbl_html = f'\n\n<figure id="{label_id}" class="table-wrapper">\n{tabular_html}\n  <figcaption>\n\n{caption_label}\n\n  </figcaption>\n</figure>\n\n'
            else:
                tbl_html = f'\n\n<div id="{label_id}" class="table-wrapper">\n{tabular_html}\n</div>\n\n'

            tbl.replace_with(tbl_html)
            tab_count += 1

        # 5. figure 環境の SVG ビルドと HTML <figure> ノード置換
        figs = list(soup.find_all('figure'))
        # TexSoup が figure を取りこぼした場合は対応が崩れるので、視点を渡さない
        # （従来どおりプリアンブルの既定値・全体の呼び出しで描画する）。
        soup_fig_views = fig_views if len(fig_views) == len(figs) else []
        for fig_index, fig in enumerate(figs):
            fig_macro_defs = _macro_defs_for_figure(macro_defs, soup_fig_views, fig_index)
            composite = len(list(fig.find_all('tikzpicture'))) > 1
            layout_body, layout_caption, layout_label, sublabels = figure_layout_parts(str(fig)) if composite else ('', '', '', [])
            caption_node = fig.find('caption')
            label_node = fig.find('label')
            
            caption_text = str(caption_node.args[0]).strip('{}') if caption_node and caption_node.args else ''
            label_id = str(label_node.args[0]).strip('{}') if label_node and label_node.args else f'{fig_prefix}{fig_count}'
            if composite:
                caption_text = layout_caption
                label_id = layout_label or f'{fig_prefix}{fig_count}'
            has_outer_label = bool(layout_label) if composite else bool(label_node and label_node.args)
            anchor_id = f'problem_{label_id}' if problem_figures and has_outer_label else label_id

            fig_map[label_id] = fig_count
            fig_anchors[label_id] = anchor_id

            tikz_node = fig.find('tikzpicture')
            if tikz_node:
                tikz_code = (f'\\setcounter{{figure}}{{{fig_count - 1}}}\n' + layout_body) if composite else str(tikz_node)
                svg_filename = f"{fig_prefix}{fig_count}.svg"
                svg_dest_path = os.path.join(output_svg_dir, svg_filename)
                os.makedirs(output_svg_dir, exist_ok=True)
                if composite:
                    if not compile_tikz_to_svg(tikz_code, svg_dest_path, fig_macro_defs, figure_layout=True):
                        raise FigureCompilationError(f'Composite figure compilation failed: {svg_dest_path}')
                else:
                    compile_tikz_to_svg(tikz_code, svg_dest_path, fig_macro_defs)
                produced_svg_names.add(svg_filename)

                web_img_src = f"{public_img_dir_rel}/{svg_filename}"
                caption_label = f"図 {fig_count}" + (f": {caption_text}" if caption_text else "")
                alt_text = build_fig_alt_text(caption_text, fig_count)
                # 表と同様、<figcaption> のタグと本文を空行で分離する（Issue #4）。
                fig_html = f'\n\n<figure id="{anchor_id}">\n  <img src="{web_img_src}" alt="{alt_text}" />\n  <figcaption>\n\n{caption_label}\n\n  </figcaption>\n</figure>\n\n'
                for sublabel in sublabels:
                    subanchor = f'problem_{sublabel}' if problem_figures else sublabel
                    fig_map[sublabel] = fig_count
                    fig_anchors[sublabel] = subanchor
                    fig_html = f'<span id="{subanchor}"></span>\n' + fig_html
                fig.replace_with(fig_html)
                fig_count += 1

        # Resolve all references after parsing and fallback have collected the
        # same figure/table maps. Resolving a comma-separated list here used to
        # mistake it for one label and bypass the shared resolver below.

        # 6. \begin{enumerate} / \begin{description} / \begin{itemize} は MathJax の TeX 表示用に完全保持する

        # 7. align / align* / gather / gather* 数式ブロック置換
        for math_env in list(soup.find_all(['align', 'align*', 'gather', 'gather*', 'eqnarray', 'eqnarray*', 'equation', 'equation*'])):
            env_name = math_env.name
            body = []
            for child in math_env.contents:
                body.append(str(child))
            align_str = ''.join(body).strip()
            math_env.replace_with(f'\n$$\n\\begin{{{env_name}}}\n{align_str}\n\\end{{{env_name}}}\n$$\n')

        md_body = str(soup)
        md_body = re.sub(r'\\begin\{tabular\}.*?\\end\{tabular\}', convert_tabular_block, md_body, flags=re.DOTALL)

        # --------------------------------------------------------------------------
        # numcases / subnumcases 環境の基本対応 (Issue #8 にて将来的に包括的対応)
        # 複雑な式番号付与を行わず、シンプルに標準の cases 環境 ($$ ... \begin{cases} ... \end{cases} $$)
        # へ変換するにとどめる。
        # --------------------------------------------------------------------------
        def replace_numcases(match):
            left_expr = re.sub(r'\\+$', '', match.group(1).strip()).strip()
            body = match.group(2).strip()
            # \label は除去しない: 後段の _promote_math_labels が $$...$$ 内の
            # \label を自前の <span id> アンカーへ変換してから MathJax に渡すため、
            # ここで消すと該当ラベルへのハイパーリンクが宛先の無いリンクになる。

            if left_expr:
                return f"\n$$\n{left_expr} \\begin{{cases}}\n{body}\n\\end{{cases}}\n$$\n"
            else:
                return f"\n$$\n\\begin{{cases}}\n{body}\n\\end{{cases}}\n$$\n"

        md_body = re.sub(r'\\begin\{(?:numcases|subnumcases)\}\s*\{([^}]*)\}(.*?)\\end\{(?:numcases|subnumcases)\}', replace_numcases, md_body, flags=re.DOTALL)
    except FigureCompilationError:
        raise
    except Exception as e:
        print(f"TexSoup warning for {tex_path}: {e}")
        # TexSoup が不整合な TeX をパース失敗した際のフォールバック
        md_body = raw_tex
        
        # フォールバック処理でも figure / tikzpicture の SVG 生成を試みる
        def replace_figure_fallback(match):
            nonlocal fig_count
            fig_content = match.group(0)
            # この figure が文書中で何番目か（fig_views と同じ数え方）
            fig_index = len(_FIGURE_ENV_RE.findall(match.string[:match.start()]))
            fig_macro_defs = _macro_defs_for_figure(macro_defs, fig_views, fig_index)
            composite = len(re.findall(r'\\begin\{tikzpicture\}', fig_content)) > 1
            layout_body, layout_caption, layout_label, sublabels = figure_layout_parts(fig_content) if composite else ('', '', '', [])
            m_tikz = re.search(r'\\begin\{tikzpicture\}.*?\\end\{tikzpicture\}', fig_content, re.DOTALL)
            m_cap = re.search(r'\\caption\{([^}]+)\}', fig_content)
            m_lbl = re.search(r'\\label\{([^}]+)\}', fig_content)

            cap_text = m_cap.group(1) if m_cap else ''
            lbl_id = m_lbl.group(1) if m_lbl else f'{fig_prefix}{fig_count}'
            if composite:
                cap_text = layout_caption
                lbl_id = layout_label or f'{fig_prefix}{fig_count}'
            has_outer_label = bool(layout_label) if composite else bool(m_lbl)
            anchor_id = f'problem_{lbl_id}' if problem_figures and has_outer_label else lbl_id

            if m_tikz:
                tikz_code = (f'\\setcounter{{figure}}{{{fig_count - 1}}}\n' + layout_body) if composite else m_tikz.group(0)
                svg_filename = f"{fig_prefix}{fig_count}.svg"
                svg_dest_path = os.path.join(output_svg_dir, svg_filename)
                os.makedirs(output_svg_dir, exist_ok=True)
                if composite:
                    if not compile_tikz_to_svg(tikz_code, svg_dest_path, fig_macro_defs, figure_layout=True):
                        raise FigureCompilationError(f'Composite figure compilation failed: {svg_dest_path}')
                else:
                    compile_tikz_to_svg(tikz_code, svg_dest_path, fig_macro_defs)
                produced_svg_names.add(svg_filename)

                web_img_src = f"{public_img_dir_rel}/{svg_filename}"
                caption_label = f"図 {fig_count}" + (f": {cap_text}" if cap_text else "")
                alt_text = build_fig_alt_text(cap_text, fig_count)
                # 表・図(メインパス)と同様、<figcaption> のタグと本文を空行で分離する（Issue #4）。
                fig_html = f'\n\n<figure id="{anchor_id}">\n  <img src="{web_img_src}" alt="{alt_text}" />\n  <figcaption>\n\n{caption_label}\n\n  </figcaption>\n</figure>\n\n'
                fig_map[lbl_id] = fig_count
                fig_anchors[lbl_id] = anchor_id
                for sublabel in sublabels:
                    subanchor = f'problem_{sublabel}' if problem_figures else sublabel
                    fig_map[sublabel] = fig_count
                    fig_anchors[sublabel] = subanchor
                    fig_html = f'<span id="{subanchor}"></span>\n' + fig_html
                fig_count += 1
                return fig_html
            return fig_content

        md_body = re.sub(r'\\begin\{figure\}.*?\\end\{figure\}', replace_figure_fallback, md_body, flags=re.DOTALL)
        # Tables need the same numbering map in the fallback path as in the
        # parser path; leave references untouched until the shared final pass.
        def replace_table_fallback(match):
            nonlocal tab_count
            code = match.group(0)
            def argument(command):
                found = re.search(r'\\' + command + r'\s*\{', code)
                return _extract_braced(code, found.end() - 1)[0][1:-1] if found else ''
            caption = argument('caption')
            label = argument('label') or f'tab_{tab_count}'
            tab_map[label] = tab_count
            tabular = re.search(r'\\begin\{tabular\}.*?\\end\{tabular\}', code, re.DOTALL)
            content = convert_tabular_block(tabular.group(0)) if tabular else ''
            if caption:
                html = (f'\n\n<figure id="{label}" class="table-wrapper">\n{content}\n'
                        f'  <figcaption>\n\n表 {tab_count}: {caption}\n\n  </figcaption>\n</figure>\n\n')
            else:
                html = f'\n\n<div id="{label}" class="table-wrapper">\n{content}\n</div>\n\n'
            tab_count += 1
            return html

        md_body = re.sub(r'\\begin\{table\}.*?\\end\{table\}', replace_table_fallback, md_body, flags=re.DOTALL)
        md_body = re.sub(r'\\begin\{(align\*?|gather\*?|equation\*?)\}(.*?)\\end\{\1\}', r'\n$$\n\\begin{\1}\2\\end{\1}\n$$\n', md_body, flags=re.DOTALL)

    # physics パッケージ \mqty マクロの標準 LaTeX 行列環境への変換
    md_body = re.sub(r'\\mqty\((.*?)\)', r'\\begin{pmatrix}\1\\end{pmatrix}', md_body, flags=re.DOTALL)
    md_body = re.sub(r'\\mqty\[(.*?)\]', r'\\begin{bmatrix}\1\\end{bmatrix}', md_body, flags=re.DOTALL)
    md_body = re.sub(r'\\mqty\{(.*?)\}', r'\\begin{matrix}\1\\end{matrix}', md_body, flags=re.DOTALL)

    # 見出しと見映えの最終整頓
    md_content = re.sub(r'\\begin\{table\}[^}\n]*|\\end\{table\}|\\centering|\\begin\{center\}|\\end\{center\}|\\endtabular', '', md_body)
    
    # \shadowbox{...} のアンラップ。中身に \begin{tabular}{...}...\end{tabular} 等
    # ネストした {} を含むことが多く、[^}]* の単純な正規表現では最初の '}' で
    # 閉じたと誤認して、本来の閉じ括弧を残したまま欠けた形になってしまう
    # （実例: titech kouki 1990年サマリーの解答表末尾に孤立した "}" が
    # 公開ページにそのまま表示されていた）。_extract_braced で対応を追跡する。
    def _unwrap_shadowbox(text):
        out = []
        i = 0
        n = len(text)
        while i < n:
            j = text.find('\\shadowbox{', i)
            if j == -1:
                out.append(text[i:])
                break
            out.append(text[i:j])
            brace_start = j + len('\\shadowbox')
            snippet, end = _extract_braced(text, brace_start)
            out.append(snippet[1:-1])
            i = end
        return ''.join(out)

    md_content = _unwrap_shadowbox(md_content)

    # フォント・スペーシング・再定義関連不要マクロの完全削除
    md_content = re.sub(r'\\renewcommand\s*\{?\\[a-zA-Z]+\}?\s*(\[[^\]]*\])?\s*\{[^}]*\}', '', md_content)
    md_content = re.sub(r'\\renewcommand\s*\{?[^}\n]+\}?\s*\{[^}]*\}', '', md_content)
    md_content = re.sub(r'\\fontsize\{[^}]*\}\{[^}]*\}', '', md_content)
    md_content = re.sub(r'\\selectfont|\\normalsize|\\noindent|\\vspace\{[^}]*\}|\\hspace\{[^}]*\}|\\pagestyle\{[^}]*\}', '', md_content)

    # 見出しセクションの整形
    # {\bf [XXX]} / \textbf{[XXX]} 形式のセクション見出しを ## 【XXX】 に変換する。
    # 以前は「解」「解説」「方針」の3語だけをハードコードしていたが、実際には
    # 「解2」「別解」「補題1」「研究」等、様々なラベルが同じ書式で使われており、
    # それらは変換対象に含まれず生の LaTeX がそのままページに漏れていた
    # （実例: titech zenki 1988/2 の {\bf [解1]}/{\bf [解2]}）。
    #
    # 裸の \[XXX\]（バックスラッシュ角カッコ）や **[XXX]**、および裸の
    # 【XXX】パススルーは一般化の対象にしない。前2つはコーパス中に「解」等の
    # ラベルでの使用例が無く不要。裸の【XXX】は tikzpicture の node ラベル
    # （例: 【$D$ による判別】）や自動文字起こし注記
    # （\begin{flushright}...\end{flushright} 経由で既に <div class="editorial-note">
    # に変換済みの【自動文字起こし・要確認】）でも使われており、見出しとして
    # 一般化すると図の中身や注記バナーを壊してしまう。
    #
    # 次の「\textbf の Markdown 化」より必ず先に実行すること。\textbf{[解2]} を
    # 先に **[解2]** へ変換してしまうと、この見出し変換が \textbf{...} 形式の
    # ラベルを検出できなくなる（実例: utokyo zenki 1994/5 の \textbf{[研究]}
    # が見出しにならず地の文の **[研究]** のまま漏れていた）。
    def _convert_bf_heading(m):
        label = next(g for g in m.groups() if g is not None)
        return f'\n\n## 【{label}】\n\n'

    md_content = re.sub(
        r'\{\\bf\s*\\?\[([^\]]*)\\?\]\}'
        r'|\\textbf\{\\?\[([^\]]*)\\?\]\}',
        _convert_bf_heading, md_content)

    # \textbf の Markdown 化。\textbf{$1^{\circ}$ 2回} のように中身に {} を含む
    # 場合分け見出しが生の TeX のまま漏れていたため (Issue #971)、中括弧の対応を
    # 数えて切り出す。数式中の \textbf は MathJax に任せる。
    # \underline{...} も Markdown に無いので <u> にする。
    md_content = _convert_text_command(md_content, 'underline', lambda s: f'<u>{s}</u>')
    md_content = _convert_text_command(md_content, 'textbf', lambda s: f'**{s}**')
    md_content = _convert_bf_groups(md_content, lambda s: f'**{s}**')
    # **AAAA****BBBB** や **AAAA** **BBBB** の自動結合 (**AAAABBBB**)
    md_content = re.sub(r'\*\*([^*]+)\*\*\s*\*\*([^*]+)\*\*', r'**\1\2**', md_content)

    # 箇条書き内のディスプレイ数式も、リスト変換時に継続行として字下げできるよう
    # 先に $$ ブロックへ変換する。
    md_content = re.sub(r'\\\[\s*(.*?)\s*\\\]', r'\n$$\n\\begin{align*}\n\1\n\\end{align*}\n$$\n', md_content, flags=re.DOTALL)

    # リスト環境 (\begin{enumerate}, \begin{description}, \begin{itemize}) の HTML/Markdown 番号付きリスト変換 (Issue #509)
    # ネストしたリスト環境も _convert_all_list_envs / _render_list_items が
    # 再帰的に処理する（単純な非貪欲正規表現は入れ子の内側の \end で止まって
    # しまい、外側の残りが生の LaTeX として漏れていた。実例: utokyo zenki
    # 1981/6, 1968/6, 1994/6, 2011/6 等）。
    md_content = _convert_all_list_envs(md_content)

    # \begin{quote}...\end{quote} は Markdown の引用にする。生のまま残ると
    # 問題文に \begin{quote} が文字列として表示される (Issue #898)。
    # リスト項目内の quote は項目の字下げを保たないとリストから抜ける。
    md_content = re.sub(
        r'^([ \t]*)\\begin\{quote\}\s*(.*?)\s*\\end\{quote\}',
        lambda m: '\n' + '\n'.join(
            m.group(1) + '> ' + line.strip() for line in m.group(2).split('\n')) + '\n',
        md_content, flags=re.DOTALL | re.MULTILINE)

    # 冒頭・単独の空の中括弧 {} や不要記号の除去
    md_content = re.sub(r'^\s*\{\}\s*$', '', md_content, flags=re.MULTILINE)
    md_content = re.sub(r'^\s*\{\}\s*', '', md_content, flags=re.MULTILINE)

    # 明示的な TeX 見出し \paragraph{...} / \subparagraph{...} の変換。
    # 場合分けの見出しには \subparagraph{$0\le x\le\dfrac{1}{2}$の時} のように
    # 引数中にネストした {} を含むことが多く、単純な [^}]+ では最初の '}' で
    # 切れてしまうため、_extract_braced で中括弧の対応を数えながら切り出す。
    def _convert_heading_command(text, command, heading_prefix):
        pattern = re.compile(r'\\' + command + r'\*?\s*\{')
        out = []
        i = 0
        while True:
            m = pattern.search(text, i)
            if not m:
                out.append(text[i:])
                break
            out.append(text[i:m.start()])
            braced, end = _extract_braced(text, m.end() - 1)
            inner = braced[1:-1]
            out.append(f'\n\n{heading_prefix} {inner}\n\n')
            i = end
        return ''.join(out)

    md_content = _convert_heading_command(md_content, 'subparagraph', '####')
    md_content = _convert_heading_command(md_content, 'paragraph', '###')

    # \subparagraph (####, 場合分けの各ケース) は見出し自体には左線が引けても
    # 本文との境界が分かりにくい (Issue #584)。見出しから次の見出し
    # (#, ##, ###, #### のいずれか) または \casesend マーカーの直前までを
    # <div class="case-block"> で囲み、本文全体に連続した境界線を引けるように
    # する。\casesend は最後のケースの直後、場合分け全体のまとめ文の手前に
    # 書くと、そのまとめ文が最後のケースの箱に取り込まれるのを防げる
    # （PDF上は空定義で何も出力しない、Web出力からもここで除去する）。
    def _wrap_subparagraph_cases(text):
        boundary_re = re.compile(r'^(#{1,4})[ \t]|\\casesend\b', re.MULTILINE)
        matches = list(boundary_re.finditer(text))
        spans = []
        for idx, m in enumerate(matches):
            if m.group(1) != '####':
                continue
            start = m.start()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
            spans.append((start, end))

        for start, end in reversed(spans):
            block = text[start:end].strip('\n')
            text = text[:start] + f'<div class="case-block">\n\n{block}\n\n</div>\n\n' + text[end:]

        return re.sub(r'\\casesend\b\s*', '', text)

    md_content = _wrap_subparagraph_cases(md_content)

    # theorem, lemma, proposition, corollary, definition, proof 環境のカード化
    md_content = convert_math_environments(md_content)
    # 本文の文末の \qed を右端に寄せた記号にする
    md_content = convert_text_qed(md_content)

    # --------------------------------------------------------------------------
    # 数式ブロック内 \label{...} の自前アンカー化
    # --------------------------------------------------------------------------
    # MathJax (tags:'ams') は \label{eq:1} を "mjx-eqn:eq:1" のような、
    # バージョン依存かつラベルによっては自動連番 ("mjx-eqn:2" 等) にフォール
    # バックする非公開の内部IDに変換してしまい、下で生成する #eq:1 形式の
    # リンクとは一致しない。MathJax のID生成に依存せず、$$...$$ ブロックの
    # 直前に自前の <span id="..."> アンカーを差し込み、\label 自体は数式内
    # から除去する。
    def _promote_math_labels(text):
        def process_block(m):
            block = m.group(0)
            labels = re.findall(r'\\label\{([^}]+)\}', block)
            if not labels:
                return block
            block_clean = re.sub(r'\\label\{[^}]+\}', '', block)
            indent = m.group(1)
            anchors = ''.join(f'{indent}<span id="{lbl}"></span>\n' for lbl in labels)
            return anchors + '\n' + block_clean

        return _MATH_BLOCK_RE.sub(process_block, text)

    md_content = _promote_math_labels(md_content)

    # --------------------------------------------------------------------------
    # 数式参照 (\eqref, \ref, \cref) の Markdown アンカーリンク化処理
    # --------------------------------------------------------------------------
    # \eqref{lbl} -> [(1)](#lbl) や \ref{lbl} -> [(1)](#lbl) への動的変換。
    # \cref{eq:1,eq:2} のような複数ラベル一括参照はカンマ区切りで別々の
    # リンクに分解する（そのまま繋げると #eq:1,eq:2 という実在しない
    # 1つのIDへのリンクになってしまうため）。
    # ただし $$...$$ ブロック（\begin{align} 等の生の LaTeX）内の \cref は、
    # \text{} などの数式の一部として使われている場合があり、Markdown の
    # [..](#..) リンク構文をそのまま埋め込むと KaTeX/MathJax が丸ごとパース
    # 失敗してブロック全体が未レンダリングの生テキストになってしまう。
    # そのためブロック内ではリンク化せず番号だけのプレーンテキストにする。
    def replace_ref_links(m, in_math=False):
        raw_lbls = [l.strip() for l in m.group(2).split(',') if l.strip()]

        def one(lbl):
            # ラベル名の書式 (eq:N, 素の数字, 1a など) によらず、実際の自動採番
            # 位置を計算済みの eq_numbers を最優先で使う。これに無ければ
            # 数式ラベルではない（図表ラベル等）とみなし、名前ベースの
            # 従来ロジックにフォールバックする。
            anchor = lbl
            if lbl in fig_map:
                label = f'図{fig_map[lbl]}'
                anchor = fig_anchors.get(lbl, lbl)
            elif lbl in tab_map:
                label = f'表{tab_map[lbl]}'
            elif lbl in eq_numbers:
                label = f'(式{eq_numbers[lbl]})'
            elif 'eq' in lbl:
                print(f"[tex_to_md] WARNING: no computed number for label '{lbl}' in {tex_path}; "
                      f"falling back to label-name digit (may be wrong)")
                label = f'(式{lbl.split(":")[-1]})'
            elif 'fig' in lbl:
                num = lbl.split(':')[-1]
                label = f'図{num}'
            elif 'tab' in lbl:
                num = lbl.split(':')[-1]
                label = f'表{num}'
            else:
                label = lbl
            if in_math:
                return label
            return f'[{label}](#{anchor})'

        return ','.join(one(lbl) for lbl in raw_lbls)

    REF_RE = re.compile(r'\\(eqref|ref|cref)\{([^}]+)\}')
    # Both display and inline math must receive plain reference text, never
    # Markdown links embedded inside TeX expressions.
    MATH_BLOCK_RE = re.compile(
        r'(?<!\\)\$\$.*?(?<!\\)\$\$|(?<!\\)\$(?!\$)(?:\\.|[^$\\])*(?<!\\)\$',
        re.DOTALL)

    def _convert_refs(text, in_math):
        return REF_RE.sub(lambda m: replace_ref_links(m, in_math=in_math), text)

    non_math_parts = MATH_BLOCK_RE.split(md_content)
    math_parts = MATH_BLOCK_RE.findall(md_content)
    rebuilt = [_convert_refs(non_math_parts[0], in_math=False)]
    for part, block in zip(non_math_parts[1:], math_parts):
        rebuilt.append(_convert_refs(block, in_math=True))
        rebuilt.append(_convert_refs(part, in_math=False))
    md_content = ''.join(rebuilt)
    # \x00EQREF\x00...\x00EQREF\x00 で囲まれた（cref を \eqref 経由でリンク化
    # するために一時的に包んだ）センチネルの剥ぎ取り。$ ではなくセンチネルを
    # 使っているため、前後に隣接する無関係なインライン数式スパンを巻き込む
    # 心配がなく安全に取り除ける。$$...$$ ブロック内（in_math=True）では
    # リンクではなく素のラベルテキストになるため、中身の形は問わず剥ぎ取る。
    md_content = re.sub(r'\x00EQREF\x00(.*?)\x00EQREF\x00', r'\1', md_content, flags=re.DOTALL)

    # --------------------------------------------------------------------------
    # 数式ブロック $$ ... $$ の中のネストされた不要な $ や \displaystyle の除去
    # --------------------------------------------------------------------------
    def clean_math_block_dollars(match):
        indent, block_content = match.group(1, 2)
        # $$...$$ ブロックの中身全体が丸ごと $...$（または $\displaystyle ...$）で
        # 包まれている場合にのみ、その外枠だけを取り除く。以前は [^$]+ で
        # ブロック内のどこにある $...$ にもマッチしていたため、
        # \text{$\vec\ell$の...} のように \text{} 内で本来の数式再突入として
        # 使われている $...$ まで誤って剥がしてしまっていた
        # （titech zenki 1977/3 で発覚）。
        stripped = block_content.strip()
        m = re.fullmatch(r'\$\s*(?:\\displaystyle\s*)?(.+?)\s*\$', stripped, flags=re.DOTALL)
        if m:
            block_clean = indent + m.group(1).strip()
        else:
            block_clean = block_content.rstrip('\n')
        return f"{indent}$$\n{block_clean}\n{indent}$$"

    # A list item indents both $$ delimiters. Match only a pair at the same
    # indentation, and stop if another delimiter appears first; otherwise a
    # later top-level block can absorb the remainder of the list as TeX.
    md_content = _MATH_BLOCK_RE.sub(clean_math_block_dollars, md_content)

    # 本文（数式・図表の外）の強制改行 \\ を <br /> に変換（またはブロック境界直前なら除去）
    md_content = convert_text_linebreaks(md_content)

    # 連続する空行を縮小
    md_content = re.sub(r'\n{3,}', '\n\n', md_content).strip()

    fm_str = "---\n"
    for k, v in frontmatter.items():
        if isinstance(v, list):
            items = ", ".join('"' + str(item).replace('"', '\\"') + '"' for item in v)
            fm_str += f'{k}: [{items}]\n'
        else:
            escaped_v = str(v).replace('"', '\\"')
            fm_str += f'{k}: "{escaped_v}"\n'
    fm_str += "---\n\n"

    os.makedirs(os.path.dirname(output_md_path), exist_ok=True)
    with open(output_md_path, 'w', encoding='utf-8') as f:
        f.write(fm_str + md_content)
    _cleanup_stale_svgs(output_svg_dir, fig_prefix, inline_prefix, produced_svg_names)

def _convert_one_task(task):
    """process_all_src の各ファイル1件分の変換を実行するワーカー関数。
    ProcessPoolExecutor に渡すため、引数は pickle 可能な単純な値のみ
    （tex_path, output_md_path, frontmatter, public_img_dir_rel,
    output_svg_dir のタプル）にしてある。"""
    tex_path, output_md_path, frontmatter, public_img_dir_rel, output_svg_dir = task
    print(f"Converting Clean: {tex_path} -> {output_md_path}")
    convert_tex_clean(tex_path, output_md_path, frontmatter, public_img_dir_rel, output_svg_dir)
    return tex_path


def process_all_src():
    src_root = "src"
    dest_root = "web/src/content/solutions"
    topic_tags = load_topic_tags()

    tasks = []
    for root, _, files in os.walk(src_root):
        for file in files:
            if file in ("problem.tex", "solution.tex"):
                parts = os.path.normpath(root).split(os.sep)
                if len(parts) == 5:
                    uni, category, year, q_num = parts[1], parts[2], parts[3], parts[4]
                    type_str = "summary" if q_num == "0" else ("problem" if file == "problem.tex" else "solution")
                    title_str = build_title(uni, category, year, q_num, type_str)

                    frontmatter = {
                        "university": uni,
                        "category": category,
                        "year": year,
                        "question": q_num,
                        "type": type_str,
                        "title": title_str
                    }

                    if type_str == "solution":
                        tags = topic_tags.get(f"{uni}/{category}/{year}/{q_num}")
                        if tags:
                            frontmatter["tags"] = tags

                    filename = f"{uni}-{category}-{year}-{q_num}-{type_str}.md"
                    output_md_path = os.path.join(dest_root, filename)

                    base_path = os.environ.get("SITE_BASE_PATH", "/").rstrip("/")
                    public_img_dir_rel = f"{base_path}/images/tikz/{uni}/{category}/{year}/{q_num}"
                    output_svg_dir = os.path.join("web", "public", "images", "tikz", uni, category, year, q_num)

                    tex_path = os.path.join(root, file)
                    tasks.append((tex_path, output_md_path, frontmatter, public_img_dir_rel, output_svg_dir))

    # 各ファイルの変換（TikZ図があれば LuaLaTeX コンパイルを含む）は他のファイルと
    # 完全に独立しているため、ProcessPoolExecutor で並列化する。compile_tikz_to_svg
    # は図ごとに tempfile.mkdtemp() で個別の一時ディレクトリを使うため、
    # 複数プロセスから同時に呼んでも衝突しない。
    #
    # as_completed でループしつつ future.result() を呼ぶことで、逐次版と同じ
    # 「どれか1件でも例外が出たら即座に全体を失敗させる」挙動を保つ
    # （例外を握りつぶして変換漏れに気づけなくなることを避ける）。
    start_time = time.monotonic()
    max_workers = os.cpu_count() or 4
    with ProcessPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(_convert_one_task, t) for t in tasks]
        for future in as_completed(futures):
            future.result()

    _prune_orphan_tikz_outputs([t[4] for t in tasks])
    elapsed = time.monotonic() - start_time
    print(f"[tex_to_md] Completed {len(tasks)} files in {elapsed:.1f}s.")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Convert TeX problem/solution files to Markdown and TikZ SVGs.")
    parser.add_argument("target", nargs="?", help="Optional single .tex file path to convert.")
    parser.add_argument(
        "--force-tikz", "--force",
        action="store_true",
        dest="force_tikz",
        help="Bypass the TikZ SVG hash cache and recompile all figures.",
    )
    return parser.parse_args(argv)


if __name__ == '__main__':
    args = parse_args()
    if args.force_tikz:
        os.environ["TEX_TO_MD_FORCE_TIKZ"] = "1"
    if args.target:
        target_path = args.target
        parts = os.path.normpath(target_path).split(os.sep)
        if len(parts) >= 6:
            # src/titech/zenki/2000/1/problem.tex
            uni, category, year, q_num = parts[1], parts[2], parts[3], parts[4]
            file = parts[5]
            type_str = "summary" if q_num == "0" else ("problem" if file == "problem.tex" else "solution")
            title_str = build_title(uni, category, year, q_num, type_str)
            frontmatter = {
                "university": uni,
                "category": category,
                "year": year,
                "question": q_num,
                "type": type_str,
                "title": title_str
            }
            if type_str == "solution":
                tags = load_topic_tags().get(f"{uni}/{category}/{year}/{q_num}")
                if tags:
                    frontmatter["tags"] = tags
            dest_root = "web/src/content/solutions"
            filename = f"{uni}-{category}-{year}-{q_num}-{type_str}.md"
            output_md_path = os.path.join(dest_root, filename)
            base_path = os.environ.get("SITE_BASE_PATH", "/").rstrip("/")
            public_img_dir_rel = f"{base_path}/images/tikz/{uni}/{category}/{year}/{q_num}"
            output_svg_dir = os.path.join("web", "public", "images", "tikz", uni, category, year, q_num)
            print(f"Pinpoint Converting: {target_path} -> {output_md_path}")
            convert_tex_clean(target_path, output_md_path, frontmatter, public_img_dir_rel, output_svg_dir)
            print("Pinpoint Conversion Finished!")
    else:
        process_all_src()
