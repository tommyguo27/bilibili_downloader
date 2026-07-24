import argparse
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# PyInstaller frozen mode support
FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    BUNDLE_ROOT = Path(sys._MEIPASS)
    REPO_ROOT = BUNDLE_ROOT
    WEB_ROOT = BUNDLE_ROOT / "web"
    DOWNLOADER_SCRIPT = BUNDLE_ROOT / "scripts" / "bilibili_downloader.py"
    COOKIE_FILE = Path(sys.executable).resolve().parent / "cookies.txt"
else:
    WEB_ROOT = REPO_ROOT / "web"
    DOWNLOADER_SCRIPT = REPO_ROOT / "scripts" / "bilibili_downloader.py"
    COOKIE_FILE = REPO_ROOT / "cookies.txt"

from scripts.bilibili_downloader import DOWNLOAD_EVENT_PREFIX


HOST = "127.0.0.1"
DEFAULT_PORT = 8765

# Login session state (in-memory)
LOGIN_SESSION = {"qrcode_key": None, "qrcode_url": None}
LOGIN_LOCK = threading.Lock()

JOBS = {}
JOBS_LOCK = threading.Lock()

import urllib.request as _urlreq


def bili_api_get(url, retries=2):
    """Fetch JSON from Bilibili API with retry on connection errors."""
    import time
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = _urlreq.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
            with _urlreq.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as err:
            last_err = err
            if attempt < retries:
                time.sleep(1)
    raise last_err


import re as _re


def extract_bvid(url):
    """Extract BV id from a Bilibili URL."""
    m = _re.search(r"/(BV[0-9A-Za-z]+)", url or "")
    return m.group(1) if m else None


def extract_season_id(url):
    """Extract season id from a bangumi URL like /bangumi/play/ss44860."""
    m = _re.search(r"/bangumi/play/ss(\d+)", url or "")
    return m.group(1) if m else None


def extract_ep_id(url):
    """Extract episode id from a bangumi URL like /bangumi/play/ep752432."""
    m = _re.search(r"/bangumi/play/ep(\d+)", url or "")
    return m.group(1) if m else None


def fetch_video_metadata(url):
    """Fetch video title and episode list from Bilibili API.

    Supports:
      - /video/BVxxx  (regular video, may have multiple pages)
      - /bangumi/play/ssXXX  (bangumi season)
      - /bangumi/play/epXXX  (bangumi episode, resolves to season)

    Returns {title, episodes: [{page, cid, part, duration}]} or {error: ...}.
    """
    # 1) Bangumi season link
    season_id = extract_season_id(url)
    if season_id:
        return _fetch_bangumi_metadata(season_id=season_id)

    # 2) Bangumi episode link -> resolve season first
    ep_id = extract_ep_id(url)
    if ep_id:
        return _fetch_bangumi_metadata(ep_id=ep_id)

    # 3) Regular BV video link
    bvid = extract_bvid(url)
    if not bvid:
        return {"error": "无法识别 B站链接，请检查链接格式"}
    try:
        data = bili_api_get(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
    except Exception as exc:
        return {"error": f"请求失败: {exc}"}
    if data.get("code") != 0:
        return {"error": data.get("message", "API返回错误")}
    vdata = data.get("data") or {}
    title = vdata.get("title") or "Untitled"
    pages = vdata.get("pages") or []
    episodes = []
    for p in pages:
        episodes.append({
            "page": p.get("page") or 1,
            "cid": p.get("cid"),
            "part": p.get("part") or f"P{p.get('page') or 1}",
            "duration": p.get("duration") or 0,
        })
    return {"title": title, "episodes": episodes}


def _fetch_bangumi_metadata(season_id=None, ep_id=None):
    """Fetch bangumi (番剧/课程) metadata via Bilibili pgc API."""
    # Build query: prefer season_id, fall back to ep_id (API accepts both)
    if season_id:
        api_url = f"https://api.bilibili.com/pgc/view/web/season?season_id={season_id}"
    elif ep_id:
        api_url = f"https://api.bilibili.com/pgc/view/web/season?ep_id={ep_id}"
    else:
        return {"error": "缺少 season_id 或 ep_id"}

    try:
        data = bili_api_get(api_url)
    except Exception as exc:
        return {"error": f"请求失败: {exc}"}
    if data.get("code") != 0:
        return {"error": data.get("message", "API返回错误")}
    result = data.get("result") or {}
    title = result.get("title") or "Untitled"
    eps = result.get("episodes") or []
    episodes = []
    for i, ep in enumerate(eps, 1):
        episodes.append({
            "page": i,
            "cid": ep.get("cid"),
            "part": ep.get("long_title") or ep.get("title") or f"第{i}集",
            "duration": ep.get("duration") or 0,
            "bvid": ep.get("bvid"),
            "ep_id": ep.get("id"),
        })
    return {"title": title, "episodes": episodes}


def generate_qrcode():
    """Generate Bilibili login QR code."""
    data = bili_api_get("https://passport.bilibili.com/x/passport-login/web/qrcode/generate")
    if data.get("code") != 0:
        raise RuntimeError(data.get("message", "QR generate failed"))
    qr_data = data["data"]
    with LOGIN_LOCK:
        LOGIN_SESSION["qrcode_key"] = qr_data["qrcode_key"]
        LOGIN_SESSION["qrcode_url"] = qr_data["url"]
    return qr_data


def poll_qrcode():
    """Poll QR code scan status. Returns status info and saves cookies on success."""
    with LOGIN_LOCK:
        qrcode_key = LOGIN_SESSION.get("qrcode_key")
    if not qrcode_key:
        return {"code": -1, "message": "No active QR session"}

    data = bili_api_get(
        f"https://passport.bilibili.com/x/passport-login/web/qrcode/poll?qrcode_key={qrcode_key}"
    )
    if data.get("code") != 0:
        raise RuntimeError(data.get("message", "QR poll failed"))

    poll_data = data["data"]
    status_code = poll_data.get("code", -1)

    result = {"code": status_code, "message": poll_data.get("message", "")}

    if status_code == 0:
        # Login success — extract cookies from response URL
        redirect_url = poll_data.get("url", "")
        if not redirect_url:
            result["code"] = -1
            result["message"] = "Login succeeded but no cookie URL"
            return result

        # Parse SESSDATA, bili_jct, DedeUserID from URL params
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(redirect_url)
        params = parse_qs(parsed.query)
        sessdata = params.get("SESSDATA", [""])[0]
        bili_jct = params.get("bili_jct", [""])[0]
        dede_user_id = params.get("DedeUserID", [""])[0]

        if not sessdata:
            result["code"] = -1
            result["message"] = "Login succeeded but SESSDATA missing"
            return result

        # Write Netscape format cookies.txt
        cookie_lines = [
            "# Netscape HTTP Cookie File",
            "# Generated by B站下载器",
            f".bilibili.com\tTRUE\t/\tFALSE\t0\tSESSDATA\t{sessdata}",
            f".bilibili.com\tTRUE\t/\tFALSE\t0\tbili_jct\t{bili_jct}",
            f".bilibili.com\tTRUE\t/\tFALSE\t0\tDedeUserID\t{dede_user_id}",
        ]
        COOKIE_FILE.write_text("\n".join(cookie_lines) + "\n", encoding="utf-8")
        result["message"] = "Login successful"
        result["username"] = dede_user_id

        # Clear QR session
        with LOGIN_LOCK:
            LOGIN_SESSION["qrcode_key"] = None
            LOGIN_SESSION["qrcode_url"] = None

    return result


def get_login_status():
    """Check if logged in (cookie file exists)."""
    cookie_exists = COOKIE_FILE.is_file()
    cookie_size = COOKIE_FILE.stat().st_size if cookie_exists else 0
    # Try to read DedeUserID from cookie file for display
    username = None
    if cookie_exists:
        try:
            content = COOKIE_FILE.read_text(encoding="utf-8")
            for line in content.splitlines():
                if "DedeUserID" in line:
                    parts = line.split("\t")
                    if len(parts) >= 7:
                        username = parts[-1]
                        break
        except Exception:
            pass
    return {"logged_in": cookie_exists, "size": cookie_size, "username": username}
DOWNLOAD_PROGRESS_PATTERN = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
DOWNLOADING_EPISODES_PREFIX = "Downloading episodes:"
PLAYLIST_ITEM_PATTERN = re.compile(r"Downloading playlist item\s+(\d+)\s+of\s+(\d+)")


def build_download_command(payload, downloader_script=None):
    url = str(payload.get("url") or "").strip()
    if not url:
        raise ValueError("Bilibili URL is required.")

    media = str(payload.get("media") or "auto").strip().lower()
    if media not in {"auto", "audio", "video"}:
        raise ValueError("Media must be auto, audio, or video.")

    episodes = str(payload.get("episodes") or "").strip()
    output = str(payload.get("output") or "").strip()

    if FROZEN:
        # In frozen mode, call self with --internal-download flag
        command = [sys.executable, "--internal-download", url]
    else:
        downloader = Path("scripts/bilibili_downloader.py") if downloader_script is None else Path(downloader_script)
        command = [sys.executable, str(downloader), url]
    if episodes:
        command.extend(["-e", episodes])
    if output:
        command.extend(["-o", output])
    if media != "auto":
        command.extend(["-m", media])
    # Pass cookie file if it exists
    if COOKIE_FILE.is_file():
        command.extend(["--cookies", str(COOKIE_FILE)])
    return command


def build_subprocess_env(base_env=None):
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["BILI_DOWNLOADER_EVENTS"] = "1"
    # Add FFmpeg to PATH: bundled (frozen) or embedded (runtime dir)
    if FROZEN:
        ffmpeg_dir = str(Path(sys._MEIPASS) / "ffmpeg")
    else:
        ffmpeg_dir = str(REPO_ROOT / "runtime" / "ffmpeg")
    if Path(ffmpeg_dir).is_dir():
        env["PATH"] = ffmpeg_dir + os.pathsep + env.get("PATH", "")
    return env


def detect_tools(path_env=None, python_executable=None):
    python_path = python_executable or sys.executable
    # Check FFmpeg: bundled (frozen) > embedded (runtime) > PATH
    if FROZEN:
        ffmpeg_dir = str(Path(sys._MEIPASS) / "ffmpeg")
    else:
        ffmpeg_dir = str(REPO_ROOT / "runtime" / "ffmpeg")
    ffmpeg_exe = str(Path(ffmpeg_dir) / "ffmpeg.exe")
    if Path(ffmpeg_exe).is_file():
        ffmpeg_path = ffmpeg_exe
    else:
        ffmpeg_path = shutil.which("ffmpeg", path=path_env)
    tools = {
        "python": {
            "ok": bool(python_path and Path(python_path).exists()),
            "path": python_path,
            "version": sys.version.split()[0],
        },
        "ffmpeg": {
            "ok": bool(ffmpeg_path),
            "path": ffmpeg_path,
        },
    }
    missing = [name for name, tool in tools.items() if not tool["ok"]]
    return {"ok": not missing, "tools": tools, "missing": missing}


def parse_downloader_event(line):
    marker_index = line.find(DOWNLOAD_EVENT_PREFIX)
    if marker_index < 0:
        return None
    event_text = line[marker_index + len(DOWNLOAD_EVENT_PREFIX) :]
    try:
        return json.loads(event_text)
    except json.JSONDecodeError:
        return None


def split_output_lines(chunk):
    return [part for part in re.split(r"[\r\n]+", chunk) if part]


def format_size_bytes(size):
    try:
        value = float(size)
    except (TypeError, ValueError):
        return None

    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            if unit == "B":
                return f"{value:.0f}{unit}"
            return f"{value:.2f}{unit}"
        value /= 1024
    return None


def format_eta(seconds):
    try:
        total_seconds = int(seconds)
    except (TypeError, ValueError):
        return None
    if total_seconds < 0:
        return None
    minutes, second = divmod(total_seconds, 60)
    hour, minute = divmod(minutes, 60)
    if hour:
        return f"{hour:02d}:{minute:02d}:{second:02d}"
    return f"{minute:02d}:{second:02d}"


def format_progress_event_log(event):
    if event.get("type") != "item_progress":
        return None
    percent = event.get("percent")
    if percent is None:
        return None

    line = f"[download] {percent}%"
    size = format_size_bytes(event.get("size_bytes"))
    if size:
        line += f" of {size}"
    speed = format_size_bytes(event.get("speed"))
    if speed:
        line += f" at {speed}/s"
    eta = format_eta(event.get("eta"))
    if eta:
        line += f" ETA {eta}"
    return line


def parse_log_episode_list(line):
    if not line.startswith(DOWNLOADING_EPISODES_PREFIX):
        return None
    episodes = []
    for raw_part in line.removeprefix(DOWNLOADING_EPISODES_PREFIX).strip().split(","):
        part = raw_part.strip()
        if part.isdigit():
            episodes.append(int(part))
    return episodes or None


def parse_download_progress(line):
    match = DOWNLOAD_PROGRESS_PATTERN.search(line)
    if match is None:
        return None
    return float(match.group(1))


def build_retry_payload(payload, item_id):
    retry_payload = dict(payload)
    retry_payload["episodes"] = str(item_id)
    return retry_payload


def make_pending_item(episode, name=None):
    item_id = str(episode)
    return {
        "id": item_id,
        "episode": episode,
        "name": name or f"下载项 {item_id}",
        "status": "pending",
        "progress": 0,
        "error": None,
    }


def parse_seed_episodes(selection):
    text = str(selection or "").strip()
    if not text or text.lower() == "all":
        return [1]

    episodes = set()
    for raw_part in text.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if "-" in part:
            start_text, end_text = part.split("-", 1)
            if start_text.isdigit() and end_text.isdigit():
                start = int(start_text)
                end = int(end_text)
                if start <= end:
                    episodes.update(range(start, end + 1))
        elif part.isdigit():
            episodes.add(int(part))

    return sorted(episodes) or [1]


def seed_items_from_payload(payload):
    return [make_pending_item(episode) for episode in parse_seed_episodes(payload.get("episodes"))]


def find_or_create_item(job, episode):
    item_id = str(episode)
    for item in job["items"]:
        if item["id"] == item_id:
            return item

    item = make_pending_item(episode, name=f"Item {item_id}")
    job["items"].append(item)
    return item


def apply_downloader_event(job, event):
    event_type = event.get("type")
    if event_type == "plan":
        title = event.get("title") or "Download"
        job["items"] = []
        for episode in event.get("episodes") or []:
            item = find_or_create_item(job, episode)
            item["name"] = f"{title} - {episode}"
        return

    episode = event.get("episode")
    if episode is None:
        return

    job["active_episode"] = episode
    item = find_or_create_item(job, episode)
    if event_type == "item_started":
        item["status"] = "downloading"
        item["error"] = None
    elif event_type == "item_progress":
        item["status"] = "downloading"
        item["progress"] = event.get("percent") or item["progress"]
        if event.get("name"):
            item["name"] = event["name"]
    elif event_type == "item_completed":
        item["status"] = "completed"
        item["progress"] = 100
        item["error"] = None
    elif event_type == "item_failed":
        item["status"] = "failed"
        item["error"] = event.get("error") or "Download failed."


def apply_log_line(job, line):
    episodes = parse_log_episode_list(line)
    if episodes:
        job["items"] = [make_pending_item(episode) for episode in episodes]
        if len(episodes) == 1:
            job["active_episode"] = episodes[0]
        return

    playlist_match = PLAYLIST_ITEM_PATTERN.search(line)
    if playlist_match:
        episode = int(playlist_match.group(1))
        job["active_episode"] = episode
        item = find_or_create_item(job, episode)
        item["status"] = "downloading"
        item["error"] = None
        return

    progress = parse_download_progress(line)
    if progress is None:
        return

    episode = job.get("active_episode")
    if episode is None:
        for item in job.get("items", []):
            if item["status"] in {"pending", "downloading"}:
                episode = item["episode"]
                job["active_episode"] = episode
                break
    if episode is None:
        episode = 1
        job["active_episode"] = episode

    item = find_or_create_item(job, episode)
    item["status"] = "downloading"
    item["progress"] = progress


def resolve_static_path(request_path, web_root=WEB_ROOT):
    path = unquote(urlsplit(request_path).path)
    if path == "/":
        path = "/index.html"
    relative = path.lstrip("/")
    if not relative:
        relative = "index.html"

    root = Path(web_root)
    candidate = root / relative
    try:
        candidate.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    return candidate


def snapshot_job(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            return None
        return {
            "id": job_id,
            "status": job["status"],
            "return_code": job["return_code"],
            "logs": list(job["logs"]),
            "items": [dict(item) for item in job.get("items", [])],
            "command": list(job["command"]),
            "payload": dict(job.get("payload", {})),
            "error": job.get("error"),
        }


def append_job_log(job_id, line):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            job["logs"].append(line)
            apply_log_line(job, line)


def append_job_log_only(job_id, line):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            job["logs"].append(line)


def finish_job_state(job, status, return_code=None, error=None):
    job["status"] = status
    job["return_code"] = return_code
    job["error"] = error
    if status == "stopped":
        final_item_status = "stopped"
    else:
        final_item_status = "completed" if status == "completed" else "failed"
    for item in job.get("items", []):
        if item["status"] in {"pending", "downloading"}:
            item["status"] = final_item_status
            if final_item_status == "completed":
                item["progress"] = 100
                item["error"] = None
            elif final_item_status == "stopped":
                item["error"] = None
            elif error:
                item["error"] = error


def apply_job_event(job_id, event):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            apply_downloader_event(job, event)


def finish_job(job_id, status, return_code=None, error=None):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            finish_job_state(job, status, return_code=return_code, error=error)


def set_job_process(job_id, process):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            job["process"] = process


def stop_job(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            raise ValueError("Job not found.")
        job["stop_requested"] = True
        process = job.get("process")
        finish_job_state(job, "stopped", return_code=None)

    if process is not None and process.poll() is None:
        process.terminate()
    return job_id


def run_job(job_id, command):
    append_job_log(job_id, f"Running: {' '.join(command)}")
    try:
        process = subprocess.Popen(
            command,
            cwd=str(REPO_ROOT),
            env=build_subprocess_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        append_job_log(job_id, f"Failed to start downloader: {exc}")
        finish_job(job_id, "failed", return_code=1, error=str(exc))
        return
    set_job_process(job_id, process)

    assert process.stdout is not None
    try:
        while True:
            chunk = process.stdout.readline()
            if chunk == "":
                break
            for clean_line in split_output_lines(chunk):
                event = parse_downloader_event(clean_line)
                if event is not None:
                    apply_job_event(job_id, event)
                    progress_line = format_progress_event_log(event)
                    if progress_line is not None:
                        append_job_log_only(job_id, progress_line)
                    continue
                append_job_log(job_id, clean_line)
    finally:
        process.stdout.close()

    return_code = process.wait()
    with JOBS_LOCK:
        stop_requested = bool(JOBS.get(job_id, {}).get("stop_requested"))
    status = "stopped" if stop_requested else ("completed" if return_code == 0 else "failed")
    append_job_log(job_id, f"Process exited with code {return_code}.")
    finish_job(job_id, status, return_code=return_code)


def create_job(payload):
    command = build_download_command(payload, downloader_script=DOWNLOADER_SCRIPT)
    job_id = uuid.uuid4().hex
    with JOBS_LOCK:
        JOBS[job_id] = {
            "status": "running",
            "return_code": None,
            "logs": [],
            "items": seed_items_from_payload(payload),
            "command": command,
            "payload": dict(payload),
            "error": None,
            "process": None,
            "stop_requested": False,
        }

    thread = threading.Thread(target=run_job, args=(job_id, command), daemon=True)
    thread.start()
    return job_id


def retry_job_item(job_id, item_id, start_thread=True):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            raise ValueError("Job not found.")

        retry_payload = build_retry_payload(job["payload"], item_id)
        command = build_download_command(retry_payload, downloader_script=DOWNLOADER_SCRIPT)
        item = find_or_create_item(job, int(item_id))
        item["status"] = "pending"
        item["progress"] = 0
        item["error"] = None
        job["status"] = "running"
        job["return_code"] = None
        job["error"] = None
        job["command"] = command
        job["logs"].append(f"Retrying item {item_id}")
        job["process"] = None
        job["stop_requested"] = False

    if start_thread:
        thread = threading.Thread(target=run_job, args=(job_id, command), daemon=True)
        thread.start()
    return job_id


class BilibiliWebHandler(BaseHTTPRequestHandler):
    server_version = "BilibiliDownloaderWeb/1.0"

    def log_message(self, format, *args):
        return

    def write_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/health":
            self.write_json(200, {"ok": True})
            return

        if self.path == "/api/tools":
            self.write_json(200, detect_tools())
            return

        if self.path == "/api/login/status":
            self.write_json(200, get_login_status())
            return

        if self.path.startswith("/api/browse"):
            from urllib.parse import urlparse, parse_qs
            import string
            qs = parse_qs(urlparse(self.path).query)
            target = (qs.get("path") or [""])[0]
            try:
                if not target:
                    # List drive letters on Windows
                    drives = []
                    if os.name == "nt":
                        for letter in string.ascii_uppercase:
                            drive = f"{letter}:\\"
                            if os.path.exists(drive):
                                drives.append(drive)
                    else:
                        drives = ["/"]
                    self.write_json(200, {"current": "", "dirs": drives, "parent": ""})
                    return
                target_path = Path(target)
                if not target_path.is_dir():
                    self.write_json(400, {"error": f"不是有效目录: {target}"})
                    return
                dirs = []
                try:
                    for entry in sorted(target_path.iterdir(), key=lambda e: e.name.lower()):
                        if entry.is_dir():
                            dirs.append(str(entry))
                except PermissionError:
                    self.write_json(403, {"error": "无权限访问该目录"})
                    return
                parent = str(target_path.parent) if target_path.parent != target_path else ""
                self.write_json(200, {"current": str(target_path), "dirs": dirs, "parent": parent})
            except Exception as exc:
                self.write_json(500, {"error": str(exc)})
            return

        if self.path.startswith("/api/metadata"):
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query)
            url = (qs.get("url") or [""])[0]
            if not url:
                self.write_json(400, {"error": "Missing url parameter"})
                return
            self.write_json(200, fetch_video_metadata(url))
            return

        if self.path.startswith("/api/jobs/"):
            job_id = self.path.rsplit("/", 1)[-1]
            job = snapshot_job(job_id)
            if job is None:
                self.write_json(404, {"error": "Job not found."})
                return
            self.write_json(200, job)
            return

        path = resolve_static_path(self.path)
        if path is None or not path.is_file():
            self.send_error(404)
            return

        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path == "/api/browse":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                self.write_json(400, {"error": "Invalid JSON"})
                return
            if payload.get("action") == "mkdir":
                target = payload.get("path", "")
                if not target:
                    self.write_json(400, {"error": "Missing path"})
                    return
                try:
                    Path(target).mkdir(parents=True, exist_ok=False)
                    self.write_json(200, {"ok": True, "path": target})
                except FileExistsError:
                    self.write_json(400, {"error": "文件夹已存在"})
                except Exception as exc:
                    self.write_json(500, {"error": str(exc)})
                return
            self.write_json(400, {"error": "Unknown action"})
            return

        if self.path == "/api/login/qrcode":
            try:
                qr_data = generate_qrcode()
                self.write_json(200, {"ok": True, "url": qr_data["url"], "qrcode_key": qr_data["qrcode_key"]})
            except Exception as exc:
                self.write_json(500, {"error": str(exc)})
            return

        if self.path == "/api/login/poll":
            try:
                result = poll_qrcode()
                self.write_json(200, result)
            except Exception as exc:
                self.write_json(500, {"error": str(exc)})
            return

        if self.path == "/api/login/logout":
            try:
                if COOKIE_FILE.is_file():
                    COOKIE_FILE.unlink()
                self.write_json(200, {"ok": True})
            except OSError as exc:
                self.write_json(500, {"error": str(exc)})
            return

        if self.path.startswith("/api/jobs/") and self.path.endswith("/stop"):
            parts = self.path.strip("/").split("/")
            if len(parts) != 4 or parts[0] != "api" or parts[1] != "jobs":
                self.write_json(404, {"error": "Not found."})
                return
            try:
                stop_job(parts[2])
            except ValueError as exc:
                self.write_json(404, {"error": str(exc)})
                return
            self.write_json(202, {"job_id": parts[2], "status": "stopped"})
            return

        if self.path.startswith("/api/jobs/") and self.path.endswith("/retry"):
            parts = self.path.strip("/").split("/")
            if len(parts) != 6 or parts[0] != "api" or parts[1] != "jobs" or parts[3] != "items":
                self.write_json(404, {"error": "Not found."})
                return
            try:
                retry_job_item(parts[2], parts[4])
            except ValueError as exc:
                self.write_json(404, {"error": str(exc)})
                return
            self.write_json(202, {"job_id": parts[2], "item_id": parts[4]})
            return

        if self.path != "/api/download":
            self.write_json(404, {"error": "Not found."})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.write_json(400, {"error": "Invalid request length."})
            return

        if length <= 0 or length > 65536:
            self.write_json(400, {"error": "Invalid request body."})
            return

        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            job_id = create_job(payload)
        except (json.JSONDecodeError, ValueError) as exc:
            self.write_json(400, {"error": str(exc)})
            return

        self.write_json(202, {"job_id": job_id})


def create_server(port):
    return ThreadingHTTPServer((HOST, port), BilibiliWebHandler)


def find_server(start_port=DEFAULT_PORT, attempts=20):
    for port in range(start_port, start_port + attempts):
        try:
            return create_server(port), port
        except OSError:
            continue
    raise RuntimeError(f"No available port found from {start_port} to {start_port + attempts - 1}.")


def create_parser():
    parser = argparse.ArgumentParser(description="Start the local B站下载器 web UI.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Preferred local port.")
    parser.add_argument("--no-open", action="store_true", help="Do not open the browser automatically.")
    parser.add_argument("--internal-download", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv=None):
    raw_argv = argv if argv is not None else sys.argv[1:]

    # Check for --internal-download BEFORE web argparse (it has different args)
    if "--internal-download" in raw_argv:
        remaining = [a for a in raw_argv if a != "--internal-download"]
        from scripts.bilibili_downloader import main as downloader_main
        return downloader_main(remaining)

    args = create_parser().parse_args(raw_argv)

    try:
        server, port = find_server(args.port)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    url = f"http://{HOST}:{port}"
    print(f"B站下载器 Web UI is running at {url}")
    print("Press Ctrl+C to stop.")
    if not args.no_open:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
