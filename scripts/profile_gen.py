#!/usr/bin/env python3
"""Profile generator for github.com/X-Xer0/X-Xer0.

Fetches public data (AniList, GitHub contributions, Minecraft render),
falls back to the last-good cache in data/ on any failure, and renders
Catppuccin Mocha (dark) / Latte (light) SVG cards with SMIL animation
into assets/. Run locally (uses `gh auth token` if no env token) or from
the scheduled GitHub Action with GITHUB_TOKEN. Stdlib + optional Pillow.
"""
import base64
import hashlib
import io
import json
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
DATA = ROOT / "data"
CONFIG_PATH = ROOT / "config" / "profile.json"
UA = "X-Xer0/profile-generator"

try:
    from PIL import Image
except Exception:
    Image = None

MONO = "ui-monospace,Menlo,Consolas,monospace"
SANS = "'Segoe UI',Helvetica,Arial,sans-serif"

THEMES = {
    "dark": {
        "bg": "#1e1e2e", "panel": "#252538", "panel2": "#181825", "surface": "#313244",
        "text": "#cdd6f4", "sub": "#a6adc8", "mauve": "#cba6f7", "blue": "#89b4fa",
        "green": "#a6e3a1", "peach": "#fab387", "yellow": "#f9e2af", "red": "#f38ba8",
        "line": "#45475a", "arch": "#1793d1",
        "terrain": [("#313244", "#252538", "#1b1b2b"), ("#a6e3a1", "#7fbc7a", "#5d9159"),
                    ("#89b4fa", "#6a9ae8", "#4c78c9"), ("#cba6f7", "#ad8add", "#8d6cc4"),
                    ("#f9e2af", "#eacb85", "#caa964")],
    },
    "light": {
        "bg": "#eff1f5", "panel": "#e6e9ef", "panel2": "#dce0e8", "surface": "#ccd0da",
        "text": "#4c4f69", "sub": "#6c6f85", "mauve": "#8839ef", "blue": "#1e66f5",
        "green": "#40a02b", "peach": "#fe640b", "yellow": "#df8e1d", "red": "#d20f39",
        "line": "#9ca0b0", "arch": "#1793d1",
        "terrain": [("#ccd0da", "#bcc0cc", "#a6adc8"), ("#40a02b", "#35852a", "#2a6b22"),
                    ("#1e66f5", "#1c5ad6", "#1749ad"), ("#8839ef", "#772fd4", "#5f27ab"),
                    ("#df8e1d", "#c67f16", "#a66a11")],
    },
}

# 5x7 pixel font for the ASCII-style XER0 wordmark (drawn as rects: renders identically everywhere)
PIXEL = {
    "X": ["10001", "01010", "00100", "00100", "00100", "01010", "10001"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    " ": ["00000"] * 7,
}


# ---------------------------------------------------------------- utilities
def esc(s):
    return xml_escape(str(s), {'"': "&quot;"})


def http_bytes(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_json(url, payload=None, headers=None, timeout=30):
    hdrs = {"User-Agent": UA, "Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def cache_path(name):
    return DATA / f"cache_{name}.json"


def load_cache(name):
    p = cache_path(name)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return None
    return None


def save_cache(name, data):
    DATA.mkdir(parents=True, exist_ok=True)
    cache_path(name).write_text(json.dumps(data))


def with_last_good(name, fn):
    try:
        data = fn()
        save_cache(name, data)
        return data
    except Exception as e:  # noqa: BLE001 - fall back to cache, keep profile alive
        print(f"[warn] fetch {name} failed: {e}; using last-good cache", file=sys.stderr)
        cached = load_cache(name)
        if cached is not None:
            return cached
        raise


def gh_token():
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(var):
            return os.environ[var]
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
        tok = out.stdout.strip()
        return tok or None
    except Exception:
        return None


def img_data_uri(raw, max_w=None, fmt="JPEG", quality=72):
    """Bytes -> data URI; downscale with Pillow when available."""
    if Image is not None and max_w:
        try:
            im = Image.open(io.BytesIO(raw)).convert("RGB" if fmt == "JPEG" else "RGBA")
            if im.width > max_w:
                im = im.resize((max_w, int(im.height * max_w / im.width)))
            buf = io.BytesIO()
            im.save(buf, format=fmt, quality=quality)
            raw = buf.getvalue()
            fmt = fmt.lower()
        except Exception as e:
            print(f"[warn] image downscale failed: {e}", file=sys.stderr)
            fmt = "png"
    else:
        fmt = "png" if fmt != "JPEG" else "jpeg"
    return f"data:image/{fmt};base64," + base64.b64encode(raw).decode()


def cover_uri(url):
    if not url:
        return None
    last = None
    for attempt in range(2):
        try:
            return img_data_uri(http_bytes(url), max_w=110)
        except Exception as e:  # transient CDN failures are common; retry once
            last = e
            time.sleep(1)
    print(f"[warn] cover fetch failed ({url}): {last}", file=sys.stderr)
    return None


def trunc(s, n):
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------- data fetch
def fetch_anilist(cfg):
    username = cfg["anilist_username"]
    user = http_json("https://graphql.anilist.co", {
        "query": "query($n:String){User(name:$n){id name statistics{anime{count} manga{count}}}}",
        "variables": {"n": username}})["data"]["User"]
    if not user:
        raise RuntimeError(f"AniList user {username!r} not found")
    uid = user["id"]
    query = """
    query($id:Int){
      a:MediaListCollection(userId:$id,type:ANIME){
        lists{name status entries{progress updatedAt
          media{title{userPreferred} episodes coverImage{medium}}}}}
      m:MediaListCollection(userId:$id,type:MANGA){
        lists{name status entries{progress updatedAt
          media{title{userPreferred} chapters coverImage{medium}}}}}
    }"""
    coll = http_json("https://graphql.anilist.co", {"query": query, "variables": {"id": uid}})["data"]

    def norm(block, total_key):
        out = {"current": [], "paused": [], "total": 0}
        if not block:
            return out
        for lst in block.get("lists") or []:
            for e in lst.get("entries") or []:
                out["total"] += 1
                m = e["media"]
                item = {
                    "title": m["title"]["userPreferred"],
                    "progress": e.get("progress") or 0,
                    "total": m.get(total_key),
                    "updatedAt": e.get("updatedAt") or 0,
                    "cover": (m.get("coverImage") or {}).get("medium"),
                    "status": lst.get("status"),
                }
                if lst.get("status") == "CURRENT":
                    out["current"].append(item)
                elif lst.get("status") == "PAUSED":
                    out["paused"].append(item)
        for k in ("current", "paused"):
            out[k].sort(key=lambda x: x["updatedAt"], reverse=True)
        return out

    return {
        "username": user["name"],
        "anime_total": (user.get("statistics", {}).get("anime") or {}).get("count", 0),
        "manga_total": (user.get("statistics", {}).get("manga") or {}).get("count", 0),
        "anime": norm(coll.get("a"), "episodes"),
        "manga": norm(coll.get("m"), "chapters"),
    }


def fetch_github(cfg):
    tok = gh_token()
    if not tok:
        raise RuntimeError("no GitHub token available (set GITHUB_TOKEN or run `gh auth login`)")
    query = """
    query($l:String!){ user(login:$l){ contributionsCollection{
      contributionCalendar{ totalContributions weeks{ contributionDays{ contributionCount date } } }
    } } }"""
    data = http_json("https://api.github.com/graphql",
                     {"query": query, "variables": {"l": cfg["github_login"]}},
                     headers={"Authorization": f"Bearer {tok}"})["data"]["user"]["contributionsCollection"]
    cal = data["contributionCalendar"]
    weeks = [[{"count": d["contributionCount"], "date": d["date"]}
              for d in w["contributionDays"]] for w in cal["weeks"]]
    return {"total": cal["totalContributions"], "weeks": weeks}


def fetch_minecraft(cfg):
    name = cfg.get("minecraft_username") or ""
    uuid = cfg.get("minecraft_uuid") or ""
    resolved_name, resolved_uuid = name, uuid
    if name:
        info = http_json(f"https://playerdb.co/api/player/minecraft/{name}")
        player = info["data"]["player"]
        resolved_name, resolved_uuid = player["username"], player["raw_id"]
    raw = None
    for url in (f"https://minotar.net/body/{resolved_name}/180.png",
                f"https://mc-heads.net/body/{resolved_uuid}/180",
                f"https://mc-heads.net/player/{resolved_uuid}"):
        try:
            blob = http_bytes(url)
            if len(blob) > 800:
                raw = blob
                break
        except Exception:
            continue
    if raw and Image is not None:
        # Some renderers return an opaque white background; flood it to transparency
        # from the corners so the render sits cleanly on the card.
        try:
            from PIL import ImageDraw
            im = Image.open(io.BytesIO(raw)).convert("RGBA")
            w, h = im.size
            corners = [im.getpixel((2, 2)), im.getpixel((w - 3, 2)),
                       im.getpixel((2, h - 3)), im.getpixel((w - 3, h - 3))]
            if all(p[0] > 235 and p[1] > 235 and p[2] > 235 for p in corners):
                for xy in ((2, 2), (w - 3, 2), (2, h - 3), (w - 3, h - 3)):
                    ImageDraw.floodfill(im, xy, (0, 0, 0, 0), thresh=36)
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            raw = buf.getvalue()
        except Exception as e:
            print(f"[warn] avatar transparency pass failed: {e}", file=sys.stderr)
        # NOTE: img_data_uri converts to RGB (dropping alpha), so embed via PNG path below.
    return {
        "username": resolved_name,
        "uuid": resolved_uuid,
        "avatar_uri": img_data_uri(raw, max_w=180, fmt="PNG") if raw else None,
    }


# ---------------------------------------------------------------- svg helpers
def rect(x, y, w, h, fill, rx=0, extra=""):
    attrs = (f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" '
             f'fill="{fill}" ')
    if extra.lstrip().startswith("<"):  # SMIL child markup -> needs explicit close tag
        return f'{attrs}>{extra}</rect>'
    return f'{attrs}{extra}/>'


def txt(x, y, s, size, fill, anchor="start", weight="normal", family=MONO, extra=""):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{family}" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}" {extra}>{esc(s)}</text>')


def canvas(w, h, t, title, inner):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
            f'viewBox="0 0 {w} {h}" role="img"><title>{esc(title)}</title>'
            f'<rect width="{w}" height="{h}" rx="10" fill="{t["bg"]}" stroke="{t["line"]}"/>'
            f'{inner}</svg>')


def pixel_word(x, y, word, block, color):
    parts, cx = [], x
    for ch in word.upper():
        pat = PIXEL.get(ch, PIXEL[" "])
        for r, row in enumerate(pat):
            for c, cell in enumerate(row):
                if cell in ("#", "1"):
                    parts.append(rect(cx + c * block, y + r * block, block - 1.5, block - 1.5, color))
        cx += 5 * block + block * 1.4
    return "".join(parts), cx - x


def level_for(total):
    lvl = int(math.sqrt(total)) if total > 0 else 0
    cur, nxt = lvl * lvl, (lvl + 1) * (lvl + 1)
    pct = 0 if nxt == cur else max(0.0, min(1.0, (total - cur) / (nxt - cur)))
    return lvl, pct


# ---------------------------------------------------------------- cards
def hero_card(t, theme_name, cfg, anilist, mc, gen_time):
    W, H = 1000, 352
    p = []
    # waybar strip
    p.append(rect(0, 0, W, 34, t["panel2"]))
    p.append(rect(14, 7, 88, 20, t["arch"], rx=4))
    p.append(txt(58, 21, "ARCH", 11, "#ffffff", anchor="middle", weight="bold"))
    for i, c in enumerate((t["mauve"], t["blue"], t["green"])):
        p.append(f'<circle cx="{122 + i * 18}" cy="17" r="4.5" fill="{c}"/>')
    p.append(txt(182, 21, cfg["github_login"], 12, t["text"]))
    p.append(txt(W / 2 + 60, 21,
                 f"reading {anilist['manga_total']} manga · watching {anilist['anime_total']} anime",
                 12, t["sub"], anchor="middle"))
    p.append(txt(W - 16, 21, f"generated {gen_time} UTC", 12, t["peach"], anchor="end"))
    # avatar panel (left)
    p.append(rect(24, 56, 184, 264, t["panel"], rx=12,
                  extra=f'stroke="{t["line"]}"'))
    if mc and mc.get("avatar_uri"):
        p.append(f'<image x="41" y="68" width="150" height="200" preserveAspectRatio="xMidYMax meet" href="{mc["avatar_uri"]}"/>')
    else:
        p.append(rect(76, 92, 80, 64, "#c98e5f", rx=4))
        p.append(rect(84, 124, 10, 10, "#232323")); p.append(rect(138, 124, 10, 10, "#232323"))
        p.append(rect(64, 164, 104, 84, t["arch"], rx=4))
        p.append(txt(116, 282, "avatar tbd", 11, t["sub"], anchor="middle"))
    if mc and mc.get("avatar_uri"):
        p.append(txt(116, 304, f"{mc.get('username') or mc.get('uuid') or ''}",
                     11, t["sub"], anchor="middle"))
    # pixel ASCII wordmark
    word, ww = pixel_word(244, 84, "XER0", 12, t["mauve"])
    p.append(word)
    p.append(rect(244 + ww + 12, 84 + 62, 11, 20, t["green"],
                  extra='<animate attributeName="opacity" values="1;0;1" dur="1.2s" repeatCount="indefinite"/>'))
    # neofetch lines
    x, y = 610, 104
    lines = [
        (f"{cfg['display_name'].lower()}@arch", t["green"], "bold"),
        (f"os: {cfg['os_line']}", t["text"], "normal"),
        (f"editor: {cfg['editor_line']} · shell: {cfg['shell']}", t["text"], "normal"),
        ("─" * 26, t["sub"], "normal"),
        ("langs: python rust c++ typescript", t["text"], "normal"),
        (f"anime: {anilist['anime_total']} tracked · manga: {anilist['manga_total']} tracked", t["text"], "normal"),
    ]
    for s, color, weight in lines:
        p.append(txt(x, y, s, 15, color, weight=weight))
        y += 30
    for i, c in enumerate((t["red"], t["peach"], t["yellow"], t["green"], t["blue"], t["mauve"])):
        p.append(rect(x + i * 22, y + 2, 18, 13, c))
    p.append(txt(24, H - 14, "yet another arch rice — this one lives on github", 11, t["sub"]))
    return canvas(W, H, t, "X-Xer0 — identity (minecraft avatar, ASCII wordmark, neofetch lines)", "".join(p))


def xp_card(t, theme_name, total):
    W, H = 1000, 96
    lvl, pct = level_for(total)
    p = [txt(24, 44, f"LVL {lvl}", 26, t["yellow"], weight="bold"),
         txt(150, 44, "polyglot builder", 16, t["text"]),
         txt(W - 24, 44, f"{total:,} contributions", 15, t["sub"], anchor="end"),
         rect(24, 60, W - 48, 14, t["surface"], rx=7)]
    fill_w = max(14, (W - 48) * pct)
    p.append(f'<rect x="24" y="60" width="{fill_w:.0f}" height="14" rx="7" fill="{t["blue"]}">'
             f'<animate attributeName="width" values="0;{fill_w:.0f}" dur="1.8s" fill="freeze"/>'
             f'<animate attributeName="opacity" values="1;0.78;1" begin="1.8s" dur="3s" repeatCount="indefinite"/></rect>')
    p.append(txt(24, 92, f"xp = total contributions · level = floor(sqrt(xp))", 11, t["sub"]))
    return canvas(W, H, t, "XP — total contributions", "".join(p))


def _entry_row(t, x, y, e, col_w, now_ts, kind_label="ch"):
    """One currently-list row; returns svg string. Row height 66."""
    p = []
    uri = cover_uri(e.get("cover"))
    if uri:
        p.append(f'<image x="{x}" y="{y}" width="42" height="56" preserveAspectRatio="xMidYMid slice" href="{uri}"/>')
        p.append(rect(x, y, 42, 56, "none", rx=3, extra=f'stroke="{t["line"]}"'))
    else:
        init = "".join(w[0] for w in e["title"].split()[:2]).upper()
        p.append(rect(x, y, 42, 56, t["surface"], rx=3))
        p.append(txt(x + 21, y + 34, init, 13, t["text"], anchor="middle", weight="bold"))
    mx = x + 54
    p.append(txt(mx, y + 18, trunc(e["title"], 30), 15, t["text"], weight="bold", family=SANS))
    total = e.get("total")
    prog = f"{e['progress']}" + (f"/{total}" if total else "")
    p.append(txt(mx, y + 36, f"{kind_label} {prog}", 11, t["sub"]))
    if total and e["progress"] <= total:
        bw = int(col_w - 64)
        pct = min(1.0, e["progress"] / total) if total else 0
        p.append(rect(mx, y + 44, bw, 6, t["surface"], rx=3))
        p.append(rect(mx, y + 44, max(8, bw * pct), 6, t["green"], rx=3))
    if now_ts - (e.get("updatedAt") or 0) <= 21 * 86400 and e.get("updatedAt"):
        p.append(rect(x + col_w - 58, y + 4, 46, 16, t["yellow"], rx=3))
        p.append(txt(x + col_w - 35, y + 16, "NEW", 10, "#11111b", anchor="middle", weight="bold"))
    if e.get("status") == "PAUSED":
        p.append(rect(x + col_w - 58, y + 4, 58, 16, t["peach"], rx=3))
        p.append(txt(x + col_w - 29, y + 16, "PAUSED", 10, "#11111b", anchor="middle", weight="bold"))
    return "".join(p)


def currently_card(t, theme_name, anilist, part):
    W = 1000
    now_ts = int(datetime.now(timezone.utc).timestamp())
    manga = anilist["manga"]["current"]
    anime = anilist["anime"]["current"]
    anime_fallback = False
    if not anime and anilist["anime"]["paused"]:
        anime = anilist["anime"]["paused"][:4]
        anime_fallback = True
    if part == "main":
        manga_rows, anime_rows = manga[:4], anime[:4]
    else:
        manga_rows, anime_rows = manga[4:16], anime[4:16]
    rows = max(len(manga_rows), len(anime_rows), 1)
    H = 76 + rows * 68 + 34
    p = [txt(24, 36, "$ currently", 17, t["green"], weight="bold"),
         txt(W - 24, 36, f"@{anilist['username']} · anilist", 13, t["sub"], anchor="end")]
    col_w = 464
    for cx, title, items, empty_lines, kind_label in (
            (24, "READING — MANGA", manga_rows,
             ["no manga tracked on anilist yet", "add a series there and it shows up here"], "ch"),
            (516, "WATCHING — ANIME", anime_rows,
             ["nothing being watched right now", "current entries on anilist appear here"], "ep")):
        p.append(txt(cx, 64, title, 12, t["blue"], weight="bold"))
        if items:
            for i, e in enumerate(items):
                p.append(_entry_row(t, cx, 78 + i * 68, e, col_w, now_ts, kind_label))
        else:
            for j, line in enumerate(empty_lines):
                p.append(txt(cx, 100 + j * 22, line, 13, t["sub"]))
    foot = "no active watching entries — showing last tracked (paused)" if anime_fallback else "live from anilist · new = updated in last 21 days"
    p.append(txt(24, H - 14, foot, 11, t["peach"] if anime_fallback else t["sub"]))
    return canvas(W, H, t, "Currently reading/watching — AniList", "".join(p))


def loadout_card(t, theme_name, cfg):
    W, H = 1000, 224
    p = [txt(24, 36, "$ loadout", 17, t["green"], weight="bold")]
    items = cfg["loadout"]
    tw, th, gap = 304, 44, 12
    for i, it in enumerate(items):
        x = 24 + (i % 3) * (tw + gap)
        y = 52 + (i // 3) * (th + gap)
        p.append(rect(x, y, tw, th, t["panel"], rx=8, extra=f'stroke="{t["line"]}"'))
        p.append(rect(x + 8, y + 7, 30, 30, it["color"], rx=6))
        p.append(txt(x + 23, y + 26, it["initials"], 11, "#11111b", anchor="middle", weight="bold"))
        p.append(txt(x + 48, y + 20, it["name"], 14, t["text"], family=SANS, weight="bold"))
        p.append(txt(x + 48, y + 37, it["sub"], 11, t["sub"]))
    return canvas(W, H, t, "Loadout — tech stack", "".join(p))


def _level(count):
    return 0 if count == 0 else 1 if count <= 3 else 2 if count <= 6 else 3 if count <= 10 else 4


def terrain_card(t, theme_name, gh):
    weeks = gh["weeks"]
    cols, rows = len(weeks), 7
    W = 1000
    tw = min(30.0, 2 * 944 / max(1, cols + rows))
    th = tw / 2
    scale = tw / 24
    heights = [2 * scale, 8 * scale, 14 * scale, 21 * scale, 30 * scale]
    max_h = heights[-1]
    span_w = (cols + rows - 2) * tw / 2 + tw
    ox = (W - span_w) / 2 + (rows - 1) * tw / 2 + tw / 2
    oy = 58 + max_h
    H = int(oy + (cols + rows - 1) * th / 2 + th + 30)
    p = [txt(24, 34, "$ contribution_world", 17, t["green"], weight="bold"),
         txt(W - 24, 34, "last 52 weeks · height = contributions/day", 12, t["sub"], anchor="end")]
    pal = t["terrain"]
    cells = []
    for x in range(cols):
        for y in range(rows):
            day = weeks[x][y] if y < len(weeks[x]) else {"count": 0, "date": ""}
            cells.append((x + y, x, y, _level(day["count"]), day))
    cells.sort()
    for _, x, y, lvl, day in cells:
        h = heights[lvl]
        cx, cy = ox + (x - y) * tw / 2, oy + (x + y) * th / 2
        top, left, right = pal[lvl]
        p.append(f'<polygon points="{cx - tw/2:.1f},{cy - h + th/2:.1f} {cx:.1f},{cy - h + th:.1f} '
                 f'{cx:.1f},{cy + th:.1f} {cx - tw/2:.1f},{cy + th/2:.1f}" fill="{left}"/>')
        p.append(f'<polygon points="{cx + tw/2:.1f},{cy - h + th/2:.1f} {cx:.1f},{cy - h + th:.1f} '
                 f'{cx:.1f},{cy + th:.1f} {cx + tw/2:.1f},{cy + th/2:.1f}" fill="{right}"/>')
        p.append(f'<polygon points="{cx:.1f},{cy - h:.1f} {cx + tw/2:.1f},{cy - h + th/2:.1f} '
                 f'{cx:.1f},{cy - h + th:.1f} {cx - tw/2:.1f},{cy - h + th/2:.1f}" fill="{top}"/>')
    # sparse month labels along the top edge (first week of each month)
    prev_month = None
    for x, wk in enumerate(weeks):
        if not wk:
            continue
        date = wk[0]["date"]
        if len(date) >= 7 and date[5:7] != prev_month and int(date[8:10]) <= 7:
            prev_month = date[5:7]
            cx = ox + x * tw / 2
            cy_top = oy + x * th / 2 - max_h - 8
            mon = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"][int(prev_month) - 1]
            p.append(txt(cx, cy_top, mon, 10, t["sub"], anchor="middle"))
    return canvas(W, H, t, "Contribution world — 3D terrain of the last 52 weeks", "".join(p))


def speedrun_card(t, theme_name, gh):
    W, H = 1000, 168
    weeks = gh["weeks"]
    cols = max(1, len(weeks))
    ground = 118
    x0, x1 = 30, W - 30
    p = [txt(24, 34, "$ year_speedrun", 17, t["green"], weight="bold"),
         txt(W - 24, 34, "calendar year replayed as a dash", 12, t["sub"], anchor="end"),
         rect(x0, ground, x1 - x0, 2, t["line"])]
    pts = []
    for i, wk in enumerate(weeks):
        x = x0 + i * (x1 - x0) / max(1, cols - 1)
        best = max((d["count"] for d in wk), default=0)
        y = ground - min(46, best * 5)
        pts.append((x, y, best, i))
        p.append(f'<line x1="{x:.1f}" y1="{ground}" x2="{x:.1f}" y2="{ground + 6}" stroke="{t["line"]}" stroke-width="1"/>')
    path = f"M {pts[0][0]:.1f},{ground}"
    for x, y, best, i in pts:
        if best > 0:
            path += f" L {x:.1f},{y}"
        path += f" L {x:.1f},{ground}"
    dur = 14.0
    for x, y, best, i in pts:
        if best <= 0:
            continue
        r = 4 + min(4, best)
        fill = t["peach"] if best >= 6 else t["green"]
        begin = -((i / max(1, cols - 1)) * dur)
        p.append(f'<circle cx="{x:.1f}" cy="{y - 8:.1f}" r="{r}" fill="{fill}">'
                 f'<animate attributeName="opacity" values="0.3;1;0.3" dur="{dur}s" '
                 f'begin="{begin:.2f}s" repeatCount="indefinite"/></circle>')
    runner = (
        f'<g><animateMotion dur="{dur}s" repeatCount="indefinite" path="{path}"/>'
        f'<rect x="-8" y="-30" width="16" height="15" rx="3" fill="#f2cd88" stroke="#7c5a2e"/>'
        f'<rect x="-4" y="-23" width="3" height="3" fill="#232323"/><rect x="3" y="-23" width="3" height="3" fill="#232323"/>'
        f'<rect x="-7" y="-14" width="14" height="11" fill="{t["arch"]}"/>'
        f'<rect x="-7" y="-3" width="5" height="3" fill="{t["panel2"]}"/><rect x="2" y="-3" width="5" height="3" fill="{t["panel2"]}"/></g>')
    p.append(runner)
    p.append(txt(x0, ground + 22, "52 weeks ago", 10, t["sub"]))
    p.append(txt(x1, ground + 22, "now", 10, t["sub"], anchor="end"))
    return canvas(W, H, t, "Year Speedrun — animated replay of the contribution calendar", "".join(p))


def game_tile(t, theme_name, game):
    W, H = 320, 208
    p = [rect(0, 0, W, H, t["panel"], rx=10, extra=f'stroke="{t["line"]}"')]
    kind = game["kind"]
    if kind == "sudoku":
        gx, gy, cell = 118, 10, 21
        p.append(rect(gx, gy, cell * 3, cell * 3, t["surface"], rx=3))
        nums = ["5", "3", "", "6", "", "", "2", "8", ""]
        for i, n in enumerate(nums):
            cx, cy = gx + (i % 3) * cell, gy + (i // 3) * cell
            if n:
                p.append(txt(cx + cell / 2, cy + 16, n, 13, t["text"], anchor="middle", weight="bold"))
        for i in range(4):
            p.append(f'<line x1="{gx + i * cell}" y1="{gy}" x2="{gx + i * cell}" y2="{gy + 3 * cell}" stroke="{t["line"]}"/>')
            p.append(f'<line x1="{gx}" y1="{gy + i * cell}" x2="{gx + 3 * cell}" y2="{gy + i * cell}" stroke="{t["line"]}"/>')
    elif kind == "typing":
        p.append(txt(24, 38, "the quick brown", 17, t["sub"]))
        p.append(txt(24, 62, "fox jumps over", 17, t["text"]))
        p.append(rect(206, 48, 3, 20, t["green"],
                      extra='<animate attributeName="opacity" values="1;0;1" dur="1s" repeatCount="indefinite"/>'))
        p.append(txt(24, 86, "the lazy dog", 17, t["sub"]))
    elif kind == "minesweeper":
        gx, gy, cell = 98, 14, 21
        for r in range(3):
            for c in range(5):
                x, y = gx + c * cell, gy + r * cell
                p.append(rect(x, y, cell - 2, cell - 2, t["surface"], rx=2))
                if (r, c) in ((0, 3), (1, 1), (2, 4)):
                    p.append(f'<circle cx="{x + cell/2:.0f}" cy="{y + cell/2:.0f}" r="5" fill="{t["text"]}"/>')
                if (r, c) == (2, 1):
                    p.append(f'<polygon points="{x + 6},{y + 4} {x + 15},{y + 9} {x + 6},{y + 14}" fill="{t["red"]}"/>')
    elif kind == "2048":
        p.append(rect(70, 22, 76, 52, t["yellow"], rx=6)); p.append(txt(108, 57, "2048", 20, "#11111b", anchor="middle", weight="bold"))
        p.append(rect(162, 22, 76, 52, t["peach"], rx=6)); p.append(txt(200, 57, "128", 20, "#11111b", anchor="middle", weight="bold"))
        p.append(rect(116, 80, 76, 14, t["surface"], rx=4))
    elif kind == "reaction":
        p.append(f'<circle cx="160" cy="52" r="26" fill="none" stroke="{t["green"]}" stroke-width="3">'
                 f'<animate attributeName="r" values="22;28;22" dur="2s" repeatCount="indefinite"/></circle>')
        p.append(f'<circle cx="160" cy="52" r="6" fill="{t["green"]}"/>')
        p.append(txt(160, 102, "click!", 13, t["green"], anchor="middle", weight="bold"))
    elif kind == "memory":
        gx, gy, cell = 104, 12, 26
        for r in range(3):
            for c in range(3):
                x, y = gx + c * (cell + 4), gy + r * (cell + 4)
                fill = t["mauve"] if (r, c) == (1, 1) else t["surface"]
                extra = ('<animate attributeName="opacity" values="1;0.35;1" dur="1.6s" repeatCount="indefinite"/>'
                         if (r, c) == (1, 1) else "")
                p.append(rect(x, y, cell, cell, fill, rx=4, extra=extra))
    p.append(txt(16, 128, game["title"], 17, t["text"], weight="bold", family=SANS))
    # wrap desc to <= 38 chars, max 2 lines
    words, lines, cur = game["desc"].split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > 38 and cur:
            lines.append(cur); cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    for j, line in enumerate(lines[:2]):
        p.append(txt(16, 148 + j * 16, line, 11, t["sub"]))
    tag_w = 14 + len(game["mode"]) * 7
    p.append(rect(16, H - 26, tag_w, 17, "none", rx=4, extra=f'stroke="{t["green"]}"'))
    p.append(txt(23, H - 13, game["mode"], 10, t["green"]))
    return canvas(W, H, t, game["title"], "".join(p))


# ---------------------------------------------------------------- main
def empty_github():
    return {"total": 0, "weeks": [[{"count": 0, "date": ""}] * 1 for _ in range(52)]}


def empty_anilist(cfg):
    empty = {"current": [], "paused": [], "total": 0}
    return {"username": cfg["anilist_username"], "anime_total": 0, "manga_total": 0,
            "anime": dict(empty), "manga": dict(empty)}


def main():
    cfg = json.loads(CONFIG_PATH.read_text())
    ASSETS.mkdir(parents=True, exist_ok=True)
    (ASSETS / "games").mkdir(parents=True, exist_ok=True)
    gen_time = datetime.now(timezone.utc).strftime("%H:%M")

    try:
        anilist = with_last_good("anilist", lambda: fetch_anilist(cfg))
    except Exception as e:
        print(f"[warn] anilist unavailable and no cache: {e}", file=sys.stderr)
        anilist = empty_anilist(cfg)
    if anilist.get("username", "").lower() != cfg["anilist_username"].lower():
        print("[warn] anilist cache is for a different username; discarding", file=sys.stderr)
        anilist = empty_anilist(cfg)
    try:
        gh = with_last_good("github", lambda: fetch_github(cfg))
    except Exception as e:
        print(f"[warn] github unavailable and no cache: {e}", file=sys.stderr)
        gh = empty_github()
    # regularise weeks to 7 days each
    gh["weeks"] = [(list(w) + [{"count": 0, "date": ""}] * 7)[:7] for w in gh.get("weeks", [])]

    try:
        mc = fetch_minecraft(cfg)
    except Exception as e:
        print(f"[warn] minecraft unavailable: {e}", file=sys.stderr)
        mc = {"username": cfg.get("minecraft_username"), "uuid": cfg.get("minecraft_uuid"), "avatar_uri": None}

    outputs = {}
    for theme_name, t in THEMES.items():
        outputs[f"hero-{theme_name}"] = hero_card(t, theme_name, cfg, anilist, mc, gen_time)
        outputs[f"xp-{theme_name}"] = xp_card(t, theme_name, gh["total"])
        outputs[f"currently-{theme_name}"] = currently_card(t, theme_name, anilist, "main")
        outputs[f"currently-more-{theme_name}"] = currently_card(t, theme_name, anilist, "more")
        outputs[f"loadout-{theme_name}"] = loadout_card(t, theme_name, cfg)
        outputs[f"terrain-{theme_name}"] = terrain_card(t, theme_name, gh)
        outputs[f"speedrun-{theme_name}"] = speedrun_card(t, theme_name, gh)
        for g in cfg["games"]:
            outputs[f"games/{g['slug']}-{theme_name}"] = game_tile(t, theme_name, g)

    for name, svg in outputs.items():
        ET.fromstring(svg)  # validate well-formed XML before writing
        path = ASSETS / f"{name}.svg"
        path.write_text(svg)
        print(f"wrote {path.relative_to(ROOT)} ({len(svg) // 1024} KiB)")
    print(f"done · contributions={gh['total']} · anilist anime current={len(anilist['anime']['current'])} "
          f"manga current={len(anilist['manga']['current'])} · mc={mc.get('username')}")


if __name__ == "__main__":
    main()
