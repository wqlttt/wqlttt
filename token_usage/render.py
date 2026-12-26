"""Render the existing profile's annual heatmaps from daily provider totals only."""
import hashlib
import re
from collections import Counter, defaultdict, deque
from datetime import date, timedelta
from pathlib import Path

THEMES = {
    'light': ('#1F1F23', '#6E6E76', '#EFEFF1 #FBE3D6 #F4B79A #E98A62 #D2602F #A3401A'),
    'dark': ('#E6E6EA', '#9A9AA3', '#24242A #4A2A1E #7A3E25 #B0552D #DE7441 #F7A273'),
}
COLORS = {
    'Anthropic': ('#D97757', '#E58A6B'), 'DeepSeek': ('#4D6BFE', '#7088FF'),
    'Cursor': ('#9A8F7A', '#B8AD98'), 'Antigravity': ('#1A73E8', '#8AB4F8'),
    'OpenAI': ('#6B6F9D', '#9A9EC9'), 'Other': ('#C9C9D1', '#5A5A62'),
    'Google': ('#188038', '#81C995'), 'xAI': ('#323238', '#D2D2D8'),
    'Zhipu': ('#7149BA', '#BF9CFB'), 'Moonshot': ('#007C96', '#67D7ED'),
    'Alibaba': ('#CC6300', '#FFAA4E'), 'MiniMax': ('#B63173', '#FF85BB'),
    'GitHub': ('#24292F', '#C9D1D9'), 'Kiro': ('#743DC1', '#BF97FF'),
}
SEGMENTS = ((13, 4, '#3DDC84'), (11, 3.4, '#2EBB6A'), (9.2, 2.9, '#249456'), (7.6, 2.4, '#1A7344'))
MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()


def _compact(n):
    for unit, suffix in ((10**12, 'T'), (10**9, 'B'), (10**6, 'M'), (10**3, 'K')):
        if n >= unit:
            return f'{n/unit:.1f}{suffix}'
    return str(n)


def _legend(totals):
    total = sum(totals.values())
    ranked = sorted((k for k in totals if k != 'Other'), key=lambda k: (-totals[k], k))
    top = [(k, totals[k]) for k in ranked[:5]]
    rest = total - sum(n for _, n in top)
    if rest:
        top.append(('Other', rest))
    return [(name, f'{n/total:.1%}') for name, n in top]


def _calendar(year, data):
    start = date(year, 1, 1)
    offset = (start.weekday() + 1) % 7
    days = (date(year, 12, 31) - start).days + 1
    # A leap year starting on Saturday spans 54 weekly columns.
    last_col = (offset + days - 1) // 7
    step = 16.2 if last_col <= 52 else (855 - 13) / last_col
    ranks = sorted(n for n in data.values() if n)
    level = {n: 1 + (i * 5 // len(ranks)) for i, n in enumerate(ranks)}
    cells, labels = [], []
    for i in range(days):
        day = start + timedelta(days=i)
        week, row = divmod(offset + i, 7)
        if day.day == 1:
            col = week + int(i > 0 and row != 0)
            labels.append((round(col * step, 1), MONTHS[day.month - 1]))
        n = data.get(day, 0)
        cells.append((round(week * step, 1), round(46 + row * 16.2, 1),
                      level.get(n, 0), day, n))
    return cells, labels


def _route(cells):
    """Walk to positive days. Blank squares are transit only."""
    columns = sorted({cell[0] for cell in cells})
    index = {x: i for i, x in enumerate(columns)}
    remaining = {(index[x], round((y-46)/16.2)): (level, day)
                 for x, y, level, day, n in cells if n > 0}
    if not remaining:
        return [], {}
    first = min(remaining, key=lambda p: (remaining[p][0], p))
    x, y = first
    # Start one step from the first bite, with the body inside the grid.
    length = len(SEGMENTS)
    directions = [(-1, 0), (0, -1), (0, 1), (1, 0)]
    entries = [[(x+i*dx, y+i*dy) for i in range(length, 0, -1)] for dx, dy in directions]
    valid = [e for e in entries if all(0 <= a < len(columns) and 0 <= b <= 6 for a, b in e)]
    trail = min(valid, key=lambda e: sum(p in remaining for p in e))
    trail.append(first)
    bites = {remaining.pop(first)[1]: len(trail)-1}
    last_col = len(columns)-1

    while remaining:
        # Cross only blank or cleared cells. A lighter shade is worth a
        # short detour, but finish a nearby cluster before crossing the year.
        head = trail[-1]
        parent = {head: None}
        queue = deque([(head, 0)])
        best = None
        best_cost = float('inf')
        while queue:
            p, distance = queue.popleft()
            if distance >= best_cost:
                break
            if p in remaining:
                cost = distance + 3 * (remaining[p][0] - 1)
                if cost < best_cost:
                    best, best_cost = p, cost
                continue
            x, y = p
            for q in ((x+1, y), (x, y+1), (x, y-1), (x-1, y)):
                if q in parent or not (0 <= q[0] <= last_col and 0 <= q[1] <= 6):
                    continue
                if p == head and q == trail[-2]:
                    continue
                parent[q] = p
                queue.append((q, distance + 1))
        if best is None:  # the only way out of a corner is back along the trail
            trail.append(trail[-2])
            continue
        path = []
        p = best
        while p != head:
            path.append(p)
            p = parent[p]
        trail.extend(reversed(path))
        bites[remaining.pop(best)[1]] = len(trail)-1

    return [(columns[x], round(46 + y*16.2, 1)) for x, y in trail], bites


def _style(cells, trail, bites, palette):
    # Travel quickly across gaps. The first bite is at 120 ms, independent
    # of the number of inactive days and the total duration of the loop.
    start = len(SEGMENTS) - 1
    arrivals = set(bites.values())
    times = {start: 0}
    for i in range(start + 1, len(trail)):
        step = 160 if i in arrivals else 48
        times[i] = times[i-1] + (120 if i == start + 1 else step)
    finish = times[len(trail)-1]
    duration = max(1600, finish + 850)

    def at(ms):
        return f'{100 * ms / duration:.4f}%'

    css = ['<style>.cell,.s{shape-rendering:geometricPrecision}',
           f'.s,.cell,.blank{{animation-duration:{duration}ms;animation-timing-function:linear;animation-iteration-count:infinite}}']
    # Empty days never affect the route. Clear the trail under the snake,
    # then fade the untouched background with the snake at the end.
    crossed = {}
    for step, pos in enumerate(trail):
        crossed.setdefault(pos, max(start, step))
    blanks, fades = {}, {}
    for x, y, _, day, n in cells:
        if n:
            continue
        step = crossed.get((x, y))
        if step is None:
            blanks[day] = 'rest'
            fades['rest'] = (finish + 35, finish + 300)
        else:
            blanks[day] = f'pass{step}'
            fades[blanks[day]] = (times[step], times[step] + 35)
    for name, (t, end) in fades.items():
        hold = f'0%,{at(t)}' if t else '0%'
        css.append(f'@keyframes {name}{{{hold}{{opacity:1}}{at(end)},100%{{opacity:0}}}}'
                   f'.{name}{{animation-name:{name}}}')
    levels = {day: level for _, _, level, day, _ in cells}
    for i, (day, step) in enumerate(bites.items()):
        t = times[step]
        color = palette[levels[day]]
        css.append(f'@keyframes e{i}{{0%,{at(t)}{{fill:{color}}}{at(t+35)},100%{{fill:transparent}}}}'
                   f'.e{i}{{animation-name:e{i}}}')

    for j, (size, _, color) in enumerate(SEGMENTS):
        delta = (13 - size) / 2
        css.append(f'@keyframes s{j}{{')
        for i, ms in times.items():
            k = i-j
            x, y = trail[k]
            # CSS interpolates straight stretches at constant speed.
            if start < i < len(trail)-1 and ms-times[i-1] == times[i+1]-ms:
                a, b = trail[k-1]
                c, d = trail[k+1]
                if abs(a+c-2*x) < .01 and abs(b+d-2*y) < .01:
                    continue
            css.append(f'{at(ms)}{{transform:translate({x+delta:.1f}px,{y+delta:.1f}px)}}')
        css.append(f'0%,{at(finish+90)}{{opacity:1}}{at(finish+300)},100%{{opacity:0}}'
                   f'100%{{transform:translate({x+delta:.1f}px,{y+delta:.1f}px)}}}}'
                   f'.s{j}{{animation-name:s{j};fill:{color}}}')
    return ''.join(css) + '</style>', blanks


def _svg(year, total, legend, cells, months, theme, route):
    trail, bites = route or ([], {})
    snake = bool(bites)
    targets = {day: i for i, day in enumerate(bites)}
    color, muted, shades = THEMES[theme]
    palette = shades.split()
    height = 272 if snake else 241
    shares = ', '.join(f'{name} {p}' for name, p in legend)
    label = (f'Token usage snake for {year}, eating only days with recorded usage. {total} tokens. {shares}.'
             if snake else f'Token activity heatmap for {year}: {total} tokens. Companies: {shares}.')
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 855 {height}" width="855" height="{height}" role="img" aria-label="{label}" '
           '''font-family='-apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif'>''']
    blanks = {}
    if snake:
        styles, blanks = _style(cells, trail, bites, palette)
        out.append(styles)
    out.append(f'<text x="855" y="{22 if snake else 24}" font-size="13" text-anchor="end"><tspan fill="{color}" font-weight="600">{total}</tspan>'
               f'<tspan fill="{muted}" dx="{6 if snake else 5}">tokens in {year}</tspan></text>')
    side = '13' if snake else '13.0'
    for x, y, level, day, n in cells:
        cls = ''
        if snake:
            cls = f'class="cell e{targets[day]}" ' if n else f'class="blank {blanks[day]}" '
        title = f'<title>{day}: {n:,} tokens</title>' if n else ''
        end = f'>{title}</rect>' if snake or n else '/>'
        out.append(f'<rect {cls}x="{x:.1f}" y="{y:.1f}" width="{side}" height="{side}" rx="3.2" fill="{palette[level]}"{end}')
    for x, text in months:
        out.append(f'<text x="{x:.1f}" y="{176 if snake else 172.6}" font-size="12" fill="{muted}">{text}</text>')
    if snake:
        for i, (size, radius, _) in enumerate(SEGMENTS):
            out.append(f'<rect class="s s{i}" x="0" y="0" width="{size:.1f}" height="{size:.1f}" rx="{radius:.1f}"/>')
    out.append(f'<text x="0" y="{196 if snake else 206.6}" font-size="{12 if snake else 12.5}" fill="{muted}">Companies</text>')
    x = 4.5 if snake else 81
    for name, p in legend:
        dot = COLORS[name][int(theme == 'dark')]
        out.append(f'<circle cx="{x:.1f}" cy="{214 if snake else 202.1}" r="4.5" fill="{dot}"/>')
        out.append(f'<text x="{x+(11.5 if snake else 11):.1f}" y="{218 if snake else 206.6}" font-size="{12.5 if snake else 13}">'
                   f'<tspan fill="{color}" font-weight="500">{name}</tspan><tspan fill="{muted}" dx="{8 if snake else 6}">{p}</tspan></text>')
        x += 55 + 7 * (len(name) + len(p)) if snake else 112
    y = 244 if snake else 234.6
    out.append(f'<text x="{713.0 if snake else 746.4}" y="{y}" font-size="11.5" fill="{muted}" text-anchor="end">Less</text>')
    for i, shade in enumerate(palette):
        x = 719 + 14*i if snake else 750.4 + 13.5*i
        out.append(f'<rect x="{x:.1f}" y="{233 if snake else 224.6}" width="11" height="11" rx="{2.4 if snake else 2.6}" fill="{shade}"/>')
    out.append(f'<text x="{855 if snake else 855.4}" y="{y}" font-size="11.5" fill="{muted}" text-anchor="end">More</text>')
    out.append('</svg>')
    return ''.join(out) if snake else '\n'.join(out)


def _update_readme(readme, year, versions):
    # Only target Token Usage image references, leaving the contribution snake alone.
    heading = re.search(r'(?m)^## Token Usage[ \t]*\n+', readme)
    if not heading:
        raise ValueError('Token Usage heading not found')
    start = heading.end()
    end = readme.find('\n## ', start)
    if end == -1:
        end = len(readme)
    section = readme[start:end]
    pictures = list(re.finditer(r'<picture>.*?</picture>', section, re.S))
    existing = []
    for block in pictures:
        match = re.search(r'assets/token-usage-(\d{4})-dark\.svg', block.group())
        if match:
            existing.append((int(match[1]), block))
    if not existing:
        raise ValueError('No Token Usage picture template found')
    if year not in dict(existing):
        other, base = existing[0]
        snippet = base.group().replace(str(other), str(year))
        anchor = next((b for y, b in existing if y < year), None)
        if anchor:
            section = section[:anchor.start()] + snippet + '\n\n' + section[anchor.start():]
        else:
            pos = existing[-1][1].end()
            section = section[:pos] + '\n\n' + snippet + section[pos:]
    for theme, version in versions.items():
        pattern = rf'(assets/token-usage-{year}-{theme}\.svg)(?:\?v=[0-9a-fA-F]+)?'
        section, n = re.subn(pattern, lambda m: m[1] + '?v=' + version, section)
        if n != 1:
            raise ValueError(f'Expected one {year} {theme} Token Usage image reference')
    return readme[:start] + section + readme[end:]


def render(repo: Path, daily: dict):
    """Update the chart assets and README, returning relative paths that changed."""
    repo = Path(repo)
    by_year, totals = defaultdict(dict), defaultdict(Counter)
    for day, row in daily.items():
        d = date.fromisoformat(day)
        for provider, n in row.items():
            if type(n) is not int or n < 0:
                raise ValueError(f'Invalid token count on {day}')
            if n:
                # Raw or unexpected labels never leave the local process.
                name = provider if provider in COLORS else 'Other'
                totals[d.year][name] += n
                by_year[d.year][d] = by_year[d.year].get(d, 0) + n

    readme = (repo / 'README.md').read_text(encoding='utf-8')
    files = {}
    for year, data in sorted(by_year.items()):
        total = _compact(sum(data.values()))
        legend = _legend(totals[year])
        cells, months = _calendar(year, data)
        route = _route(cells)
        versions = {}
        for theme in THEMES:
            for kind in ('usage', 'activity'):
                snake = kind == 'usage'
                name = f'assets/token-{kind}-{year}-{theme}.svg'
                svg = _svg(year, total, legend, cells, months, theme, route if snake else None)
                files[name] = svg.encode('utf-8')
                if snake:
                    versions[theme] = hashlib.sha256(files[name]).hexdigest()[:12]
        readme = _update_readme(readme, year, versions)
    files['README.md'] = readme.encode('utf-8')
    (repo / 'assets').mkdir(exist_ok=True)
    changed = []
    for name, encoded in files.items():
        path = repo / name
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError(f'Unexpected symlink for {name}')
        if not path.exists() or path.read_bytes() != encoded:
            path.write_bytes(encoded)
            changed.append(name)
    return changed
