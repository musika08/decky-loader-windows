"""Teach CSS Loader the class names of the current Steam build.

Class names are matched by name from Steam's scripts. Where a name is missing,
rules with identical contents in the previous and current stylesheets are lined
up, and so are the class lists in the scripts, which keep their order. The new names are appended to CSS Loader's css_translations.json.

Run after a Steam update:  python remap.py   (then reload CSS Loader)
Undo:                      python remap.py --undo
The file is left read-only so CSS Loader cannot overwrite it with the outdated
server copy. The scheduled task "CSSLoader translation check" runs --check, which
unlocks it once DeckThemes publishes translations for this Steam build.
"""
import collections, difflib, json, os, re, shutil, stat, subprocess, sys, time, urllib.request
from pathlib import Path

CSS = Path(r"C:\Program Files (x86)\Steam\steamui\css")
FILE = Path.home() / "homebrew/themes/css_translations.json"
ORIG = FILE.with_suffix(".json.orig")
CLASS = re.compile(r"\.((?:\\.|[A-Za-z_-])(?:\\.|[\w-])*)")
OLD = re.compile(r"^_?[A-Za-z0-9_-]{19,24}$")   # previous hash style
NEW = re.compile(r"^(?:\\3\d )?[\w-]{8,11}-$")  # current hash style, 12 chars


def rules(path):
    """(shape, classes) per style rule, in file order; shape ignores all class names."""
    text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8", errors="replace"), flags=re.S)
    out = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
        selector = selector.strip()
        body = re.sub(r"(animation(?:-name)?:)[^;]*", r"\1", body.strip().rstrip(";"))
        out.append((CLASS.sub(".C", selector) + "{" + body + "}", CLASS.findall(selector)))
    return out


STR = r'(?:`[^`$\\]*`|"[^"\\]*")'
PAIR = rf'(?:"[\w$-]+"|[A-Za-z_$][\w$]*):(?:\(\)=>)?(?:{STR}|[A-Za-z_$][\w$]*)'
ITEM = re.compile(rf'[{{,]"?([\w$-]+)"?:(?:\(\)=>)?({STR}|[A-Za-z_$][\w$]*)')


def modules():
    """Name -> class tables from Steam's scripts: {Name:var} and {Name:()=>var}."""
    for path in CSS.parent.glob("*.js"):
        source = path.read_text(encoding="utf-8", errors="replace")
        defined = collections.defaultdict(list)
        for m in re.finditer(rf"(?<![\w$.])([A-Za-z_$][\w$]*)=({STR})", source):
            defined[m[1]].append((m.start(), m[2][1:-1]))
        for m in re.finditer(rf"\{{{PAIR}(?:,{PAIR})*\}}", source):
            table = {}
            for name, value in ITEM.findall(m[0]):
                if value[0] in '`"':
                    table[name] = value[1:-1]
                elif value in defined:  # minified names repeat: take the closest definition
                    table[name] = min(defined[value], key=lambda d: abs(d[0] - m.start()))[1]
            if any(re.match(r"^[\w-]{11}-$", v) for v in table.values()):
                yield table


def by_name(data):
    """Translation key -> current class, matching each table to the key group sharing its names."""
    groups = collections.defaultdict(dict)
    index = collections.defaultdict(set)
    for key in data:
        group, _, name = key.partition("_")
        groups[group][name] = key
        index[name].add(group)
    best = {}
    for table in modules():
        hits = collections.Counter(g for name in table for g in index.get(name, ()))
        scores = {g: n / (len(table) + len(groups[g]) - n) for g, n in hits.items()}
        for group, score in scores.items():
            strong = score >= 0.6 or (score >= 0.3 and hits[group] >= 5)
            if strong and score == max(scores.values()) and score > best.get(group, (0,))[0]:
                best[group] = (score, table)
    found = {}
    for group, (_, table) in best.items():
        for name, value in table.items():
            if name in groups[group] and re.match(r"^[\w-]+$", value):
                found[groups[group][name]] = re.sub(r"^\d", lambda d: rf"\3{d[0]} ", value)
    return found


def by_order(known):
    """Old class -> new class: both builds list a module's classes in the same order.

    Old scripts hold {Name:"old",...}; new ones hold a=`new`,b=`new`,... Lists are
    aligned on already known pairs, and only equal-sized gaps between them are filled.
    """
    olds, news = [], []
    for path in CSS.parent.glob("*.js"):
        source = path.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r'\{(?:(?:"[\w$-]+"|[\w$]+):"[^"\\]*",?)+\}', source):
            values = [v for v in re.findall(r':"([^"\\]*)"', m[0]) if OLD.match(v)]
            if len(values) > 1:
                olds.append(values)
        for m in re.finditer(r"(?:(?<![\w$.])[A-Za-z_$][\w$]*=`[^`$\\]*`,?){2,}", source):
            values = [v for v in re.findall(r"`([^`]*)`", m[0]) if NEW.match(v) or OLD.match(v)]
            if len(values) > 1:
                news.append(values)
    where = collections.defaultdict(set)
    for i, run in enumerate(news):
        for value in run:
            where[value].add(i)
    votes = collections.defaultdict(collections.Counter)
    for old in olds:
        guess = [known.get(v, v) for v in old]
        hits = collections.Counter(i for v in set(guess) for i in where.get(v, ()))
        if not hits or hits.most_common(1)[0][1] < 2:
            continue
        run = news[hits.most_common(1)[0][0]]
        matcher = difflib.SequenceMatcher(None, guess, run, autojunk=False)
        blocks = [x for x in matcher.get_matching_blocks() if x.size]
        if not blocks:
            continue
        first, last = blocks[0], blocks[-1]
        lead = min(first.a, first.b)
        tail = min(len(old) - last.a - last.size, len(run) - last.b - last.size)
        # Gaps to fill: before the first anchor, equal-sized ones between anchors, after the last.
        gaps = [(first.a - lead, first.b - lead, lead), (last.a + last.size, last.b + last.size, tail)]
        for p, q in zip(blocks, blocks[1:]):
            if q.a - p.a - p.size == q.b - p.b - p.size:
                gaps.append((p.a + p.size, p.b + p.size, q.a - p.a - p.size))
        for i, j, size in gaps:
            for x, y in zip(old[i:i + size], run[j:j + size]):
                if NEW.match(y):
                    votes[x][y] += 1
    return {a: c.most_common(1)[0][0] for a, c in votes.items()}


def writable(on):
    if FILE.exists():
        os.chmod(FILE, stat.S_IWRITE | stat.S_IREAD if on else stat.S_IREAD)


def unlock(text=None):
    """Put the official file back (downloaded text, else the saved original) and drop the task."""
    writable(True)
    if text is None:
        shutil.move(ORIG, FILE)
    else:
        FILE.write_text(text, encoding="utf-8")
        ORIG.unlink()
    subprocess.run(["schtasks", "/delete", "/tn", "CSSLoader translation check", "/f"],
                   capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)


def check():
    """Unlock once the official file covers this build, or once Steam has renamed its classes again."""
    if not ORIG.exists():
        return "Nothing is locked."
    latest = lambda path_text: {v[-1] for v in json.loads(path_text).values()}
    ours = latest(FILE.read_text(encoding="utf-8")) - latest(ORIG.read_text(encoding="utf-8"))
    # Only the stylesheets changed by the newest update count: older leftovers stay on disk.
    sheets = max(CSS.glob("*.css"), key=lambda p: p.stat().st_size if p.stat().st_mtime > ORIG.stat().st_mtime else 0)
    if sheets.stat().st_mtime > ORIG.stat().st_mtime:
        here = set(CLASS.findall(sheets.read_text(encoding="utf-8", errors="replace")))
        kept = len(ours & here) / max(len(ours), 1)
        if kept < 0.2:
            unlock()
            return f"Steam changed its class names again ({kept:.0%} left): unlocked."
    url = os.environ.get("CSSFIX_URL", "https://api.deckthemes.com/stable.json")
    request = urllib.request.Request(url, headers={"User-Agent": "css-fix"})
    text = urllib.request.urlopen(request, timeout=60).read().decode("utf-8")
    share = len(ours & latest(text)) / max(len(ours), 1)
    if share < 0.5:
        return f"Official file covers {share:.0%} of the local additions; staying locked."
    unlock(text)
    return f"Official file covers {share:.0%}: installed and unlocked."


if "--check" in sys.argv:
    try:
        result = check()
    except Exception as error:
        result = f"Check failed: {error}"
    Path(__file__).with_name("check.log").write_text(f"{time.ctime()}  {result}\n", encoding="utf-8")
    sys.exit(print(result))

if "--undo" in sys.argv:
    writable(True)
    shutil.move(ORIG, FILE)
    sys.exit("Restored. CSS Loader downloads the official file on its next start.")

old_files, new_files = [], []
for path in CSS.glob("*.css"):
    names = CLASS.findall(path.read_text(encoding="utf-8", errors="replace"))
    new = sum(bool(NEW.match(n)) for n in names)
    old = sum(bool(OLD.match(n)) for n in names)
    if new or old:
        (new_files if new > old else old_files).append(path)
if not old_files or not new_files:
    sys.exit(f"Need old and new stylesheets, found {len(old_files)} old and {len(new_files)} new.")

new_rules = [r for p in sorted(new_files) for r in rules(p)]
votes = collections.defaultdict(collections.Counter)
for path in old_files:
    old_rules = rules(path)
    matcher = difflib.SequenceMatcher(None, [r[0] for r in old_rules], [r[0] for r in new_rules], autojunk=False)
    for block in matcher.get_matching_blocks():
        for i in range(block.size):
            for a, b in zip(old_rules[block.a + i][1], new_rules[block.b + i][1]):
                if OLD.match(a) and NEW.match(b):
                    votes[a][b] += 1
    # Rules that moved to another place in the sheet: pair those whose shape is unique on both sides.
    once_old = collections.Counter(r[0] for r in old_rules)
    once_new = {s: c for s, c in new_rules}
    count_new = collections.Counter(r[0] for r in new_rules)
    for shape, classes in old_rules:
        if once_old[shape] == 1 and count_new[shape] == 1:
            for a, b in zip(classes, once_new[shape]):
                if OLD.match(a) and NEW.match(b):
                    votes[a][b] += 1
mapping = {a: c.most_common(1)[0][0] for a, c in votes.items()}
# Confirmed by hand where Steam rewrote the rules too much to line up.
MANUAL = {
    "_3T1iFy2maYycwqgFuzERyf": "_7byyHZsSfW4-",  # footer bar
    "_2JJDHoMl4ArT89aNzlYM3N": "Yxmu0m3ras8-",  # footer button legend
    "_24_AuLm54JVe1Zc0AApCDR": "K8IaOsBnrKc-",  # library asset image (rounded tiles)
    "_282X0J4BtrSF1IXctmOe-X": "_4Lb5ZR7PF1g-",  # home: recent games inner container
    "_3Mp8R2wnoCl6ko0HAX8IHE": "_--wf8MurgEk-",  # home: background image
    "_30D-80Lg-Luy-KxOumBlaY": "PNqI-7IfIqw-",  # home: background images
    "_1SRoxsfD-XkekIXfr0ofs3": "UEe4OXX8XVo-",  # home: background
}
extra = Path(__file__).with_name("extra.json")  # matched by order plus styling, this build only
if extra.exists():
    mapping.update(json.loads(extra.read_text(encoding="utf-8")))
mapping.update(MANUAL)

source = ORIG if ORIG.exists() else FILE
data = json.loads(source.read_text(encoding="utf-8"))
named = by_name(data)
# Names are the surest source, so their pairs also anchor the order alignment.
for key, new in named.items():
    mapping.update({v: new for v in data[key] if OLD.match(v)})
while True:
    ordered = {a: b for a, b in by_order(mapping).items() if a not in mapping}
    if not ordered:
        break
    mapping.update(ordered)
    print(f"{len(ordered)} more paired by list order")
added = 0
for key, values in data.items():
    # An exact name match beats a pairing guessed from the stylesheets.
    new = named.get(key) or next((mapping[v] for v in reversed(values) if v in mapping), None)
    if new and new != values[-1]:
        values.append(new)  # the previous latest name stays as an alias
        added += 1

print(f"{len(old_files)} old and {len(new_files)} new stylesheets, {len(mapping)} classes paired, {len(named)} matched by name, {added} translations added")
if added:
    writable(True)
    if not ORIG.exists():
        shutil.copyfile(FILE, ORIG)
    FILE.write_text(json.dumps(data), encoding="utf-8")
    writable(False)
