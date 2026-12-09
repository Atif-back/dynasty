"""Сборка PDF презентации из presentation/slides.html и проверка результата.

    python tools/build_slides.py

1. Headless Chromium (Playwright) печатает slides.html в PDF 1920×1080 px без полей
   → presentation/Презентация_Джеруй.pdf.
2. Проверка через PyMuPDF: число страниц (не больше 12), шрифты на каждой странице
   (допустим только Onest), превью страниц → presentation/preview/slide-NN.png.
Код завершения 0 — всё в порядке, 1 — нарушено ограничение.
"""
import pathlib
import sys

from playwright.sync_api import sync_playwright

try:
    import pymupdf as fitz
except ImportError:  # старые версии PyMuPDF
    import fitz

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "presentation" / "slides.html"
PDF = ROOT / "presentation" / "Презентация_Джеруй.pdf"
PREVIEW = ROOT / "presentation" / "preview"
MAX_PAGES = 12


def build() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        failed = []
        page.on("requestfailed", lambda r: failed.append(r.url))
        page.goto(SRC.as_uri(), wait_until="load")
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(300)
        onest = page.evaluate("document.fonts.check('500 40px Onest')")
        external = page.evaluate(
            "Array.from(document.querySelectorAll('[src],[href]'))"
            ".map(e => e.getAttribute('src') || e.getAttribute('href'))"
            ".filter(u => /^(https?:)?\\/\\//.test(u))")
        page.pdf(path=str(PDF), width="1920px", height="1080px", print_background=True,
                 margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
                 prefer_css_page_size=True)
        browser.close()
    print(f"PDF: {PDF}")
    print(f"Onest загружен: {onest}")
    if failed:
        print("Не загрузились ресурсы:", *failed, sep="\n  ")
    if external:
        print("Внешние ссылки:", *external, sep="\n  ")
    if failed or external or not onest:
        sys.exit(1)


def check() -> int:
    doc = fitz.open(PDF)
    problems = []
    print(f"Страниц: {doc.page_count}")
    if doc.page_count > MAX_PAGES:
        problems.append(f"страниц больше {MAX_PAGES}")
    all_fonts = set()
    PREVIEW.mkdir(parents=True, exist_ok=True)
    for old in PREVIEW.glob("slide-*.png"):
        old.unlink()
    for i, page in enumerate(doc, start=1):
        # Type 3 без имени — так Chromium встраивает переменный шрифт; считаем нарушением.
        fonts = sorted({(f[3] or f"{f[2]} без имени ({f[4]})") for f in page.get_fonts(full=True)})
        all_fonts.update(fonts)
        w, h = page.rect.width, page.rect.height
        print(f"  {i:02d}: {w:.0f}×{h:.0f} pt, шрифты: {', '.join(fonts) or 'нет'}")
        pix = page.get_pixmap(matrix=fitz.Matrix(1920 / w, 1080 / h))
        pix.save(PREVIEW / f"slide-{i:02d}.png")
    bad = sorted(f for f in all_fonts if "onest" not in f.lower())
    print("Шрифты документа:", ", ".join(sorted(all_fonts)))
    if bad:
        problems.append("шрифты не Onest: " + ", ".join(bad))
    print(f"Превью: {PREVIEW}")
    if problems:
        print("ОШИБКА:", "; ".join(problems))
        return 1
    print("Проверка пройдена")
    return 0


if __name__ == "__main__":
    build()
    sys.exit(check())
