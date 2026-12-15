#!/usr/bin/env python3
"""Mint a fresh Antigravity OAuth token inside a GitHub runner.

Desktop pattern mirrors tools/gemini_mint.py: Xvfb + x11vnc + noVNC +
cloudflared; the live noVNC URL is NEVER printed (public repo logs), it is
published early to the PRIVATE hq-ai-results repo. The owner logs in with
the target Google account himself in the runner browser. agy CLI is
started headfully; its OAuth URL (captured to a file, never logged) is
opened in Chrome on the desktop if agy does not open a browser itself.
Polls for ~/.gemini/antigravity-cli/antigravity-oauth-token, then copies
token + installation_id to /tmp for the workflow to seal as secrets
AGW_TOKEN_ACC<idx> (base64) and AGW_INSTALL_ID_ACC<idx>. Values are
never printed; temp files are shredded by the workflow.
"""
import os, re, shutil, socket, subprocess, sys, tarfile, time, urllib.request

ACCOUNT = os.environ.get("MINT_ACCOUNT", "acc5")
POLL_SECS = int(os.environ.get("MINT_POLL_SECS", "2400") or "2400")
DISPLAY = ":99"
URL_FILE = "/tmp/novnc-url.txt"
TOKEN_SRC = os.path.expanduser("~/.gemini/antigravity-cli/antigravity-oauth-token")
INSTALL_SRC = os.path.expanduser("~/.gemini/antigravity-cli/installation_id")
NOVNC_RE = re.compile(r"https://[A-Za-z0-9-]+\.trycloudflare\.com")
OAUTH_RE = re.compile(r"https://accounts\.google\.com/[^\s\"'<>]+")
PROCS, LOG_FILES = [], []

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

def open_in_chrome(url):
    env = {"DISPLAY": DISPLAY}
    proxy = os.environ.get("GWEB_PROXY", "").strip()
    args = ["google-chrome", "--no-first-run", "--no-default-browser-check",
            "--disable-dev-shm-usage", "--user-data-dir=/tmp/chrome-profile"]
    if proxy: args.append(f"--proxy-server={proxy}")
    args.append(url)
    run_bg(args, "/tmp/chrome.log", env)
    log("OAuth page opened in runner Chrome")

def main():
    if os.path.exists(TOKEN_SRC):
        os.remove(TOKEN_SRC)  # never seal a pre-existing token
    start_desktop()
    publish_url_early()
    # Start agy login attempts in a visible terminal on the desktop so the
    # owner can also interact with prompts. Output goes to a file only.
    agy = shutil.which("agy") or "/tmp/agy-bin/agy"
    attempts = [[agy, "auth", "login"], [agy, "login"], [agy]]
    proc = None
    for i, argv in enumerate(attempts):
        log(f"starting agy login attempt {i+1}")
        proc = run_bg(argv, f"/tmp/agy-login-{i}.log",
                      {"DISPLAY": DISPLAY, "BROWSER": "google-chrome"})
        time.sleep(20)
        if os.path.isfile(TOKEN_SRC): break
        # If it printed an OAuth URL, open it in Chrome ourselves.
        try:
            m = OAUTH_RE.search(open(f"/tmp/agy-login-{i}.log",
                                     errors="replace").read())
        except OSError:
            m = None
        if m:
            open_in_chrome(m.group(0)); break
        if proc.poll() is None:
            log("agy still running (browser may have opened); polling")
            break
        log(f"attempt {i+1} exited rc={proc.returncode}; trying next")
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
