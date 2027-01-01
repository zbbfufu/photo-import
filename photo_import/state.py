"""State of an import, in files kept outside the photo library (locations: see config.py).

<IMPORTS>/<name>/         extracted export, anywhere below
<STATE>/imports/<name>/   plan.json (frozen), decisions.json (user's choices), journal.jsonl (copies)
<STATE>/registry.jsonl    MD5 of everything already processed, all imports together
"""
import json
import os
import re
import threading

from .edits import find_pairs
from .errors import AppError

NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,80}$')
STATUSES = ('pending', 'approved', 'skipped', 'imported')


def write_json(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_jsonl(path):
    """Valid lines of a journal; a last line cut short by a crash is ignored."""
    if not os.path.exists(path):
        return
    with open(path, encoding='utf-8') as f:
        for line in f:
            try:
                yield json.loads(line)
            except ValueError:
                continue


class Journal:
    def __init__(self, path):
        cut = False
        if os.path.exists(path) and os.path.getsize(path):
            with open(path, 'rb') as f:
                f.seek(-1, os.SEEK_END)
                cut = f.read(1) != b'\n'
        self.f = open(path, 'a', encoding='utf-8')
        if cut:
            self.f.write('\n')

    def add(self, **line):
        self.f.write(json.dumps(line) + '\n')
        self.f.flush()
        os.fsync(self.f.fileno())

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.f.close()


class Import:
    def __init__(self, cfg, name):
        if not NAME.match(name) or not os.path.isdir(os.path.join(cfg.imports, name)):
            raise AppError('unknown_import')
        self.cfg, self.name, self.source = cfg, name, os.path.join(cfg.imports, name)
        self.dir = os.path.join(cfg.state, 'imports', name)
        os.makedirs(self.dir, exist_ok=True)
        self.lock = threading.RLock()
        self.events, self.files, self.decisions = {}, [], {'events': {}, 'files': {}}
        self.load()

    def path(self, n):
        return os.path.join(self.dir, n)

    @property
    def planned(self):
        return bool(self.events) or os.path.exists(self.path('plan.json'))

    def load(self):
        if os.path.exists(self.path('plan.json')):
            with open(self.path('plan.json'), encoding='utf-8') as f:
                p = json.load(f)
            self.files, self.events = p['files'], {e['id']: e for e in p['events']}
        if os.path.exists(self.path('decisions.json')):
            with open(self.path('decisions.json'), encoding='utf-8') as f:
                self.decisions = json.load(f)
        self.by_event = {}
        for i, l in enumerate(self.files):
            if l['event']:
                self.by_event.setdefault(l['event'], []).append(i)
        self.originals = find_pairs(self.files)  # {edited version: original}

    def save_plan(self, files, events):
        with self.lock:
            if any(d.get('status') == 'imported' for d in self.decisions['events'].values()):
                raise AppError('plan_frozen')
            write_json(self.path('decisions.json'), {'events': {}, 'files': {}})
            write_json(self.path('plan.json'), {'files': files, 'events': events})
            self.load()

    def valid_folder(self, d):
        """"2024/2024-05-01_party" or a subfolder; refuses what would leave the library or break SMB clients."""
        parts = d.strip().strip('/').split('/')
        if not (re.fullmatch(r'\d{4}', parts[0]) or parts[0] == self.cfg.label_no_year) or not 2 <= len(parts) <= 5:
            raise AppError('folder_format')
        for p in parts:
            if not p or p != p.strip() or p.startswith(('.', '@', '#')) or p.endswith('.') or re.search(r'[\x00-\x1f\\:*?"<>|]', p):
                raise AppError('folder_name', name=p)
        return '/'.join(parts)

    def status(self, e):
        return self.decisions['events'].get(e, {}).get('status', 'pending')

    def folder(self, e):
        return self.decisions['events'].get(e, {}).get('folder') or self.events[e]['folder']

    def destination(self, i):
        """Final folder of a file, or None when it is excluded."""
        l = self.files[i]
        d = self.decisions['files'].get(str(i), {})
        if d.get('excluded', l['action'] != 'copy'):
            return None
        return d.get('folder') or self.folder(l['event'])

    def change_event(self, e, folder=None, status=None):
        with self.lock:
            if e not in self.events:
                raise AppError('unknown_event')
            if self.status(e) == 'imported':
                raise AppError('event_imported')
            d = dict(self.decisions['events'].get(e, {}))
            if folder is not None:
                d['folder'] = self.valid_folder(folder)
            if status is not None:
                if status not in STATUSES[:3]:
                    raise AppError('status')
                if status == 'approved' and (d.get('folder') or self.events[e]['folder']).endswith(self.cfg.label_unnamed):
                    raise AppError('name_first')
                d['status'] = status
            self.decisions['events'][e] = d
            write_json(self.path('decisions.json'), self.decisions)

    def change_files(self, indices, excluded=None, folder=None):
        with self.lock:
            folder = self.valid_folder(folder) if folder else folder
            for i in indices:
                if not 0 <= i < len(self.files) or not self.files[i]['event']:
                    raise AppError('unknown_file')
                if self.status(self.files[i]['event']) == 'imported':
                    raise AppError('event_imported')
            for i in indices:
                d = self.decisions['files'].setdefault(str(i), {})
                if excluded is not None:
                    d['excluded'] = excluded
                if folder is not None:  # '': back to the folder of the event
                    d['folder'] = folder
            write_json(self.path('decisions.json'), self.decisions)

    def mark_imported(self, e):
        with self.lock:
            self.decisions['events'].setdefault(e, {})['status'] = 'imported'
            write_json(self.path('decisions.json'), self.decisions)
