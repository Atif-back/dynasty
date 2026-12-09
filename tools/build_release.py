"""Сборка автономного комплекта релиза без сети (P05, P06, P10).

    python tools/build_release.py [--out release] [--runtime ПУТЬ_К_CPYTHON_3.11] [--site-packages ПУТЬ]

Ничего не скачивает: копирует то, что уже есть на машине.
- runtime/ — копия CPython 3.11 (по умолчанию C:\\Users\\user\\AppData\\Local\\Programs\\Python\\Python311)
  без Doc, tcl, Tools, include, libs, Scripts, тестов, tkinter/idle, pip/setuptools и __pycache__;
- vendor/  — только нужные пакеты из site-packages интерпретатора `python` из PATH
  (список VENDOR ниже найден экспериментально: трассировка импортов при работе сервиса и tests.py);
- app/, data/ (исходные данные и примеры Excel), tests.py, start.cmd, README.md, tools/banner.py.
Проверка собранного комплекта: python tools/check_release.py release
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNTIME = Path(os.environ.get("JERUY_RUNTIME_SRC",
                                      r"C:\Users\user\AppData\Local\Programs\Python\Python311"))

# (модули верхнего уровня, имя дистрибутива для *.dist-info, обязателен)
VENDOR = [
    (["fastapi"], "fastapi", True),
    (["starlette"], "starlette", True),
    (["pydantic"], "pydantic", True),
    (["pydantic_core"], "pydantic_core", True),
    (["annotated_types"], "annotated_types", True),
    (["typing_extensions"], "typing_extensions", True),
    (["typing_inspection"], "typing_inspection", False),
    (["anyio"], "anyio", True),
    (["sniffio"], "sniffio", True),
    (["idna"], "idna", True),
    (["h11"], "h11", True),
    (["click"], "click", True),
    (["colorama"], "colorama", True),
    (["uvicorn"], "uvicorn", True),
    (["sqlalchemy"], "SQLAlchemy", True),
    (["greenlet"], "greenlet", False),
    (["openpyxl"], "openpyxl", True),
    (["et_xmlfile"], "et_xmlfile", True),
    (["multipart", "python_multipart"], "python_multipart", True),
    (["psycopg"], "psycopg", False),
    (["psycopg_binary", "psycopg_binary.libs"], "psycopg_binary", False),
    (["tzdata"], "tzdata", False),          # часовые пояса для psycopg на Windows
]

RUNTIME_SKIP_TOP = {"doc", "tcl", "tools", "include", "libs", "scripts", "news.txt"}
RUNTIME_SKIP_LIB = {"idlelib", "tkinter", "turtledemo", "ensurepip", "site-packages", "venv", "__pycache__",
                    "test", "tests", "idle_test", "turtle.py"}
RUNTIME_SKIP_DLL = re.compile(r"^(_tkinter\.pyd|tcl\d+t?\.dll|tk\d+t?\.dll|_test.*\.pyd|_ctypes_test\.pyd|"
                              r"xxlimited.*\.pyd)$", re.I)
APP_SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", "*.db", "*.db-wal", "*.db-shm", "*.log")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def site_packages_of_path_python() -> Path:
    exe = shutil.which("python")  # именно `python` из PATH (CreateProcess сначала ищет рядом с текущим exe)
    if not exe:
        raise SystemExit("`python` не найден в PATH; укажите --site-packages")
    out = subprocess.run([exe, "-c", "import fastapi, os; print(os.path.dirname(os.path.dirname("
                                          "fastapi.__file__)))"], capture_output=True, text=True, check=True)
    return Path(out.stdout.strip())


def version_of(exe: Path) -> str:
    return subprocess.run([str(exe), "-c", "import sys; print(sys.version.split()[0])"], capture_output=True,
                          text=True, check=True).stdout.strip()


def copy_runtime(src: Path, dst: Path):
    dst.mkdir(parents=True)
    for item in src.iterdir():
        name = item.name.lower()
        if name in RUNTIME_SKIP_TOP:
            continue
        if item.is_file():
            shutil.copy2(item, dst / item.name)
        elif name == "lib":
            def ignore(d, names):
                return [n for n in names if n.lower() in RUNTIME_SKIP_LIB]
            shutil.copytree(item, dst / item.name, ignore=ignore)
            (dst / item.name / "site-packages").mkdir(exist_ok=True)
        elif name == "dlls":
            shutil.copytree(item, dst / item.name,
                            ignore=lambda d, names: [n for n in names if RUNTIME_SKIP_DLL.match(n)])
        else:
            shutil.copytree(item, dst / item.name, ignore=shutil.ignore_patterns("__pycache__"))


def copy_vendor(site: Path, dst: Path) -> list[str]:
    dst.mkdir(parents=True)
    copied = []
    entries = {p.name: p for p in site.iterdir()}
    for mods, dist, required in VENDOR:
        found = False
        for m in mods:
            for cand in (m, f"{m}.py"):
                p = entries.get(cand)
                if p is not None:
                    if p.is_dir():
                        shutil.copytree(p, dst / p.name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                    else:
                        shutil.copy2(p, dst / p.name)
                    found = True
                    copied.append(p.name)
            for p in site.glob(f"{m}*.pyd"):
                shutil.copy2(p, dst / p.name)
                copied.append(p.name)
        if not found:
            if required:
                raise SystemExit(f"Нет обязательного пакета {mods} в {site}")
            print(f"  пропущен необязательный пакет: {mods[0]}")
            continue
        for p in site.glob("*.dist-info"):
            if norm(p.name.split("-")[0]) == norm(dist):
                shutil.copytree(p, dst / p.name)
                copied.append(p.name)
    return copied


def dir_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "release"))
    ap.add_argument("--runtime", default=str(DEFAULT_RUNTIME))
    ap.add_argument("--site-packages", default=None)
    a = ap.parse_args()
    out, rt = Path(a.out).resolve(), Path(a.runtime)
    site = Path(a.site_packages) if a.site_packages else site_packages_of_path_python()

    if not (rt / "python.exe").exists():
        raise SystemExit(f"Нет {rt / 'python.exe'}")
    rt_ver = version_of(rt / "python.exe")
    if not rt_ver.startswith("3.11."):
        raise SystemExit(f"Нужен CPython 3.11, а в {rt} — {rt_ver}")
    print(f"Среда выполнения: {rt} (Python {rt_ver})")
    print(f"Пакеты из:        {site}")
    if not list(site.glob("pydantic_core/*cp311-win_amd64.pyd")):
        raise SystemExit("pydantic_core в site-packages собран не для cp311-win_amd64")

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    print("runtime/ ...")
    copy_runtime(rt, out / "runtime")
    print("vendor/ ...")
    copied = copy_vendor(site, out / "vendor")
    print("  " + ", ".join(c for c in copied if not c.endswith(".dist-info")))
    print("app/, data/, tests.py, start.cmd, README.md, tools/banner.py ...")
    shutil.copytree(ROOT / "app", out / "app", ignore=APP_SKIP)
    (out / "data").mkdir()
    for sub in ("seed", "excel"):
        shutil.copytree(ROOT / "data" / sub, out / "data" / sub, ignore=APP_SKIP)
    for f in ("tests.py", "start.cmd", "README.md"):
        shutil.copy2(ROOT / f, out / f)
    (out / "tools").mkdir()
    shutil.copy2(ROOT / "tools" / "banner.py", out / "tools" / "banner.py")
    raw = (out / "start.cmd").read_bytes()
    (out / "start.cmd").write_bytes(raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))

    total = dir_size(out)
    print(f"\nГотово: {out}")
    for sub in ("runtime", "vendor", "app", "data"):
        print(f"  {sub:8} {dir_size(out / sub) / 1024 / 1024:7.1f} МБ")
    print(f"  всего    {total / 1024 / 1024:7.1f} МБ")
    print("Проверка: python tools/check_release.py " + str(out))
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
