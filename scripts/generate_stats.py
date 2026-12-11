#!/usr/bin/env python3
"""Generate the two profile stat cards as static SVG files.

The cards used to be rendered by github-readme-stats.vercel.app; when that
service is down the images break. This script builds the same two cards from
GitHub data with nothing but the Python standard library, so the profile only
depends on this repository.

Outputs (default: <repo>/assets):
    github-stats.svg   total stars, commits, pull requests, issues,
                       contributions (last year), public repositories
    top-langs.svg      language share by bytes across the public repos

Run locally:
    GITHUB_TOKEN=$(gh auth token) python3 scripts/generate_stats.py

In GitHub Actions GITHUB_TOKEN is provided automatically.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

API = "https://api.github.com"
DEFAULT_USER = "bigad2007"

# ── palette (dark cyber, matches the rest of the profile) ────────────────────
BG = "#0d1117"
PANEL = "#161b22"
BORDER = "#21262d"
CYAN = "#00f5d4"
PURPLE = "#a855f7"
TEXT = "#e6edf3"
BODY = "#c9d6df"
MUTED = "#8b949e"

FONT = ("ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, "
        "'Liberation Mono', 'Courier New', monospace")

KST = timezone(timedelta(hours=9))


# ── HTTP helpers ─────────────────────────────────────────────────────────────
def _request(url: str, token: str, data: bytes | None = None) -> dict:
    req = urllib.request.Request(url, data=data)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "bigad-profile-stats")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def rest(path: str, token: str, query: dict | None = None):
    url = API + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    return _request(url, token)


def graphql(query: str, token: str, variables: dict | None = None) -> dict:
    payload = json.dumps({"query": query, "variables": variables or {}}).encode()
    out = _request(API + "/graphql", token, data=payload)
    if "errors" in out and not out.get("data"):
        raise RuntimeError(str(out["errors"])[:300])
    return out.get("data") or {}


def search_count(kind: str, qualifiers: str, token: str) -> int:
    try:
        res = rest(f"/search/{kind}", token,
                   {"q": qualifiers, "per_page": 1})
        return int(res.get("total_count", 0))
    except Exception as exc:  # noqa: BLE001 - a missing count must not kill the card
        print(f"warn: search {kind} '{qualifiers}' failed: {exc}", file=sys.stderr)
        return 0


# ── data collection ──────────────────────────────────────────────────────────
def public_repos(user: str, token: str) -> list[dict]:
    repos: list[dict] = []
    page = 1
    while page <= 5:
        batch = rest(f"/users/{user}/repos", token,
                     {"per_page": 100, "page": page, "type": "owner",
                      "sort": "pushed"})
        repos.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return repos


def contributions_last_year(user: str, token: str) -> int | None:
    query = """
    query($login:String!){
      user(login:$login){
        contributionsCollection{ contributionCalendar{ totalContributions } }
      }
    }"""
    try:
        data = graphql(query, token, {"login": user})
        return int(data["user"]["contributionsCollection"]
                   ["contributionCalendar"]["totalContributions"])
    except Exception as exc:  # noqa: BLE001
        print(f"warn: contributions via GraphQL failed: {exc}", file=sys.stderr)
        return None


def language_bytes(user: str, token: str, repos: list[dict]) -> tuple[dict, int]:
    """Return (language -> bytes, number of repos that reported languages)."""
    query = """
    query($login:String!){
      user(login:$login){
        repositories(first:100, ownerAffiliations:OWNER, isFork:false,
                     privacy:PUBLIC, orderBy:{field:PUSHED_AT, direction:DESC}){
          nodes{ languages(first:15){ edges{ size node{ name } } } }
        }
      }
    }"""
    try:
        data = graphql(query, token, {"login": user})
        nodes = data["user"]["repositories"]["nodes"]
        totals: dict[str, int] = {}
        used = 0
        for node in nodes:
            edges = (node.get("languages") or {}).get("edges") or []
            if edges:
                used += 1
            for edge in edges:
                name = edge["node"]["name"]
                totals[name] = totals.get(name, 0) + int(edge["size"])
        return totals, used
    except Exception as exc:  # noqa: BLE001
        print(f"warn: languages via GraphQL failed ({exc}); using REST",
              file=sys.stderr)

    totals = {}
    used = 0
    for repo in repos:
        if repo.get("fork"):
            continue
        try:
            langs = rest(f"/repos/{user}/{repo['name']}/languages", token)
        except Exception as exc:  # noqa: BLE001
            print(f"warn: languages for {repo['name']} failed: {exc}",
                  file=sys.stderr)
            continue
        if langs:
            used += 1
        for name, size in langs.items():
            totals[name] = totals.get(name, 0) + int(size)
    return totals, used


def collect(user: str, token: str) -> dict:
    profile = rest(f"/users/{user}", token)
    repos = public_repos(user, token)
    own = [r for r in repos if not r.get("fork") and not r.get("archived")]

    stars = sum(int(r.get("stargazers_count") or 0) for r in own)
    commits = search_count("commits", f"author:{user}", token)
    prs = search_count("issues", f"author:{user} type:pr", token)
    issues = search_count("issues", f"author:{user} type:issue", token)

    contrib = contributions_last_year(user, token)
    if contrib is None:
        since = (datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%d")
        contrib = search_count("commits",
                               f"author:{user} committer-date:>={since}", token)

    langs, lang_repos = language_bytes(user, token, repos)
    total_bytes = sum(langs.values()) or 1
    ranked = sorted(langs.items(), key=lambda kv: kv[1], reverse=True)[:6]
    top = [(name, size, size / total_bytes * 100.0) for name, size in ranked]

    return {
        "user": user,
        "name": profile.get("name") or user,
        "public_repos": int(profile.get("public_repos") or len(repos)),
        "followers": int(profile.get("followers") or 0),
        "stars": stars,
        "commits": commits,
        "prs": prs,
        "issues": issues,
        "contributions": int(contrib),
        "languages": top,
        "lang_repos": lang_repos,
        "lang_total_bytes": total_bytes,
        "generated": datetime.now(KST).strftime("%Y-%m-%d"),
    }


# ── svg building blocks ──────────────────────────────────────────────────────
def defs(card_id: str, w: int, h: int) -> str:
    return f"""  <defs>
    <linearGradient id="{card_id}-edge" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="{CYAN}"/>
      <stop offset="0.55" stop-color="{PURPLE}"/>
      <stop offset="1" stop-color="{PURPLE}" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="{card_id}-bar" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="{CYAN}"/>
      <stop offset="1" stop-color="{PURPLE}"/>
    </linearGradient>
    <radialGradient id="{card_id}-glow" cx="0.5" cy="0.5" r="0.5">
      <stop offset="0" stop-color="{PURPLE}" stop-opacity="0.22"/>
      <stop offset="1" stop-color="{PURPLE}" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="{card_id}-glow2" cx="0.5" cy="0.5" r="0.5">
      <stop offset="0" stop-color="{CYAN}" stop-opacity="0.12"/>
      <stop offset="1" stop-color="{CYAN}" stop-opacity="0"/>
    </radialGradient>
    <pattern id="{card_id}-dots" width="14" height="14" patternUnits="userSpaceOnUse">
      <circle cx="1" cy="1" r="1" fill="#ffffff" fill-opacity="0.045"/>
    </pattern>
    <clipPath id="{card_id}-clip"><rect width="{w}" height="{h}" rx="10"/></clipPath>
  </defs>"""


def header(card_id: str, title: str, subtitle: str, generated: str, w: int) -> str:
    """Terminal-prompt badge, title, muted subtitle and the generated date."""
    return f"""  <g>
    <rect x="20" y="17" width="17" height="17" rx="4" fill="{PANEL}"
          stroke="{CYAN}" stroke-opacity="0.55"/>
    <path d="M25.2 22.4l3.3 3.1-3.3 3.1" fill="none" stroke="{CYAN}"
          stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="M31 28.6h3.2" stroke="{PURPLE}" stroke-width="1.5" stroke-linecap="round"/>
    <text x="46" y="30.5" font-family="{FONT}" font-size="13" font-weight="700"
          fill="{TEXT}" letter-spacing="0.3">{escape(title)}</text>
    <text x="{46 + 8 + 7.9 * len(title):.1f}" y="30.5" font-family="{FONT}"
          font-size="10.5" fill="{MUTED}" letter-spacing="0.2">{escape(subtitle)}</text>
    <text x="{w - 20}" y="30" font-family="{FONT}" font-size="9" fill="{MUTED}"
          text-anchor="end" letter-spacing="0.6">updated {escape(generated)}</text>
    <line x1="20" y1="44.5" x2="{w - 20}" y2="44.5" stroke="{BORDER}"/>
  </g>"""


ICONS = {
    "star": '<path d="M6 0.9l1.6 3.3 3.6 0.5-2.6 2.5 0.6 3.6L6 9.2 2.8 10.8l0.6-3.6L0.8 4.7l3.6-0.5z"/>',
    "commit": ('<circle cx="6" cy="6" r="3.1"/>'
               '<path d="M0.4 6h2.1M9.5 6h2.1" stroke-width="1.4" stroke-linecap="round"/>'),
    "pr": ('<circle cx="3" cy="2.6" r="1.9"/>'
           '<circle cx="3" cy="9.4" r="1.9"/>'
           '<circle cx="9" cy="9.4" r="1.9"/>'
           '<path d="M3 4.6v2.9M9 7.4V4.6A1.7 1.7 0 0 0 7.3 2.9H6" fill="none" '
           'stroke-width="1.3" stroke-linecap="round"/>'),
    "issue": ('<circle cx="6" cy="6" r="5" fill="none" stroke-width="1.4"/>'
              '<circle cx="6" cy="6" r="1.7"/>'),
    "cal": ('<rect x="1" y="2.2" width="10" height="9" rx="1.8" fill="none" stroke-width="1.3"/>'
            '<path d="M1 5.4h10M4 0.9v2.2M8 0.9v2.2" fill="none" stroke-width="1.3" '
            'stroke-linecap="round"/>'),
    "repo": ('<path d="M2.2 1.6h5.9a1.8 1.8 0 0 1 1.8 1.8v7.1H4a1.8 1.8 0 0 1-1.8-1.8z" '
             'fill="none" stroke-width="1.3"/>'
             '<path d="M2.2 8.7A1.8 1.8 0 0 1 4 6.9h5.9" fill="none" stroke-width="1.3"/>'),
}


def icon(kind: str, x: float, y: float, color: str) -> str:
    return (f'<g transform="translate({x:.1f},{y:.1f})" fill="{color}" '
            f'stroke="{color}" stroke-width="0">{ICONS[kind]}</g>')


def stats_svg(d: dict) -> str:
    w, h = 460, 168
    items = [
        ("star", "STARS", f"{d['stars']:,}", CYAN),
        ("commit", "COMMITS", f"{d['commits']:,}", PURPLE),
        ("pr", "PULL REQUESTS", f"{d['prs']:,}", CYAN),
        ("issue", "ISSUES", f"{d['issues']:,}", PURPLE),
        ("cal", "CONTRIBUTIONS", f"{d['contributions']:,}", CYAN),
        ("repo", "PUBLIC REPOS", f"{d['public_repos']:,}", PURPLE),
    ]
    cols = [22, 240]
    rows = [56, 92, 128]
    body = []
    for idx, (kind, label, value, color) in enumerate(items):
        x = cols[idx % 2]
        top = rows[idx // 2]
        body.append(icon(kind, x, top + 1, color))
        body.append(
            f'<text x="{x + 19}" y="{top + 16}" font-family="{FONT}" font-size="19" '
            f'font-weight="700" fill="{TEXT}" letter-spacing="0.4">{escape(value)}</text>')
        body.append(
            f'<text x="{x + 19}" y="{top + 30}" font-family="{FONT}" font-size="8.5" '
            f'fill="{MUTED}" letter-spacing="1.1">{escape(label)}</text>')

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="st-title st-desc">
  <title id="st-title">{escape(d['user'])} · GitHub stats</title>
  <desc id="st-desc">{d['stars']} stars, {d['commits']} commits, {d['prs']} pull requests, {d['issues']} issues, {d['contributions']} contributions in the last year, {d['public_repos']} public repositories.</desc>
{defs('st', w, h)}
  <g clip-path="url(#st-clip)">
    <rect width="{w}" height="{h}" fill="{BG}"/>
    <rect width="{w}" height="{h}" fill="url(#st-dots)"/>
    <circle cx="392" cy="10" r="130" fill="url(#st-glow)"/>
    <circle cx="40" cy="176" r="120" fill="url(#st-glow2)"/>
    <rect width="{w}" height="2" fill="url(#st-edge)"/>
{header('st', d['user'], '// github stats', d['generated'], w)}
{chr(10).join('    ' + line for line in body)}
  </g>
  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="10" fill="none" stroke="{BORDER}"/>
</svg>
"""


def pct_label(pct: float) -> str:
    """0.03% would print as 0.0%, which reads as nothing: show a bound instead."""
    if pct < 0.05:
        return "<0.1%"
    return f"{pct:.1f}%"


def top_langs_svg(d: dict) -> str:
    w, h = 420, 168
    langs = d["languages"] or []
    rows_top = 58
    step = 21
    bar_left, bar_right = 24, 396
    lang_colors = {
        "HTML": "#e34c26", "JavaScript": "#f1e05a", "TypeScript": "#3178c6",
        "Python": "#3572a5", "CSS": "#a06bd6", "Shell": "#89e051",
        "Lua": "#5b4a9e", "C": "#8f9ba3", "C++": "#f34b7d", "Java": "#b07219",
        "Dockerfile": "#4a86c8", "Batchfile": "#c1f12e", "PowerShell": "#4a7bd0",
    }
    body = []
    for idx, (name, _size, pct) in enumerate(langs):
        top = rows_top + idx * step
        dot = lang_colors.get(name, CYAN)
        bar_w = max(2.0, (bar_right - bar_left) * pct / 100.0)
        body.append(
            f'<circle cx="26" cy="{top + 4:.1f}" r="3.2" fill="{dot}"/>')
        body.append(
            f'<text x="36" y="{top + 8:.1f}" font-family="{FONT}" font-size="11.5" '
            f'fill="{BODY}" letter-spacing="0.3">{escape(name)}</text>')
        body.append(
            f'<text x="{bar_right}" y="{top + 8:.1f}" font-family="{FONT}" font-size="10.5" '
            f'fill="{MUTED}" text-anchor="end">{escape(pct_label(pct))}</text>')
        body.append(
            f'<rect x="{bar_left}" y="{top + 12:.1f}" width="{bar_right - bar_left}" '
            f'height="5" rx="2.5" fill="{PANEL}"/>')
        body.append(
            f'<rect x="{bar_left}" y="{top + 12:.1f}" width="{bar_w:.1f}" '
            f'height="5" rx="2.5" fill="url(#tl-bar)"/>')

    summary = ", ".join(f"{name} {pct:.1f}%" for name, _s, pct in langs)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="tl-title tl-desc">
  <title id="tl-title">{escape(d['user'])} · most used languages</title>
  <desc id="tl-desc">Language share by bytes across {d['lang_repos']} public repositories: {escape(summary)}.</desc>
{defs('tl', w, h)}
  <g clip-path="url(#tl-clip)">
    <rect width="{w}" height="{h}" fill="{BG}"/>
    <rect width="{w}" height="{h}" fill="url(#tl-dots)"/>
    <circle cx="30" cy="12" r="120" fill="url(#tl-glow2)"/>
    <circle cx="392" cy="170" r="120" fill="url(#tl-glow)"/>
    <rect width="{w}" height="2" fill="url(#tl-edge)"/>
{header('tl', 'top languages', '// by bytes', d['generated'], w)}
{chr(10).join('    ' + line for line in body)}
  </g>
  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="10" fill="none" stroke="{BORDER}"/>
</svg>
"""


# ── main ─────────────────────────────────────────────────────────────────────
def main() -> int:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("error: GITHUB_TOKEN (or GH_TOKEN) is not set", file=sys.stderr)
        return 2

    user = os.environ.get("STATS_USER") or DEFAULT_USER
    repo_root = Path(__file__).resolve().parent.parent
    out_dir = Path(os.environ.get("STATS_OUT") or repo_root / "assets")
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        data = collect(user, token)
    except urllib.error.HTTPError as exc:
        print(f"error: GitHub API {exc.code} {exc.reason} for {exc.url}",
              file=sys.stderr)
        return 1

    stats_path = out_dir / "github-stats.svg"
    langs_path = out_dir / "top-langs.svg"
    stats_path.write_text(stats_svg(data), encoding="utf-8")
    langs_path.write_text(top_langs_svg(data), encoding="utf-8")

    print(f"user            {data['user']}")
    print(f"stars           {data['stars']}")
    print(f"commits         {data['commits']}")
    print(f"pull requests   {data['prs']}")
    print(f"issues          {data['issues']}")
    print(f"contributions   {data['contributions']}")
    print(f"public repos    {data['public_repos']}")
    print(f"languages       {', '.join(f'{n} {p:.1f}%' for n, _s, p in data['languages'])}")
    print(f"wrote           {stats_path} ({stats_path.stat().st_size} bytes)")
    print(f"wrote           {langs_path} ({langs_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
