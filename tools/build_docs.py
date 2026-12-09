"""Сборка пакета документации в PDF и папки для сдачи.

    python tools/build_docs.py [--out "C:\\Путь\\Dynasty_Разработка"]

1. Markdown из README.md и docs/ → HTML в фирменном стиле (Onest, логотип, цвета дизайн-системы)
   → PDF через headless Chromium (Playwright). Внешних ресурсов нет.
2. Проверка каждого PDF через PyMuPDF: шрифты только Onest.
3. Папка для сдачи: презентация, инструкция по запуску, документация, комплект для Windows,
   ссылка на код. Код завершения 0 — всё в порядке, 1 — нарушение.
"""
import argparse
import hashlib
import html
import pathlib
import re
import shutil
import subprocess
import sys

import markdown
from playwright.sync_api import sync_playwright

try:
    import pymupdf as fitz
except ImportError:
    import fitz

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
BUILD = ROOT / "var" / "docs_build"
FONTS = ROOT / "presentation" / "fonts"
LOGO = ROOT / "design-system" / "assets" / "logo-color-black.svg"
PRESENTATION = ROOT / "presentation" / "Презентация_Джеруй.pdf"
RELEASE_ZIP = ROOT / "dist" / "jeruy-release-win64.zip"
REPO = "https://github.com/Atif-back/dynasty"
TEAM = "Dynasty"


def contract_housing() -> str:
    """Из внутреннего контракта берём только профиль корпуса и API расселения."""
    text = (DOCS / "CONTRACT.md").read_text(encoding="utf-8")
    start = text.index("## Профиль корпуса")
    end = text.index("## API спорта")
    body = text[start:end]
    body = "\n".join(line for line in body.splitlines()
                     if "имплементатор" not in line and "Вторая очередь" not in line)
    body = body.replace("## Профиль корпуса (решение команды)", "## Профиль корпуса")
    return "# API расселения\n\nВсе пути — с префиксом `/api/housing`, роль «Комендант», кроме `my-bed`.\n\n" + body


def demote(md_text: str) -> str:
    """Понизить заголовки на уровень (# → ##), чтобы раздел встал внутрь общего документа."""
    out, fenced = [], False
    for line in md_text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if not fenced and re.match(r"#{1,5} ", line):
            line = "#" + line
        out.append(line)
    return "\n".join(out)


def tech_appendix() -> str:
    """Одно техническое приложение вместо четырёх рабочих документов API."""
    intro = (
        "# Техническое приложение: API сервера\n\n"
        "**Для кого.** Для жюри, которое проверяет код отдельно от защиты, и для разработчиков, которые "
        "продолжат проект. Пользователям системы этот документ не нужен: комендант, вахтовик и инструктор "
        "работают только с экранами, а сценарии их работы описаны в «Сценариях использования по ролям».\n\n"
        "**Что это.** API — внутренний интерфейс сервера: адреса, по которым экраны приложения обращаются "
        "к серверу. Например, кнопка «Подобрать койки» отправляет запрос "
        "`POST /api/housing/imports/{id}/allocate`. Через тот же API можно проверить сценарии без интерфейса "
        "и подключить другие системы, например кадровую вместо Excel.\n\n"
        "**Как пользоваться.** Сервер запущен по инструкции, адрес — `http://localhost:8000`. Вход: "
        "`POST /api/login` с телом `{\"role\":\"commandant\"}` (или `worker` с табельным номером, "
        "`instructor` с ФИО); ответ содержит токен, его передают в заголовке `Authorization: Bearer <токен>`. "
        "Ошибки возвращаются с кодом 4xx и телом `{\"detail\": \"причина по-русски\"}`. Даты в запросах и "
        "ответах — `ГГГГ-ММ-ДД`.\n\n"
        "| Раздел | Префикс | Требования ТЗ |\n|---|---|---|\n"
        "| 1. Расселение | `/api/housing` | X, R, B, K, N01–N04 |\n"
        "| 2. Ремонт комнаты | `/api/housing/repairs` | M01–M10 |\n"
        "| 3. «Что освободить» и прогноз | `/api/housing/advice`, `/api/housing/forecast` | N05–N11, G01–G06 |\n"
        "| 4. Запись на спорт и время показа | `/api/sport`, `/api/clock` | S, V, T, F11 |\n\n"
    )
    parts = [
        ("1. Расселение", contract_housing()),
        ("2. Ремонт комнаты", (DOCS / "REPAIRS_API.md").read_text(encoding="utf-8")),
        ("3. «Что освободить» и прогноз", (DOCS / "INSIGHT_API.md").read_text(encoding="utf-8")),
        ("4. Запись на спорт и время показа", (DOCS / "SPORT_API.md").read_text(encoding="utf-8")),
    ]
    body = []
    for title, text in parts:
        text = re.sub(r"\A# .*\n", "", text.lstrip())  # свой заголовок раздела вместо исходного
        body.append(f"# {title}\n\n" + text)
    # Внутри приложения разделы — второй уровень, сам документ — первый.
    return intro + "\n\n".join(demote(b) for b in body)


# (заголовок в шапке, имя файла, источник: путь или функция)
DOCUMENTS = [
    ("Инструкция по запуску", "Инструкция_по_запуску", ROOT / "README.md"),
    ("Описание решения", "01_Описание_решения", DOCS / "ARCHITECTURE.md"),
    ("Техническое приложение: API", "02_Техническое_приложение_API", tech_appendix),
]

CSS = """
@font-face { font-family: Onest; font-weight: 400; src: url('{regular}') format('truetype'); }
@font-face { font-family: Onest; font-weight: 500; src: url('{medium}') format('truetype'); }
@page { size: A4; margin: 18mm 16mm 18mm 16mm; }
* { box-sizing: border-box; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { font-family: Onest; font-weight: 400; color: #000; font-size: 10.5pt; line-height: 1.5; margin: 0;
       font-variant-numeric: tabular-nums; }
.head { display: flex; align-items: center; justify-content: space-between; padding-bottom: 6mm;
        border-bottom: 2px solid #FCB018; margin-bottom: 7mm; }
.head img { height: 13mm; }
.head .meta { text-align: right; color: #646464; font-size: 9pt; line-height: 1.35; }
.head .meta b { color: #000; font-weight: 500; font-size: 11pt; }
h1, h2, h3, h4, strong, b, th { font-weight: 500; }
h1 { font-size: 22pt; line-height: 1.15; margin: 0 0 4mm; }
h2 { font-size: 14pt; margin: 8mm 0 3mm; padding-left: 3mm; border-left: 4px solid #FCB018;
     break-after: avoid; }
h3 { font-size: 11.5pt; margin: 5mm 0 2mm; break-after: avoid; }
p { margin: 0 0 2.5mm; }
ul, ol { margin: 0 0 3mm; padding-left: 6mm; }
li { margin: 0 0 1mm; }
a { color: #000; }
code { font-family: Onest; background: #F4F4F4; padding: 0 1.2mm; border-radius: 1mm; font-size: 9.5pt; }
pre { font-family: Onest; background: #F4F4F4; border-left: 3px solid #FCB018; padding: 3mm 4mm;
      border-radius: 1.5mm; white-space: pre-wrap; word-break: break-word; font-size: 9pt;
      line-height: 1.45; margin: 0 0 3mm; break-inside: avoid; }
pre code { background: none; padding: 0; font-size: inherit; }
table { width: 100%; border-collapse: collapse; margin: 0 0 4mm; font-size: 9.5pt; }
th { text-align: left; background: #FCB018; padding: 1.8mm 2.5mm; }
td { padding: 1.8mm 2.5mm; border-bottom: 1px solid #E9E9E9; vertical-align: top; overflow-wrap: break-word; }
tr { break-inside: avoid; }
"""


def fix_lists(md_text: str) -> str:
    """Python-Markdown не видит список сразу после абзаца — вставляем пустую строку перед ним."""
    out, fenced = [], False
    is_item = lambda s: re.match(r"\s*(\d+\.|[-*]) ", s) is not None
    for line in md_text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if (not fenced and is_item(line) and out and out[-1].strip()
                and not is_item(out[-1]) and not out[-1].startswith(("|", "#", " "))):
            out.append("")
        out.append(line)
    return "\n".join(out)


def render_html(title: str, md_text: str) -> str:
    md_text = fix_lists(md_text)
    body = markdown.markdown(md_text, extensions=["tables", "fenced_code", "sane_lists"])
    css = (CSS.replace("{regular}", (FONTS / "Onest-Regular.ttf").as_uri())
              .replace("{medium}", (FONTS / "Onest-Medium.ttf").as_uri()))
    return f"""<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<title>{html.escape(title)}</title><style>{css}</style></head><body>
<div class="head"><img src="{LOGO.as_uri()}" alt="Альянс Алтын">
<div class="meta"><b>{html.escape(title)}</b><br>Джеруй · расселение и запись на спорт<br>Команда {TEAM}</div></div>
{body}</body></html>"""


def build_pdfs(out_dir: pathlib.Path) -> list[pathlib.Path]:
    BUILD.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    pdfs = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        failed: list[str] = []
        page.on("requestfailed", lambda r: failed.append(r.url))
        for title, name, src in DOCUMENTS:
            md_text = src() if callable(src) else src.read_text(encoding="utf-8")
            html_path = BUILD / f"{name}.html"
            html_path.write_text(render_html(title, md_text), encoding="utf-8")
            failed.clear()
            page.goto(html_path.as_uri(), wait_until="load")
            page.evaluate("document.fonts.ready")
            if failed:
                raise SystemExit(f"{name}: не загрузились ресурсы: {failed}")
            if re.search(r"https?://(?!github\.com/Atif-back|localhost|192\.168)", html_path.read_text(encoding="utf-8")):
                print(f"  внимание: в {name} есть внешняя ссылка (текстом)")
            pdf = (out_dir.parent if name.startswith("Инструкция") else out_dir) / f"{name}.pdf"
            page.pdf(path=str(pdf), format="A4", print_background=True, prefer_css_page_size=True)
            pdfs.append(pdf)
        browser.close()
    return pdfs


def check_fonts(pdfs: list[pathlib.Path]) -> bool:
    ok = True
    for pdf in pdfs:
        doc = fitz.open(pdf)
        fonts = sorted({(f[3] or f"{f[2]} без имени") for pg in doc for f in pg.get_fonts(full=True)})
        bad = [f for f in fonts if "onest" not in f.lower()]
        print(f"  {pdf.name}: страниц {doc.page_count}, шрифты: {', '.join(fonts)}")
        if bad:
            print(f"    ОШИБКА: шрифты не Onest: {bad}")
            ok = False
    return ok


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(pathlib.Path.home() / "Desktop" / f"{TEAM}_Разработка"))
    args = ap.parse_args()
    out = pathlib.Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    print("Документация:")
    pdfs = build_pdfs(out / "Документация")
    ok = check_fonts(pdfs + [PRESENTATION])

    shutil.copyfile(PRESENTATION, out / f"{TEAM}_Презентация.pdf")
    scenarios = DOCS / "scenarios" / "Сценарии_использования.pdf"
    if scenarios.exists():  # собирается tools/build_scenarios.py
        shutil.copyfile(scenarios, out / "Документация" / "00_Сценарии_использования_по_ролям.pdf")
        ok = check_fonts([scenarios]) and ok
    shutil.copyfile(ROOT / "README.md", out / "Инструкция_по_запуску.md")

    # Исходный код — то же, что в репозитории на коммите HEAD (без брендбука организаторов).
    code = out / "Исходный_код"
    code.mkdir()
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, check=True,
                            capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, check=True,
                           capture_output=True, text=True).stdout.strip()
    src_zip = code / "dynasty-src.zip"
    subprocess.run(["git", "archive", "--format=zip", "--prefix=dynasty/", "-o", str(src_zip), "HEAD",
                    "--", ".", ":(exclude)Брендбук*.pdf"], cwd=ROOT, check=True)
    (code / "Коммит.txt").write_text(
        f"Архив dynasty-src.zip — исходный код репозитория {REPO} на коммите {commit}.\n"
        "Внутри: app\\ (сервер и интерфейс), tests.py, start.cmd, tools\\ (сборка комплекта, документации,\n"
        "презентации), data\\ (исходные данные и книги Excel), docs\\, design-system\\, presentation\\.\n"
        "Запуск из исходников и сборка комплекта — раздел «Запасной путь» в Инструкция_по_запуску.pdf.\n",
        encoding="utf-8")
    if dirty:
        print("  внимание: в рабочем каталоге есть незакоммиченные изменения — в архив кода они не попали")

    kit = out / "Комплект_для_Windows"
    kit.mkdir()
    zip_hash = sha256(RELEASE_ZIP)
    shutil.copyfile(RELEASE_ZIP, kit / RELEASE_ZIP.name)
    (kit / "SHA256.txt").write_text(f"{zip_hash}  {RELEASE_ZIP.name}\n", encoding="utf-8")

    (out / "Ссылка_на_код.txt").write_text(
        f"Команда {TEAM} · Расселение и запись на спорт · рудник Джеруй\n\n"
        f"Код:                {REPO}\n"
        "Код без GitHub:     Исходный_код\\dynasty-src.zip в этой папке\n"
        f"Комплект для Windows: {REPO}/releases/latest  (файл {RELEASE_ZIP.name})\n"
        f"SHA-256 комплекта:  {zip_hash}\n\n"
        "Запуск: распаковать комплект, в папке release выполнить start.cmd,\n"
        "открыть http://localhost:8000 . Подробно — Инструкция_по_запуску.pdf.\n",
        encoding="utf-8")

    (out / "Состав_папки.txt").write_text(
        f"{TEAM}_Разработка\n\n"
        f"  {TEAM}_Презентация.pdf          презентация для защиты\n"
        "  Ссылка_на_код.txt               репозиторий, релиз и контрольная сумма комплекта\n"
        "  Инструкция_по_запуску.pdf       как получить комплект, запустить, войти под ролями,\n"
        "                                  примеры Excel, база, время показа, контрольные примеры, tests.py\n"
        "  Инструкция_по_запуску.md        то же в Markdown (README репозитория)\n"
        "  Документация\\                   сценарии по ролям, описание решения, техническое\n"
        "                                  приложение (API сервера — для проверки кода и разработчиков)\n"
        "  Исходный_код\\                   весь код репозитория одним архивом (без GitHub)\n"
        "  Комплект_для_Windows\\           тот же архив, что в релизе на GitHub, и его SHA-256\n",
        encoding="utf-8")

    print(f"\nПапка для сдачи: {out}")
    for p in sorted(out.rglob("*")):
        if p.is_file():
            print(f"  {p.relative_to(out)}  ({p.stat().st_size / 1024:.0f} КБ)")
    print("ИТОГ:", "OK" if ok else "ОШИБКА")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
