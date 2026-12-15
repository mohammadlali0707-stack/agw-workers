#!/usr/bin/env python3
"""Mint a fresh Antigravity OAuth token inside a GitHub runner.

Desktop pattern mirrors tools/gemini_mint.py: Xvfb + fluxbox + x11vnc +
noVNC + cloudflared; the live noVNC URL is NEVER printed (public repo
logs), it is published to the PRIVATE hq-ai-results repo together with a
desktop screenshot proving the screen is not black. The owner logs in
with the target Google account himself in the runner browser. Chrome is
launched first (visible, verified over CDP) and agy runs in a visible
xterm; its OAuth URL (captured to a file, never logged) is opened in
Chrome if agy does not open a browser itself. Polls for
~/.gemini/antigravity-cli/antigravity-oauth-token, then copies token +
installation_id to /tmp for the workflow to seal as secrets
AGW_TOKEN_ACC<idx> (base64) and AGW_INSTALL_ID_ACC<idx>. Values are
never printed; temp files are shredded by the workflow.
"""
import hashlib, json, os, re, shutil, socket, subprocess, sys, tarfile, threading, time, urllib.request

ACCOUNT = os.environ.get("MINT_ACCOUNT", "acc5")
POLL_SECS = int(os.environ.get("MINT_POLL_SECS", "2400") or "2400")
DISPLAY = ":99"
URL_FILE = "/tmp/novnc-url.txt"
SHOT_FILE = "/tmp/desktop-shot.png"
TOKEN_SRC = os.path.expanduser("~/.gemini/antigravity-cli/antigravity-oauth-token")
INSTALL_SRC = os.path.expanduser("~/.gemini/antigravity-cli/installation_id")
NOVNC_RE = re.compile(r"https://[A-Za-z0-9-]+\.trycloudflare\.com")
OAUTH_RE = re.compile(r"https://accounts\.google\.com/[^\s\"'<>]+")
PROCS, LOG_FILES = [], []
# Google authorization codes look like 4/0A... ; also accept a long
# opaque token as a fallback. Anything with spaces or a URL scheme is
# rejected so ordinary clipboard content is never typed anywhere.
CODE_RE = re.compile(r"^(?:4/[A-Za-z0-9._~-]{20,}|[A-Za-z0-9_-]{40,})$")

def log(m): print(m, flush=True)
def fail(m, c=1): log("ERROR: " + m); raise SystemExit(c)

def wait_port(host, port, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection((host, port), timeout=2): return True
        except OSError: time.sleep(0.5)
    return False

def wait_path(path, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if os.path.exists(path): return True
        time.sleep(0.5)
    return False

def run_bg(argv, logfile, env_extra=None):
    env = dict(os.environ); env.update(env_extra or {})
    f = open(logfile, "wb"); LOG_FILES.append(f)
    p = subprocess.Popen(argv, stdout=f, stderr=subprocess.STDOUT,
                         env=env, start_new_session=True)
    PROCS.append(p); return p

def novnc_root():
    if os.path.isfile("/usr/share/novnc/vnc.html"): return "/usr/share/novnc"
    url = "https://github.com/novnc/noVNC/archive/refs/tags/v1.5.0.tar.gz"
    urllib.request.urlretrieve(url, "/tmp/novnc.tar.gz")
    with tarfile.open("/tmp/novnc.tar.gz", "r:gz") as tf:
        tf.extractall(path="/tmp/novnc_dl", filter="data")
    for root, _d, files in os.walk("/tmp/novnc_dl"):
        if "vnc.html" in files: return root
    fail("noVNC download did not contain vnc.html")

def start_desktop():
    run_bg(["Xvfb", DISPLAY, "-screen", "0", "1280x800x24", "-ac"], "/tmp/xvfb.log")
    if not wait_path("/tmp/.X11-unix/X99"): fail("Xvfb did not come up")
    # A window manager makes the desktop visibly non-black (taskbar, window
    # frames) and lets the owner move/resize Chrome and the terminal.
    flux = shutil.which("fluxbox")
    if flux:
        run_bg([flux], "/tmp/fluxbox.log", {"DISPLAY": DISPLAY})
        time.sleep(2)
        log("fluxbox started")
    else:
        log("WARNING: fluxbox not installed; desktop may look bare")
    run_bg(["x11vnc", "-display", DISPLAY, "-forever", "-shared", "-nopw",
            "-localhost", "-rfbport", "5900"], "/tmp/x11vnc.log")
    if not wait_port("127.0.0.1", 5900, 20): fail("x11vnc did not come up")
    root = novnc_root(); ws = shutil.which("websockify")
    cmd = ([ws] if ws else [sys.executable, "-m", "websockify"]) + \
          ["--web", root, "6080", "localhost:5900"]
    run_bg(cmd, "/tmp/websockify.log")
    if not wait_port("127.0.0.1", 6080, 20): fail("websockify did not come up")
    url = None
    for attempt in range(3):
        logfile = f"/tmp/cloudflared-{attempt}.log"
        proc = run_bg(["/tmp/cloudflared", "tunnel", "--url",
                       "http://localhost:6080", "--no-autoupdate"], logfile)
        end = time.time() + 90
        while time.time() < end:
            try:
                m = NOVNC_RE.search(open(logfile, errors="replace").read())
                if m: url = m.group(0); break
            except OSError: pass
            time.sleep(2)
        if url: break
        log(f"cloudflared attempt {attempt+1} produced no URL; retrying")
        try: proc.terminate()
        except Exception: pass
    if not url: fail("cloudflared tunnel did not produce a URL after 3 attempts")
    with open(URL_FILE, "w") as f: f.write(url + "/vnc.html\n")
    log("remote desktop is up; noVNC URL saved for private delivery")
    return url

def chrome_args(url):
    proxy = os.environ.get("GWEB_PROXY", "").strip()
    args = ["google-chrome", "--no-sandbox", "--disable-dev-shm-usage",
            "--disable-gpu", "--remote-debugging-port=9222",
            "--user-data-dir=/tmp/chrome-profile",
            "--no-first-run", "--no-default-browser-check",
            "--disable-features=Translate",
            "--disable-blink-features=AutomationControlled",
            "--window-size=1280,760", "--window-position=0,0"]
    if proxy: args.append(f"--proxy-server={proxy}")
    args.append(url)
    return args

def start_chrome(url="about:blank"):
    run_bg(chrome_args(url), "/tmp/chrome.log", {"DISPLAY": DISPLAY})
    end = time.time() + 40
    while time.time() < end:
        try:
            with urllib.request.urlopen("http://127.0.0.1:9222/json/version",
                                        timeout=3) as r:
                if r.status == 200:
                    log("Chrome up, CDP reachable")
                    return True
        except Exception:
            time.sleep(1)
    log("WARNING: Chrome CDP did not come up within 40s")
    return False

def open_in_chrome(url):
    # Same profile: opens a new tab in the already-visible Chrome.
    run_bg(chrome_args(url), "/tmp/chrome-open.log", {"DISPLAY": DISPLAY})
    log("OAuth page opened in runner Chrome")

def screenshot_ok():
    """Take a desktop screenshot; return (ok, nonblack_ratio)."""
    scrot = shutil.which("scrot")
    if not scrot:
        log("WARNING: scrot not installed; cannot verify desktop")
        return False, 0.0
    env = dict(os.environ, DISPLAY=DISPLAY)
    try:
        subprocess.run([scrot, "-o", SHOT_FILE], env=env, timeout=20,
                       capture_output=True, check=True)
    except Exception as e:
        log(f"WARNING: screenshot failed: {type(e).__name__}")
        return False, 0.0
    # Downscale to PPM and measure how much of the frame is not near-black.
    try:
        out = subprocess.run(["convert", SHOT_FILE, "-resize", "64x40!",
                              "ppm:-"], capture_output=True, timeout=20,
                             check=True).stdout
        parts = out.split(None, 4)  # P6, w, h, maxval, raster
        raster = parts[4]
        px = len(raster) // 3
        if px == 0: return False, 0.0
        nonblack = sum(1 for i in range(px)
                       if raster[3*i] + raster[3*i+1] + raster[3*i+2] > 60)
        ratio = nonblack / px
        log(f"desktop screenshot: non-black ratio {ratio:.2f}")
        return ratio > 0.25, ratio
    except Exception as e:
        log(f"WARNING: screenshot analysis failed: {type(e).__name__}")
        return False, 0.0

def publish_url_early():
    results_dir = os.environ.get("MINT_RESULTS_DIR", "hq-ai-results").strip()
    run_id = (os.environ.get("MINT_RUN_ID", "") or "").strip()
    if not run_id or not os.path.isfile(URL_FILE):
        log("WARNING: cannot publish noVNC URL early"); return
    jobdir = os.path.join(results_dir, "jobs", f"agy-mint-{ACCOUNT}-{run_id}")
    rel = os.path.join("jobs", f"agy-mint-{ACCOUNT}-{run_id}")
    try:
        os.makedirs(jobdir, exist_ok=True)
        shutil.copyfile(URL_FILE, os.path.join(jobdir, "novnc-url.txt"))
        if os.path.isfile(SHOT_FILE):
            shutil.copyfile(SHOT_FILE, os.path.join(jobdir, "desktop-shot.png"))
        for args in (["git", "config", "user.name", "github-actions[bot]"],
                     ["git", "config", "user.email",
                      "github-actions[bot]@users.noreply.github.com"],
                     ["git", "add", rel]):
            subprocess.run(args, cwd=results_dir, check=True, capture_output=True)
        if subprocess.run(["git", "diff", "--staged", "--quiet"],
                          cwd=results_dir).returncode == 0:
            log("noVNC URL already published"); return
        subprocess.run(["git", "commit", "-m",
                        f"agy-mint: {ACCOUNT} run {run_id} noVNC URL [skip ci]"],
                       cwd=results_dir, check=True, capture_output=True)
        for i in range(1, 6):
            subprocess.run(["git", "rebase", "--abort"], cwd=results_dir,
                           capture_output=True)
            pull = subprocess.run(["git", "pull", "--rebase", "-X", "theirs",
                                   "origin", "main"], cwd=results_dir,
                                  capture_output=True)
            push = subprocess.run(["git", "push", "origin", "HEAD:main"],
                                  cwd=results_dir, capture_output=True)
            if pull.returncode == 0 and push.returncode == 0:
                log("noVNC URL published early to private results repo"); return
            time.sleep(i * 2)
        log("WARNING: early noVNC URL publish failed")
    except Exception as e:
        log(f"WARNING: early publish failed: {type(e).__name__}")

def read_x_selection(selection):
    xclip = shutil.which("xclip")
    if not xclip:
        return ""
    env = dict(os.environ, DISPLAY=DISPLAY)
    try:
        out = subprocess.run([xclip, "-selection", selection, "-o"],
                             env=env, capture_output=True, timeout=5)
        return out.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return ""

def enter_code_in_terminal(code):
    """Focus the agy xterm and type the code + Enter. Code never logged."""
    xdotool = shutil.which("xdotool")
    if not xdotool:
        log("WARNING: xdotool missing; cannot auto-enter code")
        return False
    env = dict(os.environ, DISPLAY=DISPLAY)
    try:
        # Focus the visible login terminal by its window title.
        subprocess.run([xdotool, "search", "--name", "Antigravity login",
                        "windowactivate", "--sync", "windowfocus", "--sync"],
                       env=env, capture_output=True, timeout=10)
        time.sleep(0.5)
        subprocess.run([xdotool, "type", "--clearmodifiers", "--delay", "8",
                        "--", code],
                       env=env, capture_output=True, timeout=30, check=True)
        time.sleep(0.5)
        subprocess.run([xdotool, "key", "--clearmodifiers", "Return"],
                       env=env, capture_output=True, timeout=10, check=True)
        return True
    except Exception as e:
        log(f"WARNING: auto-enter failed: {type(e).__name__}")
        return False

def clear_x_clipboard():
    # Empty the clipboard so copying the same code again re-triggers.
    xclip = shutil.which("xclip")
    if not xclip:
        return
    env = dict(os.environ, DISPLAY=DISPLAY)
    try:
        subprocess.run([xclip, "-selection", "clipboard", "-i"],
                       input=b"", env=env, capture_output=True, timeout=5)
    except Exception:
        pass

def clipboard_watcher(stop):
    """Watch the X clipboard; when an authorization code is copied in
    the runner Chrome, enter it into the agy terminal automatically.
    The owner only logs in and clicks Copy once -- no paste needed.
    The code itself is never printed or logged."""
    if not shutil.which("xclip") or not shutil.which("xdotool"):
        log("WARNING: xclip/xdotool missing; clipboard watcher disabled")
        return
    log("clipboard watcher active (auto-enters the authorization code)")
    seen = set()
    while not stop.is_set():
        if os.path.isfile(TOKEN_SRC) and os.path.getsize(TOKEN_SRC) > 50:
            return
        for selection in ("clipboard", "primary"):
            value = read_x_selection(selection)
            if not value or not CODE_RE.match(value):
                continue
            digest = hashlib.sha256(value.encode()).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            log("authorization code detected in clipboard; entering it")
            if enter_code_in_terminal(value):
                log("authorization code entered into agy terminal")
                clear_x_clipboard()
            else:
                seen.discard(digest)
            value = ""
        stop.wait(1.5)


# --- Fully automatic OAuth using the sealed Gemini web session ---
def _cdp_ws():
    import websocket
    tabs=json.load(urllib.request.urlopen("http://127.0.0.1:9222/json/list",timeout=5))
    page=[t for t in tabs if t.get("type")=="page"][0]
    return websocket.create_connection(page["webSocketDebuggerUrl"],timeout=10)
class CDP:
    def __init__(self): self.ws=_cdp_ws(); self.i=0
    def call(self,method,params=None):
        self.i+=1; self.ws.send(json.dumps({"id":self.i,"method":method,"params":params or {}}))
        while True:
            m=json.loads(self.ws.recv())
            if m.get("id")==self.i: return m.get("result",{})
    def eval(self,expr):
        r=self.call("Runtime.evaluate",{"expression":expr,"returnByValue":True})
        return (r.get("result") or {}).get("value")
def inject_gemini_cookies():
    raw=os.environ.get("GEMINI_WEB_COOKIES","").strip()
    if not raw: log("no GEMINI_WEB_COOKIES env; manual login needed"); return False
    try: cookies=json.loads(raw)
    except Exception: log("GEMINI_WEB_COOKIES not JSON"); return False
    try:
        c=CDP(); c.call("Network.enable"); c.call("Page.enable")
        n=0
        for k,v in cookies.items():
            if not (isinstance(v,str) and v): continue
            if k.startswith("__Host-"):
                c.call("Network.setCookie",{"name":k,"value":v,"url":"https://accounts.google.com/","path":"/","secure":True})
                c.call("Network.setCookie",{"name":k,"value":v,"url":"https://www.google.com/","path":"/","secure":True})
            else:
                c.call("Network.setCookie",{"name":k,"value":v,"domain":".google.com","path":"/","secure":True})
            n+=1
        log(f"injected {n} google cookies into runner Chrome")
        c.call("Page.navigate",{"url":"https://gemini.google.com/"})
        time.sleep(8)
        c.call("Page.navigate",{"url":"https://myaccount.google.com/"})
        time.sleep(6)
        txt=c.eval("document.body?document.body.innerText.slice(0,500):''") or ""
        url=c.eval("location.href") or ""
        signed="accounts.google.com" not in url and "Sign in" not in txt[:200]
        log(f"google session check: url_host={url.split('/')[2] if '//' in url else '?'} signed_in_guess={signed}")
        return signed
    except Exception as e:
        log(f"cookie inject failed: {type(e).__name__}"); return False
def oauth_automation(stop):
    """Click through Google OAuth consent and extract the code from DOM."""
    seen=set()
    while not stop.is_set():
        if os.path.isfile(TOKEN_SRC) and os.path.getsize(TOKEN_SRC)>50: return
        try:
            c=CDP()
            url=c.eval("location.href") or ""
            if "accounts.google.com" not in url:
                # agy TUI menu needs Enter to choose Google OAuth
                env=dict(os.environ,DISPLAY=DISPLAY); xd=shutil.which("xdotool")
                if xd:
                    subprocess.run([xd,"search","--name","Antigravity login","windowactivate","--sync","key","Return"],env=env,capture_output=True,timeout=10)
            txt=c.eval("document.body?document.body.innerText:''") or ""
            m=re.search(r"4/[A-Za-z0-9._~-]{20,}",txt)
            if m and m.group(0) not in seen:
                seen.add(m.group(0)); log("authorization code found in page; entering it")
                enter_code_in_terminal(m.group(0)); stop.wait(5); continue
            clicked=c.eval("""(()=>{const want=['continue','allow','authorize','yes','ادامه','مجاز','تأیید','تایید'];
              const els=[...document.querySelectorAll('button,[role=button],input[type=submit]')];
              let clicked='';for(const e of els){const t=(e.innerText||e.value||'').trim().toLowerCase();
                if(t&&want.some(w=>t===w||t.startsWith(w))&&e.offsetParent!==null){e.click();clicked=t;break}}
              if(!clicked){const rows=[...document.querySelectorAll('[data-email],[data-identifier],li,div[role=link]')];
                for(const e of rows){const t=(e.innerText||'');if(t.includes('@')&&e.offsetParent!==null){e.click();return 'account-row'}}}
              return clicked})()""")
            if clicked: log(f"oauth automation clicked: {clicked[:30]}")
        except Exception:
            pass
        stop.wait(3)

def diagnostics(stop):
    """Publish screenshot + page state (no codes/secrets) every 45s."""
    while not stop.is_set():
        stop.wait(45)
        try:
            screenshot_ok()
            state=""
            try:
                c=CDP(); url=c.eval("location.href") or ""
                title=c.eval("document.title") or ""
                txt=(c.eval("document.body?document.body.innerText.slice(0,800):''") or "")
                txt=re.sub(r"4/[A-Za-z0-9._~-]{20,}","[CODE]",txt)
                txt=re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+","[EMAIL]",txt)
                state=f"url={url[:160]}\ntitle={title[:120]}\n{txt}"
            except Exception as e: state=f"cdp err {type(e).__name__}"
            results_dir=os.environ.get("MINT_RESULTS_DIR","hq-ai-results")
            run_id=os.environ.get("MINT_RUN_ID","")
            jobdir=os.path.join(results_dir,"jobs",f"agy-mint-{ACCOUNT}-{run_id}")
            os.makedirs(jobdir,exist_ok=True)
            open(os.path.join(jobdir,"state.txt"),"w").write(state)
            if os.path.isfile(SHOT_FILE): shutil.copyfile(SHOT_FILE,os.path.join(jobdir,"desktop-shot.png"))
            rel=os.path.join("jobs",f"agy-mint-{ACCOUNT}-{run_id}")
            for args in (["git","add",rel],["git","commit","-m",f"agy-mint diag {run_id} [skip ci]"]):
                subprocess.run(args,cwd=results_dir,capture_output=True)
            subprocess.run(["git","pull","--rebase","-X","theirs","origin","main"],cwd=results_dir,capture_output=True)
            subprocess.run(["git","push","origin","HEAD:main"],cwd=results_dir,capture_output=True)
            log("diagnostics published")
        except Exception as e: log(f"diag failed {type(e).__name__}")

def main():
    if os.path.exists(TOKEN_SRC):
        os.remove(TOKEN_SRC)  # never seal a pre-existing token
    start_desktop()
    # Chrome first, visibly, so the owner never lands on a black screen.
    start_chrome("about:blank")
    inject_gemini_cookies()
    # Browser wrapper: anything agy opens goes into the visible Chrome.
    with open("/tmp/browser-open.sh", "w") as f:
        f.write("#!/bin/sh\n"
                "export DISPLAY=" + DISPLAY + "\n"
                "exec google-chrome --no-sandbox --disable-dev-shm-usage "
                "--disable-gpu --user-data-dir=/tmp/chrome-profile \"$@\"\n")
    os.chmod("/tmp/browser-open.sh", 0o755)
    agy = shutil.which("agy") or "/tmp/agy-bin/agy"
    # agy has no auth/login subcommand (verified on desktop 2026-12-15:
    # 'unexpected argument "auth"'); first interactive run prompts sign-in.
    attempts = [[agy], [agy, "-i"]]
    proc = None
    for i, argv in enumerate(attempts):
        log(f"starting agy login attempt {i+1}")
        # Visible terminal so the owner can answer prompts; output also
        # tee'd to a file for OAuth-URL capture (never printed to log).
        # Exit code goes to a marker file: the xterm sleep would otherwise
        # mask agy having exited.
        # script(1) gives agy a real PTY (its TUI needs one) while still
        # capturing output for OAuth-URL detection.
        inner = f"script -q -e -c '{' '.join(argv)}' /tmp/agy-login-{i}.log; " \
                f"echo $? > /tmp/agy-exit-{i}.txt; " \
                "echo; echo 'agy exited; window stays open'; sleep 3600"
        if shutil.which("xterm"):
            proc = run_bg(["xterm", "-geometry", "110x28+10+430",
                           "-title", "Antigravity login", "-e",
                           "bash", "-lc", inner],
                          f"/tmp/xterm-{i}.log",
                          {"DISPLAY": DISPLAY, "BROWSER": "/tmp/browser-open.sh"})
        else:
            proc = run_bg(argv, f"/tmp/agy-login-{i}.log",
                          {"DISPLAY": DISPLAY, "BROWSER": "/tmp/browser-open.sh"})
        # Watch for the OAuth URL / token for up to 45s.
        m = None
        end = time.time() + 45
        while time.time() < end:
            if os.path.isfile(TOKEN_SRC): break
            try:
                m = OAUTH_RE.search(open(f"/tmp/agy-login-{i}.log",
                                         errors="replace").read())
            except OSError:
                m = None
            if m: break
            if os.path.isfile(f"/tmp/agy-exit-{i}.txt"): break
            time.sleep(2)
        if os.path.isfile(TOKEN_SRC): break
        if m:
            open_in_chrome(m.group(0)); break
        if not os.path.isfile(f"/tmp/agy-exit-{i}.txt") and proc.poll() is None:
            log("agy still running (terminal/browser on desktop); polling")
            break
        log(f"attempt {i+1} exited; trying next")
    # Auto-enter the authorization code when the owner copies it in
    # Chrome -- pasting through noVNC with a touchpad proved unreliable.
    stop_watcher = threading.Event()
    threading.Thread(target=clipboard_watcher, args=(stop_watcher,),
                     daemon=True).start()
    threading.Thread(target=oauth_automation, args=(stop_watcher,),
                     daemon=True).start()
    threading.Thread(target=diagnostics, args=(stop_watcher,),
                     daemon=True).start()
    # Verify the desktop really shows something before handing out the link.
    time.sleep(5)
    ok, _ratio = screenshot_ok()
    if not ok:
        log("desktop looks black; relaunching Chrome and re-checking")
        start_chrome("about:blank")
        time.sleep(5)
        ok, _ratio = screenshot_ok()
    log("desktop verified visible" if ok else
        "WARNING: desktop still looks black in screenshot")
    publish_url_early()
    end = time.time() + POLL_SECS
    while time.time() < end:
        if os.path.isfile(TOKEN_SRC) and os.path.getsize(TOKEN_SRC) > 50:
            time.sleep(3)  # let agy finish writing
            shutil.copyfile(TOKEN_SRC, f"/tmp/agy-token-{ACCOUNT}.json")
            os.chmod(f"/tmp/agy-token-{ACCOUNT}.json", 0o600)
            if os.path.isfile(INSTALL_SRC):
                shutil.copyfile(INSTALL_SRC, f"/tmp/agy-install-{ACCOUNT}.txt")
            log("Antigravity OAuth token captured for sealing")
            return
        time.sleep(5)
    fail("timed out waiting for Antigravity login; secret untouched")

if __name__ == "__main__":
    main()
