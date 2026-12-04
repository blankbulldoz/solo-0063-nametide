from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "static"
EXAMPLES = ROOT / "examples"
ASSETS = frozenset({"index.html", "theme.css", "layout.css", "app.js", "api.js", "render.js",
                    "actions.js", "release.js", "bootstrap.js"})
