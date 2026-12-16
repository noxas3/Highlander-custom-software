"""
Build a single-file preview of the touchscreen that runs in any browser
with no Pi and no Python running.

    python tools/build_preview.py dist/preview.html

It takes the real ui/index.html, ui/style.css and ui/app.js, and puts
tools/preview_sim.js (a pretend car written in JavaScript) in front of
app.js, so the screen talks to that instead of the Pi.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build() -> str:
    html = (ROOT / "ui" / "index.html").read_text()
    css = (ROOT / "ui" / "style.css").read_text()
    app = (ROOT / "ui" / "app.js").read_text()
    sim = (ROOT / "tools" / "preview_sim.js").read_text()

    # Inline the stylesheet and scripts (a one-file page can't load others)
    html = html.replace('<link rel="stylesheet" href="/ui/style.css">', f"<style>\n{css}\n</style>")
    html = html.replace('<script src="/ui/app.js"></script>', f"<script>\n{sim}\n</script>\n<script>\n{app}\n</script>")
    # Title, search description, and a preview-only button to show the set-aside climate bar
    html = html.replace("<title>Hamish</title>", (
        "<title>Hamish head unit preview</title>\n"
        '  <meta name="claude:search" content="Interactive preview of a Tesla-style car touchscreen for a '
        "Toyota Highlander: music player, backup camera with guide lines, OBD2 car health and fault codes, "
        'software updates and a simulated car you can put in reverse or switch off.">'))
    html = html.replace(
        '<button data-sim="sim.drive">Resume drive loop</button>',
        '<button data-sim="sim.drive">Resume drive loop</button>\n'
        '    <button data-sim="sim.climate">Show set-aside climate bar</button>')
    # The backup defrost button belongs to the climate board, set aside for now
    html = html.replace('<button data-sim="sim.defrost_button">Backup defrost btn</button>', "")
    return html


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "dist/preview.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build())
    print(f"Wrote {out}")
