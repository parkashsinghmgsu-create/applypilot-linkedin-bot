import socket
import uvicorn

from app.config import get_settings


def _get_lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return None


if __name__ == "__main__":
    settings = get_settings()
    print(f"PC URL:     http://127.0.0.1:{settings.port}")
    if settings.host == "0.0.0.0":
        lan_ip = _get_lan_ip()
        if lan_ip:
            print(f"Mobile URL: http://{lan_ip}:{settings.port} (same Wi-Fi / Tailscale)")
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=False)
