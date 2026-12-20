"""
TikTok Downloader - bản app Android (cũng chạy được trên Termux/PC: python main.py)
Không cần Flask: dùng http.server có sẵn của Python.
"""
import os, re, sys, json, threading, zipfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import traceback
import time
import urllib.request


class _SafeStream:
    """Luong xuat chu an toan cho Android (tranh loi 'str has no attribute write')."""
    encoding = "utf-8"
    errors = "replace"

    def write(self, s):
        return len(s) if isinstance(s, str) else 0

    def flush(self):
        pass

    def isatty(self):
        return False


for _n in ("stdout", "stderr", "__stdout__", "__stderr__"):
    _s = getattr(sys, _n, None)
    if _s is None or not callable(getattr(_s, "write", None)) or not callable(getattr(_s, "isatty", None)):
        try:
            setattr(sys, _n, _SafeStream())
        except Exception:
            pass


class _QuietLogger:
    """Logger rieng cho yt-dlp: khong ghi ra stdout/stderr, chi nho dong loi/canh bao cuoi."""
    last = ""
    warn = ""

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        _QuietLogger.warn = str(msg)[:150]

    def error(self, msg):
        _QuietLogger.last = str(msg)[:200]


def only_video(info, incomplete=False):
    """Bo loc cua yt-dlp: neu moi dinh dang deu la am thanh (bai anh) thi KHONG tai."""
    fm = info.get("formats") or []
    if fm and all(f.get("vcodec") == "none" for f in fm):
        return "bài ảnh, không có video"
    return None


_LAST = {"web": ""}


RATE_MSG = ("TikTok đang giới hạn tốc độ (lỗi 429) vì nhận quá nhiều yêu cầu. "
            "Đợi 30-60 phút hoặc đổi mạng (Wi-Fi sang 4G), rồi bấm tải lại. Bài đã tải được vẫn giữ nguyên.")


def is_rate_limited(text):
    t = str(text)
    return "429" in t or "Too Many Requests" in t


def err_text(e):
    """Thong bao loi kem vi tri file:dong de de tim loi."""
    if is_rate_limited(e):
        return RATE_MSG
    try:
        tb = traceback.extract_tb(e.__traceback__)
        where = " < ".join("%s:%s" % (os.path.basename(f.filename), f.lineno) for f in tb[-3:])
    except Exception:
        where = "?"
    return ("%s [%s]" % (e, where))[:300]


ANDROID = "ANDROID_ARGUMENT" in os.environ
HOST = os.environ.get("TT_HOST", "127.0.0.1")  # Termux: dat TT_HOST=0.0.0.0 de may khac vao duoc
HERE = os.path.dirname(os.path.abspath(__file__))
BG_PATH = os.path.join(HERE, "bg.mp4")
LOGO_PATH = os.path.join(HERE, "icon.png")

try:
    import certifi
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
except Exception:
    pass


def get_base():
    base = None
    if ANDROID:
        try:
            from jnius import autoclass
            act = autoclass("org.kivy.android.PythonActivity").mActivity
            d = act.getExternalFilesDir(None)
            if d is not None:
                base = os.path.join(d.getAbsolutePath(), "downloads")
        except Exception:
            pass
        if base is None:
            base = os.path.join(os.environ.get("ANDROID_PRIVATE", HERE), "downloads")
    else:
        base = os.path.join(HERE, "downloads")
    os.makedirs(base, exist_ok=True)
    return base


BASE = get_base()
os.environ.setdefault("HOME", BASE)
JOBS = {}
VID_EXT = (".mp4", ".webm", ".mov")
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".heic")
WEB = os.environ.get("TT_WEB_BASE", "https://www.tiktok.com")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
PAUSE = 0 if os.environ.get("TT_FAST") else 2.5        # nghi giua cac bai de TikTok do chan
RETRY_WAIT = 0 if os.environ.get("TT_FAST") else 3     # cho truoc khi thu lai
STATUS_TEXT = {10101: "lỗi phía TikTok", 10204: "bài không tồn tại", 10216: "bài đã bị gỡ",
               10222: "bài riêng tư", 10223: "bài giới hạn độ tuổi", 10225: "bài bị chặn ở khu vực này"}


def clean(u):
    u = (u or "").strip().rstrip("/").split("?")[0]
    u = u.split("tiktok.com/")[-1]
    u = u.lstrip("@")
    return re.sub(r"[^\w.\-]", "", u)


def list_videos(user):
    import yt_dlp
    opts = {"extract_flat": True, "quiet": True, "skip_download": True, "cachedir": False,
            "logger": _QuietLogger(), "noprogress": True, "no_warnings": True, "no_color": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.tiktok.com/@{user}", download=False)
    return [e for e in (info.get("entries") or []) if e]


def _opener():
    """Trinh tai web nho (co cookie, co chung chi certifi) de doc trang TikTok va tai anh."""
    import ssl
    import http.cookiejar
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    op = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        urllib.request.HTTPSHandler(context=ctx),
    )
    op.addheaders = [
        ("User-Agent", UA),
        ("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"),
        ("Accept-Language", "en-US,en;q=0.9"),
        ("Referer", "https://www.tiktok.com/"),
        ("Upgrade-Insecure-Requests", "1"),
        ("Sec-Fetch-Dest", "document"),
        ("Sec-Fetch-Mode", "navigate"),
        ("Sec-Fetch-Site", "same-origin"),
    ]
    return op


def _warm(op):
    """Ghe trang chu 1 lan de lay cookie giong trinh duyet that."""
    if getattr(op, "_warmed", False):
        return
    op._warmed = True
    try:
        op.open(WEB + "/", timeout=20).read()
    except Exception:
        pass


def _fetch(op, url):
    """Doc 1 trang web. Thu bang mang cua yt-dlp truoc (neu co), loi thi thu duong tu viet."""
    ydl = getattr(op, "ydl", None)
    first = None
    if ydl is not None:
        try:
            return ydl.urlopen(url).read().decode("utf-8", "replace")
        except Exception as e:
            first = e
    try:
        return op.open(url, timeout=25).read().decode("utf-8", "replace")
    except Exception as e:
        if first is not None and is_rate_limited(first):
            raise first
        raise


def get_item(op, user, vid):
    """Doc du lieu bai dang (itemStruct) tu trang TikTok. Ly do that bai nam trong _LAST['web']."""
    _LAST["web"] = ""
    _warm(op)
    for attempt in (1, 2):
        for kind in ("photo", "video"):
            try:
                html = _fetch(op, f"{WEB}/@{user}/{kind}/{vid}")
            except Exception as e:
                code = getattr(e, "status", None) or getattr(e, "code", None)
                if code is None and is_rate_limited(e):
                    code = 429
                _LAST["web"] = ("TikTok trả lỗi HTTP %s" % code) if code else ("mở trang lỗi: %s" % e)[:120]
                if code == 429:
                    return None
                continue
            m = re.search(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html, re.S)
            if not m:
                _LAST["web"] = "trang không có dữ liệu (TikTok đòi xác minh hoặc chặn)"
                continue
            try:
                scope = json.loads(m.group(1)).get("__DEFAULT_SCOPE__") or {}
            except Exception:
                _LAST["web"] = "dữ liệu trang bị hỏng"
                continue
            det = scope.get("webapp.video-detail")
            item = None
            if isinstance(det, dict):
                item = (det.get("itemInfo") or {}).get("itemStruct")
            if item:
                return item
            if isinstance(det, dict) and det.get("statusCode") is not None:
                sc = det.get("statusCode")
                _LAST["web"] = "TikTok trả mã %s (%s)" % (sc, STATUS_TEXT.get(sc, det.get("statusMsg") or "không rõ"))
            else:
                _LAST["web"] = "trang không có phần bài đăng (có: %s)" % ",".join(list(scope.keys())[:4])
        if attempt == 1:
            time.sleep(RETRY_WAIT)
    return None


def photo_urls(op, user, vid):
    """Lay danh sach link anh cua 1 bai dang dang anh (slideshow)."""
    item = get_item(op, user, vid)
    try:
        return [i["imageURL"]["urlList"][0] for i in item["imagePost"]["images"]]
    except Exception:
        return []


def save_photos(op, user, vid, folder):
    """Tai het anh cua 1 bai dang. Tai du roi moi ghi file (khong de lai nua chung)."""
    urls = photo_urls(op, user, vid)
    datas = []
    for u in urls:
        try:
            datas.append((u, op.open(u, timeout=40).read()))
        except Exception:
            ydl = getattr(op, "ydl", None)
            if ydl is None:
                raise
            datas.append((u, ydl.urlopen(u).read()))
    saved = []
    for i, (u, data) in enumerate(datas, 1):
        m = re.search(r"\.(jpe?g|png|webp|heic)$", urlparse(u).path, re.I)
        ext = "." + m.group(1).lower() if m else ".jpg"
        path = os.path.join(folder, f"{vid}_{i}{ext}")
        with open(path, "wb") as f:
            f.write(data)
        saved.append(path)
    return saved


def has_item(folder, vid):
    """Bai nay da tai chua? Tra ve 'video', 'photo' hoac None."""
    for f in os.listdir(folder):
        if not f.startswith(vid):
            continue
        rest = f[len(vid):]
        if rest[:1].isdigit():  # la ID khac
            continue
        if f.endswith(VID_EXT) and rest.startswith("."):
            return "video"
        if f.endswith(IMG_EXT):
            return "photo"
    return None


def _entry_id(e):
    vid = str(e.get("id") or "")
    if not vid:
        m = re.search(r"/(\d{10,})", e.get("url") or "")
        vid = m.group(1) if m else ""
    return vid


def _entry_title(e):
    return " ".join(str(e.get("title") or e.get("description") or "").split())[:40]


def _item_note(folder, vid, kind):
    """Ghi chu ket qua cua 1 bai: dung luong video hoac so anh."""
    files = [f for f in os.listdir(folder) if f.startswith(vid)]
    if kind == "photo":
        return "%d ảnh" % len([f for f in files if f.endswith(IMG_EXT)])
    size = sum(os.path.getsize(os.path.join(folder, f)) for f in files if f.endswith(VID_EXT))
    return "%.1f MB" % (size / 1048576.0)


def run_download(user):
    job = JOBS[user]
    folder = os.path.join(BASE, user)
    os.makedirs(folder, exist_ok=True)
    job.update(done=0, cur=0, photos=0, failed=0)
    for f in os.listdir(folder):  # don file nhac con sot tu ban cu
        if f.endswith((".mp3", ".m4a", ".aac")):
            try:
                os.remove(os.path.join(folder, f))
            except OSError:
                pass

    state = {"it": None}

    def hook(d):
        it = state["it"]
        if d["status"] == "downloading":
            tb = d.get("total_bytes") or d.get("total_bytes_estimate")
            if tb:
                job["cur"] = min(1, d.get("downloaded_bytes", 0) / tb)
            if it is not None:
                it["k"] = "video"
                it["n"] = "đang tải %d%%" % int(job["cur"] * 100)
        elif d["status"] == "finished":
            job["cur"] = 0

    try:
        import yt_dlp
        entries = list_videos(user)
        items = [{"i": _entry_id(e), "t": _entry_title(e), "s": "w", "k": "", "n": ""} for e in entries]
        job["items"] = items
        job["total"] = len(entries)
        op = _opener()
        opts = {
            "outtmpl": os.path.join(folder, "%(id)s.%(ext)s"),
            "quiet": True,
            "match_filter": only_video,
            "progress_hooks": [hook],
            "cachedir": False,
            "logger": _QuietLogger(),
            "noprogress": True,
            "no_warnings": True,
            "no_color": True,
        }
        limited = 0  # so bai lien tiep bi TikTok gioi han
        walled = 0   # so bai lien tiep trang bi TikTok chan (bat xac minh)
        with yt_dlp.YoutubeDL(opts) as ydl:
            op.ydl = ydl
            for idx, e in enumerate(entries):
                it = items[idx]
                vid = it["i"]
                url = e.get("url") or ""
                if not vid:
                    it.update(s="fail", n="không đọc được ID bài")
                    job["failed"] += 1
                    continue
                if not url.startswith("http"):
                    url = f"{WEB}/@{user}/video/{vid}"
                it.update(s="r", n="đang tải...")
                state["it"] = it
                why = []
                _QuietLogger.warn = ""
                kind = has_item(folder, vid)
                had = bool(kind)
                if not kind:
                    # thu yt-dlp truoc, ca voi bai anh (yt-dlp moi co the ho tro)
                    try:
                        ydl.download([url.replace("/photo/", "/video/")])
                    except Exception as ex:
                        why.append("tải video: " + str(ex).replace("ERROR: ", "")[:150])
                    kind = has_item(folder, vid)
                    if not kind and not why:
                        left = [f for f in os.listdir(folder)
                                if f.startswith(vid) and not f.endswith((".mp3", ".m4a", ".aac"))]
                        if left:
                            why.append("yt-dlp để lại file lạ: " + ", ".join(left)[:60])
                    if not kind and walled >= 3:
                        why.append("bỏ qua tải ảnh qua trang vì TikTok đang chặn")
                    elif not kind:
                        it.update(k="photo", n="đang tải ảnh...")
                        try:
                            if save_photos(op, user, vid, folder):
                                kind = "photo"
                                walled = 0
                            else:
                                why.append("ảnh: " + (_LAST["web"] or "không có ảnh"))
                                walled = walled + 1 if "chặn" in _LAST["web"] else 0
                            time.sleep(PAUSE)
                        except Exception as ex:
                            why.append("ảnh: " + str(ex)[:100])
                for f in os.listdir(folder):  # don file nhac yt-dlp de lai (bai anh)
                    if f.startswith(vid) and f.endswith((".mp3", ".m4a", ".aac")):
                        try:
                            os.remove(os.path.join(folder, f))
                        except OSError:
                            pass
                state["it"] = None
                if kind:
                    job["done"] += 1
                    limited = 0
                    if kind == "photo":
                        job["photos"] += 1
                    it.update(s="ok", k=kind, n=("đã có sẵn · " if had else "") + _item_note(folder, vid, kind))
                else:
                    job["failed"] += 1
                    it.update(s="fail", n=(why[0] if why else "không tải được")[:90])
                    if why:
                        job["lasterr"] = ("bài %s → " % vid + " | ".join(why))[:420]
                    limited = limited + 1 if is_rate_limited(" ".join(why)) else 0
                    if limited >= 3:
                        raise RuntimeError(RATE_MSG)
                job["cur"] = 0
        job["status"] = "done"
    except Exception as e:
        job["status"] = "error"
        job["error"] = err_text(e)


def _download_video(url, folder):
    import yt_dlp
    opts = {
        "outtmpl": os.path.join(folder, "%(id)s.%(ext)s"),
        "format": "best[ext=mp4]/best",
        "match_filter": only_video,
        "noplaylist": True,
        "quiet": True,
        "cachedir": False,
        "logger": _QuietLogger(),
        "noprogress": True,
        "no_warnings": True,
        "no_color": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if not info:
            raise RuntimeError("Bài này không có video (có thể là bài ảnh)")
        path = None
        try:
            path = info["requested_downloads"][0]["filepath"]
        except Exception:
            pass
        if not path or not os.path.isfile(path):
            path = ydl.prepare_filename(info)
    if not os.path.isfile(path):
        vid = str(info.get("id") or "")
        for f in os.listdir(folder):
            if vid and f.startswith(vid + ".") and f.endswith(VID_EXT):
                path = os.path.join(folder, f)
                break
    if not os.path.isfile(path) or not path.endswith(VID_EXT):
        raise RuntimeError("Bài này không có video (có thể là bài ảnh)")
    return {"name": os.path.basename(path), "title": (info.get("title") or "")[:80]}


def _parse_link(op, url):
    """Link bai TikTok (ke ca link rut gon) -> (user, id) hoac None."""
    pat = r"@([\w.\-]+)/(?:video|photo)/(\d+)"
    m = re.search(pat, url)
    if not m:
        try:
            m = re.search(pat, op.open(url, timeout=25).geturl())  # link rut gon -> link that
        except Exception:
            m = None
    return (m.group(1), m.group(2)) if m else None


def _download_photo_post(url, folder):
    """Bai dang anh: tai het anh, nen thanh 1 file ZIP."""
    op = _opener()
    try:
        import yt_dlp
        op.ydl = yt_dlp.YoutubeDL({"quiet": True, "logger": _QuietLogger(), "noprogress": True,
                                   "no_warnings": True, "cachedir": False})
    except Exception:
        pass
    ids = _parse_link(op, url)
    if not ids:
        return None
    user, vid = ids
    paths = save_photos(op, user, vid, folder)
    if not paths:
        return None
    zpath = os.path.join(folder, f"{vid}_anh.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
        for p in paths:
            z.write(p, os.path.basename(p))
    return {"name": os.path.basename(zpath), "title": f"{len(paths)} ảnh"}


def download_one(url):
    """Tai 1 bai TikTok (video hoac anh) theo link, luu vao thu muc _single."""
    url = (url or "").strip()
    m = re.search(r"https?://[^\s]+", url)
    if m:
        url = m.group(0)
    if "tiktok.com" not in url:
        raise ValueError("Link không phải của TikTok")
    folder = os.path.join(BASE, "_single")
    os.makedirs(folder, exist_ok=True)
    first_err = None
    if "/photo/" not in url:
        try:
            return _download_video(url, folder)
        except Exception as e:
            first_err = e
    res = _download_photo_post(url, folder)
    if res:
        return res
    parts = []
    if first_err:
        parts.append("tải video: " + str(first_err).replace("ERROR: ", "")[:150])
    parts.append("ảnh: " + (_LAST["web"] or "không đọc được bài từ link này"))
    raise RuntimeError(" | ".join(parts))


def make_zip(user):
    folder = os.path.join(BASE, user)
    if not os.path.isdir(folder):
        return None
    zpath = os.path.join(BASE, f"{user}.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
        for f in os.listdir(folder):
            if f.endswith(VID_EXT + IMG_EXT):
                z.write(os.path.join(folder, f), f)
    return zpath


PAGE = r"""<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>TikTok Downloader</title>
<link href="https://fonts.googleapis.com/css2?family=Orbitron:wght@500;800&family=Rajdhani:wght@500;700&display=swap" rel=stylesheet>
<style>
:root{--ice:#9fe8ff;--txt:#e8f6ff}
*{box-sizing:border-box}
body{margin:0;background:#000;color:var(--txt);font-family:'Rajdhani','Segoe UI',system-ui,sans-serif;font-size:18px;font-weight:500;letter-spacing:.3px}
main{position:relative;z-index:1;max-width:480px;margin:0 auto;padding:30px 16px 60px}
#bgv{position:fixed;inset:0;width:100%;height:100%;object-fit:cover;z-index:-1;opacity:.75}
#fx{position:fixed;inset:0;z-index:0;pointer-events:none}
h2{font-family:'Orbitron',sans-serif;font-weight:800;font-size:24px;letter-spacing:3px;text-transform:uppercase;margin:0 0 14px;
  background:linear-gradient(90deg,#fff,var(--ice),#fff);background-size:200% 100%;-webkit-background-clip:text;background-clip:text;color:transparent;
  animation:shine 4s linear infinite;filter:drop-shadow(0 0 8px rgba(159,232,255,.55))}
@keyframes shine{to{background-position:-200% 0}}
input,button,select{width:100%;padding:13px;border-radius:12px;font-size:17px;margin-top:10px;font-family:inherit}
input{background:rgba(255,255,255,.07);color:#fff;border:1px solid rgba(255,255,255,.22);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);outline:0}
select{background:rgba(255,255,255,.07);color:#fff;border:1px solid rgba(255,255,255,.22);outline:0;font-size:15px}
select option{color:#000;background:#fff}
#st,#ms,#os{white-space:pre-wrap;word-break:break-word}
.lst{display:none;max-height:300px;overflow:auto;margin-top:12px;border-top:1px solid rgba(255,255,255,.12);font-size:14px;-webkit-overflow-scrolling:touch}
.row{padding:7px 2px;border-bottom:1px solid rgba(255,255,255,.07);word-break:break-word;color:rgba(232,246,255,.7)}
.row.r{color:#fff}.row.ok{color:rgba(232,246,255,.95)}.row.fail{color:#ffb3bf}
input::placeholder{color:rgba(232,246,255,.5)}
input:focus{border-color:var(--ice);box-shadow:0 0 14px rgba(159,232,255,.4)}
button{background:rgba(255,255,255,.08);color:#fff;border:1px solid rgba(255,255,255,.4);cursor:pointer;font-family:'Orbitron',sans-serif;font-weight:500;font-size:13px;letter-spacing:2px;text-transform:uppercase;transition:.2s;backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px)}
button:active{box-shadow:0 0 20px rgba(159,232,255,.85);transform:scale(.98);border-color:var(--ice)}
button:disabled{opacity:.35}
.card{background:rgba(8,10,16,.5);border:1px solid rgba(255,255,255,.16);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);padding:16px;border-radius:16px;margin-top:16px;box-shadow:0 0 30px rgba(159,232,255,.08)}
#txt b{font-family:'Orbitron',sans-serif;font-size:26px;color:#fff;text-shadow:0 0 12px var(--ice)}
#st{margin-top:10px;color:rgba(232,246,255,.85)}
.bar{height:8px;background:rgba(255,255,255,.12);border-radius:6px;margin-top:14px;position:relative}
.bar i{display:block;height:100%;width:0;opacity:0;border-radius:6px;position:relative;transition:width .4s;
  background:linear-gradient(90deg,rgba(159,232,255,0),var(--ice) 60%,#fff);box-shadow:0 0 12px rgba(159,232,255,.7)}
.bar i::before{content:"";position:absolute;inset:0;border-radius:6px;background:linear-gradient(90deg,transparent,rgba(255,255,255,.95),transparent);background-size:40% 100%;background-repeat:no-repeat;animation:run 1.4s linear infinite}
.bar i::after{content:"";position:absolute;right:-4px;top:50%;width:10px;height:10px;margin-top:-5px;border-radius:50%;background:#fff;box-shadow:0 0 10px 3px var(--ice),0 0 26px 7px rgba(159,232,255,.5)}
@keyframes run{from{background-position:-60% 0}to{background-position:160% 0}}
.brand{display:flex;align-items:center;gap:12px;margin:0 0 14px}
.brand img{width:58px;height:58px;border-radius:15px;box-shadow:0 0 18px rgba(159,232,255,.4);flex:none}
.brand h2{margin:0}
.lbl{font-family:'Orbitron',sans-serif;font-size:13px;letter-spacing:2px;text-transform:uppercase;color:var(--ice)}
#os{margin-top:10px;color:rgba(232,246,255,.85);word-break:break-word}
@media (prefers-reduced-motion:reduce){h2,.bar i::before{animation:none}}
</style>
<video id=bgv autoplay muted loop playsinline src="/bg.mp4"></video>
<canvas id=fx></canvas>
<main>
<div class=brand><img src="/logo.png" alt=""><h2>TikTok Downloader</h2></div>
<input id=u placeholder="ID hoặc link kênh (vd: @abc)">
<button onclick=check()>Kiểm tra kênh</button>
<div class=card id=info style="display:none">
  <div id=txt></div>
  <button id=dl onclick=start()>Tải toàn bộ (video + ảnh)</button>
  <div class=bar><i id=bar></i></div>
  <div id=st></div>
  <div id=lst class=lst></div>
  <button id=zip style="display:none" onclick=getZip()>Tải file ZIP</button>
</div>
<div class=card>
  <div class=lbl>Tải 1 bài (video/ảnh) bằng link</div>
  <input id=lk placeholder="Dán link video hoặc ảnh TikTok">
  <button id=ob onclick=one()>Tải bài này</button>
  <div id=os></div>
  <button id=sv style="display:none" onclick=saveOne()>Lưu về máy</button>
</div>
</main>
<script>
let user="",total=0,timer;
const $=id=>document.getElementById(id);
const vid=$('bgv');
function playBg(){vid.muted=true;const p=vid.play();if(p&&p.catch)p.catch(()=>{})}
playBg();
['touchstart','click','scroll'].forEach(ev=>addEventListener(ev,playBg,{passive:true}));
document.addEventListener('visibilitychange',()=>{if(!document.hidden)playBg()});

/* ---- hạt sao + chữ bay ---- */
const cv=$('fx'),cx=cv.getContext('2d');
let W=0,H=0;
function resize(){W=cv.width=innerWidth;H=cv.height=innerHeight}
addEventListener('resize',resize);resize();
const CH='01ABCDEFGHIJKLMNOPQRSTUVWXYZ+×*◦✦';
function mk(init){
  const isChar=Math.random()<.35;
  return {c:isChar,x:Math.random()*W,y:init?Math.random()*H:H+30,
    s:isChar?11+Math.random()*13:.6+Math.random()*1.7,
    v:.15+Math.random()*.55,t:Math.random()*6.28,a:.3+Math.random()*.5,
    ch:CH[Math.floor(Math.random()*CH.length)]};
}
const items=[];for(let i=0;i<60;i++)items.push(mk(true));
function frame(){
  cx.clearRect(0,0,W,H);
  cx.fillStyle='#cfefff';
  for(const p of items){
    p.y-=p.v;p.t+=.02;p.x+=Math.sin(p.t)*.35;
    if(p.y<-30)Object.assign(p,mk(false));
    cx.globalAlpha=p.a*(.6+.4*Math.sin(p.t*2));
    if(p.c){cx.font=p.s+'px Orbitron,monospace';cx.fillText(p.ch,p.x,p.y)}
    else{cx.beginPath();cx.arc(p.x,p.y,p.s,0,6.283);cx.fill()}
  }
  requestAnimationFrame(frame);
}
frame();

/* ---- số đếm chạy ---- */
function countUp(el,n){
  const t0=performance.now(),dur=900;
  (function step(t){
    const k=Math.min(1,(t-t0)/dur),e=1-Math.pow(1-k,3);
    el.textContent=Math.round(n*e).toLocaleString('vi-VN');
    if(k<1)requestAnimationFrame(step);
  })(t0);
}

$('u').addEventListener('keydown',e=>{if(e.key=='Enter')check()});
$('u').addEventListener('focus',e=>e.target.select());
function esc(t){return String(t).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function renderList(items){
  const el=$('lst');
  if(!items||!items.length){el.style.display='none';el.innerHTML='';return}
  el.style.display='block';
  el.innerHTML=items.map((x,n)=>{
    const s=x.s||'w';
    const ic=s=='ok'?'✅':s=='fail'?'❌':s=='r'?'⬇️':'⏳';
    const k=x.k=='video'?'🎬 Video':x.k=='photo'?'🖼️ Ảnh':'Bài';
    const name=x.t||('...'+String(x.i).slice(-6));
    return '<div class="row '+s+'">'+ic+' <b>'+(n+1)+'.</b> '+k+' · '+esc(name)+(x.n?' · '+esc(x.n):'')+'</div>';
  }).join('');
  const run=el.querySelector('.row.r');
  if(run&&!el.dataset.hold)el.scrollTop=Math.max(0,run.offsetTop-el.clientHeight/2);
}
$('lst').addEventListener('touchstart',()=>{$('lst').dataset.hold='1'},{passive:true});
function resetUI(){
  clearInterval(timer);delete $('lst').dataset.hold;renderList(null);
  $('bar').style.opacity=0;$('bar').style.width='0';
  $('st').textContent='';$('zip').style.display='none';
}
async function check(){
  resetUI();
  $('info').style.display='block';$('txt').textContent='Đang kiểm tra...';$('dl').disabled=true;
  const r=await fetch('/api/check?user='+encodeURIComponent($('u').value));
  const d=await r.json();
  if(d.error){$('txt').textContent='Lỗi: '+d.error;return}
  user=d.user;total=d.count;
  $('txt').innerHTML='@'+user+' có <b id=num>0</b> bài đăng (video + ảnh)';
  countUp($('num'),total);
  renderList(d.items);
  $('dl').disabled=total==0;
}
async function start(){
  $('dl').disabled=true;$('bar').style.opacity=1;$('bar').style.width='3%';
  delete $('lst').dataset.hold;
  await fetch('/api/download',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user,total})});
  timer=setInterval(poll,700);
}
async function poll(){
  const d=await (await fetch('/api/progress?user='+user)).json();
  const frac=d.total?Math.min(1,(d.done+(d.cur||0))/d.total):0;
  $('bar').style.width=(d.status=='done'?100:Math.max(3,frac*100))+'%';
  const ex=(d.photos?' · '+d.photos+' bài ảnh':'')+(d.failed?' · lỗi '+d.failed:'');
  const le=d.lasterr?'\nLỗi gần nhất: '+d.lasterr:'';
  const run=(d.items||[]).findIndex(x=>x.s=='r');
  $('st').textContent='Đã tải '+d.done+'/'+d.total+ex+(run>=0?'\nĐang tải bài '+(run+1)+'/'+d.total:'')+le;
  renderList(d.items);
  if(d.status!='running'){clearInterval(timer);$('dl').disabled=false;
    $('st').textContent=d.status=='done'?'Xong! '+d.done+'/'+d.total+ex+le:'Lỗi: '+d.error;
    $('zip').style.display='block';}
}
function getZip(){location='/api/zip?user='+user}
let oneFile="";
$('lk').addEventListener('keydown',e=>{if(e.key=='Enter')one()});
$('lk').addEventListener('focus',e=>e.target.select());
async function one(){
  const url=$('lk').value.trim();
  $('sv').style.display='none';
  if(!url){$('os').textContent='Dán link video vào trước nha';return}
  $('ob').disabled=true;$('os').textContent='Đang tải, chờ chút...';
  try{
    const r=await fetch('/api/one',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
    const d=await r.json();
    if(d.error){$('os').textContent='Lỗi: '+d.error}
    else{oneFile=d.name;$('os').textContent='Xong: '+(d.title||d.name);$('sv').style.display='block'}
  }catch(e){$('os').textContent='Lỗi: '+e}
  $('ob').disabled=false;
}
function saveOne(){location='/api/file?name='+encodeURIComponent(oneFile)}
</script>"""
PAGE_BYTES = PAGE.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _file(self, path, mime, name=None):
        size = os.path.getsize(path)
        start, end, code = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                a, b = m.groups()
                if a == "" and b != "":
                    start = max(0, size - int(b))
                elif a != "":
                    start = int(a)
                    end = int(b) if b else size - 1
                end = min(end, size - 1)
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code = 206
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if name:
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def do_GET(self):
        try:
            u = urlparse(self.path)
            q = parse_qs(u.query)
            user = clean(q.get("user", [""])[0])
            if u.path == "/":
                self._send(200, PAGE_BYTES, "text/html; charset=utf-8")
            elif u.path == "/bg.mp4":
                self._file(BG_PATH, "video/mp4")
            elif u.path == "/logo.png":
                self._file(LOGO_PATH, "image/png")
            elif u.path == "/api/check":
                if not user:
                    return self._json({"error": "Chưa nhập ID"}, 400)
                try:
                    vids = list_videos(user)
                    self._json({"user": user, "count": len(vids), "items": [{"i": _entry_id(e), "t": _entry_title(e)} for e in vids]})
                except Exception as e:
                    self._json({"error": err_text(e)}, 500)
            elif u.path == "/api/progress":
                self._json(JOBS.get(user, {"status": "idle", "done": 0, "total": 0}))
            elif u.path == "/api/file":
                name = os.path.basename(q.get("name", [""])[0])
                fp = os.path.join(BASE, "_single", name)
                if not name or not os.path.isfile(fp):
                    return self._send(404, "Chưa có file".encode("utf-8"), "text/plain; charset=utf-8")
                self._file(fp, "application/zip" if name.endswith(".zip") else "video/mp4", name=name)
            elif u.path == "/api/zip":
                zp = make_zip(user)
                if not zp:
                    return self._send(404, "Chưa có video".encode("utf-8"), "text/plain; charset=utf-8")
                self._file(zp, "application/zip", name=f"{user}.zip")
            else:
                self._send(404, b"not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self._json({"error": err_text(e)}, 500)
            except Exception:
                pass

    def do_POST(self):
        try:
            path_ = urlparse(self.path).path
            if path_ == "/api/one":
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
                try:
                    return self._json(download_one(data.get("url", "")))
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
            if path_ != "/api/download":
                return self._send(404, b"not found", "text/plain")
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(n) or b"{}")
            user = clean(data.get("user", ""))
            total = int(data.get("total", 0))
            if not user:
                return self._json({"error": "Chưa nhập ID"}, 400)
            if JOBS.get(user, {}).get("status") != "running":
                JOBS[user] = {"total": total, "done": 0, "cur": 0, "status": "running", "error": ""}
                threading.Thread(target=run_download, args=(user,), daemon=True).start()
            self._json({"ok": True})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self._json({"error": err_text(e)}, 500)
            except Exception:
                pass


def start_server():
    for port in range(5000, 5011):
        try:
            srv = ThreadingHTTPServer((HOST, port), Handler)
            break
        except OSError:
            continue
    else:
        raise RuntimeError("Không mở được cổng nào từ 5000 đến 5010")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return port


def run_android():
    from kivy.app import App
    from kivy.uix.label import Label
    from jnius import autoclass, PythonJavaClass, java_method
    from android.runnable import run_on_ui_thread

    port = start_server()
    activity = autoclass("org.kivy.android.PythonActivity").mActivity
    WebView = autoclass("android.webkit.WebView")
    WebViewClient = autoclass("android.webkit.WebViewClient")
    LayoutParams = autoclass("android.view.ViewGroup$LayoutParams")
    Intent = autoclass("android.content.Intent")
    Uri = autoclass("android.net.Uri")
    keep = {}

    class DL(PythonJavaClass):
        # bấm "Tải file ZIP" -> mở trình duyệt máy để tải file về thư mục Download
        __javainterfaces__ = ["android/webkit/DownloadListener"]
        __javacontext__ = "app"

        @java_method("(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;J)V")
        def onDownloadStart(self, url, ua, cd, mime, length):
            try:
                it = Intent(Intent.ACTION_VIEW, Uri.parse(url))
                activity.startActivity(it)
            except Exception:
                pass

    @run_on_ui_thread
    def make_webview():
        wv = WebView(activity)
        st = wv.getSettings()
        st.setJavaScriptEnabled(True)
        st.setDomStorageEnabled(True)
        st.setMediaPlaybackRequiresUserGesture(False)
        wv.setBackgroundColor(-16777216)
        wv.setWebViewClient(WebViewClient())
        dl = DL()
        wv.setDownloadListener(dl)
        activity.getWindow().addFlags(128)  # giữ màn hình sáng khi đang mở app
        activity.addContentView(wv, LayoutParams(-1, -1))
        wv.loadUrl("http://127.0.0.1:%d/" % port)
        keep["wv"] = wv
        keep["dl"] = dl

    class TikTokApp(App):
        def build(self):
            self.lbl = Label(text="Đang mở...")
            return self.lbl

        def on_start(self):
            try:
                make_webview()
            except Exception:
                import traceback
                self.lbl.text = traceback.format_exc()

        def on_pause(self):
            return True

        def on_resume(self):
            pass

    TikTokApp().run()


if __name__ == "__main__":
    if ANDROID:
        run_android()
    else:
        p = start_server()
        print(f"Mở trình duyệt trên máy này: http://127.0.0.1:{p}")
        if HOST != "127.0.0.1":
            try:
                import socket
                _s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                _s.connect(("8.8.8.8", 80))
                ip = _s.getsockname()[0]
                _s.close()
                print(f"Máy khác cùng Wi-Fi mở: http://{ip}:{p}")
            except Exception:
                print(f"Máy khác cùng Wi-Fi mở: http://<IP-điện-thoại>:{p}")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
