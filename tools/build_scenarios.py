"""Сборка PDF «Сценарии использования по ролям» из docs/scenarios/scenarios.html.

    python tools/build_scenarios.py

Headless Chromium (Playwright) → docs/scenarios/Сценарии_использования.pdf (страницы 1920×1080),
проверка шрифтов (только Onest) и превью страниц в var/scenarios_preview/.
"""
import pathlib
import sys

from playwright.sync_api import sync_playwright

try:
    import pymupdf as fitz
except ImportError:
    import fitz

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "scenarios" / "scenarios.html"
PDF = ROOT / "docs" / "scenarios" / "Сценарии_использования.pdf"
PREVIEW = ROOT / "var" / "scenarios_preview"


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        failed: list[str] = []
        page.on("requestfailed", lambda r: failed.append(r.url))
        page.goto(SRC.as_uri(), wait_until="load")
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(300)
        overflow = page.evaluate("""Array.from(document.querySelectorAll('.page')).map((s, i) => {
            const r = s.getBoundingClientRect(); let worst = 0;
            s.querySelectorAll('*').forEach(e => { const b = e.getBoundingClientRect();
              if (b.height && !e.closest('.foot')) worst = Math.max(worst, b.bottom - r.top); });
            return [i + 1, Math.round(worst)]; })""")
        page.pdf(path=str(PDF), width="1920px", height="1080px", print_background=True,
                 margin={"top": "0", "right": "0", "bottom": "0", "left": "0"}, prefer_css_page_size=True)
        browser.close()
    if failed:
        print("Не загрузились ресурсы:", failed)
        return 1
    doc = fitz.open(PDF)
    fonts = sorted({(f[3] or "без имени") for pg in doc for f in pg.get_fonts(full=True)})
    PREVIEW.mkdir(parents=True, exist_ok=True)
    for i, pg in enumerate(doc, 1):
        pg.get_pixmap(matrix=fitz.Matrix(1920 / pg.rect.width, 1080 / pg.rect.height)).save(PREVIEW / f"page-{i:02d}.png")
    print(f"PDF: {PDF}\nСтраниц: {doc.page_count}\nШрифты: {', '.join(fonts)}")
    tight = [f"{n}: {b}px" for n, b in overflow if b > 1000]
    print("Низ контента по страницам (до подвала ~1000px):", overflow)
    if tight:
        print("ВНИМАНИЕ, контент заходит на подвал:", tight)
    bad = [f for f in fonts if "onest" not in f.lower()]
    if bad:
        print("ОШИБКА: шрифты не Onest:", bad)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
