"""Live probe of calcpad-mu.vercel.app: auth, link hygiene, model search, real media playback.

Usage: python C:/hermes/home/skills/calcpad-media-pipeline/scripts/verify_live.py [base_url]

Stdlib only. The PIN is read from repo\\.env.example (VAULT_PIN) or repo\\.env.local and is
never printed. Prints one line per assertion; exit code 1 when any assertion fails.
"""
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "https://calcpad-mu.vercel.app"
ENV_FILES = (
    r"C:\hermes\calcpad\repo\.env.local",
    r"C:\hermes\calcpad\repo\.env.example",
)
BUCKET_HOST = re.compile(r"^[a-z0-9-]+\.[a-z0-9]+\.r2\.cloudflarestorage\.com$")
LEGACY = re.compile(r"\.(url|thumbnailUrl|domain|siteName|sourceUrl|pageUrl)$")

failures = []


def ok(cond, label, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        failures.append(label)


def read_pin():
    for path in ENV_FILES:
        try:
            for line in open(path, encoding="utf-8", errors="replace"):
                if line.strip().startswith("VAULT_PIN="):
                    value = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if value:
                        return value
        except OSError:
            continue
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


opener = urllib.request.build_opener(NoRedirect)


def req(path, method="GET", body=None, cookie=None, headers=None):
    hdr = {"Accept": "*/*"}
    if body is not None:
        hdr["Content-Type"] = "application/json"
    if cookie:
        hdr["Cookie"] = cookie
    if headers:
        hdr.update(headers)
    url = path if path.startswith("http") else BASE + path
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=hdr, method=method)
    try:
        response = opener.open(request, timeout=60)
        return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def walk_strings(node, path=""):
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from walk_strings(value, path + "." + str(key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from walk_strings(value, path + "[" + str(index) + "]")


pin = read_pin()
if not pin:
    ok(False, "VAULT_PIN readable from .env.example/.env.local")
    sys.exit(1)

status, headers, _ = req("/api/auth/unlock", "POST", {"pin": pin})
ok(status == 200, "POST /api/auth/unlock 200", str(status))
cookie = next((v.split(";")[0] for k, v in headers.items() if k.lower() == "set-cookie"), "")
ok(cookie.startswith("cpad="), "cpad session cookie set")

status, _, body = req("/api/items", cookie=cookie)
payload = json.loads(body) if status == 200 else {}
items = payload.get("items") or []
creators = payload.get("creators") or []
ok(status == 200 and bool(items), "GET /api/items", "%s items, %s creators" % (len(items), len(creators)))
leaks = [(p, v[:60]) for p, v in walk_strings(payload) if v.startswith("http://") or v.startswith("https://")]
ok(not leaks, "no http(s) string in /api/items", str(len(leaks)))
legacy = [p for p, _ in walk_strings(payload) if LEGACY.search(p)]
ok(not legacy, "no legacy link fields", str(len(legacy)))

videos = [i for i in items if i.get("mediaStatus") == "ready" and i.get("r2VideoKey")]
photos = [i for i in items if i.get("mediaStatus") == "ready" and i.get("r2ThumbKey")]
ok(bool(videos), "playable videos listed", str(len(videos)))
ok(bool(photos), "photos with a picture key", str(len(photos)))

models = sorted({i.get("model") for i in items if i.get("model")})
status, _, body = req("/api/models", cookie=cookie)
unfiltered = json.loads(body) if status == 200 else {}
ok(status == 200, "GET /api/models", str((unfiltered.get("totals") or {}).get("models")) + " models")
if models:
    token = urllib.parse.quote(models[0].split()[0][:6])
    status, _, body = req("/api/models?search=" + token, cookie=cookie)
    found = json.loads(body) if status == 200 else {}
    hits = found.get("models") or []
    ok(status == 200 and bool(hits), "GET /api/models?search=" + token, str(len(hits)) + " hit(s)")

if videos:
    vid = videos[0]
    status, _, body = req("/api/media/%s/stream?format=json" % vid["id"], cookie=cookie)
    info = json.loads(body) if status == 200 else {}
    url = info.get("url") or ""
    same_origin = url.startswith("/")
    ok(status == 200 and bool(url), "stream?format=json", "same-origin" if same_origin else url[:40])
    if same_origin:
        status, headers, chunk = req(url, cookie=cookie, headers={"Range": "bytes=0-1023"})
        ok(status in (200, 206), "ranged stream GET", "%s %s %s B" % (status, headers.get("Content-Type"), len(chunk)))
        ok(str(headers.get("Accept-Ranges", "")).lower() == "bytes", "stream advertises byte ranges")

if photos:
    photo = photos[0]
    status, headers, _ = req("/api/media/%s/thumb" % photo["id"], cookie=cookie)
    location = headers.get("Location") or headers.get("location") or ""
    host = (urllib.parse.urlparse(location).hostname or "") if location else ""
    if status in (301, 302, 307, 308) and BUCKET_HOST.match(host):
        final_status, final_headers, blob = req(location)
        ok(final_status == 200 and "image" in str(final_headers.get("Content-Type", "")),
           "photo thumb follows to our bucket", "%s %s %s B" % (final_status, final_headers.get("Content-Type"), len(blob)))
    else:
        ok(status == 200, "photo thumb inline", str(status) + " host=" + host)

status, _, html = req("/")
html_text = html.decode("utf-8", "replace")
chunks = sorted(set(re.findall(r"/_next/static/chunks/[^\"']+\.js", html_text)))
ok(bool(chunks), "page references chunks", str(len(chunks)))
bad = {"window.open": 0, 'target:"_blank"': 0, "leakgallery": 0}
for chunk in chunks:
    _, _, js = req(chunk)
    text = js.decode("utf-8", "replace")
    for key in bad:
        bad[key] += text.count(key)
ok(not any(bad.values()), "live bundles carry no external-open code", json.dumps(bad))

print("\n%d failure(s)" % len(failures))
sys.exit(1 if failures else 0)
