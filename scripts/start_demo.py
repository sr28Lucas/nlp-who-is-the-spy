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
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_PARENT = PROJECT_ROOT.parent
WORKSPACE_GRANDPARENT = WORKSPACE_PARENT.parent
TRYCLOUDFLARE_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
LHR_LIFE_RE = re.compile(r"https://[a-zA-Z0-9.-]+\.lhr\.life")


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


def _wait_dns_resolvable(url: str, timeout_sec: float = 10.0) -> bool:
    """驗證隧道配發的網域是否真的可解析，避免把無效網址寫進 QR Code。"""
    host = urlparse(url).hostname or ""
    if not host:
        return False
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            socket.gethostbyname(host)
            return True
        except OSError:
            time.sleep(1.0)
    return False


def _stop_proc(proc: subprocess.Popen[str] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()


def _start_ssh_localhost_run(port: int) -> tuple[subprocess.Popen[str] | None, str]:
    ssh_exe = shutil.which("ssh")
    if not ssh_exe:
        print("[警告] 找不到系統內建 ssh 指令，無法啟動 localhost.run")
        return None, ""
    print(f"[反代] 啟動免安裝 SSH 隧道（localhost.run · {ssh_exe}）...")
    proc = subprocess.Popen(
        [
            ssh_exe,
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "ServerAliveInterval=30",
            "-o",
            "ExitOnForwardFailure=yes",
            "-R",
            f"80:127.0.0.1:{port}",
            "nokey@localhost.run",
        ],
        stdin=subprocess.PIPE,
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
                match = LHR_LIFE_RE.search(line)
                if match:
                    found_url.append(match.group(0))
                    ready_event.set()

    threading.Thread(target=_reader, daemon=True).start()
    ready_event.wait(timeout=10.0)
    public_url = found_url[0] if found_url else ""
    if public_url and _wait_dns_resolvable(public_url, timeout_sec=5.0):
        print(f"[反代] localhost.run 公開網址就緒：{public_url}")
        print("       （已自動注入 PUBLIC_BASE_URL，免帳號、無警示頁，支援 HTTPS 與 WSS！）")
        return proc, public_url

    print("[警告] localhost.run 連線失敗（可能遭校園防火牆封鎖 TCP Port 22）")
    _stop_proc(proc)
    return None, ""


def _start_cloudflare(cf_exe: Path, port: int) -> tuple[subprocess.Popen[str] | None, str]:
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
        print(f"[反代] 取得 Cloudflare 網址：{public_url}，正在確認 DNS 生效...")
        if _wait_dns_resolvable(public_url, timeout_sec=10.0):
            print(f"[反代] Cloudflare 公開網址就緒：{public_url}")
            print("       （已自動注入 PUBLIC_BASE_URL，房間 QR Code 將直接使用此 HTTPS 網址！）")
            return proc, public_url
        print("[警告] Cloudflare Quick Tunnel 官方 DNS 尚未生效（Non-existent domain），此網址目前連不上")
        _stop_proc(proc)
        return None, ""

    print("[警告] 15 秒內尚未取得 trycloudflare 網址")
    _stop_proc(proc)
    return None, ""


def _start_ngrok(ngrok_exe: Path, port: int) -> tuple[subprocess.Popen[str] | None, str]:
    print(f"[反代] 找到 ngrok：{ngrok_exe}")
    print("[反代] 啟動 ngrok...")
    proc = subprocess.Popen(
        [str(ngrok_exe), "http", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    public_url = ""
    for _ in range(16):
        if proc.poll() is not None:
            break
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
        return proc, public_url

    err_hint = ""
    if proc.poll() is not None and proc.stdout is not None:
        out = proc.stdout.read()
        if "ERR_NGROK_4018" in out or "authentication failed" in out:
            err_hint = "（偵測到尚未登入：請先執行 `ngrok config add-authtoken <你的Token>`）"
    print(f"[警告] 尚未取得 ngrok 公開網址{err_hint}")
    _stop_proc(proc)
    return None, ""


TunnelStarter = Callable[[], "tuple[subprocess.Popen[str] | None, str]"]


def _public_url_healthy(url: str) -> bool:
    """從外網網址打一次 /api/health，確認通道真的通到本機伺服器。"""
    try:
        resp = httpx.get(
            f"{url.rstrip('/')}/api/health",
            timeout=8.0,
            headers={"ngrok-skip-browser-warning": "1"},
        )
        return resp.status_code == 200
    except httpx.HTTPError:
        return False


def _notify_server_new_url(port: int, token: str, url: str) -> bool:
    """通知本機伺服器換新網址；伺服器會即時更新所有房間的 QR Code。"""
    try:
        resp = httpx.post(
            f"http://127.0.0.1:{port}/api/launcher/public-url",
            json={"public_base_url": url},
            headers={"X-Launcher-Token": token},
            timeout=5.0,
        )
        return resp.status_code == 200
    except httpx.HTTPError:
        return False


class TunnelSupervisor:
    """外網通道看門狗：通道斷了就自動重連，網址改變時通知伺服器更新 QR Code。

    免費通道（localhost.run、Cloudflare Quick Tunnel）可能因網路逾時中斷，
    重連後網址也會不同，所以不能只在啟動時取得一次網址。
    """

    def __init__(
        self,
        start_fn: TunnelStarter,
        proc: subprocess.Popen[str] | None,
        url: str,
        notify_fn: Callable[[str], bool],
        health_fn: Callable[[str], bool] = _public_url_healthy,
        interval_sec: float = 15.0,
        max_failures: int = 3,
    ) -> None:
        self.start_fn = start_fn
        self.proc = proc
        self.url = url
        self.notify_fn = notify_fn
        self.health_fn = health_fn
        self.interval_sec = interval_sec
        self.max_failures = max_failures
        self.failures = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check_once(self) -> bool:
        """檢查一次；需要時重連。回傳這次是否換了新網址。"""
        alive = self.proc is not None and self.proc.poll() is None
        if alive and self.health_fn(self.url):
            self.failures = 0
            return False
        self.failures += 1
        if alive and self.failures < self.max_failures:
            return False  # 偶發逾時先容忍，連續失敗才重連

        print("\n[反代] 偵測到外網通道中斷，正在重新連線...", flush=True)
        _stop_proc(self.proc)
        self.proc = None
        new_proc, new_url = self.start_fn()
        if not new_url:
            print("[反代] 重新連線失敗，稍後再試（本機與同區網仍可使用）", flush=True)
            return False
        self.proc, self.failures = new_proc, 0
        if new_url == self.url:
            print(f"[反代] 通道已恢復，網址不變：{new_url}", flush=True)
            return False
        self.url = new_url
        if self.notify_fn(new_url):
            print(f"[反代] 通道已重新連線，新網址：{new_url}", flush=True)
            print("       主控台與投影幕的 QR Code 已自動更新。", flush=True)
            print("       已加入的手機請重新掃碼，輸入原本的暱稱即可接回座位。", flush=True)
        else:
            print(f"[反代] 新網址：{new_url}（通知伺服器失敗，請在主控台手動更新 QR Code）", flush=True)
        return True

    def _run(self) -> None:
        while not self._stop.wait(self.interval_sec):
            try:
                self.check_once()
            except Exception as exc:  # noqa: BLE001 - 看門狗不能因為單次錯誤停止
                print(f"[反代] 看門狗檢查時發生錯誤：{exc}", flush=True)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        _stop_proc(self.proc)


def _prompt_interactive_mode() -> tuple[str, bool]:
    print("  [1] 現場 Demo 自動反代（推薦！優先免安裝 localhost.run，失敗自動切換 Cloudflare）")
    print("  [2] 指定 Cloudflare Quick Tunnel（自動檢查 DNS，異常時自動降級 localhost.run）")
    print("  [3] 本機 / 區網熱點模式（無反代）")
    print("  [4] 100% 離線備援模式（本地靜態資源 + Ollama）")
    print("  [5] ngrok 反代模式（需先設定 ngrok authtoken）")
    print("=" * 60)
    try:
        choice = input("請選擇模式 (直接按 Enter 預設 1): ").strip()
    except EOFError:
        choice = "1"
    if not choice or choice == "1":
        return "auto", False
    if choice == "2":
        return "cloudflare", False
    if choice == "3":
        return "none", False
    if choice == "4":
        return "none", True
    if choice == "5":
        return "ngrok", False
    return "auto", False


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="誰是臥底 × AI 一鍵啟動器")
    parser.add_argument(
        "--tunnel",
        choices=["auto", "ssh", "cloudflare", "ngrok", "none"],
        default="auto",
    )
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
    env["PYTHONUNBUFFERED"] = "1"
    if offline:
        env["OFFLINE_MODE"] = "true"
        env["LLM_PROVIDER"] = "ollama"
        env["ANALYZER_PROVIDER"] = "ollama"
        tunnel = "none"
        print("[離線] 已強制切換為 100% 離線模式（本地靜態資源 + Ollama）")

    tunnel_proc: subprocess.Popen[str] | None = None
    public_url = ""
    supervisor: TunnelSupervisor | None = None

    def _open_tunnel() -> tuple[subprocess.Popen[str] | None, str]:
        """依選擇的模式開外網通道；看門狗重連時也呼叫這個函式。"""
        tunnel_proc: subprocess.Popen[str] | None = None
        public_url = ""
        if tunnel == "auto":
            tunnel_proc, public_url = _start_ssh_localhost_run(args.port)
            if not public_url:
                cf_exe = find_tunnel_binary(["cloudflared", "cloudflared.exe"], ["cloudflared*.exe"])
                if cf_exe is not None:
                    print("[反代] 自動切換備援：改試 Cloudflare Quick Tunnel...")
                    tunnel_proc, public_url = _start_cloudflare(cf_exe, args.port)
        elif tunnel == "ssh":
            tunnel_proc, public_url = _start_ssh_localhost_run(args.port)
        elif tunnel == "cloudflare":
            cf_exe = find_tunnel_binary(["cloudflared", "cloudflared.exe"], ["cloudflared*.exe"])
            if cf_exe is None:
                print("[警告] 找不到 cloudflared，自動改試免安裝 localhost.run...")
                tunnel_proc, public_url = _start_ssh_localhost_run(args.port)
            else:
                tunnel_proc, public_url = _start_cloudflare(cf_exe, args.port)
                if not public_url:
                    print("[反代] 自動切換備援：改用免安裝 localhost.run...")
                    tunnel_proc, public_url = _start_ssh_localhost_run(args.port)
        elif tunnel == "ngrok":
            ngrok_exe = find_tunnel_binary(["ngrok", "ngrok.exe"], ["ngrok*.exe"])
            if ngrok_exe is None:
                print("[警告] 找不到 ngrok（已搜尋 PATH、專案內外與 Downloads），改以區網模式啟動")
            else:
                tunnel_proc, public_url = _start_ngrok(ngrok_exe, args.port)
        return tunnel_proc, public_url

    try:
        if tunnel != "none":
            tunnel_proc, public_url = _open_tunnel()
            if not public_url:
                print("[提示] 外部反代皆未就緒，將以本機／區網熱點模式啟動伺服器")

        if public_url:
            env["PUBLIC_BASE_URL"] = public_url
            launcher_token = secrets.token_urlsafe(24)
            env["LAUNCHER_TOKEN"] = launcher_token
            supervisor = TunnelSupervisor(
                _open_tunnel,
                tunnel_proc,
                public_url,
                notify_fn=lambda url: _notify_server_new_url(args.port, launcher_token, url),
            )
            supervisor.start()
            print("[反代] 已開啟通道看門狗：每 15 秒檢查一次，斷線會自動重連並更新 QR Code")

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
        if supervisor is not None:
            print("[清理] 正在關閉反代進程...")
            supervisor.stop()
        elif tunnel_proc is not None and tunnel_proc.poll() is None:
            print("[清理] 正在關閉反代進程...")
            _stop_proc(tunnel_proc)


if __name__ == "__main__":
    main()
