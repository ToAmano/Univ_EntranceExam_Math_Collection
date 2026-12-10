"""Build a small GitHub Pages site that forwards old archive URLs."""

import argparse
from html import escape
from pathlib import Path
from urllib.parse import quote


VERIFICATION_TOKEN = "ln8dYR-Jf-TTw5pvDyCe5vkziWE6VWTNKAdq4fG7RLk"


def build_redirects(site_dir: Path, output_dir: Path, new_origin: str) -> int:
    site_dir = site_dir.resolve()
    output_dir = output_dir.resolve()
    if output_dir == site_dir or site_dir in output_dir.parents:
        raise ValueError("output directory must be outside the built site")
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError("output directory must be empty")
    if not new_origin.startswith("https://"):
        raise ValueError("new origin must use HTTPS")

    count = 0
    for source in site_dir.rglob("*.html"):
        relative = source.relative_to(site_dir)
        if relative.name == "index.html":
            route = "/" if relative.parent == Path(".") else f"/{relative.parent.as_posix()}/"
        else:
            route = f"/{relative.as_posix()}"
        # The old problem URLs already canonicalize to their solution pages.
        # Send them straight there instead of creating a redirect chain.
        if relative.name == "index.html" and relative.parent.name.endswith("-problem"):
            solution_relative = relative.parent.with_name(
                f"{relative.parent.name[:-len('-problem')]}-solution"
            ) / "index.html"
            if (site_dir / solution_relative).is_file():
                route = f"/{solution_relative.parent.as_posix()}/"
        target = f"{new_origin.rstrip('/')}{quote(route, safe='/%')}"
        escaped_target = escape(target, quote=True)
        destination = output_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            "<!doctype html>\n"
            '<html lang="ja"><head><meta charset="utf-8">\n'
            f'<meta name="google-site-verification" content="{VERIFICATION_TOKEN}">\n'
            f'<meta http-equiv="refresh" content="0;url={escaped_target}">\n'
            f'<link rel="canonical" href="{escaped_target}">\n'
            "<title>ページは移転しました</title></head><body>\n"
            f'<p>ページは<a href="{escaped_target}">こちら</a>に移転しました．</p>\n'
            "</body></html>\n",
            encoding="utf-8",
        )
        count += 1

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--origin", default="https://math.toamano.jp")
    args = parser.parse_args()
    print(f"Generated {build_redirects(args.site_dir, args.output_dir, args.origin)} redirect pages")
