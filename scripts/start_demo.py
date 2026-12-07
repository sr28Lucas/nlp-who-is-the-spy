"""誰是臥底 × AI 一鍵 Demo 啟動器（純 Python，跨平台且完全避開 Windows PowerShell/CMD 中文編碼地雷）。

用法：
    uv run python scripts/start_demo.py --interactive
    uv run python scripts/start_demo.py --tunnel cloudflare
    uv run python scripts/start_demo.py --tunnel none --offline
    uv run python scripts/start_demo.py --tunnel ngrok
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_PARENT = PROJECT_ROOT.parent
WORKSPACE_GRANDPARENT = WORKSPACE_PARENT.parent
TRYCLOUDFLARE_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


def find_tunnel_binary(command_names: list[str], file_patterns: list[str]) -> Path | None:
    """依序搜尋系統 PATH、專案內部、上層工作區與 Downloads 資料夾。"""
    for cmd in command_names:
        found = shutil.which(cmd)
        if found:
            return Path(found)

    search_dirs: list[Path] = [
        PROJECT_ROOT / "tools",
        PROJECT_ROOT / "bin",
        PROJECT_ROOT,
        PROJECT_ROOT / "scripts",
        WORKSPACE_PARENT,
        WORKSPACE_PARENT / "tools",
        WORKSPACE_GRANDPARENT,
        Path.home() / "Downloads",
    ]
    seen: set[Path] = set()
    for directory in search_dirs:
        if directory in seen or not directory.exists() or not directory.is_dir():
            continue
        seen.add(directory)
        for pattern in file_patterns:
            matches = sorted(
                (p for p in directory.glob(pattern) if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if matches:
                return matches[0]
    return None


def _ensure_env_file() -> None:
    env_file = PROJECT_ROOT / ".env"
    env_example = PROJECT_ROOT / ".env.example"
    if not env_file.exists() and env_example.exists():
        shutil.copyfile(env_example, env_file)
        print("[設定] 已自動由 .env.example 建立 .env（預設使用本機 Ollama qwen3.5:9b）")


def _start_cloudflare(cf_exe: Path, port: int) -> tuple[subprocess.Popen[str], str]:
    print(f"[反代] 找到 Cloudflare：{cf_exe}")
    print("[反代] 啟動 Cloudflare Quick Tunnel...")
    proc = subprocess.Popen(
        [str(cf_exe), "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    found_url: list[str] = []
    ready_event = threading.Event()

    def _reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            if not found_url:
                match = TRYCLOUDFLARE_RE.search(line)
                if match:
                    found_url.append(match.group(0))
                    ready_event.set()

    threading.Thread(target=_reader, daemon=True).start()
    ready_event.wait(timeout=15.0)
    public_url = found_url[0] if found_url else ""
    if public_url:
        print(f"[反代] Cloudflare 公開網址就緒：{public_url}")
        print("       （已自動注入 PUBLIC_BASE_URL，房間 QR Code 將直接使用此 HTTPS 網址！）")
    else:
        print("[警告] 15 秒內尚未取得 trycloudflare 網址，可稍後於主控台手動貼上更新 QR")
    return proc, public_url


def _start_ngrok(ngrok_exe: Path, port: int) -> tuple[subprocess.Popen[str], str]:
    print(f"[反代] 找到 ngrok：{ngrok_exe}")
    print("[反代] 啟動 ngrok...")
    proc = subprocess.Popen(
        [str(ngrok_exe), "http", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    public_url = ""
    for _ in range(20):
        time.sleep(0.5)
        try:
            resp = httpx.get("http://127.0.0.1:4040/api/tunnels", timeout=2.0)
            for item in resp.json().get("tunnels", []):
                url = str(item.get("public_url", ""))
                if url.startswith("https://"):
                    public_url = url
                    break
            if public_url:
                break
        except (httpx.HTTPError, ValueError):
            time.sleep(0.2)
    if public_url:
        print(f"[反代] ngrok 公開網址就緒：{public_url}")
        print("       （提醒：ngrok 免費版首次連線會顯示 Visit Site 警告頁）")
    else:
        print("[警告] 尚未取得 ngrok 公開網址，請確認是否已設定 ngrok authtoken")
    return proc, public_url


def _prompt_interactive_mode() -> tuple[str, bool]:
    print("  [1] 現場 Demo 模式（Cloudflare Quick Tunnel，推薦免帳號）")
    print("  [2] 本機 / 區網熱點模式（無反代）")
    print("  [3] 100% 離線備援模式（本地靜態資源 + Ollama）")
    print("  [4] ngrok 反代模式")
    print("=" * 60)
    try:
        choice = input("請選擇模式 (直接按 Enter 預設 1): ").strip()
    except EOFError:
        choice = "1"
    if not choice or choice == "1":
        return "cloudflare", False
    if choice == "2":
        return "none", False
    if choice == "3":
        return "none", True
    if choice == "4":
        return "ngrok", False
    return "cloudflare", False


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="誰是臥底 × AI 一鍵啟動器")
    parser.add_argument("--tunnel", choices=["cloudflare", "ngrok", "none"], default="cloudflare")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--interactive", action="store_true")
    args = parser.parse_args()

    print("=" * 60)
    print("  誰是臥底 × AI  一鍵 Demo 啟動器")
    print("=" * 60)

    tunnel = args.tunnel
    offline = args.offline
    if args.interactive:
        tunnel, offline = _prompt_interactive_mode()

    _ensure_env_file()

    env = os.environ.copy()
    env["APP_PORT"] = str(args.port)
    if offline:
        env["OFFLINE_MODE"] = "true"
        env["LLM_PROVIDER"] = "ollama"
        env["ANALYZER_PROVIDER"] = "ollama"
        tunnel = "none"
        print("[離線] 已強制切換為 100% 離線模式（本地靜態資源 + Ollama）")

    tunnel_proc: subprocess.Popen[str] | None = None
    public_url = ""

    try:
        if tunnel == "cloudflare":
            cf_exe = find_tunnel_binary(["cloudflared", "cloudflared.exe"], ["cloudflared*.exe"])
            if cf_exe is None:
                print("[警告] 找不到 cloudflared（已搜尋 PATH、專案內外與 Downloads），改以區網模式啟動")
            else:
                tunnel_proc, public_url = _start_cloudflare(cf_exe, args.port)
        elif tunnel == "ngrok":
            ngrok_exe = find_tunnel_binary(["ngrok", "ngrok.exe"], ["ngrok*.exe"])
            if ngrok_exe is None:
                print("[警告] 找不到 ngrok（已搜尋 PATH、專案內外與 Downloads），改以區網模式啟動")
            else:
                tunnel_proc, public_url = _start_ngrok(ngrok_exe, args.port)

        if public_url:
            env["PUBLIC_BASE_URL"] = public_url

        if not args.no_browser:
            def _open_browser() -> None:
                time.sleep(2.0)
                webbrowser.open(f"http://127.0.0.1:{args.port}")

            threading.Thread(target=_open_browser, daemon=True).start()

        print()
        print("[伺服器] 啟動 FastAPI（按 Ctrl+C 可同時關閉伺服器與反代）...")
        print(f"  本機瀏覽器：http://127.0.0.1:{args.port}")
        if public_url:
            print(f"  公開反代：  {public_url}")
        print(flush=True)

        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "0.0.0.0",
            "--port",
            str(args.port),
            "--proxy-headers",
            "--forwarded-allow-ips=*",
        ]
        subprocess.run(cmd, cwd=str(PROJECT_ROOT), env=env, check=False)
    except KeyboardInterrupt:
        print("\n[停止] 收到中斷訊號，正在關閉服務...")
    finally:
        if tunnel_proc is not None and tunnel_proc.poll() is None:
            print("[清理] 正在關閉反代進程...")
            tunnel_proc.terminate()
            try:
                tunnel_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                tunnel_proc.kill()


if __name__ == "__main__":
    main()
