#!/usr/bin/env python3
"""nhlabel - automatic leader-line labels for a tty NetHack running in a tmux pane.

Requires the game to run with OPTIONS=windowtype:tty and OPTIONS=vt_tiledata, so every
map cell arrives wrapped in  ESC[1;0;<tile>;<flags>z ... ESC[1;1z .

How it works
  * `tmux pipe-pane` copies the pane's raw output into a log file.
  * A small terminal model replays that stream: characters, colors, and the tile+flags
    of every map cell (vt_tiledata). Tile numbers are named from tilemappings.lst.
  * On every "frame done" code (ESC[1;3z) it lays out a label per interesting cell
    (monsters, objects, stairs, doors, traps...) in blank screen space, with a leader line,
    and writes it straight to the pane's tty. Previous labels are erased by restoring the
    cells from the model. Our own writes are wrapped in private OSC markers so the parser
    skips them when they come back through pipe-pane.

Display only: nothing is sent to the game, except one Ctrl-R (redraw) at start unless
--no-redraw is given, and farlook keys when --farlook is given.

Usage
  nhlabel.py [-t TARGET]            watch mode: relabel after every turn, Ctrl-C to stop
  nhlabel.py -t :2 --once           label once and exit (labels stay until the game redraws)
  nhlabel.py -t :2 --print          list interesting map cells with names, draw nothing
  nhlabel.py --replay raw.log       --print, but from an existing raw log file
  nhlabel.py --show pet,staircase   also label normally hidden categories
  nhlabel.py --hide object,lichen   hide whole categories or anything whose name contains a word
  nhlabel.py --no-default-hide      label everything (you, pet, doorways and stairs included)
  nhlabel.py --farlook              also name corpses ("gnome corpse") by farlooking them
  nhlabel.py --fetch-lst [REF]      first build tilemappings.lst from github.com/NetHack/NetHack
                                    (default branch, or a branch/tag/commit), then run as usual

Tile names come from tilemappings.lst, which must match the game's build. Without --lst the
script uses LST_DEFAULT if it exists, else the one --fetch-lst left in ~/.cache/nhlabel/.
--fetch-lst needs git, make and a C compiler; it builds only util/tilemap, not the game.

--farlook (opt-in) TYPES INTO THE GAME: after --idle seconds with no game output it sends
';' + cursor keys + '.' for one unnamed corpse (or other shared tile) and reads the answer.
Farlook takes no game time, but a key you press during that half second can mix with ours.
It needs number_pad off, and only starts when the cursor sits on the hero (a command prompt).
Answers are cached per level and square.

Categories: you, pet, monster, object, gold (gold pieces), door, doorway, staircase, altar,
fountain, trap, feature (anything else), or 'all'.
Hidden by default: doorway, door, you, pet, staircase, gold.
Toggle while running: in the game press "/", then "?", and type an exact name ("lichen",
"large box"), a category ("monster", "gold") or a name pattern with "*" ("*potion*",
"* corpse", "*"): every such lookup flips whether it is labeled. A pattern flips all names it
matches together: if any of them is labeled (those on the map first) they all get hidden,
otherwise shown. A lone "*" judges and shows only what is not hidden by default (hiding still
hides everything). "default" flips everything hidden by default and by --hide the same way. The latest toggle wins where several apply. A note shows on the pane's last
row for 5 seconds. With --prefix-toggle only lookups starting with "-" (hide) or "+" (show)
act ("-lichen", "+*potion*"), and a plain lookup is just an encyclopedia lookup.
Toggles last until the watcher stops.
At most 4 labels per room (--max-per-room), picked in the order creatures > terrain > objects,
one per description; farlook (;) in the game shows the rest. No labels during #terrain.

Sound (opt-in, --sound, or any --sound-* option): nhlabel reads the messages off the screen and
matches each against the SOUND=MESG lines of --sound-rc (default: the @file or path in
$NETHACKOPTIONS, else ~/.nethackrc), as a game built with USER_SOUNDS would: the last matching
line wins, and runs of spaces in a pattern count as one. So it works with any build, a public
server's included; the game need not support sound. With vt_tiledata, messages are told apart
from the rest of the screen; without it, the top line counts as messages. A message shown again
unchanged on a fresh line with nothing else drawn in between (^P, a repeated look) is a redraw
and stays silent. Files are looked up in --sound-dir (default: the rc's SOUNDDIR, else the rc's
directory); a missing "thud.wav" also matches thud.<any ext> or one of thud_1.ogg, thud_2.ogg...
picked at random (sound packs often ship variations). Playback is mpv, else pw-play, paplay or
ffplay (--sound-player), at the line's volume (0-100).
  nhlabel.py --sound                      labels and sound
  nhlabel.py --sound --no-labels          sound only
  nhlabel.py --replay raw.log --sound     also list the messages in the log and the file each plays
"""
import argparse, codecs, fnmatch, glob, os, random, re, shlex, shutil, signal, subprocess, sys, tempfile, time

LST_DEFAULT = os.path.expanduser('~/aur/nethack-git/src/NetHack/util/tilemappings.lst')
CACHE_DIR = os.path.join(os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'), 'nhlabel')
LST_CACHED = os.path.join(CACHE_DIR, 'tilemappings.lst')
NETHACK_GIT = 'https://github.com/NetHack/NetHack.git'
FLAGS = {0x1: 'hero', 0x2: 'corpse', 0x4: 'invisible', 0x8: 'detected', 0x10: 'pet', 0x20: 'ridden',
         0x40: 'statue', 0x80: 'pile', 0x100: 'lava', 0x200: 'ice/sink', 0x400: 'unlit',
         0x800: 'unexplored', 0x1000: 'male', 0x2000: 'female', 0x4000: 'badcoord'}
MARK_B, MARK_E = '5150;nhl-b', '5150;nhl-e'           # private OSC bodies, ignored by tmux
DEC = dict(zip('jklmnqtuvwxa~`0', '┘┐┌└┼─├┤┴┬│▒·◆█'))
BORING = re.compile(r'walls |^stone$|floor of a room|dark part of a room|corridor|unexplored|^dark |solid rock')
MSG_WIN, MAP_WIN = 1, 3                               # tty's message and map window ids
CSI = re.compile(r'\x1b\[([0-9;?>!]*)([@-~])')
CSI_PART = re.compile(r'\x1b\[[0-9;?>!]*\Z')
LOOKUP_PROMPT = 'Specify what? (type the word)'        # "/" then "?": encyclopedia lookup by name
LOOKUP = re.compile(r'Specify what\? \(type the word\) ?(.*?)\s*$')


# ---------------------------------------------------------------- tile names
def clean(s):
    s = re.sub(r'\s*\((mnum|onum|cmap|warn)=\d+\)$', '', s.strip())
    s = re.sub(r'\s*\(\d+\)$', '', s)
    s = re.sub(r'\b(male|female) ', '', s)              # gender comes from the flags
    s = re.sub(r'^cmap [A-Z] ', '', s)
    s = re.sub(r'^(\w+) \1 ', r'\1 ', s)              # "chaotic chaotic altar" -> "chaotic altar"
    s = s.split(' / ')[0]                             # unidentified appearance only: no spoilers
    return s.strip()


SHARED = [(r'^body of ', 'corpse', 'obj'), (r'^swallow ', 'engulfing monster', 'mon')]
SHARED_TILES = set()                                   # tiles that stand for several things


def load_tiles(path):
    """tile -> (name, kind). Several glyphs can share one tile (every corpse is tile 1056),
    and vt_tiledata only sends the tile, so a shared tile gets a generic name."""
    seen = {}                                          # tile -> [kind, set of names]
    with open(path, errors='replace') as f:
        for line in f:
            m = re.match(r'glyph\[\d+\] \[(\d+)\] (.*)', line)
            if not m: continue
            name = re.sub(r'^(piletop|pet|detected|ridden) ', '', clean(m.group(2)))
            kind = 'obj' if 'onum=' in line or re.match(r'(body|statue) of ', name) else \
                   'mon' if 'mnum=' in line else 'map'
            seen.setdefault(int(m.group(1)), [kind, set()])[1].add(name)
    names = {}
    for tile, (kind, ns) in seen.items():
        if len(ns) == 1:
            name = next(iter(ns))
        else:
            hit = next(((g, k) for pat, g, k in SHARED if all(re.match(pat, n) for n in ns)), None)
            name, kind = hit if hit else (min(ns, key=len), kind)
            SHARED_TILES.add(tile)
        names[tile] = (name, kind)
    return names


def fetch_lst(dest, ref=None):
    """Shallow-fetch NetHack (ref: branch, tag or commit; None: default branch) into the cache,
    build only util/tilemap and run it, which writes util/tilemappings.lst; copy that to dest."""
    src = os.path.join(CACHE_DIR, 'NetHack')
    def run(*cmd, cwd=src):
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
        if p.returncode:
            sys.exit(f'nhlabel: {" ".join(cmd)} failed:\n' + '\n'.join((p.stdout + p.stderr).splitlines()[-15:]))
        return p.stdout.strip()
    os.makedirs(src, exist_ok=True)
    if not os.path.isdir(os.path.join(src, '.git')):
        run('git', 'init', '-q'); run('git', 'remote', 'add', 'origin', NETHACK_GIT)
    print(f'nhlabel: fetching {NETHACK_GIT} {ref or "(default branch)"}', file=sys.stderr)
    run('git', 'fetch', '-q', '--depth', '1', 'origin', ref or 'HEAD')
    run('git', 'checkout', '-q', '--force', 'FETCH_HEAD')
    run('git', 'clean', '-q', '-fdx')                 # stale Makefiles from an older version
    rev = run('git', 'log', '-1', '--format=%h %cs %s')
    hint = 'macOS' if sys.platform == 'darwin' else 'linux'
    hints = sorted((h for h in os.listdir(os.path.join(src, 'sys/unix/hints'))
                    if re.fullmatch(hint + r'\.\d+', h)), key=lambda h: int(h.split('.')[1]))
    if not hints:
        sys.exit(f'nhlabel: no sys/unix/hints/{hint}.<version> in NetHack {rev}')
    print(f'nhlabel: building util/tilemap of NetHack {rev} ({hints[-1]})', file=sys.stderr)
    run('sh', 'setup.sh', f'hints/{hints[-1]}', cwd=os.path.join(src, 'sys/unix'))
    run('make', '-C', 'util', 'tilemap')
    run('./tilemap', cwd=os.path.join(src, 'util'))
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    tmp = dest + '.tmp'
    with open(os.path.join(src, 'util', 'tilemappings.lst'), 'rb') as i, open(tmp, 'wb') as o:
        o.write(i.read())
    os.replace(tmp, dest)
    print(f'nhlabel: wrote {dest}', file=sys.stderr)


# ---------------------------------------------------------------- terminal model
class Screen:
    def __init__(s, rows, cols):
        s.R, s.C = rows, cols
        s.ch = [[' '] * cols for _ in range(rows)]
        s.at = [[''] * cols for _ in range(rows)]
        s.tile = [[None] * cols for _ in range(rows)]
        s.r = s.c = 0
        s.sgr, s.g0dec, s.g1dec, s.shift = [], False, False, False
        s.saved = (0, 0, [])
        s.win, s.pending, s.frame, s.skip = None, None, 0, False
        s.msg, s.terrain = '', False                  # recent message text; #terrain view active
        s.typed, s.asking, s.lookups = '', False, []  # names submitted at the "/ ?" prompt
        s.cand = None                                 # name seen when the prompt closed, unconfirmed
        s.msgs = []                                   # (text, other) messages written to the message line
        s.run, s.run_at = '', None                    # text being written in one go, and where it began
        s.mpend, s.mpend_row, s.mpend_other, s.mpend_col = '', -1, 0, 0   # message that may wrap on
        s.other = 0                                   # count of characters drawn outside the message line
        s.buf, s.dec = '', codecs.getincrementaldecoder('utf-8')('replace')

    def feed(s, data):
        s.buf += s.dec.decode(data)
        s._run()

    def _clear(s, r, c0, c1):
        for c in range(max(0, c0), min(s.C, c1)):
            s.ch[r][c], s.at[r][c], s.tile[r][c] = ' ', '', None

    def _put(s, ch):
        if (s.g1dec if s.shift else s.g0dec) and ch in DEC:
            ch = DEC[ch]
        if 0 <= s.r < s.R and 0 <= s.c < s.C:
            s.ch[s.r][s.c], s.at[s.r][s.c] = ch, ';'.join(s.sgr)
            if s.pending is not None and s.win == MAP_WIN:
                s.tile[s.r][s.c], s.pending = s.pending, None
            else:
                s.tile[s.r][s.c] = None
        s.typed = (s.typed + ch)[-40:]
        if s.typed.endswith(LOOKUP_PROMPT):
            s.asking, s.cand = True, None             # (re)prompted: Escape cleared the line
        if s._msgwin():
            if not s.run: s.run_at = (s.r, s.c)
            s.run += ch
        else:
            s._end_run(); s.other += 1
        if s.win == MSG_WIN:
            s.msg = (s.msg + ch)[-40:]
            if s.msg.endswith('Showing known'):      # "#terrain": "Showing known terrain[, traps...] only..."
                s.terrain = True
        s.c += 1

    def _msgwin(s):
        # with vt_tiledata the game says which window it draws in (tty adds later messages and
        # prompts to the top line through the base window, 0); without it, the top line is messages
        return s.win == MSG_WIN or (s.win in (None, 0) and s.r == 0)

    def _end_run(s):
        """A run of characters written in one go on the message line is one message (tty moves
        the cursor between messages that share the line). A run at the start of the next row,
        with nothing drawn elsewhere in between, continues a long message that wrapped."""
        text, at = s.run.replace('--More--', '').strip(), s.run_at
        s.run, s.run_at = '', None
        if not text: return
        if s.mpend and at[1] == 0 and at[0] == s.mpend_row + 1 and s.other == s.mpend_other:
            s.mpend += ' ' + text
        else:
            s._flush_msg()
            s.mpend, s.mpend_other, s.mpend_col = text, s.other, at[1]
        s.mpend_row = at[0]

    def _flush_msg(s):
        if s.mpend: s.msgs.append((s.mpend, s.mpend_other, s.mpend_col))
        s.mpend = ''

    def _csi(s, params, fin):
        if params.startswith(('?', '>', '!')):
            return
        if fin in 'HfABCDGd':
            s._end_run()
        p = [int(x) if x.isdigit() else 0 for x in params.split(';')] if params else []
        n = p[0] if p and p[0] else 1
        if fin in 'Hf':
            s.r = (p[0] - 1 if p and p[0] else 0)
            s.c = (p[1] - 1 if len(p) > 1 and p[1] else 0)
        elif fin == 'A': s.r = max(0, s.r - n)
        elif fin == 'B': s.r = min(s.R - 1, s.r + n)
        elif fin == 'C': s.c += n
        elif fin == 'D': s.c = max(0, s.c - n)
        elif fin == 'G': s.c = n - 1
        elif fin == 'd': s.r = n - 1
        elif fin == 'K' and 0 <= s.r < s.R:
            mode = p[0] if p else 0
            s._clear(s.r, *( (s.c, s.C) if mode == 0 else (0, s.c + 1) if mode == 1 else (0, s.C) ))
        elif fin == 'J':
            mode = p[0] if p else 0
            rows = range(s.r + 1, s.R) if mode == 0 else range(0, s.r) if mode == 1 else range(s.R)
            for r in rows:
                s._clear(r, 0, s.C)
            if mode == 2: s.terrain = False             # full redraw (docrt) ends the #terrain view
            if mode == 0 and 0 <= s.r < s.R: s._clear(s.r, s.c, s.C)
            if mode == 1 and 0 <= s.r < s.R: s._clear(s.r, 0, s.c + 1)
        elif fin == 'm':
            for v in (params.split(';') if params else ['0']):
                if v in ('', '0'): s.sgr = []
                else: s.sgr.append(v)
        elif fin == 'z' and p and p[0] == 1 and len(p) > 1:
            if p[1] == 0 and len(p) > 2: s.pending = (p[2], p[3] if len(p) > 3 else 0)
            elif p[1] == 1: s.pending = None
            elif p[1] == 2 and len(p) > 2:
                if p[2] != s.win:
                    s._end_run()
                    if p[2] not in (MSG_WIN, 0): s._flush_msg()
                if s.asking and s.win == 0 and p[2] != 0:   # prompt window left with a name on it
                    s.asking = False
                    m = LOOKUP.search(''.join(s.ch[0]))
                    s.cand = m.group(1) if m and m.group(1) else None
                s.win = p[2]
            elif p[1] == 3:
                s._end_run(); s._flush_msg()
                s.frame += 1
                if s.cand:                                  # not re-prompted: it was Enter
                    s.lookups.append(s.cand); s.cand = None

    def _run(s):
        b, i, n = s.buf, 0, len(s.buf)
        while i < n:
            c = b[i]
            if c == '\x1b':
                if i + 1 >= n: break
                d = b[i + 1]
                if d == '[':
                    m = CSI.match(b, i)
                    if not m:
                        if CSI_PART.match(b, i): break        # incomplete, wait for more
                        i += 2; continue
                    if not s.skip: s._csi(m.group(1), m.group(2))
                    i = m.end(); continue
                if d == ']':
                    ends = [e for e in (b.find('\x07', i), b.find('\x1b\\', i)) if e != -1]
                    if not ends: break
                    e = min(ends); body = b[i + 2:e]
                    i = e + (1 if b[e] == '\x07' else 2)
                    if body == MARK_B: s.skip = True
                    elif body == MARK_E: s.skip = False
                    continue
                if d in '()':
                    if i + 2 >= n: break
                    if not s.skip:
                        if d == '(': s.g0dec = b[i + 2] == '0'
                        else: s.g1dec = b[i + 2] == '0'
                    i += 3; continue
                if not s.skip:
                    if d == '7': s.saved = (s.r, s.c, list(s.sgr))
                    elif d == '8': s.r, s.c, s.sgr = s.saved[0], s.saved[1], list(s.saved[2])
                    elif d == 'M': s.r = max(0, s.r - 1)
                i += 2; continue
            if not s.skip:
                if c == '\r': s._end_run(); s.c = 0
                elif c == '\n': s._end_run(); s.r = min(s.R - 1, s.r + 1)
                elif c == '\b': s.c = max(0, s.c - 1)
                elif c == '\x0e': s.shift = True
                elif c == '\x0f': s.shift = False
                elif c >= ' ': s._put(c)
            i += 1
        s.buf = b[i:]


# ---------------------------------------------------------------- what to label
CATEGORIES = ['you', 'pet', 'monster', 'object', 'gold', 'door', 'doorway', 'staircase',
              'altar', 'fountain', 'trap', 'feature']
DEFAULT_HIDDEN = ['doorway', 'door', 'you', 'pet', 'staircase', 'gold', 'boulder', 'fountain']
# label priority (also the per-room cut-off order): creatures > terrain features > objects
PRIORITY = {'you': 0, 'pet': 0, 'monster': 0, 'door': 1, 'doorway': 1, 'staircase': 1, 'altar': 1,
            'fountain': 1, 'trap': 1, 'feature': 1, 'object': 2, 'gold': 2}
MAX_PER_ROOM = 4
DEFAULT_KEY = 'default'                                # lookup word for everything hidden by default/--hide
FEATURE_CATS = [('doorway', r'^doorway$|broken door|no door'), ('door', r'\bdoor\b'),
                ('staircase', r'staircase|ladder'), ('altar', r'altar'),
                ('fountain', r'fountain|sink|throne|grave'),
                ('trap', r'trap|pit$|^hole$|land mine|squeaky board|^web$|magic portal|level teleporter')]


def category(name, kind, fl):
    if fl & 0x1: return 'you'
    if fl & 0x10: return 'pet'
    if kind == 'mon': return 'monster'
    if kind == 'obj': return 'gold' if name == 'gold piece' else 'object'
    for cat, pat in FEATURE_CATS:
        if re.search(pat, name): return cat
    return 'feature'


def wanted(it, hidden, shown, over=None):
    """Runtime toggles (over: exact name, category, '*' name pattern or 'default' -> shown?)
    first, the latest that applies winning; then category or name-substring rules, --show
    beating --hide. 'default' stands for everything the --hide rules (and defaults) hide."""
    def hit(rules):
        return any(x == it['cat'] or (x not in CATEGORIES and x in it['desc'].lower()) for x in rules)
    for k in reversed(over or {}):
        if k == it['cat'] or (k == DEFAULT_KEY and hit(hidden)) or \
           (it['name'] and (k == it['name'] or ('*' in k and fnmatch.fnmatchcase(it['name'], k)))):
            if k == '*' and over[k] and hit(hidden):
                continue                                 # "*" turned on leaves the default-hidden alone
            return over[k]
    return hit(shown) or not hit(hidden)


def screen_dlvl(scr):
    for r in range(scr.R - 1, -1, -1):
        m = re.search(r'Dlvl:(\d+)', ''.join(scr.ch[r]))
        if m: return int(m.group(1))
    return 0


def hero_pos(scr):
    for r in range(scr.R):
        for c in range(scr.C):
            t = scr.tile[r][c]
            if t and t[1] & 0x1: return (r, c)
    return None


NOT_ROOM = re.compile(r'walls |corridor|door|unexplored|^stone$|solid rock')


def probe(w, names):
    """A stand-in map item for a looked-up word, to ask wanted() whether it is labeled now."""
    if w in CATEGORIES:
        return dict(name=None, cat=w, desc='')
    kind = next((k for n, k in names.values() if n.lower() == w), 'map')
    return dict(name=w, cat=category(w, kind, 0), desc=w)


def room_ids(scr, names):
    """(row, col) -> room number, by flood fill over connected room squares (floor and what
    stands on it). Walls, doors, doorways and corridors separate rooms."""
    def inside(r, c):
        t = scr.tile[r][c] if 0 <= r < scr.R and 0 <= c < scr.C else None
        return bool(t) and not NOT_ROOM.search(names.get(t[0], ('', ''))[0])
    rid, n = {}, 0
    for r in range(scr.R):
        for c in range(scr.C):
            if (r, c) in rid or not inside(r, c): continue
            todo = [(r, c)]; rid[(r, c)] = n
            while todo:
                y, x = todo.pop()
                for q in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                    if q not in rid and inside(*q):
                        rid[q] = n; todo.append(q)
            n += 1
    return rid


def targets(scr, names, hidden=(), shown=(), resolved=None, over=None):
    out, dlvl, rid = [], screen_dlvl(scr), room_ids(scr, names)
    for r in range(scr.R):
        for c in range(scr.C):
            t = scr.tile[r][c]
            if not t: continue
            tile, fl = t
            name, kind = names.get(tile, (f'tile {tile}', 'map'))
            if BORING.search(name) or fl & 0x800: continue
            cat = category(name, kind, fl)
            key = (dlvl, r, c, tile)
            if resolved and resolved.get(key): name = resolved[key]
            desc = f'you ({name})' if cat == 'you' else f'pet {name}' if cat == 'pet' else name
            rank = PRIORITY[cat]
            extra = [FLAGS[b] for b in (0x4, 0x8, 0x20, 0x80) if fl & b]
            if extra: desc += ' [' + ', '.join(extra) + ']'
            out.append(dict(r=r, c=c, ch=scr.ch[r][c], at=scr.at[r][c], tile=tile, flags=fl, desc=desc, rank=rank, cat=cat, name=name.lower(),
                            key=key, shared=tile in SHARED_TILES,
                            group=(rid[(r, c)], desc) if (r, c) in rid else None))
    out = [it for it in out if wanted(it, hidden, shown, over)]
    out.sort(key=lambda x: (x['rank'], x['r'], x['c']))
    return out


# ---------------------------------------------------------------- layout
def plan(scr, items, solid=frozenset(), top=1, bottom_reserved=2, max_per_room=MAX_PER_ROOM):
    """solid: tile numbers of creatures and objects. Leader lines may cross only blank space and
    terrain, never a creature or object, labelled or not (hidden ones like you and your pet too)."""
    R, C = scr.R, scr.C
    used, tcells = set(), {(it['r'], it['c']) for it in items}
    last_row = R - 1 - bottom_reserved

    def blank(r, c):
        return top <= r <= last_row and 0 <= c < C and (r, c) not in used and (r, c) not in tcells \
            and scr.ch[r][c] == ' '

    def passable(r, c):                 # blank space or terrain (floor, walls, corridors, doors...)
        if not (top <= r <= last_row and 0 <= c < C) or (r, c) in used or (r, c) in tcells:
            return False
        t = scr.tile[r][c]
        if t is None:
            return scr.ch[r][c] == ' '
        return t[0] not in solid and not t[1] & 0x15         # hero, invisible, pet

    def free_run(r, c0, c1):            # label cells [c0, c1) plus one padding cell each side
        return all(blank(r, c) for c in range(c0, c1)) and \
            (c0 - 1 < 0 or blank(r, c0 - 1) or (r, c0 - 1) in used) and \
            (c1 >= C or blank(r, c1))

    def step(r, c):                     # cost of one leader cell
        k = 1
        if scr.ch[r][c] != ' ': k += 3                      # crossing a map square
        if any(q in used for q in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1))): k += 4  # hugging a line
        return k

    placed, done, per_room = [], set(), {}
    for it in items:                                         # items come in PRIORITY order
        grp = it.get('group')
        if grp in done:                                        # one label per description per room
            continue
        if grp and max_per_room and per_room.get(grp[0], 0) >= max_per_room:
            continue                                         # room is full: farlook (;) shows the rest
        r, c, L = it['r'], it['c'], len(it['desc'])          # plain text label
        cands = []
        for side in (1, -1):                                 # same row, right / left
            for g in range(2, C):
                lead = [(r, c + side * k) for k in range(1, g + 1)]
                if not passable(*lead[-1]): break
                lab0 = c + g + 2 if side == 1 else c - g - 1 - L
                if lab0 < 0 or lab0 + L > C: break
                if blank(r, c + side * (g + 1)) and free_run(r, lab0, lab0 + L):
                    segs = [(q, '─') for q in lead + [(r, c + side * (g + 1))]]   # line runs up to the label
                    cands.append((sum(step(*q) for q in lead), segs, (r, lab0)))
        for d in (-1, 1):                                    # vertical, then elbow right / left
            for k in range(2, 14):
                col = [(r + d * j, c) for j in range(1, k)]
                er = r + d * k
                if not all(passable(*q) for q in col) or not passable(er, c): break
                for side in (1, -1):
                    for g in range(2, 6):
                        lead = [(er, c + side * j) for j in range(1, g + 1)]
                        lab0 = c + g + 2 if side == 1 else c - g - 1 - L
                        if lab0 < 0 or lab0 + L > C: continue
                        if all(passable(*q) for q in lead) and blank(er, c + side * (g + 1)) \
                                and free_run(er, lab0, lab0 + L):
                            elbow = {(-1, 1): '╭', (-1, -1): '╮', (1, 1): '╰', (1, -1): '╯'}[(d, side)]
                            segs = [(q, '│') for q in col] + [((er, c), elbow)] + \
                                   [(q, '─') for q in lead + [(er, c + side * (g + 1))]]
                            cost = 3 + sum(step(*q) for q, _ in segs)
                            cands.append((cost, segs, (er, lab0)))
                            break
        if not cands:
            continue
        _, segs, (lr, l0) = min(cands, key=lambda x: x[0])
        for (q, _g) in segs: used.add(q)
        for cc in range(l0 - 1, l0 + L + 1): used.add((lr, cc))
        placed.append(dict(item=it, segs=segs, label=(lr, l0)))
        if grp:
            done.add(grp); per_room[grp[0]] = per_room.get(grp[0], 0) + 1
    return placed


# ---------------------------------------------------------------- drawing
def cup(r, c): return f'\x1b[{r + 1};{c + 1}H'


LEADER_BG = '100'                                       # gray background for leaders over corridors


def render(scr, placed, prev_cells, keep=frozenset(), floors=frozenset(), notice=None):
    """Where a leader crosses terrain it stays visible: on corridors (keep) the leader shows as a
    background color; on other terrain except floor (walls, doors, fountains...) the line has a gap."""
    cells = {}                                           # (r,c) -> text to draw there
    for pl in placed:
        it = pl['item']
        for (p, g) in pl['segs']:
            t = scr.tile[p[0]][p[1]]
            if t and t[0] in keep:
                at = scr.at[p[0]][p[1]]
                cells[p] = f'\x1b[0;{at + ";" if at else ""}{LEADER_BG}m{scr.ch[p[0]][p[1]]}'
            elif t and scr.ch[p[0]][p[1]] != ' ' and t[0] not in floors:
                continue                                     # gap: leave the terrain visible
            else:
                cells[p] = f'\x1b[0;90m{g}'
        lr, l0 = pl['label']
        for k, ch in enumerate(it['desc']):
            cells[(lr, l0 + k)] = f'\x1b[0;30;107m{ch}'   # black on bright white
    if notice:                                           # toggle feedback on the pane's last row, if blank
        r = scr.R - 1
        if len(notice) <= scr.C and all(scr.ch[r][c] == ' ' for c in range(len(notice))):
            for k, ch in enumerate(notice):
                cells[(r, k)] = f'\x1b[0;30;43m{ch}'      # black on yellow
    out = [f'\x1b]{MARK_B}\x07', '\x1b7', '\x1b(B\x0f']
    for (r, c) in prev_cells - cells.keys():             # erase stale label cells from the model
        at = scr.at[r][c]
        out.append(cup(r, c) + (f'\x1b[0;{at}m' if at else '\x1b[0m') + scr.ch[r][c])
    for (r, c), txt in sorted(cells.items()):
        out.append(cup(r, c) + txt)
    out += ['\x1b[0m', '\x1b8', f'\x1b]{MARK_E}\x07']
    return ''.join(out), set(cells)


# ---------------------------------------------------------------- sound
SOUND_LINE = re.compile(r'^\s*SOUND\s*=\s*MESG(?:\s+[^"\s]+)?\s+"([^"]*)"\s+"([^"]*)"\s+(-?\d+)(?:\s+(-?\d+))?',
                        re.I)
SOUNDDIR_LINE = re.compile(r'^\s*SOUNDDIR\s*=\s*(.+?)\s*$', re.I)
AUDIO_EXT = ('.ogg', '.oga', '.opus', '.wav', '.flac', '.mp3', '.m4a')


def default_sound_rc():
    """The config file the game reads: NETHACKOPTIONS='@file' or a path, else ~/.nethackrc."""
    env = os.environ.get('NETHACKOPTIONS', '')
    if env.startswith('@'): return os.path.expanduser(env[1:])
    if env.startswith(('/', '~')): return os.path.expanduser(env)
    return os.path.expanduser('~/.nethackrc')


def read_sound_rc(path):
    """-> ([(compiled pattern, filename, volume)], SOUNDDIR or None) from the rc's SOUND=MESG
    lines, in file order (the game plays the LAST matching one). Like the game's config reader,
    runs of spaces in a pattern count as one."""
    rules, sounddir = [], None
    with open(path, errors='replace') as f:
        for n, line in enumerate(f, 1):
            m = SOUNDDIR_LINE.match(line)
            if m: sounddir = os.path.expanduser(m.group(1))
            m = SOUND_LINE.match(line)
            if not m: continue
            try:
                rx = re.compile(re.sub(r' {2,}', ' ', m.group(1)))
            except re.error as e:
                print(f'nhlabel: {path}:{n}: bad SOUND pattern {m.group(1)!r}: {e}', file=sys.stderr)
                continue
            rules.append((rx, m.group(2), int(m.group(3))))
    return rules, sounddir


def match_sound(rules, text):
    """The rule the game would pick for a message: the last one in the file that matches."""
    for rule in reversed(rules):
        if rule[0].search(text): return rule
    return None


def sound_candidates(sdir, name):
    """Files that can stand for a sound file name: the file itself, the same name with another
    extension, or numbered variations name_N.ext."""
    path = name if os.path.isabs(name) else os.path.join(sdir, name)
    if os.path.isfile(path): return [path]
    stem = os.path.splitext(path)[0]
    audio = lambda ps: sorted(p for p in ps if os.path.splitext(p)[1].lower() in AUDIO_EXT and os.path.isfile(p))
    esc = glob.escape(stem)
    return audio(glob.glob(esc + '.*')) or \
        audio(p for p in glob.glob(esc + '_*') if re.fullmatch(r'_\d+', os.path.splitext(p)[0][len(stem):]))


PLAYERS = {   # command for (file, volume 0-100)
    'mpv': lambda f, v: ['mpv', '--no-video', '--no-terminal', '--really-quiet', f'--volume={v}', '--', f],
    'pw-play': lambda f, v: ['pw-play', f'--volume={v / 100:.2f}', f],
    'paplay': lambda f, v: ['paplay', f'--volume={round(v * 655.36)}', f],
    'ffplay': lambda f, v: ['ffplay', '-nodisp', '-autoexit', '-loglevel', 'quiet', '-volume', str(v), f],
}


class SoundPlayer:
    def __init__(s, sdir, rules, player=None, log=lambda m: None):
        s.dir, s.rules, s.log, s.kids = sdir, rules, log, []
        s.player = player or next((p for p in PLAYERS if shutil.which(p)), None)
        if not s.player:
            sys.exit('nhlabel: no audio player found (mpv, pw-play, paplay or ffplay); see --sound-player')
        if s.player not in PLAYERS and not shutil.which(shlex.split(s.player)[0]):
            sys.exit(f'nhlabel: --sound-player {s.player!r} not found')

    def play(s, name, vol, what):
        files = sound_candidates(s.dir, name)
        if not files:
            s.log(f'{what}: no file for {name} in {s.dir}'); return
        s.spawn(random.choice(files), vol, what)

    def spawn(s, f, vol, what):
        s.kids = [k for k in s.kids if k.poll() is None]  # reap finished players
        vol = max(0, min(100, vol))
        if s.player in PLAYERS:
            cmd = PLAYERS[s.player](f, vol)
        else:                                          # custom: {file} {volume} placeholders, else append file
            parts = shlex.split(s.player)
            cmd = [x.replace('{file}', f).replace('{volume}', str(vol)) for x in parts]
            if not any('{file}' in x for x in parts): cmd.append(f)
        s.log(f'{what} vol {vol}: {f}')
        try:
            s.kids.append(subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, start_new_session=True))
        except OSError as e:
            s.log(f'{what}: {e}')


class MessageSounds:
    """Match each message the game writes against the SOUND=MESG lines, as a game built with
    USER_SOUNDS would, and play the file. A message that starts a fresh line with nothing drawn
    outside the message line since the same text was last shown is a redraw (^P, a repeated
    look), not news, and stays silent."""
    def __init__(s, player, log):
        s.pl, s.log, s.last = player, log, None

    def pick(s, text, other, col):
        """-> (redrawn, rule or None) for one message."""
        again = s.last == (text, other) and col == 0
        s.last = (text, other)
        return again, None if again else match_sound(s.pl.rules, text)

    def feed(s, msgs):
        for text, other, col in msgs:
            again, rule = s.pick(text, other, col)
            if again: s.log(f'message (redrawn, silent): {text!r}')
            elif not rule: s.log(f'message: {text!r}')
            else: s.pl.play(rule[1], rule[2], f'message {text!r} -> {rule[1]}')


def setup_sound(a, say):
    rc = os.path.expanduser(a.sound_rc or default_sound_rc())
    if not os.path.exists(rc):
        sys.exit(f'nhlabel: sound config {rc} not found')
    rules, sounddir = read_sound_rc(rc)
    if not rules:
        sys.exit(f'nhlabel: no SOUND=MESG lines in {rc}')
    sdir = os.path.expanduser(a.sound_dir or sounddir or os.path.dirname(os.path.abspath(rc)))
    if not os.path.isdir(sdir):
        sys.exit(f'nhlabel: sound directory {sdir} not found')
    say(f'sound: {len(rules)} SOUND= lines in {rc}, files from {sdir}')
    return SoundPlayer(sdir, rules, a.sound_player, say)

# ---------------------------------------------------------------- main
def tmux(*args):
    return subprocess.run(['tmux', *args], check=True, capture_output=True, text=True).stdout.strip()


MOVES = {(0, 1): 'j', (0, -1): 'k', (1, 0): 'l', (-1, 0): 'h',
         (1, 1): 'n', (-1, 1): 'b', (1, -1): 'u', (-1, -1): 'y'}


def getpos_keys(dr, dc):
    """hjklyubn keys (capitals move 8) to move the getpos cursor by (dr, dc). Needs number_pad off."""
    keys = []
    while dr or dc:
        sr, sc = (dr > 0) - (dr < 0), (dc > 0) - (dc < 0)
        n = min(abs(dr), abs(dc)) if sr and sc else abs(dr) or abs(dc)
        k = MOVES[(sc, sr)]
        keys += [k.upper()] * (n // 8) + [k] * (n % 8)
        dr, dc = dr - sr * n, dc - sc * n
    return keys


def farlook(target, hero, cell, log=lambda m: None):
    """Ask the game what is at cell with ';' (takes no game time). Returns a name or None.
    Gives up, pressing Escape if it already started, whenever the game is not where expected."""
    disp = lambda fmt: tmux('display', '-p', '-t', target, fmt)
    top = lambda: tmux('capture-pane', '-p', '-t', target, '-S', '0', '-E', '0')
    if disp('#{pane_in_mode}') != '0': return None
    if tuple(map(int, disp('#{cursor_y} #{cursor_x}').split())) != hero: return None   # not at a command prompt
    line0 = top()
    if '--More--' in line0 or re.search(r'Pick|Move cursor|For instructions|[?\]:]\s*$', line0):
        return None                                   # the game is asking something: keep out
    keys = getpos_keys(cell[0] - hero[0], cell[1] - hero[1])
    tmux('send-keys', '-t', target, '\\;', *keys)       # '\;': a bare ';' is tmux's command separator
    time.sleep(0.5)
    if tuple(map(int, disp('#{cursor_y} #{cursor_x}').split())) != cell or 'Pick' not in top() and not keys:
        tmux('send-keys', '-t', target, 'Escape')
        log(f'farlook: cursor not on {cell}, cancelled')
        return None
    tmux('send-keys', '-t', target, '.')
    for _ in range(20):
        time.sleep(0.1)
        line = top().replace('--More--', '').strip()
        if line and not line.startswith('Pick'):
            break
    else:
        return None
    if '--More--' in top():
        tmux('send-keys', '-t', target, 'Escape')
    m = re.match(r'^\S\s+(.*)$', line)
    if not m: return None
    text = m.group(1)
    inner = re.search(r'\(([^()]*)\)\s*$', text)       # "a piece of food (a gnome corpse)"
    name = re.sub(r'^(an?|the|some) ', '', (inner.group(1) if inner else text).strip())
    log(f'farlook {cell}: {line!r} -> {name!r}')
    return name or None


def print_items(items):
    for it in items:
        fl = ','.join(n for b, n in FLAGS.items() if it['flags'] & b) or '-'
        print(f"row {it['r']:2} col {it['c']:3}  {it['ch']}  tile {it['tile']:5}  flags {it['flags']:5} ({fl:12})  {it['cat']:9}  {it['desc']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('-t', '--target', default=':2', help='tmux pane running tty NetHack (default :2)')
    ap.add_argument('--lst', help=f'tilemappings.lst from a matching NetHack build (default: {LST_DEFAULT} '
                                  f'if it exists, else {LST_CACHED})')
    ap.add_argument('--fetch-lst', nargs='?', const='', metavar='REF',
                    help=f'build tilemappings.lst from {NETHACK_GIT} at REF (default branch if omitted) '
                         'into --lst or the cache, then continue')
    ap.add_argument('--once', action='store_true', help='draw labels once and exit')
    ap.add_argument('--print', action='store_true', help='list labelled cells, draw nothing')
    ap.add_argument('--replay', metavar='LOG', help='read a raw log instead of a live pane (implies --print)')
    ap.add_argument('--no-redraw', action='store_true', help='do not send Ctrl-R at start')
    ap.add_argument('--log', help='raw stream log path (default: temp file)')
    ap.add_argument('--hide', default='', metavar='LIST',
                    help='comma list of categories or name substrings to hide, added to the defaults')
    ap.add_argument('--show', default='', metavar='LIST',
                    help='comma list of categories or name substrings to show, overriding --hide and defaults')
    ap.add_argument('--farlook', action='store_true',
                    help='name corpses and other shared tiles by sending farlook (;) to the game when idle')
    ap.add_argument('--idle', type=float, default=3.0, metavar='SEC',
                    help='--farlook waits this long with no game output before typing (default 3)')
    ap.add_argument('--verbose', action='store_true', help='log farlook activity to stderr')
    ap.add_argument('--max-per-room', type=int, default=MAX_PER_ROOM, metavar='N',
                    help=f'at most N labels per room, creatures > terrain > objects (default {MAX_PER_ROOM}, 0: no limit)')
    ap.add_argument('--prefix-toggle', action='store_true',
                    help='in-game "/ ?" lookups act only with a "-" (hide) or "+" (show) prefix, instead of toggling')
    ap.add_argument('--no-default-hide', action='store_true',
                    help=f'do not hide the default categories ({",".join(DEFAULT_HIDDEN)})')
    ap.add_argument('--sound', action='store_true',
                    help='play the SOUND=MESG files for the messages on screen (any build; no game sound support needed)')
    ap.add_argument('--sound-dir', metavar='DIR',
                    help="sound files directory (implies --sound; default: the rc's SOUNDDIR, else the rc's folder)")
    ap.add_argument('--sound-rc', metavar='FILE',
                    help='config with the SOUND=MESG and SOUNDDIR lines (implies --sound; '
                         'default: @file in $NETHACKOPTIONS, else ~/.nethackrc)')
    ap.add_argument('--sound-player', metavar='CMD',
                    help=f'{", ".join(PLAYERS)} (default: the first one installed), or a command line '
                         'with {file} and {volume} (0-100) placeholders')
    ap.add_argument('--no-labels', action='store_true',
                    help='draw no labels (with --sound: sound only)')
    ap.epilog = 'categories: ' + ', '.join(CATEGORIES) + ', all.  default hidden: ' + ', '.join(DEFAULT_HIDDEN)
    a = ap.parse_args()
    split = lambda v: [x.strip().lower() for x in v.split(',') if x.strip()]
    hidden = ([] if a.no_default_hide else list(DEFAULT_HIDDEN)) + split(a.hide)
    shown = split(a.show)
    if 'all' in shown: shown = list(CATEGORIES)
    if 'all' in hidden: hidden = list(CATEGORIES)
    a.sound = a.sound or bool(a.sound_dir or a.sound_rc or a.sound_player)
    if a.no_labels and not a.sound and not a.replay:
        sys.exit('nhlabel: --no-labels without --sound leaves nothing to do')
    say = (lambda m: print(m, file=sys.stderr, flush=True)) if a.verbose else (lambda m: None)
    player = setup_sound(a, say) if a.sound else None
    if a.no_labels and not a.fetch_lst:
        names = {}
    else:
        names = None
    if a.fetch_lst is not None:
        a.lst = a.lst or LST_CACHED
        fetch_lst(a.lst, a.fetch_lst or None)
    a.lst = a.lst or (LST_DEFAULT if os.path.exists(LST_DEFAULT) else LST_CACHED)
    if names is None and not os.path.exists(a.lst):
        sys.exit(f'nhlabel: {a.lst} not found. Point --lst at the tilemappings.lst of the running '
                 'NetHack build, or run with --fetch-lst [REF] to build one from upstream.')
    if names is None:
        names = load_tiles(a.lst)
    corridors = frozenset(t for t, (n, _k) in names.items() if 'corridor' in n)
    floors = frozenset(t for t, (n, _k) in names.items() if n in ('floor of a room', 'dark part of a room'))
    solid = frozenset(t for t, (n, k) in names.items()                   # creatures and objects
                      if k != 'map' or n.startswith('warning'))

    if a.replay:
        scr = Screen(60, 250)
        scr.feed(open(a.replay, 'rb').read())
        if not a.no_labels:
            print_items(targets(scr, names, hidden, shown))
        if player:
            scr._end_run(); scr._flush_msg()
            ms = MessageSounds(player, lambda m: None)
            for text, other, col in scr.msgs:
                again, rule = ms.pick(text, other, col)
                files = sound_candidates(player.dir, rule[1]) if rule else []
                to = (f"{rule[1]} vol {rule[2]} -> {', '.join(map(os.path.basename, files)) or 'NO FILE'}"
                      if rule else '-')
                print(f"{'(redraw) ' if again else ''}{text!r}  ->  {to}")
        return

    w, h, tty = tmux('display', '-p', '-t', a.target, '#{pane_width} #{pane_height} #{pane_tty}').split()
    scr = Screen(int(h), int(w))
    log = a.log or os.path.join(tempfile.gettempdir(), f'nhlabel-{os.getuid()}-{re.sub(r"\W", "_", a.target)}.log')
    open(log, 'w').close()
    tmux('pipe-pane', '-t', a.target, f'cat >> {shlex.quote(log)}')
    if not a.no_redraw and not a.no_labels:
        tmux('send-keys', '-t', a.target, 'C-r')

    msnd = MessageSounds(player, say) if player else None
    drawn, seen_frame, last_data = set(), 0, time.time()
    resolved, items, last_look = {}, [], 0.0           # farlook cache: (dlvl, row, col, tile) -> name
    over, notice, notice_until = {}, None, 0.0         # runtime toggles from "/ ?" lookups
    stop = [False]
    signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__(0, True))
    f = open(log, 'rb')
    try:
        t0 = time.time()
        while not stop[0]:
            data = f.read()
            if data:
                scr.feed(data); last_data = time.time()
            if msnd:
                if not data and scr.mpend and time.time() - last_data > 0.3:
                    scr._end_run(); scr._flush_msg()   # no more output: the message is complete
                msnd.feed(scr.msgs)
            scr.msgs.clear()
            for w in scr.lookups:                        # every "/ ?" lookup flips that name or category
                w, want = w.strip().lower(), None            # want: None flips, True/False sets
                if a.prefix_toggle:                          # only "+name" shows, "-name" hides
                    if len(w) < 2 or w[0] not in '+-':
                        continue                             # a plain lookup only reads the encyclopedia
                    want, w = w[0] == '+', w[1:].strip()
                if not w:
                    continue
                if w == DEFAULT_KEY or '*' in w:         # group: flip every member together
                    if w == DEFAULT_KEY:                     # what the default/--hide rules hide
                        seen = [it for it in targets(scr, names) if not wanted(it, hidden, ())]
                        if not seen:
                            seen = [probe(x, names) for x in hidden]
                    else:
                        plain = (lambda it: wanted(it, hidden, ())) if w == '*' else (lambda it: True)
                        seen = [it for it in targets(scr, names) if fnmatch.fnmatchcase(it['name'], w) and plain(it)]
                        if not seen:
                            seen = [it for it in (probe(n.lower(), names) for n in {n for n, _ in names.values()}
                                                  if fnmatch.fnmatchcase(n.lower(), w)) if plain(it)]
                    if not seen:
                        notice, notice_until = f' nhlabel: nothing matches {w} ', time.time() + 5
                        say(notice.strip()); seen_frame = None
                        continue
                    now_shown = not any(wanted(it, hidden, shown, over) for it in seen) if want is None else want
                else:
                    now_shown = not wanted(probe(w, names), hidden, shown, over) if want is None else want
                over.pop(w, None); over[w] = now_shown
                notice, notice_until = f' nhlabel: {w} {"shown" if now_shown else "hidden"} ', time.time() + 5
                say(notice.strip()); seen_frame = None    # relabel on the next quiet moment
            scr.lookups.clear()
            if notice and time.time() > notice_until:
                notice, seen_frame = None, None
            if not a.no_labels and scr.frame != seen_frame and time.time() - last_data > 0.12:
                seen_frame = scr.frame
                items = targets(scr, names, hidden, shown, resolved, over)
                if a.print:
                    print_items(items); break
                placed = [] if scr.terrain else plan(scr, items, solid, max_per_room=a.max_per_room)
                out, drawn = render(scr, placed, drawn, corridors, floors, notice)
                with open(tty, 'w') as t:
                    t.write(out)
                if a.once:
                    print(f'labelled {len(placed)} of {len(items)} interesting cells', file=sys.stderr)
                    break
            now = time.time()
            if a.farlook and not a.no_labels and not (a.once or a.print or scr.terrain) \
                    and now - last_data > a.idle and now - last_look > a.idle:
                todo = [it for it in items if it['shared'] and it['key'] not in resolved]
                hero = hero_pos(scr)
                if todo and hero:
                    it = todo[0]
                    resolved[it['key']] = farlook(a.target, hero, (it["r"], it["c"]), say)  # None: tried, keep generic
                    last_look = time.time()
            if (a.once or a.print) and time.time() - t0 > 8:
                sys.exit('no vt_tiledata frame seen - is the game in tty mode with vt_tiledata on?')
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        if not a.once and drawn:                      # watch mode: wipe labels on exit
            out, _ = render(scr, [], drawn)
            with open(tty, 'w') as t:
                t.write(out)
        tmux('pipe-pane', '-t', a.target)             # stop recording
        f.close()
        os.unlink(log)


if __name__ == '__main__':
    main()
