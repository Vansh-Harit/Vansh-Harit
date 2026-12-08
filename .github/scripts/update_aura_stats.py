#!/usr/bin/env python3
"""Refresh live Mission-Control telemetry in assets/aura-stats.svg."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USERNAME = os.environ.get("PROFILE_USERNAME", "Vansh-Harit")
SVG_PATH = Path("assets/aura-stats.svg")

PALETTE = ["#22D3EE", "#8B5CF6", "#10B981", "#F59E0B", "#EC4899"]

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    repositories(ownerAffiliations: OWNER, isFork: false, first: 100) {
      totalCount
      nodes {
        stargazerCount
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node { name }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalPullRequestReviewContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            contributionCount
          }
        }
      }
    }
  }
}
"""


def _request_json(
    url: str,
    token: str | None = None,
    data: dict | None = None,
) -> dict | list:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "profile-stats-workflow",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(data).encode("utf-8") if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def compute_language_shares(
    lang_bytes: dict[str, int], top_n: int = 5
) -> list[tuple[str, float, str]]:
    """Return top-N (language, percentage, hex_color) sorted descending."""
    total = sum(v for v in lang_bytes.values() if v > 0)
    if total <= 0:
        return []
    ranked = sorted(
        ((k, v) for k, v in lang_bytes.items() if v > 0),
        key=lambda item: item[1],
        reverse=True,
    )[:top_n]
    return [
        (name, round((size / total) * 100.0, 1), PALETTE[idx % len(PALETTE)])
        for idx, (name, size) in enumerate(ranked)
    ]


def _bucket_weekly_commits(iso_dates: list[str], weeks: int = 16) -> list[int]:
    """Bucket ISO-8601 commit timestamps into the last `weeks` weekly bins."""
    now = datetime.now(timezone.utc)
    buckets = [0] * weeks
    for raw in iso_dates:
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        age_days = (now - dt).days
        if 0 <= age_days < weeks * 7:
            idx = weeks - 1 - (age_days // 7)
            buckets[idx] += 1
    return buckets


def fetch_graphql_stats(username: str, token: str) -> dict:
    """Query GraphQL contributionsCollection (includes private if PAT has repo scope)."""
    payload = _request_json(
        "https://api.github.com/graphql",
        token=token,
        data={"query": GRAPHQL_QUERY, "variables": {"login": username}},
    )
    if isinstance(payload, dict) and payload.get("errors"):
        raise RuntimeError(f"GraphQL errors: {payload['errors']}")
    user = payload["data"]["user"]
    repos = user["repositories"]["nodes"]
    stars = sum(int(r.get("stargazerCount", 0)) for r in repos)
    lang_bytes: dict[str, int] = {}
    for repo in repos:
        for edge in repo.get("languages", {}).get("edges", []):
            name = edge["node"]["name"]
            lang_bytes[name] = lang_bytes.get(name, 0) + int(edge.get("size", 0))

    cc = user["contributionsCollection"]
    cal = cc["contributionCalendar"]
    total_contribs = int(cal["totalContributions"])
    prs = int(cc["totalPullRequestContributions"])
    reviews = int(cc["totalPullRequestReviewContributions"])
    weekly = [
        sum(int(d["contributionCount"]) for d in w.get("contributionDays", []))
        for w in cal.get("weeks", [])[-16:]
    ]

    return {
        "repos": int(user["repositories"]["totalCount"]),
        "stars": stars,
        "commits": total_contribs,
        "secondary_label": "PRs & REVIEWS",
        "secondary_value": prs + reviews,
        "mode": "FULL TELEMETRY",
        "languages": compute_language_shares(lang_bytes),
        "weekly_commits": weekly,
    }


def fetch_public_stats(username: str, token: str | None = None) -> dict:
    """Query public REST endpoints using GITHUB_TOKEN (token-free default)."""
    q_user = urllib.parse.quote(username)
    repos = _request_json(
        f"https://api.github.com/users/{q_user}/repos?per_page=100&type=owner&sort=pushed",
        token=token,
    )
    owned = [r for r in repos if not r.get("fork")]
    stars = sum(int(r.get("stargazers_count", 0)) for r in owned)

    commit_count = 0
    commit_dates: list[str] = []
    lang_bytes: dict[str, int] = {}
    for repo in owned:
        q_repo = urllib.parse.quote(repo["name"])
        langs = _request_json(
            f"https://api.github.com/repos/{q_user}/{q_repo}/languages",
            token=token,
        )
        if isinstance(langs, dict):
            for lang, size in langs.items():
                lang_bytes[lang] = lang_bytes.get(lang, 0) + int(size)

        page = 1
        while True:
            commits = _request_json(
                f"https://api.github.com/repos/{q_user}/{q_repo}/commits?author={q_user}&per_page=100&page={page}",
                token=token,
            )
            commit_count += len(commits)
            for c in commits:
                date_str = (
                    c.get("commit", {}).get("author", {}).get("date")
                    or c.get("commit", {}).get("committer", {}).get("date")
                )
                if date_str:
                    commit_dates.append(date_str)
            if len(commits) < 100:
                break
            page += 1

    pr_search = _request_json(
        f"https://api.github.com/search/issues?q=author:{q_user}+type:pr+is:public",
        token=token,
    )
    pr_count = int(pr_search.get("total_count", 0)) if isinstance(pr_search, dict) else 0

    return {
        "repos": len(owned),
        "stars": stars,
        "commits": commit_count,
        "secondary_label": "PUBLIC PRs",
        "secondary_value": pr_count,
        "mode": "PUBLIC TELEMETRY",
        "languages": compute_language_shares(lang_bytes),
        "weekly_commits": _bucket_weekly_commits(commit_dates, weeks=16),
    }


def fetch_stats(
    username: str,
    github_token: str | None = None,
    stats_token: str | None = None,
) -> dict:
    """Prefer GH_STATS_TOKEN GraphQL when available; fall back cleanly to REST."""
    if stats_token:
        try:
            return fetch_graphql_stats(username, stats_token)
        except (urllib.error.HTTPError, urllib.error.URLError, KeyError, RuntimeError) as exc:
            print(f"Warning: GH_STATS_TOKEN GraphQL failed ({exc}); falling back to public REST.", file=sys.stderr)
    return fetch_public_stats(username, github_token)


def _render_gauge(cx: int, cy: int, value: int, label: str, color: str, cap: int) -> str:
    r = 34
    circ = 2 * 3.14159 * r
    ratio = min(1.0, max(0.08, value / max(1, cap)))
    dash = circ * ratio
    return f'''  <g>
    <circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#1E293B" stroke-width="5" />
    <circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" stroke-width="5" stroke-linecap="round"
      stroke-dasharray="{dash:.1f} {circ:.1f}" transform="rotate(-90 {cx} {cy})">
      <animate attributeName="stroke-dasharray" from="0 {circ:.1f}" to="{dash:.1f} {circ:.1f}" dur="1.4s" fill="freeze" />
    </circle>
    <text x="{cx}" y="{cy + 7}" text-anchor="middle" class="mono num" fill="#F8FAFC">{value}</text>
    <text x="{cx}" y="{cy + 56}" text-anchor="middle" class="mono lbl">{html.escape(label)}</text>
  </g>'''


def _render_sparkline(weekly: list[int]) -> str:
    x0, y0, w, h = 38.0, 174.0, 784.0, 56.0
    if not weekly:
        return (
            f'<line x1="{x0}" y1="{y0 + h}" x2="{x0 + w}" y2="{y0 + h}" stroke="#1E293B" stroke-width="1.5" />'
            f'<text x="{x0}" y="{y0 + 34}" class="mono legend">AWAITING VELOCITY SAMPLES</text>'
        )
    peak = max(weekly) or 1
    n = len(weekly)
    step = w / max(1, n - 1)
    pts: list[tuple[float, float]] = []
    for i, val in enumerate(weekly):
        px = x0 + i * step
        py = y0 + h - (val / peak) * (h - 8)
        pts.append((px, py))

    poly_pts = " ".join(f"{px:.1f},{py:.1f}" for px, py in pts)
    area_pts = f"{x0:.1f},{y0 + h:.1f} " + poly_pts + f" {pts[-1][0]:.1f},{y0 + h:.1f}"
    dots = "".join(
        f'<circle cx="{px:.1f}" cy="{py:.1f}" r="2.5" fill="#22D3EE" />'
        for px, py in pts[:-1]
    )
    lx, ly = pts[-1]
    return f'''  <polygon points="{area_pts}" fill="url(#sparkArea)" />
  <polyline points="{poly_pts}" fill="none" stroke="#22D3EE" stroke-width="2" stroke-linejoin="round" />
  {dots}
  <circle cx="{lx:.1f}" cy="{ly:.1f}" r="4" fill="#10B981">
    <animate attributeName="r" values="3.5;6;3.5" dur="2s" repeatCount="indefinite" />
  </circle>'''


def render_aura_stats_svg(stats: dict) -> str:
    """Render the Mission-Control Telemetry Console SVG."""
    repos = int(stats["repos"])
    stars = int(stats["stars"])
    commits = int(stats["commits"])
    sec_val = int(stats["secondary_value"])
    sec_label = str(stats["secondary_label"])
    mode = html.escape(str(stats["mode"]))
    languages: list[tuple[str, float, str]] = stats.get("languages", [])
    weekly: list[int] = stats.get("weekly_commits", [])

    commit_label = "CONTRIBUTIONS" if mode == "FULL TELEMETRY" else "COMMITS"
    gauges = "\n".join([
        _render_gauge(121, 92, repos, "REPOSITORIES", "#22D3EE", 25),
        _render_gauge(327, 92, stars, "STARS", "#A78BFA", 20),
        _render_gauge(533, 92, commits, commit_label, "#10B981", max(100, commits)),
        _render_gauge(739, 92, sec_val, sec_label, "#FBBF24", 20),
    ])

    spark = _render_sparkline(weekly)

    bar_width = 784.0
    bar_x = 38.0
    bar_y = 264.0
    bar_segments: list[str] = []
    legend_items: list[str] = []

    if languages:
        total_pct = sum(pct for _, pct, _ in languages) or 100.0
        cursor_x = bar_x
        legend_x = 38
        for idx, (lang, pct, color) in enumerate(languages):
            seg_w = (pct / total_pct) * bar_width
            if idx == len(languages) - 1:
                seg_w = max(0.0, (bar_x + bar_width) - cursor_x)
            bar_segments.append(
                f'<rect x="{cursor_x:.1f}" y="{bar_y:.1f}" width="{seg_w:.1f}" height="7" rx="2" fill="{color}" />'
            )
            cursor_x += seg_w
            safe_lang = html.escape(lang)
            legend_items.append(
                f'<circle cx="{legend_x}" cy="292" r="4" fill="{color}" />'
                f'<text x="{legend_x + 10}" y="296" class="mono legend">{safe_lang} {pct:.1f}%</text>'
            )
            legend_x += 156
    else:
        bar_segments.append(
            f'<rect x="{bar_x:.1f}" y="{bar_y:.1f}" width="{bar_width:.1f}" height="7" rx="3.5" fill="#1F2937" />'
        )
        legend_items.append(
            '<text x="38" y="296" class="mono legend">NO LANGUAGE DATA</text>'
        )

    return f'''<svg width="860" height="320" viewBox="0 0 860 320" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="border" x1="0" y1="0" x2="860" y2="0" gradientUnits="userSpaceOnUse">
      <stop stop-color="#22D3EE" />
      <stop offset="0.5" stop-color="#8B5CF6" />
      <stop offset="1" stop-color="#10B981" />
    </linearGradient>
    <linearGradient id="beam" x1="-120" y1="0" x2="120" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#22D3EE" stop-opacity="0" />
      <stop offset="0.5" stop-color="#22D3EE" stop-opacity="0.85" />
      <stop offset="1" stop-color="#8B5CF6" stop-opacity="0" />
      <animateTransform attributeName="gradientTransform" type="translate" from="-120 0" to="980 0" dur="4.5s" repeatCount="indefinite" />
    </linearGradient>
    <linearGradient id="sparkArea" x1="0" y1="174" x2="0" y2="230" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#22D3EE" stop-opacity="0.35" />
      <stop offset="1" stop-color="#22D3EE" stop-opacity="0.0" />
    </linearGradient>
    <radialGradient id="g1" cx="15%" cy="25%" r="45%">
      <stop stop-color="#22D3EE" stop-opacity="0.14" />
      <stop offset="1" stop-color="#22D3EE" stop-opacity="0" />
    </radialGradient>
    <radialGradient id="g2" cx="85%" cy="75%" r="45%">
      <stop stop-color="#8B5CF6" stop-opacity="0.16" />
      <stop offset="1" stop-color="#8B5CF6" stop-opacity="0" />
    </radialGradient>
    <style>
      .mono {{ font-family: "JetBrains Mono", Consolas, monospace; }}
      .hdr {{ font-size: 11px; letter-spacing: 3px; fill: #94A3B8; font-weight: 700; }}
      .badge {{ font-size: 10px; letter-spacing: 2px; fill: #22D3EE; font-weight: 700; }}
      .num {{ font-size: 20px; font-weight: 800; }}
      .lbl {{ font-size: 10px; letter-spacing: 2.5px; fill: #94A3B8; font-weight: 600; }}
      .legend {{ font-size: 11px; fill: #CBD5E1; }}
    </style>
  </defs>

  <rect x="1" y="1" width="858" height="318" rx="18" fill="#05060B" />
  <rect x="1" y="1" width="858" height="318" rx="18" fill="url(#g1)" />
  <rect x="1" y="1" width="858" height="318" rx="18" fill="url(#g2)" />
  <rect x="1.5" y="1.5" width="857" height="317" rx="17.5" fill="none" stroke="#1E293B" />
  <rect x="1.5" y="1.5" width="857" height="317" rx="17.5" fill="none" stroke="url(#border)" stroke-width="1.2" opacity="0.35" />
  <line x1="38" y1="2" x2="822" y2="2" stroke="url(#beam)" stroke-width="2" />

  <text x="38" y="34" class="mono hdr">MISSION CONTROL // ENGINEERING TELEMETRY</text>
  <circle cx="672" cy="30" r="4" fill="#10B981">
    <animate attributeName="opacity" values="1;0.35;1" dur="2.2s" repeatCount="indefinite" />
  </circle>
  <text x="684" y="34" class="mono badge">{mode}</text>

{gauges}

  <text x="38" y="164" class="mono hdr">16-WEEK COMMIT VELOCITY</text>
{spark}

  <text x="38" y="254" class="mono hdr">LANGUAGE DISTRIBUTION</text>
  {"".join(bar_segments)}
  {"".join(legend_items)}
</svg>
'''


def main() -> None:
    github_token = os.environ.get("GITHUB_TOKEN") or None
    stats_token = os.environ.get("GH_STATS_TOKEN") or None
    stats = fetch_stats(USERNAME, github_token=github_token, stats_token=stats_token)
    svg = render_aura_stats_svg(stats)
    SVG_PATH.parent.mkdir(parents=True, exist_ok=True)
    SVG_PATH.write_text(svg, encoding="utf-8")
    print(
        f"Updated telemetry ({stats['mode']}): repos={stats['repos']}, "
        f"stars={stats['stars']}, commits={stats['commits']}, "
        f"{stats['secondary_label']}={stats['secondary_value']}"
    )


if __name__ == "__main__":
    main()
