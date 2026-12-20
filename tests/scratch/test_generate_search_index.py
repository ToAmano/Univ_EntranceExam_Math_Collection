import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scratch"))

from generate_search_index import build_search_index, clean_tex_for_search, load_groups_by_pid


class GenerateSearchIndexTests(unittest.TestCase):
    def test_clean_tex_strips_tikz_comments_and_boilerplate_while_keeping_caption_and_math(self):
        tex = r"""
\documentclass[../../main.tex]{subfiles}
\begin{document}
\begin{oframed}
  \subfile{problem}
\end{oframed}
% hidden comment
{\bf [解答]}
\begin{figure}[htb]
  \centering
  \begin{tikzpicture}
    \draw[blue!85!black] (0,0) -- (1,1);
  \end{tikzpicture}
  \caption{放物線と通過領域の境界}
  \label{fig:sample}
\end{figure}
\paragraph{(1)}
\begin{align}
  f(x)=\dfrac{1}{2}\sin x + \sqrt{3}\cos2\theta \geqq 0
\end{align}
\qed
\end{document}
"""
        cleaned = clean_tex_for_search(tex)
        self.assertNotIn("tikzpicture", cleaned)
        self.assertNotIn("hidden comment", cleaned)
        self.assertNotIn("documentclass", cleaned)
        self.assertNotIn("oframed", cleaned)
        self.assertIn("放物線と通過領域の境界", cleaned)
        self.assertIn("1/2", cleaned)
        self.assertIn("sin x", cleaned)
        self.assertIn("√(3)", cleaned)
        self.assertIn("cos 2θ ≧ 0", cleaned)

    def test_build_search_index_combines_problem_solution_and_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            qdir = src / "utokyo" / "zenki" / "2024" / "1"
            qdir.mkdir(parents=True)
            (qdir / "problem.tex").write_text(r"正四面体$OABC$の体積を求めよ．", encoding="utf-8")
            (qdir / "solution.tex").write_text(r"コーシー・シュワルツの不等式より$\int_0^1 x\,dx = \dfrac{1}{2}$．", encoding="utf-8")

            # Summary q=0 should be excluded
            sdir = src / "utokyo" / "zenki" / "2024" / "0"
            sdir.mkdir(parents=True)
            (sdir / "solution.tex").write_text("全体総評", encoding="utf-8")

            groups_file = root / "problem_groups.yaml"
            groups_file.write_text(
                "- id: tetra\n  name: 正四面体の体積\n  problems:\n    - utokyo/zenki/2024/1\n  related: []\n",
                encoding="utf-8",
            )

            payload = build_search_index(src_dir=src, groups_path=groups_file)
            self.assertEqual(payload["version"], 1)
            self.assertEqual(list(payload["items"].keys()), ["utokyo-zenki-2024-1-solution"])
            item = payload["items"]["utokyo-zenki-2024-1-solution"]
            self.assertEqual(item["g"], ["正四面体の体積"])
            self.assertIn("正四面体", item["p"])
            self.assertIn("コーシー・シュワルツの不等式", item["s"])
            self.assertIn("∫", item["s"])
            self.assertIn("1/2", item["s"])

    def test_load_groups_by_pid_matches_real_catalog(self):
        groups_file = Path(__file__).resolve().parents[2] / "data" / "problem_groups.yaml"
        mapping = load_groups_by_pid(groups_file)
        self.assertGreater(len(mapping), 1000)
        self.assertIn("パラメータ積分の最大最小", mapping["utokyo/zenki/2024/2"])


if __name__ == "__main__":
    unittest.main()
