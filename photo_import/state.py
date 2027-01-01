"""State of an import, in files kept outside the photo library (locations: see config.py).

<IMPORTS>/<name>/         extracted export, anywhere below
<STATE>/imports/<name>/   plan.json (frozen), decisions.json (user's choices), journal.jsonl (copies)
<STATE>/registry.jsonl    MD5 of everything already processed, all imports together
"""
import json
import os
import re
import threading
from datetime import datetime

from .edits import find_pairs
from .errors import AppError
from .plan import day_of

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
        self.proposed, self.files, self.decisions = {}, [], {'events': {}, 'files': {}}
        self.load()

    def path(self, n):
        return os.path.join(self.dir, n)

    @property
    def planned(self):
        return bool(self.proposed) or os.path.exists(self.path('plan.json'))

    def load(self):
        if os.path.exists(self.path('plan.json')):
            with open(self.path('plan.json'), encoding='utf-8') as f:
                p = json.load(f)
            self.files, self.proposed = p['files'], {e['id']: e for e in p['events']}
        if os.path.exists(self.path('decisions.json')):
            with open(self.path('decisions.json'), encoding='utf-8') as f:
                self.decisions = json.load(f)
        self.home = [l['event'] for l in self.files]  # event proposed by the plan; l['event'] is the current one
        self.arrange()
        self.adopt_folders()
        self.originals = find_pairs(self.files)  # {edited version: original}

    def arrange(self):
        """Applies the moves: `events` holds the proposed and created events that have at least one file."""
        moved, by_event = set(), {}
        for i, home in enumerate(self.home):
            if home:
                e = self.decisions['files'].get(str(i), {}).get('event') or home
                if e != home:
                    moved |= {e, home}
                self.files[i]['event'] = e
                by_event.setdefault(e, []).append(i)
        events = {}
        for e, v in self.all_events().items():
            if e in moved and e in by_event:
                by_event[e].sort(key=lambda i: (self.files[i]['date'], self.files[i]['source']))
                days = [day_of(datetime.fromisoformat(self.files[i]['date'])).isoformat() for i in by_event[e] if self.files[i]['date']]
                v = dict(v, start=min(days, default=''), end=max(days, default=''))
            if e in by_event:
                events[e] = v
        self.by_event, self.events = by_event, events

    def all_events(self):
        return self.proposed | {e: dict(id=e, type='created', start='', end='', folder=d, albums=[], people=[], gps=None)
                                for e, d in self.decisions.get('created', {}).items()}

    def event_for(self, folder):
        """The event still to be imported that goes to `folder`, created when there is none."""
        everything = self.all_events()
        for e, v in everything.items():
            if (self.decisions['events'].get(e, {}).get('folder') or v['folder']) == folder and self.status(e) in ('pending', 'approved'):
                return e
        k = 1
        while f'N{k:04}' in everything:
            k += 1
        self.decisions.setdefault('created', {})[f'N{k:04}'] = folder
        return f'N{k:04}'

    def move(self, indices, folder):
        """Moves files to the event of `folder`; '' puts them back in the event proposed by the plan."""
        target = self.event_for(folder) if folder else None
        self.assign(indices, target)
        return target

    def assign(self, indices, target):
        for i in indices:
            d = self.decisions['files'].setdefault(str(i), {})
            d.pop('folder', None)
            d.pop('event', None)
            if target and target != self.home[i]:
                d['event'] = target
        self.arrange()
        for e in self.all_events().keys() - self.events.keys():  # emptied: must not come back approved
            self.decisions['events'].pop(e, None)
            self.decisions.get('created', {}).pop(e, None)

    def merge(self, e, same_status=False):
        """Puts the files of `e` in the other event still to be imported that goes to the same folder, if any.

        That event keeps its status: approving a few photos never approves others that were not reviewed.
        """
        if self.status(e) in ('pending', 'approved'):
            for o in self.events:
                if (o != e and self.folder(o) == self.folder(e) and self.status(o) in ('pending', 'approved')
                        and (not same_status or self.status(o) == self.status(e))):
                    self.assign(self.by_event[e], o)
                    return o
        return e

    def adopt_folders(self):
        """Decisions of older versions: a move only gave a folder to the file (before 0.1.6), and events renamed
        alike stayed apart (before 0.1.8)."""
        old = {}
        for i, d in self.decisions['files'].items():
            if d.get('folder') and self.status(self.files[int(i)]['event']) != 'imported':
                old.setdefault(d['folder'], []).append(int(i))
        for folder, indices in old.items():
            self.move(indices, folder)
        merged = [e for e in reversed(self.events) if self.decisions['events'].get(e, {}).get('folder') and self.merge(e, same_status=True) != e]
        if old or merged:
            write_json(self.path('decisions.json'), self.decisions)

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
        """Returns the id of the event, which is another one when it was merged."""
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
            e = self.merge(e)
            write_json(self.path('decisions.json'), self.decisions)
            return e

    def change_files(self, indices, excluded=None, folder=None):
        with self.lock:
            folder = self.valid_folder(folder) if folder else folder
            for i in indices:
                if not 0 <= i < len(self.files) or not self.files[i]['event']:
                    raise AppError('unknown_file')
                if self.status(self.files[i]['event']) == 'imported':
                    raise AppError('event_imported')
            if folder == '' and any(self.status(self.home[i]) == 'imported' for i in indices):
                raise AppError('event_imported')
            if excluded is not None:
                for i in indices:
                    self.decisions['files'].setdefault(str(i), {})['excluded'] = excluded
            target = self.move(indices, folder) if folder is not None else None
            write_json(self.path('decisions.json'), self.decisions)
            return target

    def mark_imported(self, e):
        with self.lock:
            self.decisions['events'].setdefault(e, {})['status'] = 'imported'
            write_json(self.path('decisions.json'), self.decisions)
