#!/usr/bin/env python3
"""Generate repository-scoped activity using only Python's standard library."""

import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
import email.utils
import html
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time as clock
import urllib.error
import urllib.parse
import urllib.request

USER = "r1w1s1"
REPO = "NixOS/nixpkgs"
API = "https://api.github.com"
BEGIN = "<!-- nixpkgs-activity:start -->"
END = "<!-- nixpkgs-activity:end -->"
UTC = timezone.utc


class ActivityError(Exception):
    """A failure that must not replace published data."""


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def iso(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


class GitHub:
    def __init__(self, token=None, opener=urllib.request.urlopen, sleep=clock.sleep):
        self.token = token
        self.opener = opener
        self.sleep = sleep

    def get(self, path, params=None):
        url = API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "nixpkgs-activity",
                   "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        for attempt in range(4):
            try:
                with self.opener(urllib.request.Request(url, headers=headers), timeout=45) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                exc.close()
                # Never log response bodies, request headers, or credentials.
                retry = exc.code in (429, 500, 502, 503, 504) or (
                    exc.code == 403 and (exc.headers.get("Retry-After") or
                                         exc.headers.get("X-RateLimit-Remaining") == "0"))
                delay = 2 ** attempt
                if exc.headers.get("Retry-After"):
                    value = exc.headers["Retry-After"]
                    try:
                        delay = float(value)
                    except ValueError:
                        delay = (email.utils.parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
                elif exc.headers.get("X-RateLimit-Remaining") == "0":
                    delay = max(1, float(exc.headers.get("X-RateLimit-Reset", 0)) - clock.time() + 1)
                if not retry or attempt == 3 or delay > 120:
                    raise ActivityError(f"GitHub HTTP {exc.code}; existing output preserved. Retry later.") from None
                self.sleep(max(1, delay))
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt == 3:
                    raise ActivityError("GitHub connection failed; existing output preserved.") from None
                self.sleep(2 ** attempt)
            except (ValueError, UnicodeError):
                raise ActivityError("Invalid GitHub response; existing output preserved.") from None
        raise ActivityError("GitHub retry limit reached")

    def pages(self, path):
        result = []
        for page in range(1, 10001):
            batch = self.get(path, {"per_page": 100, "page": page})
            if not isinstance(batch, list):
                raise ActivityError("Unexpected paginated response")
            result.extend(batch)
            if len(batch) < 100:
                return result
        raise ActivityError("Pagination safety limit exceeded")

    def search(self, qualifiers, start, end):
        """Split created-time ranges to avoid GitHub Search's 1,000-result cap."""
        query = f"repo:{REPO} {qualifiers} created:{iso(start)}..{iso(end)}"
        params = {"q": query, "per_page": 100, "page": 1, "sort": "created", "order": "asc"}
        first = self.get("/search/issues", params)
        self.check_search(first)
        count = first["total_count"]
        if count > 1000:
            seconds = int((end - start).total_seconds())
            if seconds < 1:
                raise ActivityError("Search exceeds 1,000 results in a single second")
            middle = start + timedelta(seconds=seconds // 2)
            return self.search(qualifiers, start, middle) + self.search(
                qualifiers, middle + timedelta(seconds=1), end)
        result = list(first["items"])
        for page in range(2, (count + 99) // 100 + 1):
            params["page"] = page
            response = self.get("/search/issues", params)
            self.check_search(response)
            if response["total_count"] != count:
                raise ActivityError("Search changed during pagination; retry later")
            result.extend(response["items"])
        if len(result) != count or len({item["id"] for item in result}) != count:
            raise ActivityError("Incomplete or unstable search results")
        return result

    @staticmethod
    def check_search(response):
        if (not isinstance(response, dict) or response.get("incomplete_results") is not False
                or not isinstance(response.get("total_count"), int)
                or not isinstance(response.get("items"), list)):
            raise ActivityError("GitHub returned incomplete search results")


def collect(api, now):
    start = datetime.combine(now.date() - timedelta(days=364), time.min, UTC)
    # Search timestamps have second precision; all comparisons use this same snapshot.
    now = now.replace(microsecond=0)
    prs = api.search(f"is:pr author:{USER}", start, now)
    issues = api.search(f"is:issue author:{USER}", start, now)
    # No updated/created window here: a recent review may be on an old PR.
    candidates = api.search(f"is:pr reviewed-by:{USER}", datetime(1970, 1, 1, tzinfo=UTC), now)
    events = []
    counts = dict(prs=0, merged=0, open=0, issues=0, reviews=0)

    def check_item(item, kind):
        expected = f"https://github.com/{REPO}/{'pull' if kind == 'pr' else 'issues'}/{item['number']}"
        if (item["user"]["login"].casefold() != USER.casefold() or
                item["html_url"] != expected or not start <= timestamp(item["created_at"]) <= now):
            raise ActivityError("Search returned an unexpected author, repository, or date")

    def event(kind, item, when, url, identity):
        if not url.startswith(f"https://github.com/{REPO}/"):
            raise ActivityError("Unexpected contribution URL")
        events.append(dict(kind=kind, title=item["title"], number=item["number"],
                           at=when, url=url, identity=identity))

    for item in prs:
        check_item(item, "pr")
        pr = api.get(f"/repos/{REPO}/pulls/{item['number']}")
        if (pr["base"]["repo"]["full_name"] != REPO or
                pr["user"]["login"].casefold() != USER.casefold() or
                pr["number"] != item["number"]):
            raise ActivityError("Unexpected pull request data")
        counts["prs"] += 1
        counts["merged"] += pr["merged_at"] is not None
        counts["open"] += pr["state"] == "open"
        event("PR", item, timestamp(item["created_at"]), item["html_url"], f"pr:{item['id']}")
    for item in issues:
        check_item(item, "issue")
        counts["issues"] += 1
        event("Issue", item, timestamp(item["created_at"]), item["html_url"], f"issue:{item['id']}")
    for item in candidates:
        if item["html_url"] != f"https://github.com/{REPO}/pull/{item['number']}":
            raise ActivityError("Unexpected review candidate")
        for review in api.pages(f"/repos/{REPO}/pulls/{item['number']}/reviews"):
            if not review.get("user") or review["user"]["login"].casefold() != USER.casefold():
                continue
            if not review.get("submitted_at") or review["state"] == "PENDING":
                continue
            when = timestamp(review["submitted_at"])
            if start <= when <= now:
                counts["reviews"] += 1
                event("Review", item, when, review["html_url"], f"review:{review['id']}")
    if len({e["identity"] for e in events}) != len(events):
        raise ActivityError("Duplicate contribution records")
    return start, now, counts, sorted(events, key=lambda e: (e["at"], e["identity"]), reverse=True)


def render_svg(start, now, counts, events):
    daily = Counter(e["at"].date() for e in events)
    first = start.date() - timedelta(days=(start.weekday() + 1) % 7)
    columns = ((now.date() - first).days // 7) + 1
    width = 800
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="286" viewBox="0 0 {width} 286" role="img" aria-labelledby="title desc">',
             '<title id="title">Nixpkgs Contribution Activity</title>',
             f'<desc id="desc">{len(events)} contributions by {USER} to {REPO}, {start.date()} through {now.date()} UTC. '
             f'{counts["prs"]} PRs, {counts["merged"]} merged, {counts["open"]} open, {counts["issues"]} issues, {counts["reviews"]} reviews.</desc>',
             '<style>text{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;fill:#24292f}.muted{fill:#57606a}.panel{fill:#ffffff;stroke:#d0d7de}.cell{fill:#ebedf0}.l1{fill:#b3d3ef}.l2{fill:#7eb3df}.l3{fill:#5277c3}.l4{fill:#405e9b}@media(prefers-color-scheme:dark){text{fill:#e6edf3}.muted{fill:#9198a1}.panel{fill:#0d1117;stroke:#30363d}.cell{fill:#21262d}.l1{fill:#294867}.l2{fill:#416b96}.l3{fill:#5277c3}.l4{fill:#7eb3df}}</style>',
             '<rect class="panel" x=".5" y=".5" width="799" height="285" rx="8"/>',
             '<text x="24" y="32" font-size="17" font-weight="600">Nixpkgs Contribution Activity</text>',
             f'<text class="muted" x="24" y="54" font-size="12">{USER} · {REPO} · {start.date()} – {now.date()} UTC</text>']
    x0, y0, pitch = 58, 85, 13
    for row, label in ((1, "Mon"), (3, "Wed"), (5, "Fri")):
        parts.append(f'<text class="muted" x="24" y="{y0 + row * pitch + 9}" font-size="9">{label}</text>')
    month = None
    for column in range(columns):
        for row in range(7):
            day = first + timedelta(days=column * 7 + row)
            if day < start.date() or day > now.date():
                continue
            if day.month != month:
                if day.day <= 7 or month is None:
                    parts.append(f'<text class="muted" x="{x0 + column * pitch}" y="76" font-size="9">{day:%b}</text>')
                month = day.month
            n = daily[day]
            level = 0 if n == 0 else 1 if n == 1 else 2 if n <= 3 else 3 if n <= 6 else 4
            parts.append(f'<rect class="cell l{level}" x="{x0 + column * pitch}" y="{y0 + row * pitch}" width="10" height="10" rx="2"><title>{day}: {n} contributions</title></rect>')
    parts.append(f'<text class="muted" x="24" y="195" font-size="11">{len(events)} contributions · PRs + issues + submitted reviews</text>')
    parts.append('<text class="muted" x="558" y="195" font-size="10">Less</text>')
    for i in range(5):
        parts.append(f'<rect class="cell l{i}" x="{588 + 14 * i}" y="186" width="10" height="10" rx="2"/>')
    parts.append('<text class="muted" x="663" y="195" font-size="10">More</text>')
    for i, (key, label) in enumerate((("prs", "Total PRs"), ("merged", "Merged"), ("open", "Open"), ("issues", "Issues"), ("reviews", "Reviews"))):
        x = 24 + i * 153
        parts.append(f'<text x="{x}" y="235" font-size="23" font-weight="600">{counts[key]}</text><text class="muted" x="{x}" y="258" font-size="12">{label}</text>')
    parts.append('</svg>')
    return "\n".join(parts) + "\n"


def markdown_title(value):
    value = " ".join(value.split())
    value = html.escape(value, quote=False)
    return re.sub(r"([\\`*_{}\[\]()!|])", r"\\\1", value)


def render_section(start, now, counts, events):
    lines = [BEGIN, "## Nixpkgs Contribution Activity", "",
             "![Nixpkgs contribution heatmap](nixpkgs-activity.svg)", "",
             f"**{start.date()} – {now.date()} (365 UTC calendar days, including today).**",
             f"Updated {now.date()} UTC. Only `{USER}` contributions to [`{REPO}`](https://github.com/{REPO}).", "",
             f"**PRs: {counts['prs']} · Merged: {counts['merged']} · Open: {counts['open']} · Issues: {counts['issues']} · Reviews: {counts['reviews']}**", "",
             "PRs and issues are counted by creation date. Merged/open are current statuses of those PRs,",
             "not merge events in the window. Each submitted review counts once, including reviews on older PRs;",
             "pending reviews, standalone comments, commits, and merge events are excluded from the heatmap.", "",
             "### Recent contributions", "",
             "Latest activity on up to five distinct PRs/issues.", ""]
    seen = set()
    for e in events:
        # PRs and issues share a number namespace within this single repository.
        if e["number"] in seen:
            continue
        seen.add(e["number"])
        lines.append(f"- {e['at'].date()} · {e['kind']} · [{markdown_title(e['title'])} (#{e['number']})]({e['url']})")
        if len(seen) == 5:
            break
    if not events:
        lines.append("No contributions in this window.")
    lines.extend(["", END])
    return "\n".join(lines)


def update_readme(original, section):
    if BEGIN not in original and END not in original:
        return original + ("" if original.endswith("\n\n") else "\n" if original.endswith("\n") else "\n\n") + section + "\n"
    if original.count(BEGIN) != 1 or original.count(END) != 1 or original.index(BEGIN) > original.index(END):
        raise ActivityError("README activity markers are malformed")
    before, rest = original.split(BEGIN)
    _, after = rest.split(END)
    return before + section + after


def publish(outputs):
    # Stage every file only after all requests, validation, and rendering succeed.
    staged = []
    try:
        for path, content in outputs:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix="." + path.name + ".", delete=False) as handle:
                staged.append((Path(handle.name), path))
                handle.write(content)
            os.chmod(handle.name, 0o644)
        for temporary, target in staged:
            os.replace(temporary, target)
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parents[1],
                        help="Directory containing README.md; also receives the SVG")
    args = parser.parse_args()
    try:
        original = (args.output_dir / "README.md").read_text(encoding="utf-8")
        start, now, counts, events = collect(GitHub(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")), datetime.now(UTC))
        svg = render_svg(start, now, counts, events)
        readme = update_readme(original, render_section(start, now, counts, events))
        publish([(args.output_dir / "nixpkgs-activity.svg", svg), (args.output_dir / "README.md", readme)])
        print(f"Updated {start.date()} through {now.date()} UTC: {counts}; {len(events)} events")
    except (ActivityError, OSError, KeyError, TypeError, ValueError) as exc:
        # Do not print arbitrary exception text, which could contain untrusted data.
        print(f"Activity update failed ({type(exc).__name__}); no successful API snapshot published.", file=sys.stderr)
        if isinstance(exc, ActivityError):
            print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
