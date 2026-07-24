
import json, os, re, shutil, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlsplit, urlparse, parse_qs
from collections import namedtuple

# ---- Constants ----
DOWNLOAD_EVENT_PREFIX = "__DOWNLOADER_EVENT__:"

# ---- Log helpers ----
def safe_print(*args, **kwargs):
    """print with flush by default."""
    if "flush" not in kwargs:
        kwargs["flush"] = True
    print(*args, **kwargs)


# ---- Data Structures ----
PlanSummary = namedtuple("PlanSummary", ["url", "title", "total_episodes", "is_playlist", "episodes"])
DownloadResult = namedtuple("DownloadResult", ["succeeded_episodes", "failed_episodes"])

# ---- Bilibili API helpers ----
BILI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://www.bilibili.com",
}

def fetch_text(url, cookies=None):
    """Fetch URL as text with B站 headers."""
    import urllib.request, gzip
    headers = dict(BILI_HEADERS)
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", errors="replace")


def bili_api_get(url, cookies=None):
    """GET from B站 API, return json dict."""
    text = fetch_text(url, cookies=cookies)
    return json.loads(text)


def fetch_bilibili_cid(bvid, page=1):
    """Fetch cid for a BV video (or specific page)."""
    data = bili_api_get(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
    if data.get("code") != 0:
        return None
    vdata = data.get("data") or {}
    title = vdata.get("title") or "Untitled"
    pages = vdata.get("pages") or []
    cids = [(p.get("page") or i+1, p.get("cid")) for i, p in enumerate(pages)]
    return {"title": title, "cids": cids}


def fetch_bilibili_playurl(bvid, cid, is_pgc=False, cookie_file=None):
    """Fetch stream URLs for a video cid. Returns {video_url, audio_url} or {}."""
    if is_pgc:
        api_url = f"https://api.bilibili.com/pgc/player/web/playurl?cid={cid}&bvid={bvid}&qn=80&type=&otype=json&fourk=1&fnver=0&fnval=4048"
    else:
        api_url = f"https://api.bilibili.com/x/player/playurl?cid={cid}&bvid={bvid}&qn=80&type=&otype=json&fourk=1&fnver=0&fnval=4048"
    cookies = _load_cookies_dict(cookie_file)
    try:
        data = bili_api_get(api_url, cookies=cookies)
    except Exception:
        return {}
    if data.get("code") != 0:
        return {}
    result = data.get("result") or data.get("data") or {}
    dash = result.get("dash")
    result_data = result  # for non-DASH fallback
    if dash:
        videos = dash.get("video") or []
        audios = dash.get("audio") or []
        video_url = ""
        audio_url = ""
        if videos:
            sorted_v = sorted(videos, key=lambda x: x.get("bandwidth", 0), reverse=True)
            video_url = sorted_v[0].get("baseUrl") or sorted_v[0].get("base_url") or ""
        if audios:
            sorted_a = sorted(audios, key=lambda x: x.get("bandwidth", 0), reverse=True)
            audio_url = sorted_a[0].get("baseUrl") or sorted_a[0].get("base_url") or ""
        return {"video_url": video_url, "audio_url": audio_url}
    # Non-DASH fallback
    durl = result_data.get("durl")
    if durl and len(durl) > 0:
        return {"video_url": durl[0].get("url", ""), "audio_url": ""}
    return {}


# ---- URL detection and extraction ----
def extract_bvid(url):
    match = re.search(r"/video/(BV[0-9A-Za-z]+)", urlsplit(url).path)
    if match is None:
        return None
    return match.group(1)


def extract_season_id(url):
    """Extract season_id from bangumi/play/ssXXXX."""
    parsed = urlsplit(url)
    if "bilibili.com" not in parsed.netloc.lower():
        return None
    m = re.search(r"/ss(\d+)", parsed.path, re.IGNORECASE)
    return m.group(1) if m else None


def extract_ep_id(url):
    match = re.search(r"/ep(\d+)", urlsplit(url).path, re.IGNORECASE)
    return match.group(1) if match else None


def is_bilibili_video_url(url):
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if "bilibili.com" not in host:
        return False
    path = parts.path.lower()
    return path.startswith("/video/") or path.startswith("/bangumi/play/")


def is_bilibili_audio_url(url):
    parts = urlsplit(url)
    return "bilibili.com" in parts.netloc.lower() and parts.path.lower().startswith("/audio/")


def is_bilibili_audio_playlist_url(url):
    parts = urlsplit(url)
    return is_bilibili_audio_url(url) and parts.path.lower().startswith("/audio/am")


def is_bilibili_audio_track_url(url):
    parts = urlsplit(url)
    return is_bilibili_audio_url(url) and parts.path.lower().startswith("/audio/au")


def infer_media_type(url):
    if is_bilibili_audio_url(url):
        return "audio"
    return "video"


# ---- Cookie helpers ----
COOKIE_FILE_DEFAULT = Path(__file__).resolve().parent.parent / "cookies.txt"
# In frozen mode, also check exe directory
if getattr(sys, 'frozen', False):
    _exe_cookie = Path(sys.executable).resolve().parent / "cookies.txt"
    if _exe_cookie.is_file():
        COOKIE_FILE_DEFAULT = _exe_cookie

def resolve_cookie_file(cookie_file=None):
    if cookie_file:
        path = Path(cookie_file)
        if path.is_file():
            return path
    if COOKIE_FILE_DEFAULT.is_file():
        return COOKIE_FILE_DEFAULT
    return None


def _load_cookies_dict(cookie_file=None):
    """Parse Netscape cookies.txt into {name: value} dict for API requests."""
    path = resolve_cookie_file(cookie_file)
    if not path:
        return None
    cookies = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 7:
                    name, val = parts[5], parts[6]
                    if name:
                        cookies[name] = val
    except OSError:
        return None
    return cookies if cookies else None


# ---- Progress reporting ----
_DOWNLOAD_EVENTS_ENABLED = False

def enable_download_events():
    global _DOWNLOAD_EVENTS_ENABLED
    _DOWNLOAD_EVENTS_ENABLED = True

def disable_download_events():
    global _DOWNLOAD_EVENTS_ENABLED
    _DOWNLOAD_EVENTS_ENABLED = False

def emit_download_event(event_type, **kwargs):
    if not _DOWNLOAD_EVENTS_ENABLED:
        return
    payload = {"event": event_type}
    payload.update(kwargs)
    safe_print("__DOWNLOADER_EVENT__:" + json.dumps(payload, ensure_ascii=False))


def create_progress_hook(progress_context=None):
    def hook(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            percent = (downloaded / total * 100) if total > 0 else 0
            speed_str = d.get("_speed_str", "")
            eta_str = d.get("_eta_str", "")
            emit_download_event("progress",
                episode=progress_context.get("episode") if progress_context else d.get("info_dict", {}).get("playlist_index"),
                total=progress_context.get("total") if progress_context else 1,
                percent=round(percent, 1),
                speed=speed_str,
                eta=eta_str,
            )
        elif d["status"] == "finished":
            emit_download_event("item_completed",
                episode=progress_context.get("episode") if progress_context else d.get("info_dict", {}).get("playlist_index"),
                percent=100,
            )
    return hook


# ---- API metadata fetch (unified) ----
def fetch_bangumi_season_info(season_id=None, ep_id=None):
    """Fetch full season info from B站 pgc API, including episode list + bvid mapping."""
    if ep_id:
        api_url = f"https://api.bilibili.com/pgc/view/web/season?ep_id={ep_id}"
    elif season_id:
        api_url = f"https://api.bilibili.com/pgc/view/web/season?season_id={season_id}"
    else:
        return None
    try:
        data = bili_api_get(api_url)
    except Exception:
        return None
    if data.get("code") != 0:
        return None
    result = data.get("result") or {}
    title = result.get("title") or "Untitled"
    eps = result.get("episodes") or []
    episodes = []
    for i, ep in enumerate(eps, 1):
        episodes.append({
            "page": i,
            "cid": ep.get("cid"),
            "bvid": ep.get("bvid") or "",
            "ep_id": ep.get("id"),
            "part": ep.get("long_title") or ep.get("title") or f"第{i}集",
            "duration": ep.get("duration") or 0,
        })
    # Also include season_id for later use
    return {
        "title": title,
        "season_id": result.get("season_id") or season_id,
        "episodes": episodes,
        "is_bangumi": True,
    }


def fetch_bilibili_api_metadata(url):
    """Fetch video metadata via Bilibili API (fallback when yt-dlp gets 412).
    Supports both BV videos and bangumi links.
    """
    # Try bangumi link first
    season_id = extract_season_id(url)
    ep_id = extract_ep_id(url)
    if season_id or ep_id:
        info = fetch_bangumi_season_info(season_id=season_id, ep_id=ep_id)
        if info:
            total = len(info["episodes"])
            return {
                "title": info["title"],
                "is_playlist": total > 1,
                "total_episodes": total,
                "season_id": info.get("season_id"),
                "episodes": info["episodes"],
                "_type": "playlist",
                "webpage_url": url,
                "id": f"ss{info.get('season_id','')}",
            }

    # BV video
    bvid = extract_bvid(url)
    if not bvid:
        return None
    api_url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
    try:
        data = json.loads(fetch_text(api_url))
    except (json.JSONDecodeError, OSError):
        return None
    if data.get("code") != 0:
        return None
    video_data = data.get("data") or {}
    pages = video_data.get("pages") or []
    title = video_data.get("title") or "Untitled"
    total = len(pages) if len(pages) > 1 else 1
    return {
        "title": title,
        "is_playlist": len(pages) > 1,
        "total_episodes": total,
        "_type": "playlist" if len(pages) > 1 else "video",
        "webpage_url": url,
        "id": bvid,
        "bvid": bvid,
    }


# ---- Metadata via yt-dlp (primary) ----
def fetch_metadata(url, cookie_file=None):
    try:
        from yt_dlp import YoutubeDL
    except ImportError as exc:
        raise RuntimeError("yt-dlp is not installed. Run: python -m pip install -U yt-dlp") from exc

    options = {
        "extract_flat": True,
        "quiet": True,
        "skip_download": True,
    }
    resolved = resolve_cookie_file(cookie_file)
    if resolved:
        options["cookiefile"] = str(resolved)
    try:
        with YoutubeDL(options) as ydl:
            return ydl.extract_info(url, download=False)
    except Exception as exc:
        err_str = str(exc)
        if is_bilibili_video_url(url):
            reason = "412" if "412" in err_str else str(exc)[:80]
            safe_print(f"yt-dlp failed ({reason}), falling back to Bilibili API...", file=sys.stderr)
            api_result = fetch_bilibili_api_metadata(url)
            if api_result is not None:
                return api_result
        raise


# ---- Download item building ----
def build_download_items(url, summary, episodes):
    """Build list of (episode_number, url) for all selected episodes."""
    items = []
    is_bangumi = "/bangumi/" in url
    is_bangumi_season = "/bangumi/play/ss" in url
    if summary.is_playlist:
        if "episodes" in summary._asdict() if hasattr(summary, '_asdict') else False:
            eps_list = getattr(summary, 'episodes', [])
        else:
            eps_list = []
        
        if eps_list:
            for ep_num in episodes:
                ep_info = next((e for e in eps_list if e["page"] == ep_num), None)
                if ep_info:
                    if is_bangumi_season:
                        # For season links, keep original URL — yt-dlp season extractor
                        # handles episode selection via playlist_items option
                        ep_url = url
                    elif is_bangumi and ep_info.get("ep_id"):
                        ep_url = f"https://www.bilibili.com/bangumi/play/ep{ep_info['ep_id']}"
                    elif ep_info.get("bvid"):
                        ep_url = f"https://www.bilibili.com/video/{ep_info['bvid']}?p={ep_num}"
                    else:
                        ep_url = url
                else:
                    ep_url = url
                items.append((ep_num, ep_url))
        else:
            for ep_num in episodes:
                items.append((ep_num, url))
    else:
        items.append((episodes[0] if episodes else 1, url))
    return items


# ---- yt-dlp option builders ----
def build_audio_options(output_dir, playlist_items=None, progress_hooks=None, cookie_file=None):
    options = {
        "format": "bestaudio/best",
        "noplaylist": playlist_items is None,
        "outtmpl": str(output_dir / "%(title).200B-%(id)s.%(ext)s"),
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "0",
            }
        ],
    }
    if playlist_items is not None:
        options["playlist_items"] = playlist_items
    if progress_hooks:
        options["progress_hooks"] = progress_hooks
    resolved = resolve_cookie_file(cookie_file)
    if resolved:
        options["cookiefile"] = str(resolved)
    return options


def build_video_options(output_dir, progress_hooks=None, cookie_file=None, playlist_items=None):
    options = {
        "format": "bv*+ba/best",
        "merge_output_format": "mp4",
        "noplaylist": playlist_items is None,
        "outtmpl": str(output_dir / "%(title).200B-%(id)s.%(ext)s"),
    }
    if playlist_items is not None:
        options["playlist_items"] = playlist_items
    if progress_hooks:
        options["progress_hooks"] = progress_hooks
    resolved = resolve_cookie_file(cookie_file)
    if resolved:
        options["cookiefile"] = str(resolved)
    return options


# ---- Main download functions ----
def download_items(ydl, items, total_episodes, progress_context=None):
    """Download items using an already-constructed YoutubeDL instance."""
    succeeded = []
    failed = []
    for episode, item_url in items:
        emit_download_event("item_started", episode=episode, total=total_episodes, url=item_url)
        if progress_context is not None:
            progress_context["episode"] = episode
            progress_context["total"] = total_episodes
        try:
            ydl.download([item_url])
            succeeded.append(episode)
        except Exception as exc:
            safe_print(f"Download failed for episode {episode}: {exc}", file=sys.stderr)
            failed.append(episode)
    return DownloadResult(succeeded_episodes=succeeded, failed_episodes=failed)


def download_via_api(episode, url, output_dir, media, total_episodes, progress_context=None, api_metadata=None, cookie_file=None):
    """Fallback: download directly via Bilibili API + FFmpeg when yt-dlp gets 412.
    
    Arguments:
        episode: episode number (1-based)
        url: original B站 URL
        output_dir: output directory
        media: "video" or "audio"
        total_episodes: total number of episodes
        progress_context: dict for progress tracking
        api_metadata: optional pre-fetched API metadata dict (to avoid duplicate API calls)
    Returns exit code: 0 = success, non-zero = failure
    """
    # Determine if this is a bangumi link
    is_bangumi = "/bangumi/" in url
    season_id = extract_season_id(url)
    ep_id_from_url = extract_ep_id(url)

    if is_bangumi and api_metadata:
        # Reuse pre-fetched metadata
        eps_list = api_metadata.get("episodes", [])
    elif is_bangumi:
        info = fetch_bangumi_season_info(season_id=season_id, ep_id=ep_id_from_url)
        eps_list = info["episodes"] if info else []
        api_metadata = info
    else:
        eps_list = []
        bvid = extract_bvid(url)
        if bvid:
            cid_info = fetch_bilibili_cid(bvid)
            if cid_info:
                # Construct minimal episode list
                cids = cid_info["cids"]
                for i, (pn, pcid) in enumerate(cids, 1):
                    eps_list.append({"page": pn, "cid": pcid, "bvid": bvid})

    # Find the right episode info
    ep_info = next((e for e in eps_list if e["page"] == episode), None)
    if not ep_info:
        raise RuntimeError(f"Cannot find episode {episode} in metadata")

    bvid = ep_info.get("bvid") or extract_bvid(url)
    cid = ep_info.get("cid")
    if not bvid:
        raise RuntimeError(f"Cannot determine BV id for episode {episode}")
    if not cid:
        raise RuntimeError(f"Cannot find cid for episode {episode}")

    stream_urls = fetch_bilibili_playurl(bvid, cid, is_pgc=is_bangumi, cookie_file=cookie_file)
    if not stream_urls:
        raise RuntimeError(f"Cannot fetch stream URLs for {bvid} cid={cid}")

    output_dir.mkdir(parents=True, exist_ok=True)
    
    # Use episode title for filename
    ep_part = ep_info.get("part", f"P{episode}")
    safe_part = re.sub(r'[\\/:*?"<>|]', '_', ep_part)[:200]
    
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg not found in PATH")

    ff_headers = [
        "Referer: https://www.bilibili.com",
        "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ]

    video_url = stream_urls.get("video_url")
    audio_url = stream_urls.get("audio_url")

    if media == "video":
        ext = "mp4"
        out_file = str(output_dir / f"{safe_part}-{bvid}.{ext}")

        if video_url and audio_url:
            safe_print(f"  FFmpeg: downloading + merging episode {episode} ({ep_part})...")
            cmd = [
                ffmpeg, "-y",
                "-headers", "\r\n".join(ff_headers) + "\r\n",
                "-i", video_url,
                "-headers", "\r\n".join(ff_headers) + "\r\n",
                "-i", audio_url,
                "-c", "copy",
                "-movflags", "+faststart",
                out_file,
            ]
        elif video_url:
            safe_print(f"  FFmpeg: downloading video episode {episode} ({ep_part})...")
            cmd = [
                ffmpeg, "-y",
                "-headers", "\r\n".join(ff_headers) + "\r\n",
                "-i", video_url,
                "-c", "copy",
                "-movflags", "+faststart",
                out_file,
            ]
        else:
            raise RuntimeError("No video stream URL available")

        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        if result.returncode != 0:
            try:
                os.remove(out_file)
            except OSError:
                pass
            err = result.stderr.split("\n")[-5:] if result.stderr else ["unknown"]
            raise RuntimeError(f"FFmpeg failed: {' '.join(err)}")
        safe_print(f"  Saved: {out_file}")
    else:
        ext = "mp3"
        out_file = str(output_dir / f"{safe_part}-{bvid}.{ext}")
        if not audio_url:
            raise RuntimeError("No audio stream URL available")
        safe_print(f"  FFmpeg: downloading audio episode {episode} ({ep_part})...")
        cmd = [
            ffmpeg, "-y",
            "-headers", "\r\n".join(ff_headers) + "\r\n",
            "-i", audio_url,
            "-q:a", "0",
            out_file,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        if result.returncode != 0:
            try:
                os.remove(out_file)
            except OSError:
                pass
            err = result.stderr.split("\n")[-5:] if result.stderr else ["unknown"]
            raise RuntimeError(f"FFmpeg failed: {' '.join(err)}")
        safe_print(f"  Saved: {out_file}")

    return 0


def download_video(url, summary, episodes, output_dir, download_items_override=None, cookie_file=None):
    try:
        from yt_dlp import YoutubeDL
    except ImportError as exc:
        raise RuntimeError("yt-dlp is not installed.") from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    items = download_items_override or build_download_items(url, summary, episodes)
    progress_context = {"episode": None, "total": summary.total_episodes}
    progress_hooks = [create_progress_hook(progress_context)]

    # For bangumi season links, use playlist_items to let yt-dlp handle episode selection
    is_bangumi_season = "/bangumi/play/ss" in url
    if is_bangumi_season and summary.is_playlist:
        playlist_items = ",".join(str(e) for e in episodes)
        opts = build_video_options(output_dir, progress_hooks=progress_hooks, cookie_file=cookie_file, playlist_items=playlist_items)
        # For playlists, pass the season URL once — yt-dlp will download selected items
        with YoutubeDL(opts) as ydl:
            emit_download_event("item_started", episode=episodes[0], total=summary.total_episodes, url=url)
            try:
                ydl.download([url])
                result = DownloadResult(succeeded_episodes=list(episodes), failed_episodes=[])
                for ep in episodes:
                    emit_download_event("item_completed", episode=ep, percent=100)
            except Exception as exc:
                safe_print(f"Download failed: {exc}", file=sys.stderr)
                result = DownloadResult(succeeded_episodes=[], failed_episodes=list(episodes))
    else:
        with YoutubeDL(build_video_options(output_dir, progress_hooks=progress_hooks, cookie_file=cookie_file)) as ydl:
            result = download_items(ydl, items, total_episodes=summary.total_episodes, progress_context=progress_context)

    # Fallback to API download for failed items due to 412
    if result.failed_episodes and is_bilibili_video_url(url):
        # Pre-fetch metadata once for all episodes
        api_meta = fetch_bilibili_api_metadata(url)
        for episode in result.failed_episodes:
            try:
                safe_print(f"[fallback] Episode {episode} via Bilibili API...")
                emit_download_event("item_started", episode=episode, total=summary.total_episodes, url=url)
                code = download_via_api(episode, url, output_dir, "video", summary.total_episodes, progress_context, api_metadata=api_meta, cookie_file=cookie_file)
                if code == 0:
                    result.succeeded_episodes.append(episode)
                    emit_download_event("item_completed", episode=episode, percent=100)
                else:
                    result.failed_episodes.append(episode)
            except Exception as exc:
                safe_print(f"[fallback] Failed episode {episode}: {exc}", file=sys.stderr)

    return result


def download_audio(url, summary, episodes, output_dir, download_items_override=None, cookie_file=None):
    try:
        from yt_dlp import YoutubeDL
    except ImportError as exc:
        raise RuntimeError("yt-dlp is not installed.") from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    items = download_items_override or build_download_items(url, summary, episodes)
    progress_context = {"episode": None, "total": summary.total_episodes}
    progress_hooks = [create_progress_hook(progress_context)]

    # For audio playlists, we handle episode by episode
    if download_items_override is None and is_bilibili_audio_playlist_url(url):
        result = DownloadResult(succeeded_episodes=[], failed_episodes=[])
        for episode, item_url in items:
            with YoutubeDL(
                build_audio_options(
                    output_dir,
                    playlist_items=str(episode),
                    progress_hooks=progress_hooks,
                    cookie_file=cookie_file,
                )
            ) as ydl:
                episode_result = download_items(
                    ydl, [(episode, item_url)],
                    total_episodes=summary.total_episodes,
                    progress_context=progress_context,
                )
            result.succeeded_episodes.extend(episode_result.succeeded_episodes)
            result.failed_episodes.extend(episode_result.failed_episodes)
        return result

    # For bangumi season links, use playlist_items
    is_bangumi_season = "/bangumi/play/ss" in url
    if is_bangumi_season and summary.is_playlist:
        playlist_items = ",".join(str(e) for e in episodes)
        with YoutubeDL(build_audio_options(output_dir, playlist_items=playlist_items, progress_hooks=progress_hooks, cookie_file=cookie_file)) as ydl:
            result = download_items(ydl, items, total_episodes=summary.total_episodes, progress_context=progress_context)
    else:
        with YoutubeDL(build_audio_options(output_dir, progress_hooks=progress_hooks, cookie_file=cookie_file)) as ydl:
            result = download_items(ydl, items, total_episodes=summary.total_episodes, progress_context=progress_context)

    # Fallback for 412
    if result.failed_episodes and is_bilibili_video_url(url):
        api_meta = fetch_bilibili_api_metadata(url)
        for episode in result.failed_episodes:
            try:
                safe_print(f"[fallback] Episode {episode} via Bilibili API...")
                emit_download_event("item_started", episode=episode, total=summary.total_episodes, url=url)
                code = download_via_api(episode, url, output_dir, "audio", summary.total_episodes, progress_context, api_metadata=api_meta, cookie_file=cookie_file)
                if code == 0:
                    result.succeeded_episodes.append(episode)
                    emit_download_event("item_completed", episode=episode, percent=100)
                else:
                    result.failed_episodes.append(episode)
            except Exception as exc:
                safe_print(f"[fallback] Failed episode {episode}: {exc}", file=sys.stderr)

    return result


# ---- CLI entry point ----
def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="Bilibili Video Downloader CLI")
    parser.add_argument("url", nargs="?", help="B站视频/番剧链接")
    parser.add_argument("-o", "--output", default=None, help="输出目录")
    parser.add_argument("-t", "--type", choices=["video", "audio"], default="video", help="下载类型")
    parser.add_argument("-e", "--episodes", default=None, help="分集编号，如 1,2,3-5")
    parser.add_argument("-c", "--cookies", default=None, help="cookies.txt 路径")
    parser.add_argument("--no-progress", action="store_true", help="禁用进度事件")
    parser.add_argument("--api-only", action="store_true", help="强制使用 API 下载，跳过 yt-dlp")
    args = parser.parse_args(argv)

    if not args.no_progress:
        enable_download_events()

    url = args.url
    if not url:
        safe_print("错误: 请提供 B站链接", file=sys.stderr)
        sys.exit(1)

    if not is_bilibili_video_url(url):
        safe_print("错误: 不支持的链接，请使用 B站视频/番剧链接", file=sys.stderr)
        sys.exit(1)

    output_dir = Path(args.output) if args.output else Path.home() / "Downloads"
    media = args.type
    cookie_file = args.cookies

    # Parse episodes
    episode_set = set()
    if args.episodes:
        for part in args.episodes.split(","):
            part = part.strip()
            if "-" in part:
                a, b = part.split("-", 1)
                for i in range(int(a), int(b) + 1):
                    episode_set.add(i)
            else:
                episode_set.add(int(part))
    episodes = sorted(episode_set) if episode_set else None

    try:
        # Fetch metadata
        if args.api_only:
            summary_data = fetch_bilibili_api_metadata(url)
        else:
            summary_data = fetch_metadata(url, cookie_file=cookie_file)
    except Exception as exc:
        safe_print(f"错误: 无法获取视频信息: {exc}", file=sys.stderr)
        sys.exit(1)

    if summary_data is None:
        safe_print("错误: 无法解析视频信息", file=sys.stderr)
        sys.exit(1)

    # Normalize yt-dlp playlist format to our internal format
    if "entries" in summary_data and "total_episodes" not in summary_data:
        # yt-dlp extract_info returns: title, playlist_count, entries[{url,id}]
        raw_entries = summary_data.get("entries") or []
        eps_list = []
        for i, entry in enumerate(raw_entries, 1):
            ep_url = entry.get("url", "")
            ep_id = entry.get("id", "")
            # Extract ep_id from bangumi URL
            if "/ep" in ep_url:
                try:
                    ep_id_num = int(ep_url.rsplit("/ep", 1)[-1])
                except ValueError:
                    ep_id_num = None
            else:
                ep_id_num = None
            eps_list.append({
                "page": i,
                "cid": None,
                "bvid": entry.get("id", ""),
                "ep_id": ep_id_num,
                "part": entry.get("title") or f"第{i}集",
                "duration": entry.get("duration") or 0,
            })
        summary_data = {
            "title": summary_data.get("title", ""),
            "total_episodes": summary_data.get("playlist_count") or len(eps_list),
            "is_playlist": len(eps_list) > 1,
            "episodes": eps_list,
        }

    title = summary_data.get("title", "")
    total = summary_data.get("total_episodes", 1)
    is_playlist = summary_data.get("is_playlist", total > 1)

    eps_list = summary_data.get("episodes", [])
    summary = PlanSummary(url=url, title=title, total_episodes=total, is_playlist=is_playlist, episodes=eps_list)

    if episodes is None:
        episodes = list(range(1, total + 1))

    safe_print(f"  标题: {title}")
    safe_print(f"  集数: {total}")
    if episodes != list(range(1, total + 1)):
        safe_print(f"  选择下载: {episodes}")
    safe_print(f"  输出目录: {output_dir}")
    safe_print("")

    # Download
    if args.api_only:
        # Pure API download
        api_meta = summary_data
        for ep_num in episodes:
            try:
                emit_download_event("item_started", episode=ep_num, total=total, url=url)
                code = download_via_api(ep_num, url, output_dir, media, total, 
                    progress_context={"episode": ep_num, "total": total},
                    api_metadata=api_meta, cookie_file=cookie_file)
                if code == 0:
                    emit_download_event("item_completed", episode=ep_num, percent=100)
                    safe_print(f"  ✓ 第{ep_num}集 完成")
                else:
                    safe_print(f"  ✗ 第{ep_num}集 失败", file=sys.stderr)
            except Exception as exc:
                safe_print(f"  ✗ 第{ep_num}集: {exc}", file=sys.stderr)
    else:
        download = download_video if media == "video" else download_audio
        result = download(url, summary, episodes, output_dir, cookie_file=cookie_file)
        safe_print(f"\n完成: {len(result.succeeded_episodes)} 集成功, {len(result.failed_episodes)} 集失败")
        if result.failed_episodes:
            safe_print(f"失败集: {result.failed_episodes}")


if __name__ == "__main__":
    main()
