"""Проверка комплекта релиза фактом (P03, P05, P06).

    python tools/check_release.py [каталог_релиза] [--port N] [--inherit-env] [--keep-db] [--no-tests]
                                  [--archive ZIP_ОРГАНИЗАТОРОВ]

1. start.cmd --check в чистом окружении (PATH только C:\\Windows\\System32, без PYTHONPATH/PYTHONHOME/
   VIRTUAL_ENV): какой интерпретатор и откуда грузятся пакеты.
2. start.cmd на свободном порту: /api/health, вход комендантом, загрузка книги Вахта_2026-12-12.xlsx,
   подбор, сохранение, № 1003 → П1-201-2; остановка, повторный запуск — назначение на месте (P03).
3. runtime\\python.exe tests.py --quick из каталога релиза в том же чистом окружении
   (с --archive ZIP — полный прогон tests.py --archive ZIP).
4. Размер комплекта.

Внимание: каталог var\\ релиза удаляется до и после проверки (кроме --keep-db).
"""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

FAILS: list[str] = []


def ok(name: str, cond, detail: str = "") -> bool:
    cond = bool(cond)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)
    return cond


def clean_env(port: int, inherit: bool) -> dict:
    if inherit:
        env = dict(os.environ)
    else:
        keep = ("SystemRoot", "windir", "SystemDrive", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                "USERNAME", "COMPUTERNAME", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "HOMEDRIVE", "HOMEPATH")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        sysroot = env.get("SystemRoot", r"C:\Windows")
        env["PATH"] = sysroot + r"\System32"
        env["PATHEXT"] = ".COM;.EXE;.BAT;.CMD"
        env["ComSpec"] = sysroot + r"\System32\cmd.exe"
    for k in ("PYTHONHOME", "VIRTUAL_ENV", "PYTHONSTARTUP", "DATABASE_URL", "JERUY_TODAY") + \
            (() if inherit else ("PYTHONPATH",)):
        env.pop(k, None)
    env["JERUY_PORT"] = str(port)
    return env


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, port: int):
        self.port = port
        self.token = None

    def req(self, method: str, path: str, body=None, headers=None, raw: bytes | None = None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        h = dict(headers or {})
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        from urllib.parse import quote
        c.request(method, quote(path, safe="/?=&"), body=data, headers=h)
        r = c.getresponse()
        payload = r.read()
        try:
            return r.status, json.loads(payload.decode("utf-8"))
        except Exception:
            return r.status, payload.decode("utf-8", "replace")

    def login(self, role: str, login: str = ""):
        st, js = self.req("POST", "/api/login", {"role": role, "login": login})
        self.token = js.get("token") if st == 200 else None
        return st, js

    def upload(self, path: Path):
        boundary = uuid.uuid4().hex
        head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{path.name}\"\r\n"
                "Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n").encode()
        raw = head + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        return self.req("POST", "/api/housing/imports", raw=raw,
                        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})


def wait_health(port: int, proc, timeout: float = 90) -> dict | None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            return None
        try:
            st, js = Client(port).req("GET", "/api/health")
            if st == 200:
                return js
        except OSError:
            pass
        time.sleep(0.5)
    return None


def cmd_line(rel: Path, *args: str) -> str:
    """Строка для cmd.exe /c: внешние кавычки сохраняют путь с пробелами, скобками и кириллицей."""
    tail = "".join(f" {a}" for a in args)
    return f'cmd.exe /d /c ""{rel / "start.cmd"}"{tail}"'


def start(rel: Path, env: dict, log: Path):
    f = open(log, "w", encoding="utf-8", errors="replace")
    p = subprocess.Popen(cmd_line(rel), cwd=str(rel), env=env, stdout=f,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    p._log = f  # noqa: SLF001
    return p


def server_exe(cmd_pid: int) -> str:
    ps = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
          f"Get-CimInstance Win32_Process -Filter 'ParentProcessId={cmd_pid}' | "
          "Where-Object {$_.Name -like 'python*'} | Select-Object -ExpandProperty ExecutablePath")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=60)
        return out.stdout.decode("utf-8", "replace").strip() or out.stdout.decode("cp866", "replace").strip()
    except Exception as e:  # noqa: BLE001
        return f"? {e!r}"


def stop(p):
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    try:
        p.wait(timeout=20)
    except subprocess.TimeoutExpired:
        pass
    p._log.close()  # noqa: SLF001
    time.sleep(1.0)


def show_log(log: Path, n: int = 15):
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    for ln in lines[:n]:
        print(f"    | {ln}")


def dir_size(p: Path) -> tuple[int, int]:
    total = files = 0
    for f in p.rglob("*"):
        if f.is_file():
            total += f.stat().st_size
            files += 1
    return total, files


def main() -> int:
    argv = sys.argv[1:]
    valued = {i + 1 for i, a in enumerate(argv) if a in ("--port", "--archive")}
    args = [a for i, a in enumerate(argv) if not a.startswith("--") and i not in valued]
    rel = Path(args[0] if args else Path(__file__).resolve().parent.parent / "release").resolve()
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else free_port()
    inherit = "--inherit-env" in sys.argv
    env = clean_env(port, inherit)
    logdir = Path(os.environ.get("TEMP", rel)) / f"jeruy_check_{port}"
    logdir.mkdir(parents=True, exist_ok=True)
    print(f"Каталог релиза: {rel}")
    print(f"Порт: {port}; окружение: {'унаследованное' if inherit else 'чистое, PATH=' + env['PATH']}")
    if "--keep-db" not in sys.argv:
        shutil.rmtree(rel / "var", ignore_errors=True)

    print("\n1. start.cmd --check")
    out = subprocess.run(cmd_line(rel, "--check"), cwd=str(rel), env=env,
                         capture_output=True, stdin=subprocess.DEVNULL)
    text = out.stdout.decode("utf-8", "replace") + out.stderr.decode("utf-8", "replace")
    for ln in text.splitlines():
        print(f"    | {ln}")
    has_rt = (rel / "runtime" / "python.exe").exists()
    if has_rt:
        rel_s = str(rel).lower()
        lines = [ln.strip() for ln in text.splitlines()]
        paths = [ln for ln in lines if ln[:2].lower() in ("c:", "d:", "e:") or ln.startswith("\\\\")]
        ok("Интерпретатор и все пути sys.path — внутри каталога релиза",
           paths and all(p.lower().startswith(rel_s) for p in paths),
           str([p for p in paths if not p.lower().startswith(rel_s)]))
        fl = next((ln for ln in lines if ln.startswith("fastapi")), "")
        ok("fastapi загружается из vendor релиза", str(rel / "vendor").lower() in fl.lower(), fl)
    ok("start.cmd --check: все пакеты и app.main загружаются", out.returncode == 0, str(out.returncode))

    book = next((rel / "data" / "excel").glob("*2026-12-12*.xlsx"))
    print("\n2. Первый запуск start.cmd, загрузка книги, подбор, сохранение")
    log1 = logdir / "server1.log"
    p = start(rel, env, log1)
    try:
        t0 = time.time()
        h = wait_health(port, p)
        ok("GET /api/health отвечает", h and h.get("ok"), str(h))
        print(f"    сервер поднялся за {time.time() - t0:.1f} с; health={h}")
        show_log(log1)
        if has_rt:
            exe = server_exe(p.pid)
            print(f"    процесс сервера: {exe}")
            ok("Сервер запущен интерпретатором из runtime релиза",
               exe.lower().startswith(str(rel / 'runtime').lower()), exe)
        c = Client(port)
        st, html = c.req("GET", "/")
        ok("GET / — экран входа", st == 200 and "<html" in str(html).lower(), str(st))
        st, _ = c.req("GET", "/commandant/")
        ok("GET /commandant/ — экран коменданта", st == 200, str(st))
        st, js = c.login("commandant")
        ok("Вход комендантом", st == 200 and c.token, str(js)[:200])
        st, v = c.upload(book)
        ok(f"Загрузка {book.name}", st == 200 and v["batch"]["counts"]["arrivals"] == 137, str(v)[:300])
        bid = v["batch"]["id"]
        st, v = c.req("POST", f"/api/housing/imports/{bid}/allocate")
        r = next((x for x in v.get("arrivals", []) if x["ext_id"] == "1003"), None) if st == 200 else None
        ok("Подбор: № 1003 → П1-201-2", r and r["bed_code"] == "П1-201-2", str(r)[:300])
        st, v = c.req("POST", f"/api/housing/imports/{bid}/save")
        ok("Сохранение назначений", st == 200 and v["batch"]["status"] == "saved", str(v)[:300])
        st, card = c.req("GET", "/api/housing/people/1003")
        ok("Карточка № 1003: проживание на П1-201-2",
           st == 200 and any(s.get("bed_code") == "П1-201-2" for s in card.get("stays", [])), str(card)[:300])
        st, opts = c.req("GET", "/api/login-options")
        instr = (opts or {}).get("instructors", []) if st == 200 else []
        if instr:
            c2 = Client(port)
            st, _ = c2.login("instructor", instr[0])
            ok(f"Вход инструктором ({instr[0]})", st == 200 and c2.token)
        c3 = Client(port)
        st, _ = c3.login("worker", "1003")
        ok("Вход вахтовиком по табельному № 1003", st == 200 and c3.token)
    finally:
        stop(p)
    ok("Сервер остановлен", wait_health(port, type("P", (), {"poll": lambda self: None})(), timeout=2) is None)

    print("\n3. Повторный запуск: назначение сохранилось (P03, P06)")
    db_file = rel / "var" / "jeruy.db"
    ok(f"Файл базы существует: {db_file}", db_file.exists())
    log2 = logdir / "server2.log"
    p = start(rel, env, log2)
    try:
        h = wait_health(port, p)
        ok("GET /api/health после перезапуска", h and h.get("ok"), str(h))
        c = Client(port)
        c.login("commandant")
        st, card = c.req("GET", "/api/housing/people/1003")
        ok("После перезапуска карточка № 1003 показывает П1-201-2",
           st == 200 and any(s.get("bed_code") == "П1-201-2" for s in card.get("stays", [])), str(card)[:300])
        w = Client(port)
        w.login("worker", "1003")
        st, mb = w.req("GET", "/api/housing/my-bed?date=2026-12-13")
        ok("«Моя койка» № 1003 на 13.12.2026 — П1-201-2", st == 200 and mb.get("bed_code") == "П1-201-2", str(mb))
    finally:
        stop(p)

    if "--no-tests" not in sys.argv:
        archive = sys.argv[sys.argv.index("--archive") + 1] if "--archive" in sys.argv else None
        targs = ["--archive", str(Path(archive).resolve())] if archive else ["--quick"]
        print(f"\n4. tests.py {' '.join(targs)} из каталога релиза")
        py = str(rel / "runtime" / "python.exe") if has_rt else (shutil.which("python", path=env["PATH"]) or "python")
        t0 = time.time()
        out = subprocess.run([py, "tests.py", *targs], cwd=str(rel), env=env, capture_output=True,
                             stdin=subprocess.DEVNULL)
        text = out.stdout.decode("utf-8", "replace") + out.stderr.decode("utf-8", "replace")
        tail = text.splitlines()
        for ln in tail[:3] + ["    ..."] + tail[-14:]:
            print(f"    | {ln}")
        ok(f"tests.py {targs[0]}: код возврата 0 ({time.time() - t0:.0f} с)", out.returncode == 0,
           str(out.returncode))
        (logdir / "tests.log").write_text(text, encoding="utf-8")

    if "--keep-db" not in sys.argv:
        shutil.rmtree(rel / "var", ignore_errors=True)
    for pc in list(rel.rglob("__pycache__")):  # кэш байт-кода, созданный при проверке, в комплект не входит
        shutil.rmtree(pc, ignore_errors=True)
    size, files = dir_size(rel)
    print(f"\nРазмер комплекта: {size / 1024 / 1024:.1f} МБ, файлов {files}")
    for sub in ("runtime", "vendor", "app", "data"):
        if (rel / sub).exists():
            s, n = dir_size(rel / sub)
            print(f"  {sub:8} {s / 1024 / 1024:7.1f} МБ  {n} файлов")
    print(f"Журналы: {logdir}")
    print("\nИТОГ:", "OK" if not FAILS else f"НАРУШЕНИЙ {len(FAILS)}: " + "; ".join(FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
