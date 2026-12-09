"""Сборка PDF презентации из presentation/slides.html и проверка результата.

    python tools/build_slides.py

1. Headless Chromium (Playwright) печатает slides.html в PDF 1280×720 px (16:9) без полей
   → presentation/Презентация_Джеруй.pdf. Перед печатью проверяется вёрстка: ни один элемент
   не выходит за границы своего слайда и нет текста мельче 16 px.
2. Проверка через PyMuPDF: число страниц (не больше 12 и равно числу слайдов), шрифты на каждой
   странице (допустим только Onest), превью страниц → presentation/preview/slide-NN.png.
Код завершения 0 — всё в порядке, 1 — нарушено ограничение.
"""
import pathlib
import sys

from playwright.sync_api import sync_playwright

try:
    import pymupdf as fitz
except ImportError:  # старые версии PyMuPDF
    import fitz

sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # «×» в выводе ломает консоль cp1251

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "presentation" / "slides.html"
PDF = ROOT / "presentation" / "Презентация_Джеруй.pdf"
PREVIEW = ROOT / "presentation" / "preview"
WIDTH, HEIGHT = 1280, 720
MAX_PAGES = 12
MIN_FONT_PX = 16

# Элементы, вылезающие за слайд, и текст мельче MIN_FONT_PX.
LAYOUT_JS = """(minFont) => {
  const small = [], overflow = [];
  document.querySelectorAll('.slide').forEach((s, i) => {
    const sr = s.getBoundingClientRect();
    const n = String(i + 1).padStart(2, '0');
    s.querySelectorAll('*').forEach(el => {
      const r = el.getBoundingClientRect();
      if (!r.width && !r.height) return;
      const text = Array.from(el.childNodes).filter(t => t.nodeType === 3).map(t => t.textContent).join('').trim();
      if (text) {
        const fs = parseFloat(getComputedStyle(el).fontSize);
        if (fs < minFont) small.push(`${n}: ${fs}px «${text.slice(0, 40)}»`);
      }
      if (r.left < sr.left - 0.5 || r.top < sr.top - 0.5 || r.right > sr.right + 0.5 || r.bottom > sr.bottom + 0.5)
        overflow.push(`${n}: <${el.tagName.toLowerCase()} class="${el.className}"> ${text.slice(0, 40)}`);
    });
  });
  return { small, overflow, slides: document.querySelectorAll('.slide').length };
}"""


def build() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT})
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
        layout = page.evaluate(LAYOUT_JS, MIN_FONT_PX)
        page.pdf(path=str(PDF), width=f"{WIDTH}px", height=f"{HEIGHT}px", print_background=True,
                 margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
                 prefer_css_page_size=True)
        browser.close()
    print(f"PDF: {PDF}")
    print(f"Onest загружен: {onest}")
    if failed:
        print("Не загрузились ресурсы:", *failed, sep="\n  ")
    if external:
        print("Внешние ссылки:", *external, sep="\n  ")
    if layout["small"]:
        print(f"Текст мельче {MIN_FONT_PX} px:", *layout["small"], sep="\n  ")
    if layout["overflow"]:
        print("Выходит за границы слайда:", *layout["overflow"], sep="\n  ")
    if failed or external or not onest or layout["small"] or layout["overflow"]:
        sys.exit(1)
    return layout["slides"]


def check(slides: int) -> int:
    doc = fitz.open(PDF)
    problems = []
    print(f"Слайдов в HTML: {slides}, страниц в PDF: {doc.page_count}")
    if doc.page_count > MAX_PAGES:
        problems.append(f"страниц больше {MAX_PAGES}")
    if doc.page_count != slides:
        problems.append("число страниц не равно числу слайдов (содержимое перетекло на лишнюю страницу)")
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
        pix = page.get_pixmap(matrix=fitz.Matrix(WIDTH / w, HEIGHT / h))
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
    sys.exit(check(build()))
