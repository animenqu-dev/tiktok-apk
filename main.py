"""
TikTok Downloader - bản app Android (cũng chạy được trên Termux/PC: python main.py)
Không cần Flask: dùng http.server có sẵn của Python.
"""
import os, re, sys, json, threading, zipfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import base64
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
STATE = {"user": ""}  # kenh tai gan nhat (de khi nap lai trang van thay tien trinh)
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


_WV = {"view": None, "err": "", "fails": 0}
_WV_LOCK = threading.Lock()
_JS_READ = ("(function(){var e=document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__');"
            "return e?e.textContent:''})()")
PAGE_RE = r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>'


def _wv_ui(fn, wait=10):
    """Chay fn tren luong giao dien cua Android roi doi no xong."""
    from android.runnable import run_on_ui_thread
    done = threading.Event()
    box = {}

    @run_on_ui_thread
    def job():
        try:
            box["r"] = fn()
        except Exception as e:
            box["e"] = e
        finally:
            done.set()

    job()
    if not done.wait(wait):
        raise RuntimeError("giao diện Android không phản hồi")
    if "e" in box:
        raise box["e"]
    return box.get("r")


def _wv_make():
    """Tao 1 WebView an (2x2 diem, trong suot) de doc trang TikTok nhu trinh duyet that."""
    from jnius import autoclass
    activity = autoclass("org.kivy.android.PythonActivity").mActivity
    WebView = autoclass("android.webkit.WebView")
    WebViewClient = autoclass("android.webkit.WebViewClient")
    LP = autoclass("android.view.ViewGroup$LayoutParams")
    wv = WebView(activity)
    st = wv.getSettings()
    st.setJavaScriptEnabled(True)
    st.setDomStorageEnabled(True)
    st.setUserAgentString(UA)
    wv.setWebViewClient(WebViewClient())
    wv.setAlpha(0.0)
    wv.setClickable(False)
    wv.setFocusable(False)
    activity.addContentView(wv, LP(2, 2))
    return wv


def _wv_cb_class():
    if "cls" in _WV:
        return _WV["cls"]
    from jnius import PythonJavaClass, java_method

    class CB(PythonJavaClass):
        __javainterfaces__ = ["android/webkit/ValueCallback"]
        __javacontext__ = "app"

        def __init__(self, box, ev):
            super().__init__()
            self.box = box
            self.ev = ev

        @java_method("(Ljava/lang/Object;)V")
        def onReceiveValue(self, value):
            try:
                self.box["v"] = str(value)
            finally:
                self.ev.set()

    _WV["cls"] = CB
    return CB


WV_TIMEOUT = float(os.environ.get("TT_WV_TIMEOUT", "28"))


def webview_page_json(url, expect="", timeout=None):
    """Mo trang bang WebView an (trinh duyet that cua dien thoai), tra ve chuoi JSON du lieu trang hoac ''.
    Chi chay tren Android. Loi/het gio thi tra ve '' va ghi ly do vao _WV['err']."""
    if not ANDROID:
        return ""
    timeout = timeout or WV_TIMEOUT
    if _WV["fails"] >= 3:
        _WV["err"] = "WebView đã tạm tắt vì thất bại liên tiếp"
        return ""
    with _WV_LOCK:
        try:
            if _WV["view"] is None:
                _WV["view"] = _wv_ui(_wv_make)
            wv = _WV["view"]
            _wv_ui(lambda: (wv.stopLoading(), wv.loadUrl("about:blank")))  # xoa trang cu, tranh doc nham bai truoc
            time.sleep(.3)
            _wv_ui(lambda: wv.loadUrl(url))
            CB = _wv_cb_class()
            end = time.time() + timeout
            seen = ""
            while time.time() < end:
                time.sleep(.8)
                ev, box = threading.Event(), {}
                cb = CB(box, ev)
                _wv_ui(lambda: wv.evaluateJavascript(_JS_READ, cb))
                ev.wait(4)
                raw = box.get("v", "")
                if raw and raw != "null":
                    try:
                        raw = json.loads(raw)  # evaluateJavascript tra ve chuoi da boc dau nhay
                    except Exception:
                        pass
                else:
                    raw = ""
                if raw:
                    seen = raw
                    if not expect or expect in raw:
                        _WV["fails"] = 0
                        return raw
            _WV["fails"] += 1
            _WV["err"] = "WebView mở trang nhưng không thấy dữ liệu bài" if not seen else "WebView đọc nhầm trang"
            return ""
        except Exception as e:
            _WV["fails"] += 1
            _WV["err"] = ("WebView lỗi: %s" % e)[:120]
            return ""


def _parse_item(raw):
    """Chuoi JSON cua trang -> (itemStruct hoac None, ly do neu khong co)."""
    try:
        scope = json.loads(raw).get("__DEFAULT_SCOPE__") or {}
    except Exception:
        return None, "dữ liệu trang bị hỏng"
    det = scope.get("webapp.video-detail")
    item = (det.get("itemInfo") or {}).get("itemStruct") if isinstance(det, dict) else None
    if item:
        return item, ""
    if isinstance(det, dict) and det.get("statusCode") is not None:
        sc = det.get("statusCode")
        return None, "TikTok trả mã %s (%s)" % (sc, STATUS_TEXT.get(sc, det.get("statusMsg") or "không rõ"))
    return None, "trang không có phần bài đăng (có: %s)" % ",".join(list(scope.keys())[:4])


def get_item(op, user, vid):
    """Doc du lieu bai dang (itemStruct) tu trang TikTok. Ly do that bai nam trong _LAST['web'].
    Thu mang cua yt-dlp, mang tu viet; tren Android con thu them WebView (trinh duyet that)."""
    _LAST["web"] = ""
    _WV["err"] = ""
    _warm(op)
    wv_tried = False
    wv_note = ""
    for attempt in (1, 2):
        for kind in ("photo", "video"):
            u = f"{WEB}/@{user}/{kind}/{vid}"
            raw = ""
            try:
                html = _fetch(op, u)
                m = re.search(PAGE_RE, html, re.S)
                raw = m.group(1) if m else ""
                if not raw:
                    _LAST["web"] = "trang không có dữ liệu (TikTok đòi xác minh hoặc chặn)"
            except Exception as e:
                code = getattr(e, "status", None) or getattr(e, "code", None)
                if code is None and is_rate_limited(e):
                    code = 429
                _LAST["web"] = ("TikTok trả lỗi HTTP %s" % code) if code else ("mở trang lỗi: %s" % e)[:120]
                if code == 429:
                    return None
            if raw:
                item, why = _parse_item(raw)
                if item:
                    return item
                _LAST["web"] = why
            if ANDROID and not wv_tried:
                wv_tried = True
                raw2 = webview_page_json(u, expect=vid)
                if raw2:
                    item, why = _parse_item(raw2)
                    if item:
                        return item
                    _LAST["web"] = why + " (đã thử cả WebView)"
                    wv_note = ""
                else:
                    wv_note = _WV["err"] or "WebView không đọc được trang"
        if attempt == 1:
            time.sleep(RETRY_WAIT)
    if wv_note:
        _LAST["web"] = (_LAST["web"] + " | " + wv_note)[:220]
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
    _WV["fails"] = 0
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
:root{--ice:#75dfff;--txt:#eafbff}
*{box-sizing:border-box}
body{margin:0;background:#030509;color:var(--txt);font-family:'Rajdhani','Segoe UI',system-ui,sans-serif;font-size:18px;font-weight:500;letter-spacing:.3px}
main{position:relative;z-index:1;max-width:480px;margin:0 auto;padding:30px 16px 60px}
h2{font-family:'Orbitron',sans-serif;font-weight:800;font-size:24px;letter-spacing:3px;text-transform:uppercase;margin:0 0 14px;
  background:linear-gradient(90deg,#fff,var(--ice),#fff);background-size:200% 100%;-webkit-background-clip:text;background-clip:text;color:transparent;
  animation:shine 4s linear infinite,gtitle 13s steps(1) infinite;filter:drop-shadow(0 1px 3px rgba(2,6,14,.98)) drop-shadow(0 0 6px rgba(2,6,14,.92)) drop-shadow(0 0 18px rgba(2,6,14,.8)) drop-shadow(0 0 12px rgba(117,223,255,.4))}
@keyframes shine{to{background-position:-200% 0}}
input,button,select{width:100%;padding:13px;border-radius:12px;font-size:17px;margin-top:10px;font-family:inherit}
input{background:rgba(3,10,22,.55);color:#fff;border:1px solid rgba(117,223,255,.22);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);outline:0}
select{background:rgba(3,10,22,.55);color:#fff;border:1px solid rgba(117,223,255,.22);outline:0;font-size:15px}
select option{color:#000;background:#fff}
#st,#ms,#os{white-space:pre-wrap;word-break:break-word}
.lst{display:none;position:relative;max-height:300px;overflow:auto;margin-top:12px;border-top:1px solid rgba(117,223,255,.12);font-size:14px;-webkit-overflow-scrolling:touch}
.row{padding:7px 2px;border-bottom:1px solid rgba(117,223,255,.07);word-break:break-word;color:rgba(234,251,255,.7)}
.row.r{color:#fff}.row.ok{color:rgba(234,251,255,.95)}.row.fail{color:#ffb3bf}
input::placeholder{color:rgba(234,251,255,.5)}
input:focus{border-color:var(--ice);box-shadow:0 0 14px rgba(117,223,255,.4)}
button{background:rgba(3,10,22,.55);color:#fff;border:1px solid rgba(117,223,255,.4);cursor:pointer;font-family:'Orbitron',sans-serif;font-weight:500;font-size:13px;letter-spacing:2px;text-transform:uppercase;transition:.2s;backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px)}
button:active{box-shadow:0 0 20px rgba(117,223,255,.85);transform:scale(.98);border-color:var(--ice)}
button:disabled{opacity:.35}
.card{background:rgba(7,20,38,.60);border:1px solid rgba(117,223,255,.16);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);padding:16px;border-radius:16px;margin-top:16px;box-shadow:0 0 30px rgba(117,223,255,.08)}
#txt b{font-family:'Orbitron',sans-serif;font-size:26px;color:#fff;text-shadow:0 0 12px var(--ice)}
#st{margin-top:10px;color:rgba(234,251,255,.85)}
.bar{height:8px;background:rgba(117,223,255,.12);border-radius:6px;margin-top:14px;position:relative}
.bar i{display:block;height:100%;width:0;opacity:0;border-radius:6px;position:relative;transition:width .4s;
  background:linear-gradient(90deg,rgba(117,223,255,0),var(--ice) 60%,#fff);box-shadow:0 0 12px rgba(117,223,255,.7)}
.bar i::before{content:"";position:absolute;inset:0;border-radius:6px;background:linear-gradient(90deg,transparent,rgba(117,223,255,.95),transparent);background-size:40% 100%;background-repeat:no-repeat;animation:run 1.4s linear infinite}
.bar i::after{content:"";position:absolute;right:-4px;top:50%;width:10px;height:10px;margin-top:-5px;border-radius:50%;background:#fff;box-shadow:0 0 10px 3px var(--ice),0 0 26px 7px rgba(117,223,255,.5)}
@keyframes run{from{background-position:-60% 0}to{background-position:160% 0}}
.brand{display:flex;align-items:center;gap:12px;margin:0 0 14px}
.brand img{width:58px;height:58px;border-radius:15px;box-shadow:0 0 18px rgba(117,223,255,.4);flex:none}
.brand h2{margin:0}
.rl{width:46px;height:46px;margin:0 0 0 auto;padding:0;font-size:24px;line-height:1;border-radius:50%;flex:none}
.lbl{font-family:'Orbitron',sans-serif;font-size:13px;letter-spacing:2px;text-transform:uppercase;color:var(--ice)}
#os{margin-top:10px;color:rgba(234,251,255,.85);word-break:break-word}
/* ===================== VIP MAX · he thong hieu ung ===================== */
@property --ang{syntax:'<angle>';initial-value:0deg;inherits:false}
:root{--ice2:#00cfff;--crys:#eafbff;--navy:#071426;--ink:#030509}

/* ---------- 1) lop nen (duoi lop kinh) ---------- */
#bgp{position:fixed;inset:-4%;z-index:-3;pointer-events:none;transform:translate3d(calc(var(--px,0)*-10px),calc(var(--py,0)*-8px),0)}
#bgd{position:absolute;inset:0;animation:drift 57s steps(114) infinite alternate}
#bgi{position:absolute;inset:0;background:url(/bg.jpg) center 40%/cover no-repeat;transform-origin:62% 28%;animation:zoom 41s steps(82) infinite alternate}
#glow{position:fixed;inset:-5%;z-index:-2;pointer-events:none;opacity:.65;
  background:radial-gradient(70% 42% at 66% 8%,rgba(234,251,255,.62),rgba(117,223,255,.22) 40%,transparent 72%),
             radial-gradient(60% 40% at 12% 92%,rgba(0,110,220,.30),transparent 72%),
             radial-gradient(45% 30% at 88% 58%,rgba(0,207,255,.20),transparent 75%);
  transform:translate3d(calc(var(--px,0)*-18px),calc(var(--py,0)*-12px),0);
  animation:amb 9s steps(36) infinite alternate}
#fog{position:fixed;inset:-10%;z-index:-2;pointer-events:none;opacity:.55}
#fog::before,#fog::after{content:"";position:absolute;inset:0;
  background:radial-gradient(40% 25% at 30% 70%,rgba(60,130,200,.24),transparent 70%),radial-gradient(35% 22% at 75% 40%,rgba(117,223,255,.15),transparent 70%)}
#fog::before{animation:fogA 47s steps(94) infinite alternate}
#fog::after{opacity:.7;transform:scaleX(-1);animation:fogB 61s steps(122) infinite alternate}
#dof{display:none;position:fixed;inset:0;z-index:-1;pointer-events:none;
  -webkit-backdrop-filter:blur(2.5px);backdrop-filter:blur(2.5px);
  -webkit-mask-image:radial-gradient(ellipse 85% 72% at 50% 45%,transparent 52%,#000 100%);mask-image:radial-gradient(ellipse 85% 72% at 50% 45%,transparent 52%,#000 100%)}
@keyframes zoom{from{transform:scale(1)}to{transform:scale(1.03)}}
@keyframes drift{from{transform:translate3d(-1%,.6%,0)}to{transform:translate3d(1%,-.6%,0)}}
@keyframes amb{from{opacity:.5}to{opacity:.8}}
@keyframes fogA{from{transform:translate3d(-5%,2%,0)}to{transform:translate3d(6%,-3%,0)}}
@keyframes fogB{from{transform:scaleX(-1) translate3d(4%,-2%,0)}to{transform:scaleX(-1) translate3d(-6%,3%,0)}}

/* ---------- 2) lop tren giao dien (khong chan cham, nhe, khong lam mo lai kinh) ---------- */
#fx{position:fixed;inset:0;z-index:3;pointer-events:none}
#rays{position:fixed;left:66%;top:-6%;width:0;height:0;z-index:4;pointer-events:none;opacity:.38}
#rays i{position:absolute;left:-45px;top:0;width:90px;height:150vh;transform-origin:50% 0;
  background:linear-gradient(180deg,rgba(234,251,255,.34),rgba(117,223,255,.11) 45%,transparent 86%);filter:blur(5px)}
#rays i:nth-child(1){transform:rotate(16deg);animation:rA 19s ease-in-out infinite alternate}
#rays i:nth-child(2){width:130px;left:-65px;transform:rotate(28deg);animation:rB 29s ease-in-out infinite alternate;opacity:.8}
#rays i:nth-child(3){width:70px;left:-35px;transform:rotate(41deg);animation:rC 23s ease-in-out infinite alternate;opacity:.9}
#rays i:nth-child(4){width:110px;left:-55px;transform:rotate(8deg);animation:rD 37s ease-in-out infinite alternate;opacity:.6}
#rays i:nth-child(5){width:80px;left:-40px;transform:rotate(54deg);animation:rE 31s ease-in-out infinite alternate;opacity:.55}
@keyframes rA{from{transform:rotate(12deg)}to{transform:rotate(22deg)}}
@keyframes rB{from{transform:rotate(25deg)}to{transform:rotate(33deg)}}
@keyframes rC{from{transform:rotate(38deg)}to{transform:rotate(46deg)}}
@keyframes rD{from{transform:rotate(5deg)}to{transform:rotate(13deg)}}
@keyframes rE{from{transform:rotate(50deg)}to{transform:rotate(60deg)}}
#rings{position:fixed;left:66%;top:7%;width:0;height:0;z-index:4;pointer-events:none}
#rings i{position:absolute;border-radius:50%;border:1px solid rgba(117,223,255,.55);opacity:0;transform:scale(.25);
  box-shadow:0 0 22px rgba(117,223,255,.35),inset 0 0 22px rgba(117,223,255,.16)}
#rings i:nth-child(1){width:280px;height:280px;left:-140px;top:-140px;animation:ring 11s ease-out infinite}
#rings i:nth-child(2){width:420px;height:420px;left:-210px;top:-210px;animation:ring 17s ease-out 4s infinite}
#rings i:nth-child(3){width:620px;height:620px;left:-310px;top:-310px;border-style:dashed;border-color:rgba(117,223,255,.38);animation:ring 23s ease-out 9s infinite}
@keyframes ring{0%{opacity:0;transform:scale(.25)}12%{opacity:.5}60%{opacity:.18}100%{opacity:0;transform:scale(1.35)}}
#sweep{position:fixed;top:-20%;left:0;width:34vw;height:140%;z-index:4;pointer-events:none;opacity:0;filter:blur(3px);
  transform:translate3d(-60vw,0,0) skewX(-18deg);
  background:linear-gradient(90deg,transparent,rgba(117,223,255,.10) 30%,rgba(234,251,255,.34) 50%,rgba(117,223,255,.10) 70%,transparent)}
#sweep.go{animation:sweep 3.2s cubic-bezier(.45,.05,.25,1) forwards}
@keyframes sweep{0%{opacity:0;transform:translate3d(-60vw,0,0) skewX(-18deg)}15%,85%{opacity:1}100%{opacity:0;transform:translate3d(140vw,0,0) skewX(-18deg)}}
#ca{position:fixed;inset:0;z-index:5;pointer-events:none;
  background:radial-gradient(120% 95% at 47% 50%,transparent 62%,rgba(255,30,80,.085) 100%),radial-gradient(120% 95% at 53% 50%,transparent 62%,rgba(0,207,255,.085) 100%)}
#vg{position:fixed;inset:0;z-index:5;pointer-events:none;background:radial-gradient(125% 95% at 50% 45%,transparent 52%,rgba(0,0,0,.34) 100%);animation:vg 7s ease-in-out infinite alternate}
@keyframes vg{from{opacity:.72}to{opacity:1}}
#grain{display:none;position:fixed;inset:-60px;z-index:5;pointer-events:none;opacity:.075;background-size:96px;animation:grain .9s steps(6) infinite}
@keyframes grain{0%{transform:translate(0,0)}20%{transform:translate(-18px,12px)}40%{transform:translate(14px,-22px)}60%{transform:translate(-9px,-14px)}80%{transform:translate(20px,18px)}100%{transform:translate(0,0)}}
#gl{position:fixed;inset:0;z-index:6;pointer-events:none;opacity:0;
  background:linear-gradient(0deg,transparent 0 11%,rgba(255,40,90,.40) 11% 12.2%,transparent 12.2% 38%,rgba(40,220,255,.40) 38% 39.6%,transparent 39.6% 64%,rgba(255,40,90,.34) 64% 65.1%,transparent 65.1% 86%,rgba(40,220,255,.34) 86% 87.2%,transparent 87.2%);
  animation:glitch 13s steps(1) infinite}
@keyframes glitch{0%,95%{opacity:0;transform:none}95.4%{opacity:.15;transform:translateX(-5px)}96.2%{opacity:0}96.8%{opacity:.13;transform:translateX(6px)}97.6%{opacity:.15;transform:translateX(-3px)}98.4%,100%{opacity:0;transform:none}}
@keyframes gtitle{0%,95%{filter:drop-shadow(0 1px 3px rgba(2,6,14,.98)) drop-shadow(0 0 6px rgba(2,6,14,.92)) drop-shadow(0 0 18px rgba(2,6,14,.8)) drop-shadow(0 0 12px rgba(117,223,255,.4))}
  95.4%,97.6%{filter:drop-shadow(-2px 0 rgba(255,40,90,.75)) drop-shadow(2px 0 rgba(0,207,255,.75)) drop-shadow(0 0 12px rgba(117,223,255,.6))}
  98.4%,100%{filter:drop-shadow(0 1px 3px rgba(2,6,14,.98)) drop-shadow(0 0 6px rgba(2,6,14,.92)) drop-shadow(0 0 18px rgba(2,6,14,.8)) drop-shadow(0 0 12px rgba(117,223,255,.4))}}

/* ---------- 3) kinh cao cap: vien chay, phan xa anh sang ---------- */
.card{position:relative;background-image:linear-gradient(180deg,rgba(234,251,255,.05),transparent 42%)}
.card::before{content:"";position:absolute;inset:-1px;border-radius:inherit;padding:1px;pointer-events:none;opacity:.6;
  background:linear-gradient(135deg,rgba(117,223,255,.55),transparent 35%,transparent 65%,rgba(0,207,255,.45));
  -webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);-webkit-mask-composite:xor;mask-composite:exclude}
.fx3 .card::before{opacity:.9;animation:spin 8s linear infinite;
  background:conic-gradient(from var(--ang),rgba(117,223,255,.10) 0 58%,rgba(117,223,255,.95) 80%,rgba(234,251,255,.95) 86%,rgba(117,223,255,.10) 94%)}
@keyframes spin{to{--ang:360deg}}
.card::after{content:"";position:absolute;inset:0;border-radius:inherit;pointer-events:none;opacity:0;
  background:linear-gradient(105deg,transparent 38%,rgba(234,251,255,.11) 50%,transparent 62%) no-repeat;background-size:60% 100%;background-position:-120% 0}
.sweeping .card::after{animation:sheen 3.2s cubic-bezier(.45,.05,.25,1)}
@keyframes sheen{0%{opacity:0;background-position:-120% 0}15%,85%{opacity:1}100%{opacity:0;background-position:220% 0}}
button{position:relative;overflow:hidden;background-image:linear-gradient(180deg,rgba(234,251,255,.07),transparent 55%)}

/* ---------- 4) tuong tac ---------- */
@keyframes rise{from{opacity:0;transform:translateY(14px)}}
main>*{animation:rise .6s ease backwards}
main>*:nth-child(2){animation-delay:.05s}main>*:nth-child(3){animation-delay:.1s}main>*:nth-child(4){animation-delay:.15s}main>*:nth-child(5){animation-delay:.2s}
button,input,.card{transition:transform .2s,box-shadow .25s,border-color .25s,background-color .25s}
input:focus{border-color:transparent;box-shadow:0 0 16px rgba(117,223,255,.45);
  background:linear-gradient(rgba(3,10,22,.8),rgba(3,10,22,.8)) padding-box,conic-gradient(from var(--ang),rgba(117,223,255,.18) 0 55%,var(--ice) 75%,var(--crys) 82%,rgba(117,223,255,.18) 95%) border-box;
  animation:spin 3.6s linear infinite}
.rp{position:absolute;width:12px;height:12px;margin:-6px 0 0 -6px;border-radius:50%;pointer-events:none;transform:scale(0);
  background:radial-gradient(circle,rgba(234,251,255,.8),rgba(117,223,255,.38) 45%,transparent 70%);animation:rp .65s ease-out forwards}
@keyframes rp{to{transform:scale(24);opacity:0}}
button:disabled::after{content:"";position:absolute;right:14px;top:50%;width:16px;height:16px;margin-top:-8px;border-radius:50%;
  border:2px solid rgba(117,223,255,.25);border-top-color:var(--ice);animation:spin2 .8s linear infinite}
@keyframes spin2{to{transform:rotate(360deg)}}
.busy{border-color:rgba(117,223,255,.38)}
.busy .bar{box-shadow:0 0 18px rgba(117,223,255,.28)}
.busy .bar i::before{animation-duration:.9s}
.busy .bar i::after{animation:head 1.2s ease-in-out infinite}
@keyframes head{50%{box-shadow:0 0 14px 5px var(--ice),0 0 34px 10px rgba(117,223,255,.55)}}
.busy .row.r{animation:prow 1.4s ease-in-out infinite}
@keyframes prow{50%{background:rgba(117,223,255,.10)}}
.okglow{animation:rise .6s ease backwards,okg 2.4s ease-out}
@keyframes okg{0%{box-shadow:0 0 0 rgba(80,255,210,0)}25%{box-shadow:0 0 38px rgba(80,255,215,.5),inset 0 0 26px rgba(80,255,215,.16);border-color:rgba(130,255,228,.8)}100%{box-shadow:0 0 30px rgba(117,223,255,.08)}}
.errglow{animation:rise .6s ease backwards,erg 2.8s ease-out}
@keyframes erg{0%{box-shadow:0 0 0 rgba(255,110,140,0)}30%{box-shadow:0 0 30px rgba(255,110,140,.3),inset 0 0 22px rgba(255,110,140,.10);border-color:rgba(255,140,160,.6)}100%{box-shadow:0 0 30px rgba(117,223,255,.08)}}
@media (hover:hover){
  button:not(:disabled):hover{transform:translateY(-1px);border-color:var(--ice);box-shadow:0 0 16px rgba(117,223,255,.38)}
  .card:hover{border-color:rgba(117,223,255,.34);box-shadow:0 0 34px rgba(117,223,255,.14)}
}

/* ---------- 5) tu giam hieu ung theo may (JS gan class fx0..fx3 len <html>) ---------- */
.fx0 #fog,.fx0 #rays,.fx0 #rings,.fx0 #sweep,.fx0 #grain,.fx0 #dof,.fx0 #ca,.fx0 #gl,.fx0 #fx{display:none!important}
.fx0 #bgd,.fx0 #bgi,.fx0 #glow,.fx0 #vg{animation:none}
.fx1 #fog,.fx1 #rings,.fx1 #sweep,.fx1 #grain,.fx1 #dof,.fx1 #ca,.fx1 #gl{display:none!important}
.fx1 #rays i:nth-child(n+4){display:none}
.fx1 #vg{animation:none}
.fx2 #grain,.fx2 #dof{display:none!important}
.fx3 #grain,.fx3 #dof{display:block}
.fx0 .card::before,.fx1 .card::before{animation:none}
.fx0 input:focus,.fx1 input:focus,.fx2 input:focus{animation-duration:6s}
@media (prefers-reduced-motion:reduce){
  *,*::before,*::after{animation:none!important;transition:none!important}
  #fx,#rays,#rings,#sweep,#grain,#gl,#fog{display:none!important}
}

/* ===== bang mau chu: hop voi nen xanh den - xanh bang ===== */
:root{--t1:#eafbff;--t2:#c4e6f4;--t3:#a3cadb;--acc:#75dfff;--acc2:#00cfff;--ok:#9af7de;--warn:#ffbccb;
  --tsh:0 1px 2px rgba(2,6,14,.92),0 0 8px rgba(2,6,14,.7)}
body{color:var(--t1);text-shadow:var(--tsh)}
h2{text-shadow:none;background-image:linear-gradient(90deg,#eafbff,#c4f0ff 35%,#8fe6ff 50%,#c4f0ff 65%,#eafbff)}
.lbl{color:var(--acc);text-shadow:0 0 12px rgba(117,223,255,.5),var(--tsh)}
#txt{color:var(--t1)}
#txt b{color:var(--t1);text-shadow:0 0 14px var(--acc),0 0 30px rgba(0,207,255,.5),var(--tsh)}
#st,#os{color:var(--t2)}
input{color:var(--t1)}
input::placeholder{color:var(--t3);opacity:1}
button{color:var(--t1)}
.row{color:var(--t3)}.row.r{color:var(--acc)}.row.ok{color:var(--t1)}.row.fail{color:var(--warn)}
</style>
<div id=bgp><div id=bgd><div id=bgi></div></div></div>
<div id=glow></div>
<div id=fog></div>
<div id=dof></div>
<canvas id=fx></canvas>
<div id=rays><i></i><i></i><i></i><i></i><i></i></div>
<div id=rings><i></i><i></i><i></i></div>
<div id=sweep></div>
<div id=ca></div>
<div id=vg></div>
<div id=grain></div>
<div id=gl></div>
<main>
<div class=brand><img src="/logo.png" alt=""><h2>TikTok Downloader</h2><button class=rl onclick="location.reload()" aria-label="Tải lại">⟳</button></div>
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
(async()=>{
  try{
    const s=await (await fetch('/api/state')).json();
    if(!s.user)return;
    user=s.user;$('u').value=s.user;
    const d=await (await fetch('/api/progress?user='+encodeURIComponent(user))).json();
    total=d.total||0;
    $('info').style.display='block';
    $('txt').innerHTML='@'+esc(user)+' có <b>'+total+'</b> bài đăng (video + ảnh)';
    $('bar').style.opacity=1;
    if(s.status=='running'){$('dl').disabled=true;timer=setInterval(poll,700)}
    await poll();
  }catch(e){}
})();
</script>
<script>
/* ===================== VIP MAX · he thong hieu ung (khong dung vao logic tai) ===================== */
(()=>{
'use strict';
const $=id=>document.getElementById(id);
const root=document.documentElement;
const REDUCE=matchMedia('(prefers-reduced-motion: reduce)').matches;
const FINE=matchMedia('(hover:hover) and (pointer:fine)').matches;
const rnd=(a,b)=>a+Math.random()*(b-a);
const cores=navigator.hardwareConcurrency||4,mem=navigator.deviceMemory||4;
/* muc hieu ung: 3 toi da, 2 vua, 1 nhe, 0 tinh. May nao cung bat dau o muc phu hop roi tu dieu chinh */
let level=REDUCE?0:(FINE&&cores>=8&&mem>=4)?3:(mem<=2||cores<=4)?1:2;
let forced=false;
const qm=/[?&]fx=([0-3])/.exec(location.search);
if(qm){level=+qm[1];forced=true}
let busy=false,hidden=document.hidden,battLow=false,cur=-1;
const eff=()=>{let l=level;if(battLow)l=Math.min(l,1);if(busy)l=Math.min(l,2);return l};

/* ---------- canvas: hat bui, nang luong, bokeh, dai nang luong, sao choi ---------- */
const cv=$('fx'),cx=cv.getContext('2d');
let W=0,H=0,rib=[];
function buildGrad(){
  rib=[0,1,2].map(k=>{const g=cx.createLinearGradient(0,0,W,0);
    g.addColorStop(0,'rgba(0,207,255,0)');g.addColorStop(.5,'rgba(117,223,255,'+(.26-k*.05)+')');g.addColorStop(1,'rgba(234,251,255,0)');return g});
}
function resize(){W=cv.width=innerWidth;H=cv.height=innerHeight;buildGrad()}
let rt=0;addEventListener('resize',()=>{clearTimeout(rt);rt=setTimeout(resize,120)});
resize();
function spr(size,stops){
  const c=document.createElement('canvas');c.width=c.height=size;const g=c.getContext('2d');
  const r=g.createRadialGradient(size/2,size/2,0,size/2,size/2,size/2);
  stops.forEach(s=>r.addColorStop(s[0],s[1]));g.fillStyle=r;g.fillRect(0,0,size,size);return c;
}
const S_DUST=spr(32,[[0,'rgba(234,251,255,1)'],[.28,'rgba(117,223,255,.6)'],[1,'rgba(0,207,255,0)']]);
const S_EN=spr(48,[[0,'rgba(255,255,255,1)'],[.2,'rgba(117,223,255,.85)'],[.55,'rgba(0,207,255,.25)'],[1,'rgba(0,207,255,0)']]);
const S_BK=spr(96,[[0,'rgba(117,223,255,.10)'],[.75,'rgba(117,223,255,.16)'],[.9,'rgba(234,251,255,.32)'],[1,'rgba(117,223,255,0)']]);
const D=0,E=1,B=2;
let P=[];
function mk(type,init){
  const z=Math.random();                       /* do sau: 0 xa ... 1 gan */
  const p={type:type,z:z,x:rnd(0,W),y:rnd(0,H),ex:0,ey:0,ph:rnd(0,6.28),t:rnd(0,100),life:0,max:rnd(9,19),s:0,a:0,h:rnd(0,6.28),sp:0};
  if(type===D){p.s=3+z*8;p.sp=rnd(8,26)*(.4+z);p.h=-1.57+rnd(-.9,.9);p.a=.3+z*.5}
  else if(type===E){p.s=14+z*20;p.sp=rnd(28,80)*(.5+z*.7);p.a=.55+z*.4;p.max=rnd(5,11)}
  else{p.s=46+z*80;p.sp=rnd(4,14);p.h=-1.57+rnd(-1.4,1.4);p.a=.5+z*.5;p.max=rnd(10,20)}
  p.life=init?rnd(0,p.max):0;
  return p;
}
const CNT=[[0,0,0],[12,0,3],[26,8,5],[42,14,8]];   /* [bui, nang luong, bokeh] theo muc */
function syncCounts(){
  const c=CNT[eff()]||CNT[0];
  [D,E,B].forEach(type=>{
    const have=P.filter(p=>p.type===type);
    while(have.length<c[type]){const p=mk(type,true);P.push(p);have.push(p)}
    if(have.length>c[type]){const drop=new Set(have.slice(c[type]));P=P.filter(p=>!drop.has(p))}
  });
}
function ribbons(now,e){
  const t=now*.00018,n=e>=3?3:2;
  cx.lineCap='round';
  for(let k=0;k<n;k++){
    const y0=H*(.28+k*.22),amp=H*(.05+k*.015);
    cx.strokeStyle=rib[k];
    for(let pass=0;pass<2;pass++){
      cx.lineWidth=pass?1.3:5+k*1.5;cx.globalAlpha=pass?1:.35;
      cx.beginPath();
      for(let x=0;x<=W+18;x+=18){
        const u=x/W,y=y0+Math.sin(u*5.2+t*(2+k)+k*1.7)*amp+Math.sin(u*2.3-t*1.4+k)*amp*.6;
        if(x)cx.lineTo(x,y);else cx.moveTo(x,y);
      }
      cx.stroke();
    }
  }
  cx.globalAlpha=1;
}
let comets=[];
function spawnComet(){
  const fromLeft=Math.random()<.5,sp=rnd(300,460),ang=rnd(.12,.42)*(Math.random()<.5?1:-1),dir=fromLeft?1:-1;
  comets.push({x:fromLeft?-40:W+40,y:rnd(H*.08,H*.7),vx:Math.cos(ang)*sp*dir,vy:Math.sin(ang)*sp,life:0,max:rnd(2.6,3.6),ux:Math.cos(ang)*dir,uy:Math.sin(ang)});
}
function schedComet(){setTimeout(()=>{if(!hidden&&comets.length<2){const e=eff();if(e>=3||(e===2&&Math.random()<.5))spawnComet()}schedComet()},rnd(7000,16000))}
let ev=null;
function startEv(){ev={t0:performance.now(),dur:5200,tx:W*rnd(.38,.72),ty:H*rnd(.28,.55)}}
function schedEv(){setTimeout(()=>{if(!hidden&&eff()>=2)startEv();schedEv()},rnd(24000,48000))}
let mx=0,my=0,px=0,py=0,lpx=9,lpy=9;
if(FINE&&!REDUCE)addEventListener('pointermove',e=>{mx=(e.clientX/innerWidth-.5)*2;my=(e.clientY/innerHeight-.5)*2},{passive:true});
function parallax(){
  if(!FINE||REDUCE)return;
  px+=(mx-px)*.1;py+=(my-py)*.1;
  if(Math.abs(px-lpx)>.002||Math.abs(py-lpy)>.002){lpx=px;lpy=py;root.style.setProperty('--px',px.toFixed(3));root.style.setProperty('--py',py.toFixed(3))}
}
function draw(now,dt,e){
  cx.clearRect(0,0,W,H);
  cx.globalCompositeOperation='lighter';
  if(e>=2)ribbons(now,e);
  let f=0;
  if(ev){const q=(now-ev.t0)/ev.dur;if(q>=1)ev=null;else f=Math.sin(q*6.2832)}   /* tu tap roi phan tan */
  for(const p of P){
    p.life+=dt;if(p.life>=p.max)Object.assign(p,mk(p.type,false));
    p.t+=dt;
    const h=p.h+Math.sin(p.t*(p.type===E?1.3:.7)+p.ph)*(p.type===E?.9:.5);
    p.x+=Math.cos(h)*p.sp*dt+p.ex*dt;p.y+=Math.sin(h)*p.sp*dt+p.ey*dt;
    if(f&&p.type!==B){const dx=ev.tx-p.x,dy=ev.ty-p.y,d=Math.hypot(dx,dy)||1,a=f*(180+p.z*200);p.ex+=dx/d*a*dt;p.ey+=dy/d*a*dt}
    const dmp=Math.pow(.3,dt);p.ex*=dmp;p.ey*=dmp;
    if(p.x<-80||p.x>W+80||p.y<-80||p.y>H+80){Object.assign(p,mk(p.type,false));continue}
    const env=Math.sin(Math.PI*Math.min(1,p.life/p.max))*(.75+.25*Math.sin(p.t*2.4+p.ph));
    cx.globalAlpha=p.a*env;
    const x=p.x+px*p.z*18,y=p.y+py*p.z*12,s=p.s;
    if(p.type===D)cx.drawImage(S_DUST,x-s/2,y-s/2,s,s);
    else if(p.type===B)cx.drawImage(S_BK,x-s/2,y-s/2,s,s);
    else{
      cx.drawImage(S_EN,x-s/2,y-s/2,s,s);
      if(e>=3)for(let k=1;k<=3;k++){const tx=x-Math.cos(h)*k*9,ty=y-Math.sin(h)*k*9,ts=s*(1-k*.2);cx.globalAlpha=p.a*env*(1-k*.27);cx.drawImage(S_EN,tx-ts/2,ty-ts/2,ts,ts)}
    }
  }
  /* sao choi */
  for(let i=comets.length-1;i>=0;i--){
    const c=comets[i];c.life+=dt;c.x+=c.vx*dt;c.y+=c.vy*dt;
    if(c.life>c.max||c.x<-150||c.x>W+150){comets.splice(i,1);continue}
    const env=Math.sin(Math.PI*c.life/c.max);
    for(let k=0;k<12;k++){const s=26-k*1.7;cx.globalAlpha=(1-k/12)*.9*env;cx.drawImage(S_EN,c.x-c.ux*k*11-s/2,c.y-c.uy*k*11-s/2,s,s)}
  }
  cx.globalAlpha=1;cx.globalCompositeOperation='source-over';
}
/* ---------- vong lap + tu dieu chinh theo FPS ---------- */
let last=0,cleared=false,gov={n:0,sum:0,skip:60};
function governor(el){
  if(forced)return;
  if(gov.skip>0){gov.skip--;return}
  gov.n++;gov.sum+=el;
  if(gov.n>=60){
    const avg=gov.sum/gov.n;gov.n=0;gov.sum=0;
    if(avg>90&&level>0){level=0;apply()}
    else if(avg>48&&level>1){level--;apply();gov.skip=40}
  }
}
function frame(now){
  requestAnimationFrame(frame);
  if(hidden)return;
  const e=eff();
  if(e===0){if(!cleared){cx.clearRect(0,0,W,H);cleared=true}return}
  const el=now-last;if(el<30)return;
  last=now;cleared=false;
  governor(el);parallax();
  draw(now,Math.min(el,60)/1000,e);
}
/* ---------- grain, ap dung muc ---------- */
let grainDone=false;
function makeGrain(){
  if(grainDone)return;grainDone=true;
  const c=document.createElement('canvas');c.width=c.height=96;const g=c.getContext('2d'),d=g.createImageData(96,96);
  for(let i=0;i<d.data.length;i+=4){const v=Math.random()*255|0;d.data[i]=d.data[i+1]=d.data[i+2]=v;d.data[i+3]=Math.random()*130|0}
  g.putImageData(d,0,0);$('grain').style.backgroundImage='url('+c.toDataURL('image/png')+')';
}
function apply(){
  const e=eff();
  if(e===cur)return;
  cur=e;root.classList.remove('fx0','fx1','fx2','fx3');root.classList.add('fx'+e);
  if(e>=3)makeGrain();
  syncCounts();
}
/* ---------- tia sang quet ngang (khong deu may moc) ---------- */
const sw=$('sweep');
sw.addEventListener('animationend',()=>sw.classList.remove('go'));
function sweepNow(){
  if(eff()<2||hidden||REDUCE)return;
  root.classList.add('sweeping');sw.classList.remove('go');void sw.offsetWidth;sw.classList.add('go');
  setTimeout(()=>root.classList.remove('sweeping'),3300);
}
function schedSweep(){setTimeout(()=>{sweepNow();schedSweep()},rnd(16000,34000))}
/* ---------- tuong tac: vong sang khi bam, nhay sang khi thanh cong/loi ---------- */
document.addEventListener('pointerdown',e=>{
  const b=e.target.closest&&e.target.closest('button');
  if(!b||b.disabled||REDUCE||eff()===0)return;
  const r=b.getBoundingClientRect(),s=document.createElement('span');
  s.className='rp';s.style.left=(e.clientX-r.left)+'px';s.style.top=(e.clientY-r.top)+'px';
  b.appendChild(s);s.addEventListener('animationend',()=>s.remove());setTimeout(()=>s.remove(),900);
},{passive:true});
function flash(el,cls,ms){
  if(!el)return;
  el.classList.remove('okglow','errglow');void el.offsetWidth;el.classList.add(cls);
  setTimeout(()=>el.classList.remove(cls),ms||2800);
}
let stKey='',osKey='',txKey='';
function fxStatus(){
  const st=($('st').textContent||'').trim();
  const running=/^Đã tải/.test(st);
  const key=running?'run':/^Xong!/.test(st)?'done':/^Lỗi/.test(st)?'err':'';
  if(running!==busy){busy=running;$('info').classList.toggle('busy',running);apply();syncCounts()}
  if(key!==stKey){
    const prev=stKey;stKey=key;
    if(key==='done'&&prev==='run'){flash($('info'),/lỗi [1-9]/.test(st)?'errglow':'okglow');sweepNow()}
    else if(key==='err')flash($('info'),'errglow');
  }
}
function fxOne(){
  const t=($('os').textContent||'').trim(),key=/^Xong/.test(t)?'ok':/^Lỗi/.test(t)?'err':'';
  if(key===osKey)return;osKey=key;
  const c=$('os').closest('.card');
  if(key==='ok'){flash(c,'okglow');sweepNow()}else if(key==='err')flash(c,'errglow');
}
function fxCheck(){
  const key=/^Lỗi/.test(($('txt').textContent||'').trim())?'err':'';
  if(key===txKey)return;txKey=key;if(key)flash($('info'),'errglow');
}
const MO=(el,fn)=>{if(el)new MutationObserver(fn).observe(el,{childList:true,characterData:true,subtree:true})};
MO($('st'),fxStatus);MO($('os'),fxOne);MO($('txt'),fxCheck);
/* ---------- an toan: an tab / pin yeu ---------- */
document.addEventListener('visibilitychange',()=>{hidden=document.hidden});
try{if(navigator.getBattery)navigator.getBattery().then(b=>{
  const f=()=>{const low=b.level<.2&&!b.charging;if(low!==battLow){battLow=low;apply()}};
  f();b.addEventListener('levelchange',f);b.addEventListener('chargingchange',f);
})}catch(e){}
/* ---------- khoi dong ---------- */
apply();
if(!REDUCE){requestAnimationFrame(frame);schedSweep();schedComet();schedEv()}
window.__fx={get level(){return level},get eff(){return eff()},set(l){level=l;forced=true;apply()},sweep:sweepNow,gather:startEv,
  bench(n){let t0=performance.now();for(let i=0;i<n;i++)draw(1000+i*33,.033,eff());return (performance.now()-t0)/n},count(){return P.length}};
})();
</script>"""
BG_IMG = base64.b64decode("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")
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
            elif u.path == "/bg.jpg":
                self._send(200, BG_IMG, "image/jpeg")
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
            elif u.path == "/api/state":
                self._json({"user": STATE["user"], "status": JOBS.get(STATE["user"], {}).get("status", "")})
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
            STATE["user"] = user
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
