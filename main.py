"""
TikTok Downloader - bản app Android (cũng chạy được trên Termux/PC: python main.py)
Không cần Flask: dùng http.server có sẵn của Python.
"""
import os, re, sys, json, threading, zipfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import traceback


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
    """Logger rieng cho yt-dlp: khong ghi ra stdout/stderr, chi nho dong loi cuoi."""
    last = ""

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        _QuietLogger.last = str(msg)[:200]


def err_text(e):
    """Thong bao loi kem vi tri file:dong de de tim loi."""
    try:
        tb = traceback.extract_tb(e.__traceback__)
        where = " < ".join("%s:%s" % (os.path.basename(f.filename), f.lineno) for f in tb[-3:])
    except Exception:
        where = "?"
    return ("%s [%s]" % (e, where))[:300]


ANDROID = "ANDROID_ARGUMENT" in os.environ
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


def count_videos(folder):
    if not os.path.isdir(folder):
        return 0
    return sum(1 for f in os.listdir(folder) if f.endswith(VID_EXT))


def run_download(user):
    job = JOBS[user]
    folder = os.path.join(BASE, user)
    os.makedirs(folder, exist_ok=True)
    job["done"] = count_videos(folder)
    job["cur"] = 0

    def hook(d):
        if d["status"] == "downloading":
            tb = d.get("total_bytes") or d.get("total_bytes_estimate")
            if tb:
                job["cur"] = min(1, d.get("downloaded_bytes", 0) / tb)
        elif d["status"] == "finished":
            job["done"] += 1
            job["cur"] = 0

    try:
        import yt_dlp
        opts = {
            "outtmpl": os.path.join(folder, "%(id)s.%(ext)s"),
            "quiet": True,
            "ignoreerrors": True,
            "progress_hooks": [hook],
            "download_archive": os.path.join(folder, "_archive.txt"),
            "cachedir": False,
            "logger": _QuietLogger(),
            "noprogress": True,
            "no_warnings": True,
            "no_color": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([f"https://www.tiktok.com/@{user}"])
        job["done"] = count_videos(folder)
        job["cur"] = 0
        job["status"] = "done"
    except Exception as e:
        job["status"] = "error"
        job["error"] = err_text(e)


def make_zip(user):
    folder = os.path.join(BASE, user)
    if not os.path.isdir(folder):
        return None
    zpath = os.path.join(BASE, f"{user}.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
        for f in os.listdir(folder):
            if f.endswith(VID_EXT):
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
input,button{width:100%;padding:13px;border-radius:12px;font-size:17px;margin-top:10px;font-family:inherit}
input{background:rgba(255,255,255,.07);color:#fff;border:1px solid rgba(255,255,255,.22);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);outline:0}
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
  <button id=dl onclick=start()>Tải toàn bộ video</button>
  <div class=bar><i id=bar></i></div>
  <div id=st></div>
  <button id=zip style="display:none" onclick=getZip()>Tải file ZIP</button>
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
function resetUI(){
  clearInterval(timer);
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
  $('txt').innerHTML='@'+user+' có <b id=num>0</b> video';
  countUp($('num'),total);
  $('dl').disabled=total==0;
}
async function start(){
  $('dl').disabled=true;$('bar').style.opacity=1;$('bar').style.width='3%';
  await fetch('/api/download',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user,total})});
  timer=setInterval(poll,700);
}
async function poll(){
  const d=await (await fetch('/api/progress?user='+user)).json();
  const frac=d.total?Math.min(1,(d.done+(d.cur||0))/d.total):0;
  $('bar').style.width=(d.status=='done'?100:Math.max(3,frac*100))+'%';
  $('st').textContent='Đã tải '+d.done+'/'+d.total;
  if(d.status!='running'){clearInterval(timer);$('dl').disabled=false;
    $('st').textContent=d.status=='done'?'Xong! '+d.done+' video':'Lỗi: '+d.error;
    $('zip').style.display='block';}
}
function getZip(){location='/api/zip?user='+user}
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
                    self._json({"user": user, "count": len(vids)})
                except Exception as e:
                    self._json({"error": err_text(e)}, 500)
            elif u.path == "/api/progress":
                self._json(JOBS.get(user, {"status": "idle", "done": 0, "total": 0}))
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
            if urlparse(self.path).path != "/api/download":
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
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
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
        print(f"Mở trình duyệt: http://127.0.0.1:{p}")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
