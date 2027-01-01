"""Compares an extracted Google Takeout export with the photo library and proposes one folder per event. Read-only."""
import collections
import datetime as dt
import hashlib
import json
import os
import re
import struct
import unicodedata

from .errors import AppError

# Takeout names its folders and files in the language of the account: English and French are recognised.
YEAR = re.compile(r'^Photos (?:from|de) (\d{4})$')
TRASH = {'corbeille', 'trash', 'bin'}
UNTITLED = re.compile(r'(sans titre|untitled)', re.I)
EDITED = re.compile(r'-(?:modifié|edited)(?=(?:\(\d+\))?$)', re.I)
TO_SORT_NAME = re.compile(r'(-wa\d{4}|screenshot|capture d.écran|^collage|^received_)', re.I)
TO_SORT_FOLDER = {'whatsapp video', 'whatsapp images', 'twitter', 'mctd', 'hangouts', 'mms', 'workchat',
                  'messenger_lite', 'instagram', 'pocketcamp', 'screenshots', 'messenger'}
TIMESTAMPED_NAME = re.compile(r'(19|20)\d{6}[_-]\d{6}')
SUPPL = '.supplemental-metadata'


def nfc(s):
    return unicodedata.normalize('NFC', s)


def list_files(root):
    """{relative path: (size, mtime)}, without Synology thumbnails and hidden files."""
    res = {}
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != '@eaDir' and not d.startswith(('.', '#'))]
        for n in names:
            if n.startswith('.') or n in ('Thumbs.db', 'SYNOFILE_THUMB'):
                continue
            p = os.path.join(base, n)
            st = os.stat(p)
            res[os.path.relpath(p, root)] = (st.st_size, int(st.st_mtime))
    return res


class Hashes:
    """MD5 cached by path, size and mtime; computed only on demand."""

    def __init__(self, cache):
        self.cache, self.d, self.computed = cache, {}, 0
        if os.path.exists(cache):
            with open(cache, encoding='utf-8') as f:
                self.d = json.load(f)

    def md5(self, path, size, mtime):
        c = self.d.get(path)
        if c and c[1] == size and c[2] == mtime:
            return c[0]
        x = hashlib.md5()
        with open(path, 'rb') as f:
            for b in iter(lambda: f.read(1 << 20), b''):
                x.update(b)
        h = x.hexdigest()
        self.computed += 1
        if self.computed % 500 == 0:
            self.save()
        self.d[path] = [h, size, mtime]
        return h

    def save(self):
        with open(self.cache + '.tmp', 'w', encoding='utf-8', errors='surrogateescape') as f:
            json.dump(self.d, f)
        os.replace(self.cache + '.tmp', self.cache)


def exif_date(path):
    """DateTimeOriginal of a JPEG, or None."""
    try:
        with open(path, 'rb') as f:
            b = f.read(262144)
        if b[:2] != b'\xff\xd8':
            return None
        i = 2
        while i + 10 < len(b) and b[i] == 0xFF:
            n = struct.unpack('>H', b[i + 2:i + 4])[0]
            if b[i + 1] == 0xE1 and b[i + 4:i + 10] == b'Exif\0\0':
                t = b[i + 10:i + 2 + n]
                e = '<' if t[:2] == b'II' else '>'

                def ifd(o):
                    for k in range(struct.unpack(e + 'H', t[o:o + 2])[0]):
                        q = t[o + 2 + 12 * k:o + 14 + 12 * k]
                        yield struct.unpack(e + 'H', q[:2])[0], struct.unpack(e + 'I', q[8:12])[0]
                sub = dict(ifd(struct.unpack(e + 'I', t[4:8])[0])).get(0x8769)
                o = dict(ifd(sub)).get(0x9003) if sub else None
                v = t[o:o + 19].decode('ascii', 'replace') if o else ''
                return v if re.match(r'(19|20)\d\d:\d\d:\d\d \d\d:\d\d:\d\d$', v) else None
            i += 2 + n
    except (OSError, struct.error, IndexError):
        pass
    return None


def index_sidecars(names):
    """{(media name, truncated or not, '(n)'): json name}, for old and new Takeout formats."""
    idx = {}
    for j in names:
        s = nfc(j[:-5]).lower()
        m = re.match(r'(.*?)(\(\d+\))?$', s, re.S)
        for base, n in ((s, ''), (m[1], m[2] or '')):
            idx.setdefault((base, n), j)
            k = base.rfind('.')
            if k > 0 and len(base) - k > 1 and SUPPL.startswith(base[k:]):
                idx.setdefault((base[:k], n), j)
    return idx


def find_sidecar(idx, name):
    name = nfc(name).lower()
    stem, ext = os.path.splitext(name)
    for t in dict.fromkeys((stem, EDITED.sub('', stem))):
        m = re.match(r'(.*?)(\(\d+\))?$', t, re.S)
        for x in (ext, '', '.heic', '.jpg', '.jpeg', '.mp.jpg', '.dng', '.png'):
            for base, n in ((t + x, ''), (m[1] + x, m[2] or '')):
                for c in (base, base[:46]):
                    if (c, n) in idx:
                        return idx[(c, n)]
    return None


def slug(s):
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '_', s).strip('_')


def days_of_folder(name):
    """Days covered by a name such as 2012-05-12_13_weekend or 2013-07-30-08_06_sardinia."""
    m = re.match(r'(\d{4})-(\d\d)-(\d\d)(?:-(\d\d)_(\d\d)|_(\d\d))?(?:_|$)', name)
    if not m:
        return []
    try:
        a = dt.date(int(m[1]), int(m[2]), int(m[3]))
        b = dt.date(a.year, int(m[4]), int(m[5])) if m[4] else a.replace(day=int(m[6])) if m[6] else a
    except ValueError:
        return [a] if 'a' in locals() else []
    return [a + dt.timedelta(k) for k in range((b - a).days + 1)] if 0 <= (b - a).days <= 31 else [a]


def takeout_root(folder):
    """"Google Photos" folder of an extracted export: the one that holds the "Photos from YYYY" folders."""
    for base, dirs, _ in os.walk(folder):
        dirs[:] = [d for d in dirs if d != '@eaDir']
        if any(YEAR.match(nfc(d)) for d in dirs):
            return base
    raise AppError('no_year_folder')


def day_of(when):
    """An evening ends at 4 am."""
    return (when - dt.timedelta(hours=4)).date()


def build(takeout, cfg, hashes, registry=(), threshold=20, step=lambda code: None):
    """Returns (files, events). `registry`: MD5 already processed, which are never proposed again."""
    T, B = takeout_root(os.path.abspath(takeout)), os.path.abspath(cfg.photos)
    step('inventory')
    tk, lib = list_files(T), list_files(B)
    by_folder = collections.defaultdict(list)
    for p in tk:
        by_folder[os.path.dirname(p)].append(os.path.basename(p))
    medias = [p for p in tk if not p.lower().endswith(('.json', '.html')) and os.path.dirname(p)]

    # In the library, only files of the same size as a file of the export can be identical to it.
    sizes = {tk[p][0] for p in medias}
    step('hash_library')
    lib_md5 = collections.defaultdict(list)
    for p, (s, m) in sorted(lib.items()):
        if s in sizes:
            lib_md5[hashes.md5(os.path.join(B, p), s, m)].append(p)
    step('hash_export')
    key = {p: hashes.md5(os.path.join(T, p), *tk[p]) for p in sorted(medias)}
    hashes.save()

    step('metadata')
    idx = {d: index_sidecars([n for n in ns if n.endswith('.json')]) for d, ns in by_folder.items()}
    albums = collections.defaultdict(set)
    for p in medias:
        d = nfc(os.path.dirname(p))
        if not YEAR.match(d) and not UNTITLED.match(d) and d.lower() not in TRASH:
            albums[key[p]].add(re.sub(r'\(\d+\)$', '', d))

    def meta(p):
        d, n = os.path.split(p)
        j = find_sidecar(idx[d], n)
        if not j:
            return {}
        try:
            with open(os.path.join(T, d, j), encoding='utf-8') as f:
                return json.load(f)
        except ValueError:
            return {}

    # One copy per content, preferably the one in the year folder; the trash is left out.
    chosen = {}
    for p in sorted(medias, key=lambda p: (not YEAR.match(nfc(os.path.dirname(p))), p)):
        if nfc(os.path.dirname(p)).lower() not in TRASH:
            chosen.setdefault(key[p], p)
    lib_names = collections.defaultdict(list)
    for p in lib:
        lib_names[(p.split(os.sep)[0], nfc(os.path.basename(p)).lower())].append(p)

    items, votes = [], collections.defaultdict(collections.Counter)
    for c, p in chosen.items():
        j = meta(p)
        d, n = os.path.split(p)
        ts = int((j.get('photoTakenTime') or {}).get('timestamp') or 0)
        y = YEAR.match(nfc(d))
        when = dt.datetime.fromtimestamp(ts, cfg.tz).replace(tzinfo=None) if ts else None
        day = day_of(when) if when else None
        if c in lib_md5:
            x = lib_md5[c][0].split(os.sep)[:-1][:2]
            # Only dated folders attract the photos of the same day, not thematic ones (2014_cats, from_drive).
            if day and len(x) == 2 and re.match(r'\d{4}[-_]\d\d(?!\d)', x[1]):
                votes[day][os.sep.join(x)] += 1
        o = j.get('googlePhotosOrigin') or {}
        g = j.get('geoData') or {}
        items.append(dict(md5=c, path=p, name=n, ts=ts, when=when, day=day, year=y[1] if y else str(day.year) if day else None,
                          origin=next(iter(o), ''), size=tk[p][0], people=[x.get('name', '') for x in j.get('people') or []],
                          gps=(g['latitude'], g['longitude']) if g.get('latitude') else None, albums=sorted(albums[c]),
                          device_folder=((o.get('mobileUpload') or {}).get('deviceFolder') or {}).get('localFolderName', '')))
    lib_folders = {os.sep.join(p.split(os.sep)[:2]) for p in lib if p.count(os.sep) > 1}
    dated_folders = {}
    for p in sorted(lib):
        x = p.split(os.sep)
        if len(x) > 2:
            for q in days_of_folder(x[1]):
                dated_folders.setdefault(q, os.sep.join(x[:2]))

    step('sorting')
    lines, keep = [], []

    def line(e, action, reason, detail='', folder=''):
        l = dict(action=action, reason=reason, detail=detail, folder=folder, name=e['name'], source=e['path'], md5=e['md5'], event='',
                 date=e['when'].isoformat(' ') if e['when'] else '', timestamp=e['ts'], bytes=e['size'],
                 partner=e['origin'] == 'fromPartnerSharing', albums=e['albums'])
        lines.append(l)
        return l

    for e in items:
        if e['md5'] in lib_md5:
            line(e, 'skip', 'already_in_library', lib_md5[e['md5']][0])
            continue
        if e['md5'] in registry:
            line(e, 'skip', 'already_processed')
            continue
        d = os.path.dirname(e['path'])
        m = re.match(r'(.*\.mp)(~\d+)?$', e['name'].lower())
        if m:
            jpg = next((x for x in by_folder[d] if x.lower() in (e['name'].lower() + '.jpg', m[1] + '.jpg')), None)
            if jpg:
                with open(os.path.join(T, e['path']), 'rb') as f, open(os.path.join(T, d, jpg), 'rb') as g:
                    if f.read() in g.read():
                        line(e, 'skip', 'video_in_photo', jpg)
                        continue
        twins = lib_names.get((e['year'], nfc(e['name']).lower()), [])
        if twins:
            ed = exif_date(os.path.join(T, e['path']))
            sure = [q for q in twins if (ed and exif_date(os.path.join(B, q)) == ed) or TIMESTAMPED_NAME.search(e['name'])]
            if sure:
                q = max(sure, key=lambda q: lib[q][0])
                r = e['size'] / lib[q][0]
                if r < 0.98:
                    line(e, 'skip', 'compressed_version', q)
                elif r > 1.02:
                    l = line(e, 'copy', 'better_version', q, os.path.dirname(q))
                    t, x = os.path.splitext(e['name'])
                    l['name'] = t + '_google' + x
                else:
                    line(e, 'check', 'same_name_date_size', q, os.path.dirname(q))
                continue
            e['twin'] = twins[0]  # same name, without proof that it is the same photo
        if not e['day']:
            line(e, 'check', 'no_date', '', f'{e["year"] or cfg.label_no_year}/{cfg.label_undated}')
            continue
        keep.append(e)

    by_md5 = {e['md5']: e for e in items}

    def to_sort(e):
        return e['origin'] == 'composition' or TO_SORT_NAME.search(e['name']) or e['device_folder'].lower() in TO_SORT_FOLDER

    days = collections.defaultdict(list)
    for e in keep:
        if not to_sort(e):
            days[e['day']].append(e)
    groups = collections.OrderedDict()  # proposed folder -> (type, items)
    rest = [e for e in keep if to_sort(e)]
    busy = []
    for j in sorted(days):
        es = days[j]
        v = votes[j].most_common(1)
        if j in dated_folders:
            target = dated_folders[j]
        elif v and v[0][1] >= 3 and v[0][0].count(os.sep) == 1 and v[0][1] * 2 > sum(votes[j].values()):
            target = v[0][0]
        else:
            target = None
        if target:
            groups.setdefault(target, ('existing', []))[1].extend(es)
        elif len(es) >= threshold:
            if busy and (j - busy[-1][-1][0]).days == 1 and j.year == busy[-1][0][0].year:
                busy[-1].append((j, es))
            else:
                busy.append([(j, es)])
        else:
            rest.extend(es)
    for run in busy:
        es = [e for _, x in run for e in x]
        a, b = run[0][0], run[-1][0]
        al = collections.Counter(x for e in es for x in e['albums']).most_common(1)
        name = (slug(al[0][0]) if al and al[0][1] * 2 >= len(es) else '') or cfg.label_unnamed
        end = '' if b == a else b.strftime('_%d') if b.month == a.month else b.strftime('-%m_%d')
        groups[f'{a.year}/{a.isoformat()}{end}_{name}'] = ('new', es)
    misc = cfg.label_misc
    for e in sorted(rest, key=lambda e: e['ts']):
        y = e['day'].year
        t = f'{y}-{e["day"].month:02}_{misc}'
        t = next((x for x in (f'{y}_{misc}', f'{y}-{misc}') if f'{y}/{x}' in lib_folders), t)  # existing yearly folder
        if to_sort(e):
            groups.setdefault(f'{y}/{t}/{cfg.label_to_sort}', ('to_sort', []))[1].append(e)
        else:
            groups.setdefault(f'{y}/{t}', ('misc', []))[1].append(e)

    # "copy" and "check" lines without an event join the one of their folder.
    for l in [l for l in lines if l['action'] != 'skip']:
        groups.setdefault(l['folder'], ('check' if l['action'] == 'check' else 'existing', []))[1].append(l)
    events = []
    for k, (folder, (kind, es)) in enumerate(sorted(groups.items()), 1):
        ident, ls = f'E{k:04d}', []
        for e in es:
            if 'action' in e:
                l = e
            elif 'twin' in e:
                l = line(e, 'copy', 'same_name', e['twin'], folder)
            else:
                l = line(e, 'copy', kind, '', folder)
            l['event'] = ident
            ls.append(l)
        raw = [by_md5[l['md5']] for l in ls]
        gps = sorted(e['gps'] for e in raw if e['gps'])
        js = [e['day'].isoformat() for e in raw if e['day']]

        def top(c):
            return [x for x, _ in collections.Counter(x for x in c if x).most_common(5)]
        events.append(dict(id=ident, type=kind, start=min(js, default=''), end=max(js, default=''), folder=folder,
                           albums=top(x for e in raw for x in e['albums']), people=top(x for e in raw for x in e['people']),
                           gps=gps[len(gps) // 2] if gps and kind in ('new', 'existing') else None))
    lines.sort(key=lambda l: (l['event'], l['date'], l['source']))
    # No file may silently disappear from the plan.
    if not len({l['source'] for l in lines}) == len(lines) == len(chosen):
        raise AppError('inconsistent_plan', lines=len(lines), contents=len(chosen))
    return [dict(l, source=os.path.relpath(os.path.join(T, l['source']), takeout)) for l in lines], events
