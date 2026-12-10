"""Tests for TikZ SVG hash caching and stale output cleanup in tex_to_md."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scratch import tex_to_md


def _mock_compile_env(monkeypatch, calls):
    orig_exists = tex_to_md.os.path.exists
    monkeypatch.setattr(tex_to_md.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(tex_to_md.os.path, "exists", lambda p: True if str(p).startswith("/usr/bin/") else orig_exists(p))

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == "lualatex":
            out_opt = next(a for a in cmd if a.startswith("-output-directory="))
            out_dir = Path(out_opt.split("=", 1)[1])
            (out_dir / "fig.pdf").write_bytes(b"%PDF-1.4\n")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[0].endswith("pdfcrop"):
            Path(cmd[-1]).write_bytes(b"%PDF-1.4 cropped\n")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[0].endswith("pdftocairo"):
            Path(cmd[-1]).write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    monkeypatch.setattr(tex_to_md, "_run_subprocess", fake_run)


def test_compile_tikz_hits_cache_and_invalidates_on_change(tmp_path, monkeypatch):
    calls = []
    _mock_compile_env(monkeypatch, calls)

    svg = tmp_path / "fig_1.svg"
    code = r"\begin{tikzpicture}\draw (0,0)--(1,1);\end{tikzpicture}"

    assert tex_to_md.compile_tikz_to_svg(code, str(svg), macro_defs=r"\def\a{1}")
    assert len(calls) == 2  # lualatex + pdftocairo
    assert svg.is_file()
    assert (tmp_path / "fig_1.svg.sha256").is_file()

    # Second run with identical input skips compilation completely
    calls.clear()
    assert tex_to_md.compile_tikz_to_svg(code, str(svg), macro_defs=r"\def\a{1}")
    assert calls == []

    # Changing macro_defs invalidates cache
    calls.clear()
    assert tex_to_md.compile_tikz_to_svg(code, str(svg), macro_defs=r"\def\a{2}")
    assert len(calls) == 2

    # Changing figure_layout invalidates cache
    calls.clear()
    assert tex_to_md.compile_tikz_to_svg(code, str(svg), macro_defs=r"\def\a{2}", figure_layout=True)
    assert len(calls) == 3  # lualatex + pdfcrop + pdftocairo

    # Empty SVG invalidates cache even when .sha256 exists
    svg.write_bytes(b"")
    calls.clear()
    assert tex_to_md.compile_tikz_to_svg(code, str(svg), macro_defs=r"\def\a{2}", figure_layout=True)
    assert len(calls) == 3


def test_force_flag_and_env_bypass_cache(tmp_path, monkeypatch):
    calls = []
    _mock_compile_env(monkeypatch, calls)

    svg = tmp_path / "fig_1.svg"
    code = r"\begin{tikzpicture}\draw (0,0)--(1,0);\end{tikzpicture}"

    assert tex_to_md.compile_tikz_to_svg(code, str(svg))
    assert len(calls) == 2

    calls.clear()
    assert tex_to_md.compile_tikz_to_svg(code, str(svg), force=True)
    assert len(calls) == 2

    monkeypatch.setenv("TEX_TO_MD_FORCE_TIKZ", "1")
    calls.clear()
    assert tex_to_md.compile_tikz_to_svg(code, str(svg))
    assert len(calls) == 2


def test_failed_compile_removes_stale_cache(tmp_path, monkeypatch):
    svg = tmp_path / "fig_1.svg"
    cache = tmp_path / "fig_1.svg.sha256"
    cache.write_text("stale-hash\n", encoding="utf-8")

    monkeypatch.setattr(
        tex_to_md,
        "_run_subprocess",
        lambda cmd, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="error"),
    )
    assert not tex_to_md.compile_tikz_to_svg(
        r"\begin{tikzpicture}\broken\end{tikzpicture}",
        str(svg),
        force=True,
    )
    assert not cache.exists()


def test_web_public_svg_keeps_sidecar_outside_public_dir(tmp_path, monkeypatch):
    svg_root = tmp_path / "web" / "public" / "images" / "tikz"
    cache_root = tmp_path / "scratch" / ".tikz_cache"
    monkeypatch.setattr(tex_to_md, "TIKZ_SVG_ROOT", str(svg_root))
    monkeypatch.setenv("TEX_TO_MD_TIKZ_CACHE_DIR", str(cache_root))

    target_svg = svg_root / "utokyo" / "zenki" / "2015" / "3" / "fig_1.svg"
    cache_path = Path(tex_to_md._tikz_cache_path(str(target_svg)))
    assert cache_path == cache_root / "utokyo" / "zenki" / "2015" / "3" / "fig_1.svg.sha256"
    assert not str(cache_path).startswith(str(svg_root))


def test_cleanup_stale_svgs_keeps_sibling_types_and_external_images(tmp_path):
    svg_dir = tmp_path / "imgs"
    svg_dir.mkdir()
    for name in ("fig_1.svg", "fig_2.svg", "inline_2.svg", "fig_problem_1.svg", "photo.png"):
        (svg_dir / name).write_text("<svg/>", encoding="utf-8")
        (svg_dir / f"{name}.sha256").write_text("abc\n", encoding="utf-8")

    tex_to_md._cleanup_stale_svgs(str(svg_dir), "fig_", "inline_", {"fig_1.svg"})

    assert (svg_dir / "fig_1.svg").exists()
    assert not (svg_dir / "fig_2.svg").exists()
    assert not (svg_dir / "fig_2.svg.sha256").exists()
    assert not (svg_dir / "inline_2.svg").exists()
    assert not (svg_dir / "inline_2.svg.sha256").exists()
    # Sibling problem figure & external asset remain untouched
    assert (svg_dir / "fig_problem_1.svg").exists()
    assert (svg_dir / "photo.png").exists()


def test_parse_args_supports_force_tikz():
    args = tex_to_md.parse_args(["--force-tikz", "src/utokyo/zenki/2015/3/solution.tex"])
    assert args.force_tikz is True
    assert args.target == "src/utokyo/zenki/2015/3/solution.tex"
