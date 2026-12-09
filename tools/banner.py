"""Сообщение при запуске start.cmd: адреса сервиса и путь к базе.

    python tools/banner.py           — адреса и база (печатается перед запуском uvicorn)
    python tools/banner.py --check   — какой интерпретатор и какие пакеты используются
"""
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def lan_addresses() -> list[str]:
    found: list[str] = []
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127.") and ip not in found:
                found.append(ip)
    except OSError:
        pass
    try:  # адрес интерфейса маршрута по умолчанию (пакеты не отправляются)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if not ip.startswith("127.") and ip not in found:
                found.insert(0, ip)
    except OSError:
        pass
    return found


def database() -> str:
    from app import config
    url = config.DATABASE_URL
    if url.startswith("sqlite:///"):
        return str(Path(url[len("sqlite:///"):]))
    if "@" in url:  # не показываем пароль
        head, tail = url.split("@", 1)
        scheme = head.split("://", 1)[0]
        return f"{scheme}://…@{tail}"
    return url


def check() -> int:
    print(f"Python {sys.version.split()[0]}: {sys.executable}")
    print("sys.path:")
    for p in sys.path:
        print(f"  {p}")
    rc = 0
    for name in ("fastapi", "starlette", "pydantic", "pydantic_core", "uvicorn", "sqlalchemy", "openpyxl",
                 "multipart", "anyio", "h11"):
        try:
            mod = __import__(name)
            print(f"{name:14} {getattr(mod, '__version__', ''):10} {Path(mod.__file__).parent}")
        except Exception as e:  # noqa: BLE001
            print(f"{name:14} НЕ ЗАГРУЖАЕТСЯ: {e!r}")
            rc = 1
    try:
        import app.main  # noqa: F401
        print("app.main загружается")
    except Exception as e:  # noqa: BLE001
        print(f"app.main НЕ ЗАГРУЖАЕТСЯ: {e!r}")
        rc = 1
    return rc


def main() -> int:
    if "--check" in sys.argv[1:]:
        return check()
    port = os.environ.get("JERUY_PORT", "8000")
    print("Джеруй: расселение и спорт")
    print(f"  На этом компьютере:  http://localhost:{port}")
    for ip in lan_addresses():
        print(f"  В сети лагеря:       http://{ip}:{port}")
    print(f"  База данных:         {database()}")
    print("  Остановить сервер:   Ctrl+C в этом окне")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
