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

PKT = timezone(timedelta(hours=5))  # Asia/Karachi
FONT = "-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
LOCKSCREEN_FONT = "'SF Pro Rounded', 'SF Pro Display', ui-rounded, -apple-system, BlinkMacSystemFont, 'Segoe UI Variable Display', 'Segoe UI Light', 'Segoe UI', Helvetica, Arial, sans-serif"


def graphql(query: str, variables: dict, token: str) -> dict:
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "profile-obsidian-glass-cards",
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
                lang_colors[name] = edge["node"]["color"] or "#58A6FF"
        if not repos["pageInfo"]["hasNextPage"]:
            break
        cursor = repos["pageInfo"]["endCursor"]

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
            "total_range": f"{fmt_date(start_d, today.year)} – Present",
            "current": 0,
            "current_range": fmt_date(today, today.year),
            "longest": 0,
            "longest_range": fmt_date(today, today.year),
        }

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
            else f"{fmt_date(start_d, today.year)} – {fmt_date(end_d, today.year)}"
        )

    long_range = (
        fmt_date(longest_end, today.year)
        if longest_start == longest_end
        else f"{fmt_date(longest_start, today.year)} – {fmt_date(longest_end, today.year)}"
    )

    return {
        "total": total_contributions,
        "total_range": f"{fmt_date(active_dates[0], today.year)} – Present",
        "current": curr_len,
        "current_range": curr_range,
        "longest": longest_len,
        "longest_range": long_range,
    }


def obsidian_card_shell(uid: str, w: int, h: int, bg_decor: str, inner_svg: str, extra_defs: str = "") -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" fill="none">
  <defs>
    <clipPath id="{uid}-clip">
      <rect x="0.75" y="0.75" width="{w - 1.5}" height="{h - 1.5}" rx="18"/>
    </clipPath>
    <linearGradient id="{uid}-bg" x1="0" y1="0" x2="{w}" y2="{h}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#11151C"/>
      <stop offset="50%" stop-color="#0D1117"/>
      <stop offset="100%" stop-color="#0A0D12"/>
    </linearGradient>
    <linearGradient id="{uid}-sheen" x1="0" y1="0" x2="0" y2="78" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.065"/>
      <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="{uid}-border" x1="0" y1="0" x2="{w}" y2="{h}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.22"/>
      <stop offset="48%" stop-color="#FFFFFF" stop-opacity="0.07"/>
      <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0.14"/>
    </linearGradient>
    <linearGradient id="{uid}-glass-num" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.98"/>
      <stop offset="55%" stop-color="#F1F5F9" stop-opacity="0.86"/>
      <stop offset="100%" stop-color="#CBD5E1" stop-opacity="0.62"/>
    </linearGradient>
    {extra_defs}
  </defs>

  <g clip-path="url(#{uid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{uid}-bg)"/>
    {bg_decor}
    <rect x="0" y="0" width="{w}" height="78" fill="url(#{uid}-sheen)"/>
  </g>

  <rect x="0.75" y="0.75" width="{w - 1.5}" height="{h - 1.5}" rx="18" stroke="url(#{uid}-border)" stroke-width="1"/>
  {inner_svg}
</svg>
"""


def render_stats_svg(data: dict) -> str:
    w, h = 460, 218
    rows = [
        ("Total Stars", f"{data['stars']:,}", "#E3B341", "M8 1.5l1.95 3.95 4.35.63-3.15 3.07.74 4.35L8 11.45 4.11 13.5l.74-4.35L1.7 6.08l4.35-.63L8 1.5z"),
        ("Total Commits", f"{data['commits']:,}", "#39C5CF", "M8 5a3 3 0 100 6 3 3 0 000-6zm-6.5 3h3.5m6 0h3.5"),
        ("Total PRs", f"{data['prs']:,}", "#A371F7", "M5 3.5a1.5 1.5 0 100 3 1.5 1.5 0 000-3zm0 3v6m6-3a1.5 1.5 0 100 3 1.5 1.5 0 000-3zm0-3v3m0-3A2.5 2.5 0 008.5 4H8"),
        ("Total Issues", f"{data['issues']:,}", "#F78166", "M8 2a6 6 0 100 12A6 6 0 008 2zm0 3.2v3.2m0 2.3v.3"),
        ("Contributed to", f"{data['contributed_to']:,}", "#79C0FF", "M3 2.5h8.5a1.5 1.5 0 011.5 1.5v9.5H4.5A1.5 1.5 0 013 12V2.5zm0 8.5h10"),
    ]

    rows_svg = []
    for i, (label, val, icon_color, path_d) in enumerate(rows):
        y = 69 + i * 31
        rows_svg.append(
            f'<g transform="translate(24, {y - 12})">'
            f'<path d="{path_d}" stroke="{icon_color}" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
            f'</g>'
            f'<text x="48" y="{y}" fill="#C9D1D9" font-family="{FONT}" font-size="13.5" font-weight="400">{html.escape(label)}</text>'
            f'<text x="254" y="{y}" text-anchor="end" fill="#F0F6FC" font-family="{LOCKSCREEN_FONT}" font-size="14.5" font-weight="500">{html.escape(val)}</text>'
        )
        if i < len(rows) - 1:
            rows_svg.append(
                f'<line x1="24" y1="{y + 11}" x2="254" y2="{y + 11}" stroke="#FFFFFF" stroke-opacity="0.06" stroke-width="1"/>'
            )

    extra_defs = """
    <radialGradient id="st-halo" cx="362" cy="114" r="82" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#38BDF8" stop-opacity="0.20"/>
      <stop offset="55%" stop-color="#2DD4BF" stop-opacity="0.07"/>
      <stop offset="100%" stop-color="#0D1117" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="st-octo" x1="328" y1="80" x2="396" y2="148" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#E6F7FF"/>
      <stop offset="55%" stop-color="#A5E3F9"/>
      <stop offset="100%" stop-color="#60C5E8"/>
    </linearGradient>
    <filter id="st-glow" x="-35%" y="-35%" width="170%" height="170%">
      <feGaussianBlur stdDeviation="5.5" result="b"/>
      <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
    """

    bg_decor = '<circle cx="362" cy="114" r="82" fill="url(#st-halo)"/>'

    inner = f"""
    <!-- Header -->
    <g transform="translate(24, 21)">
      <path d="M8 1.5l1.95 3.95 4.35.63-3.15 3.07.74 4.35L8 11.45 4.11 13.5l.74-4.35L1.7 6.08l4.35-.63L8 1.5z"
            stroke="#8B949E" stroke-width="1.35" stroke-linejoin="round" fill="none"/>
    </g>
    <text x="46" y="34" fill="#F0F6FC" font-family="{LOCKSCREEN_FONT}" font-size="15.5" font-weight="500" letter-spacing="-0.2">GitHub Stats</text>
    <g transform="translate(148, 22)">
      <circle cx="6.5" cy="6.5" r="5.5" stroke="#6E7681" stroke-width="1.2" fill="none"/>
      <path d="M6.5 5.8v3.2m0-5.1v.3" stroke="#6E7681" stroke-width="1.25" stroke-linecap="round"/>
    </g>

    {''.join(rows_svg)}

    <!-- Concentric Glass Radar + Luminous Octocat -->
    <g transform="translate(362, 114)">
      <circle cx="0" cy="0" r="64" stroke="#7DD3FC" stroke-opacity="0.11" stroke-width="1" fill="none"/>
      <circle cx="0" cy="0" r="52" stroke="#7DD3FC" stroke-opacity="0.20" stroke-width="1.2" fill="#FFFFFF" fill-opacity="0.02"/>
      <circle cx="0" cy="0" r="41" stroke="#E0F2FE" stroke-opacity="0.26" stroke-width="1.2" fill="#0B111A" fill-opacity="0.55"/>

      <circle cx="44" cy="-27" r="2.2" fill="#7DD3FC" fill-opacity="0.85"/>
      <circle cx="-48" cy="20" r="1.8" fill="#5EEAD4" fill-opacity="0.75"/>
      <circle cx="24" cy="59" r="1.6" fill="#93C5FD" fill-opacity="0.7"/>

      <circle cx="0" cy="0" r="32.5" fill="#131A24"/>
      <g transform="translate(-33, -33) scale(2.75)" filter="url(#st-glow)">
        <path fill="url(#st-octo)" d="M12 .5A11.5 11.5 0 008.36 22.9c.58.1.79-.25.79-.56v-2.1c-3.2.7-3.88-1.54-3.88-1.54-.52-1.34-1.28-1.7-1.28-1.7-1.05-.72.08-.7.08-.7 1.16.08 1.77 1.2 1.77 1.2 1.03 1.77 2.7 1.26 3.36.96.1-.75.4-1.26.73-1.55-2.55-.29-5.24-1.28-5.24-5.7 0-1.26.45-2.29 1.19-3.1-.12-.29-.52-1.47.11-3.06 0 0 .97-.31 3.17 1.18a11 11 0 015.78 0c2.2-1.49 3.17-1.18 3.17-1.18.63 1.59.23 2.77.11 3.06.74.81 1.19 1.84 1.19 3.1 0 4.43-2.7 5.4-5.26 5.69.42.36.79 1.06.79 2.14v3.18c0 .31.21.67.8.56A11.5 11.5 0 0012 .5z"/>
      </g>
    </g>
    """
    return obsidian_card_shell("st", w, h, bg_decor, inner, extra_defs)


def render_langs_svg(data: dict) -> str:
    w, h = 460, 218
    langs = data["languages"]
    cx, cy, r = 368, 114, 52
    circ = 2 * math.pi * r
    gap = 2.6 if len(langs) > 1 else 0.0

    rows_svg = []
    arcs_svg = []
    offset = 0.0
    for i, lang in enumerate(langs):
        y = 69 + i * 31
        raw_name = lang["name"]
        display_name = raw_name if len(raw_name) <= 16 else raw_name[:15] + "…"
        name = html.escape(display_name)
        color = html.escape(lang["color"])
        pct = lang["pct"]
        bar_w = max(4.0, (pct / 100.0) * 48.0)

        rows_svg.append(
            f'<circle cx="29" cy="{y - 4.5}" r="4.5" fill="{color}"/>'
            f'<text x="42" y="{y}" fill="#D0D7DE" font-family="{FONT}" font-size="13" font-weight="400">{name}</text>'
            f'<rect x="176" y="{y - 7.5}" width="48" height="5" rx="2.5" fill="#FFFFFF" fill-opacity="0.09"/>'
            f'<rect x="176" y="{y - 7.5}" width="{bar_w:.1f}" height="5" rx="2.5" fill="{color}"/>'
            f'<text x="274" y="{y}" text-anchor="end" fill="#8B949E" font-family="{LOCKSCREEN_FONT}" font-size="12.5" font-weight="500">{pct:.1f}%</text>'
        )
        if i < len(langs) - 1:
            rows_svg.append(
                f'<line x1="24" y1="{y + 11}" x2="274" y2="{y + 11}" stroke="#FFFFFF" stroke-opacity="0.06" stroke-width="1"/>'
            )

        seg = (pct / 100.0) * circ
        arc_len = max(seg - gap, 1.5)
        arcs_svg.append(
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" stroke-width="15" '
            f'stroke-dasharray="{arc_len:.2f} {circ:.2f}" stroke-dashoffset="{-offset:.2f}" '
            f'transform="rotate(-90 {cx} {cy})"/>'
        )
        offset += seg

    top_raw = langs[0]["name"] if langs else "Code"
    top_name = html.escape(top_raw if len(top_raw) <= 17 else top_raw[:16] + "…")
    top_pct = f"{langs[0]['pct']:.1f}%" if langs else "—"
    top_name_size = "9.0" if len(top_raw) > 12 else "10.0"

    extra_defs = """
    <radialGradient id="lg-halo" cx="368" cy="114" r="78" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#F97316" stop-opacity="0.12"/>
      <stop offset="60%" stop-color="#14B8A6" stop-opacity="0.06"/>
      <stop offset="100%" stop-color="#0D1117" stop-opacity="0"/>
    </radialGradient>
    """
    bg_decor = '<circle cx="368" cy="114" r="78" fill="url(#lg-halo)"/>'

    inner = f"""
    <!-- Header -->
    <g transform="translate(24, 21)">
      <path d="M5.5 3.5L1.5 8l4 4.5M10.5 3.5l4 4.5-4 4.5" stroke="#8B949E" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" fill="none"/>
    </g>
    <text x="46" y="34" fill="#F0F6FC" font-family="{LOCKSCREEN_FONT}" font-size="15.5" font-weight="500" letter-spacing="-0.2">Top Languages</text>

    {''.join(rows_svg)}

    <!-- Donut Chart with Lock Screen Glass Readout -->
    <circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#FFFFFF" stroke-opacity="0.06" stroke-width="15"/>
    {''.join(arcs_svg)}
    <circle cx="{cx}" cy="{cy}" r="39" fill="#0B0E14" stroke="#FFFFFF" stroke-opacity="0.08" stroke-width="1"/>
    <text x="{cx}" y="{cy + 3}" text-anchor="middle" fill="url(#lg-glass-num)" stroke="#FFFFFF" stroke-opacity="0.22" stroke-width="0.35"
          font-family="{LOCKSCREEN_FONT}" font-size="20" font-weight="300" letter-spacing="-0.6">{top_pct}</text>
    <text x="{cx}" y="{cy + 18}" text-anchor="middle" fill="#8B949E" font-family="{FONT}" font-size="{top_name_size}" font-weight="500">{top_name}</text>
    """
    return obsidian_card_shell("lg", w, h, bg_decor, inner, extra_defs)


def render_streak_svg(data: dict) -> str:
    w, h = 940, 206
    s = data["streak"]
    cx, cy, r = 470, 77, 43
    circ = 2 * math.pi * r
    notch = 36.0
    arc = circ - notch

    # Subtle green GitHub contribution mosaic fading in bottom-left corner
    greens = ["#0E4429", "#006D32", "#26A641", "#39D353"]
    mosaic = []
    cols, rows_n = 11, 7
    cell, gap_px = 6.5, 3.0
    start_x, start_y = 14.0, h - (rows_n * (cell + gap_px)) - 10.0
    for row in range(rows_n):
        for col in range(cols):
            dist = (col / cols) * 0.95 + ((rows_n - 1 - row) / rows_n) * 0.95
            if dist > 1.08:
                continue
            level = (row * 5 + col * 3) % len(greens)
            opacity = max(0.05, (1.0 - dist * 0.85) * 0.48)
            mx = start_x + col * (cell + gap_px)
            my = start_y + row * (cell + gap_px)
            mosaic.append(
                f'<rect x="{mx:.1f}" y="{my:.1f}" width="{cell}" height="{cell}" rx="1.5" '
                f'fill="{greens[level]}" fill-opacity="{opacity:.2f}"/>'
            )

    extra_defs = f"""
    <radialGradient id="sk-center-glow" cx="{cx}" cy="{cy}" r="102" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#F59E0B" stop-opacity="0.18"/>
      <stop offset="52%" stop-color="#EA580C" stop-opacity="0.06"/>
      <stop offset="100%" stop-color="#0D1117" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="sk-ring" x1="{cx - r}" y1="{cy - r}" x2="{cx + r}" y2="{cy + r}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FFE4B5"/>
      <stop offset="48%" stop-color="#F59E0B"/>
      <stop offset="100%" stop-color="#EA580C"/>
    </linearGradient>
    <linearGradient id="sk-flame" x1="0" y1="0" x2="0" y2="24" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FFF7D6"/>
      <stop offset="52%" stop-color="#FBBF24"/>
      <stop offset="100%" stop-color="#EA580C"/>
    </linearGradient>
    <linearGradient id="sk-div" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0"/>
      <stop offset="50%" stop-color="#FFFFFF" stop-opacity="0.11"/>
      <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>
    </linearGradient>
    <filter id="sk-ring-glow" x="-45%" y="-45%" width="190%" height="190%">
      <feGaussianBlur stdDeviation="4.2" result="b"/>
      <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
    <filter id="sk-flame-glow" x="-60%" y="-60%" width="220%" height="220%">
      <feGaussianBlur stdDeviation="2.8" result="b"/>
      <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
    """

    bg_decor = f'<circle cx="{cx}" cy="{cy}" r="102" fill="url(#sk-center-glow)"/>' + "".join(mosaic)

    longest_str = str(s["longest"])
    num_half_w = len(longest_str) * 11.5
    medal_x = 768 + num_half_w + 7

    inner = f"""
    <!-- Left: Total Contributions -->
    <text x="165" y="92" text-anchor="middle" fill="url(#sk-glass-num)" stroke="#FFFFFF" stroke-opacity="0.22" stroke-width="0.45"
          font-family="{LOCKSCREEN_FONT}" font-size="44" font-weight="300" letter-spacing="-1.6">{s['total']:,}</text>
    <text x="165" y="126" text-anchor="middle" fill="#D0D7DE" font-family="{FONT}" font-size="11.2" font-weight="600" letter-spacing="1.4">TOTAL CONTRIBUTIONS</text>
    <text x="165" y="148" text-anchor="middle" fill="#7D8590" font-family="{FONT}" font-size="12" font-weight="400" letter-spacing="0.2">{html.escape(s['total_range'])}</text>

    <!-- Hairline Vertical Dividers -->
    <rect x="318" y="34" width="1" height="138" fill="url(#sk-div)"/>
    <rect x="622" y="34" width="1" height="138" fill="url(#sk-div)"/>

    <!-- Center: Current Streak with Classy Champagne-Amber Glass Ring -->
    <circle cx="{cx}" cy="{cy}" r="{r + 7}" fill="none" stroke="#FFE4B5" stroke-opacity="0.09" stroke-width="1"/>
    <circle cx="{cx}" cy="{cy}" r="{r}" fill="#0B0F17" fill-opacity="0.52" stroke="#FFFFFF" stroke-opacity="0.07" stroke-width="3.8"/>
    <circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="url(#sk-ring)" stroke-width="3.8"
            stroke-linecap="round" stroke-dasharray="{arc:.2f} {circ:.2f}"
            transform="rotate(-64 {cx} {cy})" filter="url(#sk-ring-glow)"/>

    <!-- Refined Ember Flame -->
    <g transform="translate({cx - 10.5}, {cy - r - 12.5}) scale(0.86)" filter="url(#sk-flame-glow)">
      <path fill="url(#sk-flame)" d="M13.2 1.2c.4 3.4-1.7 5.6-3.3 7.4-1.4 1.6-2.5 3.1-2.5 5.3a5.8 5.8 0 0011.6 0c0-3.2-1.8-6-4-8.1-.1 1.7-.9 2.9-2 3.6.7-2.6.9-5.6.2-8.2z"/>
    </g>

    <text x="{cx}" y="{cy + 14}" text-anchor="middle" fill="url(#sk-glass-num)" stroke="#FFFFFF" stroke-opacity="0.26" stroke-width="0.45"
          font-family="{LOCKSCREEN_FONT}" font-size="40" font-weight="300" letter-spacing="-1.0">{s['current']}</text>
    <text x="{cx}" y="155" text-anchor="middle" fill="#F6C89F" font-family="{FONT}" font-size="11.4" font-weight="600" letter-spacing="1.6">CURRENT STREAK</text>
    <text x="{cx}" y="176" text-anchor="middle" fill="#7D8590" font-family="{FONT}" font-size="12" font-weight="400" letter-spacing="0.2">{html.escape(s['current_range'])}</text>

    <!-- Right: Longest Streak + Subtle Medal Icon -->
    <text x="768" y="92" text-anchor="middle" fill="url(#sk-glass-num)" stroke="#FFFFFF" stroke-opacity="0.22" stroke-width="0.45"
          font-family="{LOCKSCREEN_FONT}" font-size="44" font-weight="300" letter-spacing="-1.6">{longest_str}</text>
    <g transform="translate({medal_x:.1f}, 67)">
      <circle cx="7.5" cy="6.5" r="5" stroke="#8B949E" stroke-width="1.35" fill="none"/>
      <path d="M4.8 11L3.8 17.8 7.5 15.8 11.2 17.8 10.2 11" stroke="#8B949E" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round" fill="none"/>
    </g>
    <text x="775" y="126" text-anchor="middle" fill="#D0D7DE" font-family="{FONT}" font-size="11.2" font-weight="600" letter-spacing="1.4">LONGEST STREAK</text>
    <text x="775" y="148" text-anchor="middle" fill="#7D8590" font-family="{FONT}" font-size="12" font-weight="400" letter-spacing="0.2">{html.escape(s['longest_range'])}</text>
    """
    return obsidian_card_shell("sk", w, h, bg_decor, inner, extra_defs)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate obsidian glass GitHub profile SVG cards.")
    parser.add_argument("--user", default="chahmedraza089", help="GitHub username")
    parser.add_argument("--out", default="profile-cards", help="Output directory")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or os.environ.get("TOKEN")
    if not token:
        sys.exit("Missing GITHUB_TOKEN environment variable.")

    data = fetch_profile_data(args.user, token)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "stats.svg").write_text(render_stats_svg(data), encoding="utf-8")
    (out_dir / "top-langs.svg").write_text(render_langs_svg(data), encoding="utf-8")
    (out_dir / "streak.svg").write_text(render_streak_svg(data), encoding="utf-8")
    print(f"Generated obsidian glass cards for {args.user} in {out_dir}/")


if __name__ == "__main__":
    main()
