import argparse
import html
import json
import math
import os
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Choose: "apple_blue", "vision_indigo", or "titanium_flame"
PALETTE = "apple_blue"

PALETTES = {
    "apple_blue": {
        "orb1": "#0A84FF",
        "orb2": "#30D5C8",
        "orb3": "#5E5CE6",
        "accent": "#64D2FF",
        "ring_start": "#0A84FF",
        "ring_mid": "#30D5C8",
        "ring_end": "#64D2FF",
        "flame_top": "#FFD60A",
        "flame_bot": "#FF6B00",
        "icon_start": "#0A84FF",
        "icon_end": "#30D5C8",
    },
    "vision_indigo": {
        "orb1": "#5E5CE6",
        "orb2": "#BF5AF2",
        "orb3": "#30D5C8",
        "accent": "#A78BFA",
        "ring_start": "#BF5AF2",
        "ring_mid": "#5E5CE6",
        "ring_end": "#30D5C8",
        "flame_top": "#FFD60A",
        "flame_bot": "#FF375F",
        "icon_start": "#BF5AF2",
        "icon_end": "#5E5CE6",
    },
    "titanium_flame": {
        "orb1": "#0A84FF",
        "orb2": "#FF6600",
        "orb3": "#636366",
        "accent": "#70B5FF",
        "ring_start": "#0A84FF",
        "ring_mid": "#FF9F0A",
        "ring_end": "#FF453A",
        "flame_top": "#FFD60A",
        "flame_bot": "#FF453A",
        "icon_start": "#0A84FF",
        "icon_end": "#FF6600",
    },
}

PKT = timezone(timedelta(hours=5))  # Asia/Karachi
FONT = "-apple-system, BlinkMacSystemFont, 'SF Pro Display', 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"


def graphql(query: str, variables: dict, token: str) -> dict:
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "profile-glass-cards",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"GitHub API HTTP {e.code}: {e.read().decode('utf-8', 'ignore')}") from e
    if payload.get("errors"):
        raise RuntimeError(payload["errors"][0].get("message", str(payload["errors"])))
    return payload["data"]


def fetch_profile_data(username: str, token: str) -> dict:
    base_query = """
    query($login: String!) {
      user(login: $login) {
        createdAt
        pullRequests { totalCount }
        issues { totalCount }
        repositoriesContributedTo(
          contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]
        ) { totalCount }
        contributionsCollection {
          contributionYears
        }
      }
    }
    """
    user = graphql(base_query, {"login": username}, token)["user"]
    if not user:
        raise RuntimeError(f"Could not resolve to a User with the login of '{username}'.")

    # Paginate owned non-fork repositories for stars and languages
    repo_query = """
    query($login: String!, $cursor: String) {
      user(login: $login) {
        repositories(
          first: 100
          ownerAffiliations: OWNER
          isFork: false
          after: $cursor
        ) {
          pageInfo { hasNextPage endCursor }
          nodes {
            stargazerCount
            languages(first: 10, orderBy: { field: SIZE, direction: DESC }) {
              edges {
                size
                node { name color }
              }
            }
          }
        }
      }
    }
    """
    total_stars = 0
    lang_sizes: dict[str, int] = {}
    lang_colors: dict[str, str] = {}
    cursor = None
    while True:
        repos = graphql(repo_query, {"login": username, "cursor": cursor}, token)["user"]["repositories"]
        for node in repos["nodes"]:
            total_stars += node["stargazerCount"]
            for edge in node["languages"]["edges"]:
                name = edge["node"]["name"]
                lang_sizes[name] = lang_sizes.get(name, 0) + edge["size"]
                lang_colors[name] = edge["node"]["color"] or "#64D2FF"
        if not repos["pageInfo"]["hasNextPage"]:
            break
        cursor = repos["pageInfo"]["endCursor"]

    # Fetch contribution calendar across all active years
    year_query = """
    query($login: String!, $from: DateTime!, $to: DateTime!) {
      user(login: $login) {
        contributionsCollection(from: $from, to: $to) {
          totalCommitContributions
          restrictedContributionsCount
          contributionCalendar {
            weeks {
              contributionDays {
                date
                contributionCount
              }
            }
          }
        }
      }
    }
    """
    years = sorted(set(user["contributionsCollection"]["contributionYears"] or [datetime.now(PKT).year]))
    total_commits = 0
    daily_counts: dict[str, int] = {}

    for yr in years:
        coll = graphql(
            year_query,
            {"login": username, "from": f"{yr}-01-01T00:00:00Z", "to": f"{yr}-12-31T23:59:59Z"},
            token,
        )["user"]["contributionsCollection"]
        total_commits += coll["totalCommitContributions"] + coll["restrictedContributionsCount"]
        for week in coll["contributionCalendar"]["weeks"]:
            for day in week["contributionDays"]:
                d = day["date"]
                daily_counts[d] = max(daily_counts.get(d, 0), day["contributionCount"])

    streak = compute_streaks(daily_counts, user["createdAt"])

    top_langs = sorted(lang_sizes.items(), key=lambda x: x[1], reverse=True)[:5]
    top_total = sum(sz for _, sz in top_langs) or 1
    languages = [
        {"name": name, "pct": (sz / top_total) * 100.0, "color": lang_colors[name]}
        for name, sz in top_langs
    ]

    return {
        "stars": total_stars,
        "commits": total_commits,
        "prs": user["pullRequests"]["totalCount"],
        "issues": user["issues"]["totalCount"],
        "contributed_to": user["repositoriesContributedTo"]["totalCount"],
        "languages": languages,
        "streak": streak,
    }


def fmt_date(d: date, current_year: int) -> str:
    if d.year == current_year:
        return f"{d.strftime('%b')} {d.day}"
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def compute_streaks(daily_counts: dict[str, int], created_at: str) -> dict:
    today = datetime.now(PKT).date()
    today_iso = today.isoformat()
    filtered = {k: v for k, v in daily_counts.items() if k <= today_iso}

    total_contributions = sum(filtered.values())
    active_dates = sorted(date.fromisoformat(d) for d, c in filtered.items() if c > 0)

    if not active_dates:
        start_d = date.fromisoformat(created_at[:10])
        return {
            "total": 0,
            "total_range": f"{fmt_date(start_d, today.year)} - Present",
            "current": 0,
            "current_range": fmt_date(today, today.year),
            "longest": 0,
            "longest_range": fmt_date(today, today.year),
        }

    # Longest streak
    longest_len = 0
    longest_start = active_dates[0]
    longest_end = active_dates[0]
    run_start = active_dates[0]
    run_len = 1
    for i in range(1, len(active_dates)):
        if active_dates[i] == active_dates[i - 1] + timedelta(days=1):
            run_len += 1
        else:
            if run_len >= longest_len:
                longest_len, longest_start, longest_end = run_len, run_start, active_dates[i - 1]
            run_start = active_dates[i]
            run_len = 1
    if run_len >= longest_len:
        longest_len, longest_start, longest_end = run_len, run_start, active_dates[-1]

    # Current streak (counts today, or yesterday if no commit yet today)
    active_set = set(active_dates)
    if today in active_set:
        end_d = today
    elif (today - timedelta(days=1)) in active_set:
        end_d = today - timedelta(days=1)
    else:
        end_d = None

    if end_d is None:
        curr_len = 0
        curr_range = "No active streak"
    else:
        start_d = end_d
        while (start_d - timedelta(days=1)) in active_set:
            start_d -= timedelta(days=1)
        curr_len = (end_d - start_d).days + 1
        curr_range = (
            fmt_date(end_d, today.year)
            if start_d == end_d
            else f"{fmt_date(start_d, today.year)} - {fmt_date(end_d, today.year)}"
        )

    long_range = (
        fmt_date(longest_end, today.year)
        if longest_start == longest_end
        else f"{fmt_date(longest_start, today.year)} - {fmt_date(longest_end, today.year)}"
    )

    return {
        "total": total_contributions,
        "total_range": f"{fmt_date(active_dates[0], today.year)} - Present",
        "current": curr_len,
        "current_range": curr_range,
        "longest": longest_len,
        "longest_range": long_range,
    }


def glass_shell(uid: str, w: int, h: int, pal: dict, orbs_svg: str, inner_svg: str, extra_defs: str = "") -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" fill="none">
  <defs>
    <clipPath id="{uid}-clip">
      <rect x="0.75" y="0.75" width="{w - 1.5}" height="{h - 1.5}" rx="20"/>
    </clipPath>
    <linearGradient id="{uid}-bg" x1="0" y1="0" x2="{w}" y2="{h}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#0B101B"/>
      <stop offset="55%" stop-color="#0D1320"/>
      <stop offset="100%" stop-color="#090D16"/>
    </linearGradient>
    <linearGradient id="{uid}-glass" x1="0" y1="0" x2="{w}" y2="{h}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.11"/>
      <stop offset="42%" stop-color="#FFFFFF" stop-opacity="0.035"/>
      <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0.065"/>
    </linearGradient>
    <linearGradient id="{uid}-sheen" x1="0" y1="0" x2="0" y2="90" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.14"/>
      <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="{uid}-border" x1="0" y1="0" x2="{w}" y2="{h}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.34"/>
      <stop offset="45%" stop-color="#FFFFFF" stop-opacity="0.07"/>
      <stop offset="100%" stop-color="{pal['accent']}" stop-opacity="0.26"/>
    </linearGradient>
    <filter id="{uid}-blur" x="-40%" y="-40%" width="180%" height="180%">
      <feGaussianBlur stdDeviation="38"/>
    </filter>
    {extra_defs}
  </defs>

  <g clip-path="url(#{uid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{uid}-bg)"/>
    <g filter="url(#{uid}-blur)">
      {orbs_svg}
    </g>
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{uid}-glass)"/>
    <ellipse cx="{w * 0.35:.1f}" cy="-10" rx="{w * 0.55:.1f}" ry="78" fill="url(#{uid}-sheen)"/>
  </g>

  <rect x="0.75" y="0.75" width="{w - 1.5}" height="{h - 1.5}" rx="20" stroke="url(#{uid}-border)" stroke-width="1.25"/>
  {inner_svg}
</svg>
"""


def render_stats_svg(data: dict, pal: dict) -> str:
    w, h = 460, 210
    rows = [
        ("Total Stars", f"{data['stars']:,}", "M8 1.5l1.95 3.95 4.35.63-3.15 3.07.74 4.35L8 11.45 4.11 13.5l.74-4.35L1.7 6.08l4.35-.63L8 1.5z"),
        ("Total Commits", f"{data['commits']:,}", "M8 5a3 3 0 100 6 3 3 0 000-6zm-6.5 3h3.5m6 0h3.5"),
        ("Total PRs", f"{data['prs']:,}", "M5 3.5a1.5 1.5 0 100 3 1.5 1.5 0 000-3zm0 3v6m6-3a1.5 1.5 0 100 3 1.5 1.5 0 000-3zm0-3v3m0-3A2.5 2.5 0 008.5 4H8"),
        ("Total Issues", f"{data['issues']:,}", "M8 2a6 6 0 100 12A6 6 0 008 2zm0 3.5v3m0 2.2v.3"),
        ("Contributed to", f"{data['contributed_to']:,}", "M3 2.5h8.5a1.5 1.5 0 011.5 1.5v9.5H4.5A1.5 1.5 0 013 12V2.5zm0 8.5h10"),
    ]

    rows_svg = []
    for i, (label, val, path_d) in enumerate(rows):
        y = 66 + i * 28
        rows_svg.append(
            f'<g transform="translate(26, {y - 11})">'
            f'<path d="{path_d}" stroke="{pal["accent"]}" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
            f'</g>'
            f'<text x="52" y="{y}" fill="#C9D1D9" font-family="{FONT}" font-size="13.5" font-weight="500">{html.escape(label)}</text>'
            f'<text x="248" y="{y}" text-anchor="end" fill="#F0F6FC" font-family="{FONT}" font-size="14" font-weight="700">{html.escape(val)}</text>'
        )

    extra_defs = f"""
    <linearGradient id="st-octo" x1="315" y1="62" x2="415" y2="162" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="{pal['icon_start']}"/>
      <stop offset="100%" stop-color="{pal['icon_end']}"/>
    </linearGradient>
    <filter id="st-glow" x="-30%" y="-30%" width="160%" height="160%">
      <feGaussianBlur stdDeviation="8" result="b"/>
      <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
    """

    orbs = (
        f'<circle cx="65" cy="30" r="85" fill="{pal["orb1"]}" fill-opacity="0.28"/>'
        f'<circle cx="400" cy="185" r="95" fill="{pal["orb2"]}" fill-opacity="0.22"/>'
        f'<circle cx="240" cy="120" r="70" fill="{pal["orb3"]}" fill-opacity="0.14"/>'
    )

    inner = f"""
    <text x="26" y="37" fill="{pal['accent']}" font-family="{FONT}" font-size="17" font-weight="700" letter-spacing="-0.2">GitHub Stats</text>
    {''.join(rows_svg)}
    <g transform="translate(362, 114)">
      <circle cx="0" cy="0" r="54" fill="#FFFFFF" fill-opacity="0.05" stroke="#FFFFFF" stroke-opacity="0.16" stroke-width="1.2"/>
      <circle cx="0" cy="0" r="46" fill="url(#st-octo)" fill-opacity="0.14"/>
      <g transform="translate(-38, -38) scale(3.16)" filter="url(#st-glow)">
        <path fill="url(#st-octo)" d="M12 .5A11.5 11.5 0 008.36 22.9c.58.1.79-.25.79-.56v-2.1c-3.2.7-3.88-1.54-3.88-1.54-.52-1.34-1.28-1.7-1.28-1.7-1.05-.72.08-.7.08-.7 1.16.08 1.77 1.2 1.77 1.2 1.03 1.77 2.7 1.26 3.36.96.1-.75.4-1.26.73-1.55-2.55-.29-5.24-1.28-5.24-5.7 0-1.26.45-2.29 1.19-3.1-.12-.29-.52-1.47.11-3.06 0 0 .97-.31 3.17 1.18a11 11 0 015.78 0c2.2-1.49 3.17-1.18 3.17-1.18.63 1.59.23 2.77.11 3.06.74.81 1.19 1.84 1.19 3.1 0 4.43-2.7 5.4-5.26 5.69.42.36.79 1.06.79 2.14v3.18c0 .31.21.67.8.56A11.5 11.5 0 0012 .5z"/>
      </g>
    </g>
    """
    return glass_shell("st", w, h, pal, orbs, inner, extra_defs)


def render_langs_svg(data: dict, pal: dict) -> str:
    w, h = 460, 210
    langs = data["languages"]
    cx, cy, r = 356, 114, 52
    circ = 2 * math.pi * r
    gap = 2.6 if len(langs) > 1 else 0.0

    rows_svg = []
    arcs_svg = []
    offset = 0.0
    for i, lang in enumerate(langs):
        y = 66 + i * 28
        name = html.escape(lang["name"])
        color = html.escape(lang["color"])
        pct = lang["pct"]
        rows_svg.append(
            f'<circle cx="32" cy="{y - 4}" r="5" fill="{color}"/>'
            f'<text x="48" y="{y}" fill="#D0D7DE" font-family="{FONT}" font-size="13.5" font-weight="500">{name}</text>'
            f'<text x="242" y="{y}" text-anchor="end" fill="#8B949E" font-family="{FONT}" font-size="12.5" font-weight="600">{pct:.1f}%</text>'
        )
        seg = (pct / 100.0) * circ
        arc_len = max(seg - gap, 1.5)
        arcs_svg.append(
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" stroke-width="15" '
            f'stroke-dasharray="{arc_len:.2f} {circ:.2f}" stroke-dashoffset="{-offset:.2f}" '
            f'transform="rotate(-90 {cx} {cy})"/>'
        )
        offset += seg

    top_name = html.escape(langs[0]["name"]) if langs else "Code"
    top_pct = f"{langs[0]['pct']:.0f}%" if langs else "—"

    orbs = (
        f'<circle cx="400" cy="35" r="90" fill="{pal["orb2"]}" fill-opacity="0.26"/>'
        f'<circle cx="70" cy="185" r="85" fill="{pal["orb1"]}" fill-opacity="0.24"/>'
        f'<circle cx="250" cy="95" r="70" fill="{pal["orb3"]}" fill-opacity="0.14"/>'
    )

    inner = f"""
    <text x="26" y="37" fill="{pal['accent']}" font-family="{FONT}" font-size="17" font-weight="700" letter-spacing="-0.2">Top Languages</text>
    {''.join(rows_svg)}
    <circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#FFFFFF" stroke-opacity="0.08" stroke-width="15"/>
    {''.join(arcs_svg)}
    <circle cx="{cx}" cy="{cy}" r="36" fill="#0B101B" fill-opacity="0.55" stroke="#FFFFFF" stroke-opacity="0.12" stroke-width="1"/>
    <text x="{cx}" y="{cy - 1}" text-anchor="middle" fill="#F0F6FC" font-family="{FONT}" font-size="17" font-weight="700">{top_pct}</text>
    <text x="{cx}" y="{cy + 15}" text-anchor="middle" fill="#8B949E" font-family="{FONT}" font-size="10.5" font-weight="600">{top_name}</text>
    """
    return glass_shell("lg", w, h, pal, orbs, inner)


def render_streak_svg(data: dict, pal: dict) -> str:
    w, h = 940, 195
    s = data["streak"]
    cx, cy, r = 470, 80, 42
    circ = 2 * math.pi * r
    notch = 38.0
    arc = circ - notch

    extra_defs = f"""
    <linearGradient id="sk-ring" x1="{cx - r}" y1="{cy - r}" x2="{cx + r}" y2="{cy + r}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="{pal['ring_start']}"/>
      <stop offset="52%" stop-color="{pal['ring_mid']}"/>
      <stop offset="100%" stop-color="{pal['ring_end']}"/>
    </linearGradient>
    <linearGradient id="sk-flame" x1="0" y1="0" x2="0" y2="24" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="{pal['flame_top']}"/>
      <stop offset="100%" stop-color="{pal['flame_bot']}"/>
    </linearGradient>
    <linearGradient id="sk-div" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0"/>
      <stop offset="50%" stop-color="#FFFFFF" stop-opacity="0.18"/>
      <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>
    </linearGradient>
    <filter id="sk-ring-glow" x="-40%" y="-40%" width="180%" height="180%">
      <feGaussianBlur stdDeviation="5" result="b"/>
      <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
    """

    orbs = (
        f'<circle cx="155" cy="175" r="105" fill="{pal["orb1"]}" fill-opacity="0.24"/>'
        f'<circle cx="470" cy="40" r="120" fill="{pal["orb2"]}" fill-opacity="0.22"/>'
        f'<circle cx="790" cy="165" r="105" fill="{pal["orb3"]}" fill-opacity="0.24"/>'
    )

    inner = f"""
    <!-- Left: Total Contributions -->
    <text x="160" y="84" text-anchor="middle" fill="#F0F6FC" font-family="{FONT}" font-size="34" font-weight="800" letter-spacing="-0.8">{s['total']:,}</text>
    <text x="160" y="120" text-anchor="middle" fill="{pal['accent']}" font-family="{FONT}" font-size="14.5" font-weight="600">Total Contributions</text>
    <text x="160" y="146" text-anchor="middle" fill="#8B949E" font-family="{FONT}" font-size="12.5" font-weight="500">{html.escape(s['total_range'])}</text>

    <!-- Dividers -->
    <rect x="318" y="34" width="1.2" height="128" fill="url(#sk-div)"/>
    <rect x="622" y="34" width="1.2" height="128" fill="url(#sk-div)"/>

    <!-- Center: Current Streak with Gradient Circle -->
    <circle cx="{cx}" cy="{cy}" r="{r}" fill="#FFFFFF" fill-opacity="0.035" stroke="#FFFFFF" stroke-opacity="0.10" stroke-width="6"/>
    <circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="url(#sk-ring)" stroke-width="6"
            stroke-linecap="round" stroke-dasharray="{arc:.2f} {circ:.2f}"
            transform="rotate(-64 {cx} {cy})" filter="url(#sk-ring-glow)"/>

    <!-- Flame Icon at top of ring -->
    <g transform="translate({cx - 11}, {cy - r - 14}) scale(0.92)">
      <path fill="url(#sk-flame)" d="M13.2 1.2c.4 3.4-1.7 5.6-3.3 7.4-1.4 1.6-2.5 3.1-2.5 5.3a5.8 5.8 0 0011.6 0c0-3.2-1.8-6-4-8.1-.1 1.7-.9 2.9-2 3.6.7-2.6.9-5.6.2-8.2z"/>
    </g>

    <text x="{cx}" y="{cy + 11}" text-anchor="middle" fill="#F0F6FC" font-family="{FONT}" font-size="32" font-weight="800">{s['current']}</text>
    <text x="{cx}" y="150" text-anchor="middle" fill="{pal['accent']}" font-family="{FONT}" font-size="14.5" font-weight="700">Current Streak</text>
    <text x="{cx}" y="172" text-anchor="middle" fill="#8B949E" font-family="{FONT}" font-size="12.5" font-weight="500">{html.escape(s['current_range'])}</text>

    <!-- Right: Longest Streak -->
    <text x="780" y="84" text-anchor="middle" fill="#F0F6FC" font-family="{FONT}" font-size="34" font-weight="800" letter-spacing="-0.8">{s['longest']}</text>
    <text x="780" y="120" text-anchor="middle" fill="{pal['accent']}" font-family="{FONT}" font-size="14.5" font-weight="600">Longest Streak</text>
    <text x="780" y="146" text-anchor="middle" fill="#8B949E" font-family="{FONT}" font-size="12.5" font-weight="500">{html.escape(s['longest_range'])}</text>
    """
    return glass_shell("sk", w, h, pal, orbs, inner, extra_defs)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Apple Glassmorphism GitHub profile SVG cards.")
    parser.add_argument("--user", default="chahmedraza089", help="GitHub username")
    parser.add_argument("--out", default="profile-cards", help="Output directory")
    parser.add_argument("--palette", default=PALETTE, choices=list(PALETTES.keys()))
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or os.environ.get("TOKEN")
    if not token:
        sys.exit("Missing GITHUB_TOKEN environment variable.")

    pal = PALETTES[args.palette]
    data = fetch_profile_data(args.user, token)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "stats.svg").write_text(render_stats_svg(data, pal), encoding="utf-8")
    (out_dir / "top-langs.svg").write_text(render_langs_svg(data, pal), encoding="utf-8")
    (out_dir / "streak.svg").write_text(render_streak_svg(data, pal), encoding="utf-8")
    print(f"Generated glassmorphism cards for {args.user} in {out_dir}/")


if __name__ == "__main__":
    main()
