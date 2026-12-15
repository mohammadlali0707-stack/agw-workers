#!/usr/bin/env python3
"""One-time ACC5 Google Drive setup for the Maktabkhooneh pipeline.

Runs ONLY inside GitHub Actions in agw-workers, where the existing
YouTube OAuth client secrets already live. Mohammad authorizes the
ACC5 account once (scope drive.file only) in Muse's browser and pastes
the single-use authorization code into the workflow_dispatch form.
This script then, without printing any credential or token:

  1. exchanges the code for access + refresh tokens (client secret
     never leaves GitHub Secrets),
  2. verifies the Drive account quota (ACC5 is the 5 TB account),
  3. finds/creates the private archive root folder (app-created, as
     required by the drive.file scope),
  4. uploads + deletes a tiny private test file to prove write access,
  5. writes ACC5_DRIVE_CLIENT_ID / ACC5_DRIVE_CLIENT_SECRET /
     ACC5_DRIVE_REFRESH_TOKEN / ACC5_DRIVE_FOLDER_ID directly into the
     private maktabkhooneh-notes-pipeline repo secrets (sealed-box
     encrypted via the GitHub API), and verifies the names exist.

Env: AUTH_CODE, YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, ACC6_PAT,
     ROOT_FOLDER_NAME (optional).
"""
import base64, json, os, sys, urllib.error, urllib.parse, urllib.request

TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
REDIRECT_URI = "https://developers.google.com/oauthplayground"
PIPELINE_REPO = "mohammadlali0707-stack/maktabkhooneh-notes-pipeline"
GH = "https://api.github.com"

def fail(code, msg):
    print(msg, file=sys.stderr)
    sys.exit(code)

def http(method, url, headers=None, data=None):
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"raw": raw[:300].decode("utf-8", "replace")}
        return e.code, body

def drive_call(method, url, token, body=None):
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    status, resp = http(method, url, headers, data)
    if status >= 400:
        blob = json.dumps(resp)
        if "SERVICE_DISABLED" in blob or "accessNotConfigured" in blob:
            fail(6, "DRIVE_API_DISABLED: Google Drive API در پروژه‌ی "
                    "0707 فعال نیست. در کنسول گوگل (حساب اصلی) Drive API "
                    "را فعال کن و دوباره اجرا کن: "
                    "https://console.cloud.google.com/apis/library/"
                    "drive.googleapis.com")
        fail(6, f"DRIVE_API_ERROR status={status} "
                f"error={resp.get('error', {}).get('message', '')[:200]}")
    return resp

def gh_call(method, path, pat, body=None):
    headers = {"Authorization": f"Bearer {pat}",
               "Accept": "application/vnd.github+json"}
    data = json.dumps(body).encode() if body is not None else None
    if data:
        headers["Content-Type"] = "application/json"
    status, resp = http(method, GH + path, headers, data)
    if status >= 400:
        fail(7, f"GITHUB_API_ERROR {method} {path} status={status} "
                f"message={resp.get('message', '')[:200]}")
    return resp

def set_secret(pat, name, value, pubkey):
    from nacl import encoding, public
    pk = public.PublicKey(pubkey["key"].encode(), encoding.Base64Encoder())
    sealed = public.SealedBox(pk).encrypt(value.encode())
    gh_call("PUT", f"/repos/{PIPELINE_REPO}/actions/secrets/{name}", pat, {
        "encrypted_value": base64.b64encode(sealed).decode(),
        "key_id": pubkey["key_id"]})
    print(f"secret written: {name}")

def main():
    code = os.environ.get("AUTH_CODE", "").strip()
    client_id = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    pat = os.environ.get("ACC6_PAT", "").strip()
    root_name = os.environ.get("ROOT_FOLDER_NAME", "").strip() \
        or "Maktabkhooneh Archive"
    if not code:
        fail(2, "AUTH_CODE_MISSING: کد رضایت ACC5 لازم است.")
    if not client_id or not client_secret:
        fail(2, "CLIENT_SECRETS_MISSING: YOUTUBE_CLIENT_ID/SECRET در "
                "agw-workers تنظیم نیست.")
    if not pat:
        fail(2, "ACC6_PAT_MISSING: برای نوشتن secret در ریپوی پایپلاین "
                "لازم است.")
    # Mask the single-use code in logs as well.
    print(f"::add-mask::{code}")

    form = urllib.parse.urlencode({
        "code": code, "client_id": client_id,
        "client_secret": client_secret, "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code"}).encode()
    status, tok = http("POST", TOKEN_URL,
                       {"Content-Type": "application/x-www-form-urlencoded"},
                       form)
    if status != 200 or "access_token" not in tok:
        fail(3, "TOKEN_EXCHANGE_FAILED: "
                f"status={status} error={tok.get('error', '')} "
                f"{tok.get('error_description', '')[:160]} — کد یک‌بارمصرف "
                "است؛ رضایت را دوباره بگیر و کد تازه بده.")
    if "drive.file" not in tok.get("scope", ""):
        fail(3, f"SCOPE_MISMATCH: scope برگشتی drive.file نیست: "
                f"{tok.get('scope', '')}")
    refresh = tok.get("refresh_token", "")
    if not refresh:
        fail(3, "NO_REFRESH_TOKEN: لینک رضایت باید access_type=offline و "
                "prompt=consent داشته باشد؛ دوباره رضایت بگیر.")
    print(f"::add-mask::{refresh}")
    print("::add-mask::" + tok["access_token"])
    access = tok["access_token"]
    print("token exchange ok (drive.file)")

    about = drive_call("GET", f"{DRIVE}/about?fields="
                       "user(emailAddress),storageQuota(limit,usage)",
                       access)
    email = about.get("user", {}).get("emailAddress", "")
    limit = int(about.get("storageQuota", {}).get("limit", 0) or 0)
    masked = (email[:2] + "***@" + email.split("@")[-1]) if "@" in email \
        else "?"
    print(f"drive account: {masked} quota_limit_gb={limit / 1e9:.0f}")
    if limit and limit < 1_000_000_000_000:
        print("WARNING_QUOTA_SMALL: این حساب کمتر از ۱ ترابایت است؛ "
              "احتمالاً ACC5 (۵ ترابایت) نیست. ادامه نمی‌دهم.",
              file=sys.stderr)
        fail(4, "WRONG_ACCOUNT_QUOTA: با حساب ACC5 رضایت بده.")

    q = (f"name = '{root_name.replace(chr(39), chr(92) + chr(39))}' and "
         "'root' in parents and mimeType = "
         "'application/vnd.google-apps.folder' and trashed = false")
    found = drive_call("GET", f"{DRIVE}/files?" + urllib.parse.urlencode(
        {"q": q, "fields": "files(id,name)"}), access).get("files", [])
    if found:
        root_id = found[0]["id"]
        print(f"archive root exists: {root_name}")
    else:
        root_id = drive_call("POST", f"{DRIVE}/files", access, {
            "name": root_name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": ["root"]})["id"]
        print(f"archive root created: {root_name} (private)")

    # Prove private write access with a tiny test file, then delete it.
    boundary = "----acc5setup"
    meta = json.dumps({"name": "acc5-setup-test.txt",
                       "parents": [root_id]})
    payload = (f"--{boundary}\r\nContent-Type: application/json\r\n\r\n"
               f"{meta}\r\n--{boundary}\r\nContent-Type: text/plain\r\n\r\n"
               "maktabkhooneh pipeline drive setup test\n"
               f"\r\n--{boundary}--\r\n").encode()
    status, up = http("POST", f"{UPLOAD}/files?uploadType=multipart",
                      {"Authorization": f"Bearer {access}",
                       "Content-Type":
                           f"multipart/related; boundary={boundary}"},
                      payload)
    if status not in (200, 201) or "id" not in up:
        fail(5, f"TEST_UPLOAD_FAILED status={status}")
    drive_call("DELETE", f"{DRIVE}/files/{up['id']}", access)
    print("private test upload + delete ok")

    pubkey = gh_call("GET", f"/repos/{PIPELINE_REPO}/actions/secrets/"
                     "public-key", pat)
    set_secret(pat, "ACC5_DRIVE_CLIENT_ID", client_id, pubkey)
    set_secret(pat, "ACC5_DRIVE_CLIENT_SECRET", client_secret, pubkey)
    set_secret(pat, "ACC5_DRIVE_REFRESH_TOKEN", refresh, pubkey)
    set_secret(pat, "ACC5_DRIVE_FOLDER_ID", root_id, pubkey)

    names = [s["name"] for s in gh_call(
        "GET", f"/repos/{PIPELINE_REPO}/actions/secrets?per_page=100",
        pat).get("secrets", [])]
    need = ["ACC5_DRIVE_CLIENT_ID", "ACC5_DRIVE_CLIENT_SECRET",
            "ACC5_DRIVE_REFRESH_TOKEN", "ACC5_DRIVE_FOLDER_ID"]
    missing = [n for n in need if n not in names]
    if missing:
        fail(7, f"SECRETS_NOT_VERIFIED missing={missing}")
    print("DRIVE_ACC5_SETUP_OK: هر چهار secret در ریپوی پایپلاین "
          "ثبت و تأیید شدند؛ پوشه‌ی آرشیو خصوصی آماده است.")

if __name__ == "__main__":
    main()
