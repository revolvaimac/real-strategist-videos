#!/usr/bin/env python3
"""Nightly cloud poster for The Real Strategist.

Finds new videos on the YouTube channel and posts each one to
X (through Buffer) and Substack. Runs on GitHub Actions, so no Mac
or browser is needed. State lives in posted.json; the result of the
last run is written to last_run.json.

Env: BUFFER_KEY, SUBSTACK_SID (cookie value), GITHUB_TOKEN, DRY_RUN=1
"""
import html, json, os, re, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone

CHANNEL = "UCjKYJHwmB4qgFKexMEnLuyQ"
REPO = "revolvaimac/real-strategist-videos"
REL = f"https://github.com/{REPO}/releases/download/v1/"
ORG = "6b2095ffe17bb87b757fd658"
X_CH = "6b2096cfb77058c040c82a68"
PUB = "https://realstrategist.substack.com"
BYLINE = 580365559
AI = "Edited and enhanced by AI."
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
DRY = os.environ.get("DRY_RUN") == "1"
HERE = os.path.dirname(os.path.abspath(__file__))
try:
    FILE_MAP = json.load(open(os.path.join(HERE, "file_map.json")))
except FileNotFoundError:
    FILE_MAP = {}


def http(url, data=None, headers=None, method=None):
    h = {"User-Agent": UA}
    h.update(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, body, h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


# ---------- YouTube ----------
def videos():
    for i in range(6):
        s, x = http(f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL}")
        if s == 200:
            break
        time.sleep(20 * (i + 1))
    if s != 200:
        raise RuntimeError(f"YouTube feed {s}")
    out = []
    for e in x.split("<entry>")[1:]:
        g = lambda p: html.unescape(re.search(p, e, re.S).group(1)) if re.search(p, e, re.S) else ""
        out.append({
            "id": g(r"<yt:videoId>(.*?)</yt:videoId>"),
            "title": g(r"<title>(.*?)</title>"),
            "published": g(r"<published>(.*?)</published>"),
            "desc": g(r"<media:description>(.*?)</media:description>"),
        })
    return sorted(out, key=lambda v: v["published"])


def clean_title(t):
    t = re.sub(r"#\w+", "", t)
    t = re.sub(r"\|.*$", "", t)
    t = re.sub(r"\(.*?\)", "", t)
    return re.sub(r"\s+", " ", t).strip()


def toks(s):
    return set(re.findall(r"[a-z0-9]+", s.lower().replace(",", " ").replace("$", " ")))


def match_file(title, assets):
    t = toks(clean_title(title))
    scored = []
    for a in assets:
        f = toks(a[:-4].replace("-", " "))
        if not f:
            continue
        scored.append((len(t & f) / len(t | f), a))
    scored.sort(reverse=True)
    if not scored:
        return None, 0
    best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0
    if best[0] >= 0.5 and best[0] - second >= 0.1:
        return best[1], round(best[0], 2)
    return None, round(best[0], 2)


def release_assets():
    hdr = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        hdr["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    s, x = http(f"https://api.github.com/repos/{REPO}/releases/tags/v1", headers=hdr)
    if s != 200:
        raise RuntimeError(f"GitHub release {s}")
    rid = json.loads(x)["id"]
    names = []
    for page in range(1, 20):
        s, x = http(f"https://api.github.com/repos/{REPO}/releases/{rid}/assets?per_page=100&page={page}", headers=hdr)
        got = json.loads(x) if s == 200 else []
        names += [a["name"] for a in got if a["name"].endswith(".mp4")]
        if len(got) < 100:
            break
    return names


# ---------- caption ----------
def caption_parts(desc):
    lines = [l.strip() for l in desc.split("\n")]
    tags = " ".join(w for l in lines for w in l.split() if w.startswith("#"))
    body = [l for l in lines if l and not l.startswith("#") and l != AI
            and not l.lower().startswith("follow for the next move")]
    return body, tags


def x_text(desc, title):
    body, tags = caption_parts(desc)
    if not body:
        body = [clean_title(title)]
    paras = list(body)
    while True:
        t = "\n\n".join(paras + [AI] + ([tags] if tags else []))
        if len(t) <= 280 or len(paras) <= 1:
            break
        paras = paras[:-1]
    if len(t) > 280:
        t = t[:277] + "..."
    return t


# ---------- X via Buffer ----------
def buffer(q, v=None):
    s, x = http("https://api.buffer.com", {"query": q, "variables": v or {}},
                {"Authorization": "Bearer " + os.environ["BUFFER_KEY"]})
    d = json.loads(x)
    if s != 200 or d.get("errors"):
        raise RuntimeError(f"Buffer {s}: {x[:300]}")
    return d["data"]


def buffer_upload(fn):
    s, x = http("https://uploads.buffer.com/uploads/url",
                {"url": REL + fn, "metadata": {"name": fn, "organizationId": ORG}},
                {"Authorization": "Bearer " + os.environ["BUFFER_KEY"], "Prefer": "wait=60"})
    if s >= 300:
        raise RuntimeError(f"Buffer upload {s}: {x[:300]}")
    a0 = json.loads(x)
    aid = a0["id"]
    if a0.get("status") == "ready":
        return aid
    q = "query($i:AssetsInput!){assets(input:$i){edges{node{id status}}}}"
    for _ in range(60):
        time.sleep(5)
        e = buffer(q, {"i": {"organizationId": ORG, "ids": [aid]}})["assets"]["edges"]
        st = e[0]["node"]["status"] if e else "?"
        if st == "ready":
            return aid
        if st in ("failed", "error"):
            raise RuntimeError("Buffer asset failed")
    raise RuntimeError("Buffer asset not ready after 5 min")


def post_x(fn, text):
    aid = buffer_upload(fn)
    if DRY:
        return {"dry_run": True, "asset": aid}
    q = """mutation($i:CreatePostInput!){createPost(input:$i){
      ... on PostActionSuccess{post{id status}} ... on MutationError{message}}}"""
    d = buffer(q, {"i": {"text": text, "channelId": X_CH, "schedulingType": "automatic",
                         "mode": "shareNow", "assets": [{"video": {"id": aid}}]}})["createPost"]
    if "post" not in d:
        raise RuntimeError("Buffer createPost: " + json.dumps(d))
    pid = d["post"]["id"]
    for _ in range(24):
        time.sleep(5)
        p = buffer('query($i:PostInput!){post(input:$i){status externalLink error{message}}}',
                   {"i": {"id": pid}})["post"]
        if p.get("externalLink"):
            return {"buffer_id": pid, "url": p["externalLink"]}
        if p.get("error"):
            raise RuntimeError("X post error: " + p["error"]["message"])
    return {"buffer_id": pid, "url": None, "note": "sent to Buffer, link not back yet"}


# ---------- Substack ----------
SID = None


def sid_variants():
    import urllib.parse
    raw = os.environ.get("SUBSTACK_SID", "").strip().strip('"').strip("'")
    if raw.lower().startswith("substack.sid="):
        raw = raw.split("=", 1)[1]
    vs = [raw, urllib.parse.unquote(raw), urllib.parse.quote(raw, safe="")]
    return [v for i, v in enumerate(vs) if v and v not in vs[:i]]


def sub(path, data=None):
    return http(PUB + path, data, {"Cookie": "substack.sid=" + SID,
                                   "Origin": PUB, "Referer": PUB + "/publish/post"})


def sentence_case(t):
    return t[:1] + t[1:] if t.isupper() else t


def post_substack(v):
    body, _ = caption_parts(v["desc"])
    P = lambda s: {"type": "paragraph", "content": [{"type": "text", "text": s}]}
    content = [{"type": "youtube2", "attrs": {"videoId": v["id"], "startTime": None, "endTime": None}}]
    content += [P(b) for b in body]
    content += [{"type": "horizontal_rule"},
                {"type": "paragraph", "content": [
                    {"type": "text", "text": "Subscribe and you'll get the full first chapter of "},
                    {"type": "text", "text": "Checkmate", "marks": [{"type": "em"}]},
                    {"type": "text", "text": ', "Thinking Five Moves Ahead," free in your welcome email. A new move goes up every day.'}]},
                {"type": "paragraph", "content": [{"type": "text", "text": AI, "marks": [{"type": "em"}]}]}]
    doc = {"type": "doc", "content": content}
    title = clean_title(v["title"])
    s, x = sub("/api/v1/drafts", {"draft_title": title, "draft_subtitle": body[-1] if len(body) > 1 else "",
                                  "draft_body": json.dumps(doc), "type": "newsletter", "audience": "everyone",
                                  "draft_bylines": [{"id": BYLINE, "is_guest": False}]})
    if s >= 300:
        raise RuntimeError(f"Substack draft {s}: {x[:200]}")
    did = json.loads(x)["id"]
    if DRY:
        sub_delete(did)
        return {"dry_run": True, "draft": did}
    s, x = sub(f"/api/v1/drafts/{did}/publish", {"send": True, "share_automatically": False})
    if s >= 300:
        raise RuntimeError(f"Substack publish {s}: {x[:200]}")
    slug = json.loads(x).get("slug")
    return {"url": f"{PUB}/p/{slug}"}


def sub_delete(did):
    http(PUB + f"/api/v1/drafts/{did}", None,
         {"Cookie": "substack.sid=" + SID, "Origin": PUB}, method="DELETE")


def substack_ok():
    global SID
    vs = sid_variants()
    if not vs:
        return "no SUBSTACK_SID secret"
    info = []
    for v in vs:
        SID = v
        s, x = sub("/api/v1/drafts?offset=0&limit=1")
        if s == 200:
            return None
        info.append(f"{s} {x[:60]!r}")
    print(f"SUBSTACK_SID length {len(vs[0])}, starts {vs[0][:4]!r}; tries: {info}")
    return f"Substack sign-in not accepted (HTTP {s})"


# ---------- main ----------
def main():
    state_p = os.path.join(HERE, "posted.json")
    state = json.load(open(state_p))
    since = state.get("since", "2026-12-11")
    run = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "dry_run": DRY, "items": [], "problems": []}
    vids = [v for v in videos() if v["published"] >= since]
    new_x = [v for v in vids if v["id"] not in state["x"]]
    new_s = [v for v in vids if v["id"] not in state["substack"]]
    if DRY and not new_x and not new_s and vids:
        new_x = new_s = [vids[-1]]  # exercise the full path on the latest video
    assets = release_assets() if new_x else []
    # Substack sits behind a Cloudflare bot check that blocks cloud servers,
    # so Substack posts are left for the 8 PM check to publish from the Mac.
    s_err = "handled from the Mac" if new_s else None
    run["substack_pending"] = [{"video": v["id"], "title": v["title"], "desc": v["desc"]} for v in new_s]
    for v in sorted({v["id"]: v for v in new_x + new_s}.values(), key=lambda v: v["published"]):
        item = {"video": v["id"], "title": v["title"]}
        if v in new_x:
            fn, score = match_file(v["title"], assets)
            for key, f in FILE_MAP.items():  # videos whose title doesn't match a file name
                if key in v["desc"] and f in assets:
                    fn, score = f, "caption"
            item["file"], item["match"] = fn, score
            if not fn:
                item["x"] = "skipped: no release file clearly matches"
                run["problems"].append(f"X skipped '{v['title']}': no matching file")
            else:
                try:
                    item["x"] = post_x(fn, x_text(v["desc"], v["title"]))
                    if not DRY:
                        state["x"].append(v["id"])
                except Exception as e:
                    item["x"] = f"failed: {e}"
                    run["problems"].append(f"X failed '{v['title']}': {e}")
        if v in new_s and not s_err:
            try:
                item["substack"] = post_substack(v)
                if not DRY:
                    state["substack"].append(v["id"])
            except Exception as e:
                item["substack"] = f"failed: {e}"
                run["problems"].append(f"Substack failed '{v['title']}': {e}")
        run["items"].append(item)
    json.dump(state, open(state_p, "w"), indent=1)
    json.dump(run, open(os.path.join(HERE, "last_run.json"), "w"), indent=1)
    print(json.dumps(run, indent=1))
    sm = os.environ.get("GITHUB_STEP_SUMMARY")
    if sm:
        open(sm, "a").write("```json\n" + json.dumps(run, indent=1) + "\n```\n")
    return 1 if run["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
