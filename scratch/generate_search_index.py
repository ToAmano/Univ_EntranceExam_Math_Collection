#!/usr/bin/env python3
"""generate_search_index.py

Builds a compact client-side full-text keyword search index from:
- src/<univ>/<cat>/<year>/<q>/problem.tex
- src/<univ>/<cat>/<year>/<q>/solution.tex
- data/problem_groups.yaml

Outputs web/public/search-index.json for lazy-loading on /search/.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
GROUPS_PATH = ROOT / "data/problem_groups.yaml"
OUTPUT_PATH = ROOT / "web/public/search-index.json"

CAPTION_RE = re.compile(r"\\caption\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}")
COMMENT_RE = re.compile(r"(?<!\\)%[^\n]*")
TIKZ_RE = re.compile(r"\\begin\{tikzpicture\}.*?\\end\{tikzpicture\}", re.DOTALL)
FIG_TAB_RE = re.compile(r"\\begin\{(?:figure|table)\}.*?\\end\{(?:figure|table)\}", re.DOTALL)
SIMPLE_FRAC_RE = re.compile(r"\\(?:d|t)?frac\{([^{}]+)\}\{([^{}]+)\}")
SIMPLE_SQRT_RE = re.compile(r"\\sqrt\{([^{}]+)\}")

# Commands whose inner {...} text is meaningful prose/math to keep.
UNWRAP_CMDS_RE = re.compile(
    r"\\(?:paragraph|subparagraph|textbf|text|mathrm|mathbf|mathit|underline|boxed|emph)\{([^{}]*)\}"
)

DROP_ARG_CMDS_RE = re.compile(
    r"\\(?:documentclass(?:\[[^\]]*\])?|usepackage(?:\[[^\]]*\])?|subfile|input|label|cref|eqref|ref|tdplotsetmaincoords|setcounter|rhead|setlength|hspace\*?|vspace\*?)\{[^{}]*\}(?:\{[^{}]*\})*"
)

MATH_SYMBOL_REPLACEMENTS = [
    (r"\\leqq(?![A-Za-z])", "≦"),
    (r"\\leq(?![A-Za-z])", "≦"),
    (r"\\le(?![A-Za-z])", "≦"),
    (r"\\geqq(?![A-Za-z])", "≧"),
    (r"\\geq(?![A-Za-z])", "≧"),
    (r"\\ge(?![A-Za-z])", "≧"),
    (r"\\neq(?![A-Za-z])", "≠"),
    (r"\\ne(?![A-Za-z])", "≠"),
    (r"\\times(?![A-Za-z])", "×"),
    (r"\\cdot(?![A-Za-z])", "・"),
    (r"\\cdots(?![A-Za-z])", "…"),
    (r"\\ldots(?![A-Za-z])", "…"),
    (r"\\dots(?![A-Za-z])", "…"),
    (r"\\pm(?![A-Za-z])", "±"),
    (r"\\mp(?![A-Za-z])", "∓"),
    (r"\\infty(?![A-Za-z])", "∞"),
    (r"\\int(?![A-Za-z])", "∫"),
    (r"\\sum(?![A-Za-z])", "Σ"),
    (r"\\prod(?![A-Za-z])", "Π"),
    (r"\\sqrt(?![A-Za-z])", "√"),
    (r"\\pi(?![A-Za-z])", "π"),
    (r"\\theta(?![A-Za-z])", "θ"),
    (r"\\alpha(?![A-Za-z])", "α"),
    (r"\\beta(?![A-Za-z])", "β"),
    (r"\\gamma(?![A-Za-z])", "γ"),
    (r"\\delta(?![A-Za-z])", "δ"),
    (r"\\lambda(?![A-Za-z])", "λ"),
    (r"\\sigma(?![A-Za-z])", "σ"),
    (r"\\omega(?![A-Za-z])", "ω"),
    (r"\\varphi(?![A-Za-z])", "φ"),
    (r"\\phi(?![A-Za-z])", "φ"),
    (r"\\Leftrightarrow(?![A-Za-z])", "⇔"),
    (r"\\Longleftrightarrow(?![A-Za-z])", "⇔"),
    (r"\\Rightarrow(?![A-Za-z])", "⇒"),
    (r"\\Leftarrow(?![A-Za-z])", "⇐"),
    (r"\\rightarrow(?![A-Za-z])", "→"),
    (r"\\to(?![A-Za-z])", "→"),
    (r"\\in(?![A-Za-z])", "∈"),
    (r"\\subset(?![A-Za-z])", "⊂"),
    (r"\\subseteq(?![A-Za-z])", "⊆"),
    (r"\\cap(?![A-Za-z])", "∩"),
    (r"\\cup(?![A-Za-z])", "∪"),
    (r"\\angle(?![A-Za-z])", "∠"),
    (r"\\triangle(?![A-Za-z])", "△"),
    (r"\\overrightarrow(?![A-Za-z])", "vec "),
    (r"\\vec(?![A-Za-z])", "vec "),
]

NOISE_CMDS_RE = re.compile(
    r"\\(?:begin|end)\{[^}]*\}(?:\[[^\]]*\])?|"
    r"\\(?:item(?:\[[^\]]*\])?|notag|nonumber|qed|casesend|centering|noindent|"
    r"quad|qquad|displaystyle|textstyle|scriptstyle|bf|bfseries|itshape|"
    r"left|right|bigl|bigr|Bigl|Bigr|biggl|biggr|limits|nolimits|"
    r"hfill|newline|newpage|clearpage|null|dfrac|tfrac|frac|boxed|"
    r"text|mathrm|mathbf|mathit)(?![A-Za-z])"
)

SHORT_ESCAPES_RE = re.compile(r"\\([,:;! \[\]\(\)])")


def clean_tex_for_search(text: str) -> str:
    """Strip TeX boilerplate/TikZ while preserving readable prose, captions, and math."""
    if not text:
        return ""

    text = COMMENT_RE.sub("", text)

    # Keep captions from figure/table blocks before stripping diagram code.
    captions = [m.group(1).strip() for m in CAPTION_RE.finditer(text) if m.group(1).strip()]

    text = TIKZ_RE.sub(" ", text)
    text = FIG_TAB_RE.sub(" ", text)
    text = re.sub(r"\\begin\{oframed\}.*?\\end\{oframed\}", " ", text, flags=re.DOTALL)
    text = DROP_ARG_CMDS_RE.sub(" ", text)

    for _ in range(3):
        text = UNWRAP_CMDS_RE.sub(r" \1 ", text)
        text = SIMPLE_FRAC_RE.sub(r"\1/\2", text)
        text = SIMPLE_SQRT_RE.sub(r"√(\1)", text)

    for pattern, repl in MATH_SYMBOL_REPLACEMENTS:
        text = re.sub(pattern, repl, text)

    text = NOISE_CMDS_RE.sub(" ", text)
    text = SHORT_ESCAPES_RE.sub(" ", text)

    # Strip remaining backslashes before ASCII command names (e.g., \sin -> sin, \log -> log).
    text = re.sub(r"\\([A-Za-z]+)", r" \1 ", text)
    text = text.replace("\\\\", " ").replace("&", " ").replace("$", " ")
    text = text.replace("{", "").replace("}", "")
    text = text.replace("`", "")

    if captions:
        cleaned_caps = " ".join(clean_caption(c) for c in captions)
        text = f"{text} {cleaned_caps}"

    return re.sub(r"\s+", " ", text).strip()


def clean_caption(caption: str) -> str:
    """Clean caption TeX lightly without recursion."""
    for _ in range(2):
        caption = UNWRAP_CMDS_RE.sub(r" \1 ", caption)
        caption = SIMPLE_FRAC_RE.sub(r"\1/\2", caption)
        caption = SIMPLE_SQRT_RE.sub(r"√(\1)", caption)
    for pattern, repl in MATH_SYMBOL_REPLACEMENTS:
        caption = re.sub(pattern, repl, caption)
    caption = NOISE_CMDS_RE.sub(" ", caption)
    caption = SHORT_ESCAPES_RE.sub(" ", caption)
    caption = re.sub(r"\\([A-Za-z]+)", r" \1 ", caption)
    caption = caption.replace("$", " ").replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", caption).strip()


def _unquote_yaml_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _strip_yaml_comment(line: str) -> str:
    """Strip unquoted trailing YAML comments."""
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx]
    return line


def load_groups_by_pid(groups_path: Path = GROUPS_PATH) -> dict[str, list[str]]:
    """Map problem ID (univ/cat/year/q) to unique curated group names using stdlib only."""
    if not groups_path.exists():
        return {}
    mapping: dict[str, list[str]] = {}
    current_name = ""
    in_pid_list = False

    for raw_line in groups_path.read_text(encoding="utf-8").splitlines():
        line = _strip_yaml_comment(raw_line).rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("- id:"):
            current_name = ""
            in_pid_list = False
            continue
        if stripped.startswith("name:"):
            current_name = _unquote_yaml_scalar(stripped[len("name:") :])
            in_pid_list = False
            continue
        if stripped.startswith(("problems:", "related:")):
            in_pid_list = True
            continue
        if in_pid_list and stripped.startswith("- "):
            pid = _unquote_yaml_scalar(stripped[2:])
            if pid and current_name:
                lst = mapping.setdefault(pid, [])
                if current_name not in lst:
                    lst.append(current_name)
            continue
        in_pid_list = False
    return mapping


def build_search_index(src_dir: Path = SRC_DIR, groups_path: Path = GROUPS_PATH) -> dict[str, object]:
    """Scan src_dir and return the compact search index payload."""
    groups_by_pid = load_groups_by_pid(groups_path)
    items: dict[str, dict[str, object]] = {}

    for sfile in sorted(src_dir.glob("*/*/*/*/solution.tex")):
        rel = sfile.relative_to(src_dir)
        if len(rel.parts) < 5:
            continue
        uni, cat, year, q = rel.parts[:4]
        if not (q.isdigit() and int(q) >= 1 and year.isdigit()):
            continue
        pid = f"{uni}/{cat}/{year}/{q}"
        slug = f"{uni}-{cat}-{year}-{q}-solution"
        pfile = sfile.parent / "problem.tex"

        prob_raw = pfile.read_text(encoding="utf-8", errors="ignore") if pfile.exists() else ""
        sol_raw = sfile.read_text(encoding="utf-8", errors="ignore")

        entry: dict[str, object] = {
            "p": clean_tex_for_search(prob_raw),
            "s": clean_tex_for_search(sol_raw),
        }
        groups = groups_by_pid.get(pid)
        if groups:
            entry["g"] = groups
        items[slug] = entry

    return {"version": 1, "items": items}


def write_search_index(output_path: Path = OUTPUT_PATH, src_dir: Path = SRC_DIR, groups_path: Path = GROUPS_PATH) -> int:
    """Write the search index atomically and return number of indexed problems."""
    payload = build_search_index(src_dir=src_dir, groups_path=groups_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".search_index_", dir=str(output_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        os.chmod(tmp, 0o644)
        os.replace(tmp, output_path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return len(payload["items"])


def main() -> None:
    count = write_search_index()
    size_kb = OUTPUT_PATH.stat().st_size / 1024
    print(f"Generated {OUTPUT_PATH} ({count} problems, {size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
