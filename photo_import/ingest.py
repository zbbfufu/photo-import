"""Copies the approved events into the photo library.

The library may be synchronised with a versioned bucket, so nothing temporary is written there and nothing is
renamed. Each file is created directly under its final name (O_EXCL: never overwrites), and the journal, kept
in the state folder, makes it possible to find and redo an interrupted copy.
"""
import collections
import hashlib
import os

from .errors import AppError
from .state import Journal, read_jsonl

BLOCK = 1 << 20


def md5(path):
    x = hashlib.md5()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(BLOCK), b''):
            x.update(b)
    return x.hexdigest()


def resume(imp, photos):
    """Deletes the files that the app created without finishing them. Returns the sources already copied."""
    started, done = {}, {}
    for l in read_jsonl(imp.path('journal.jsonl')):
        if l['op'] == 'created':
            started[l['target']] = l
        elif l['op'] in ('done', 'removed'):
            started.pop(l['target'], None)
            if l['op'] == 'done':
                done[l['source']] = l['target']
    with Journal(imp.path('journal.jsonl')) as j:
        for target, l in started.items():
            p = os.path.join(photos, target)
            if os.path.exists(p):
                if os.path.getsize(p) == l['bytes'] and md5(p) == l['md5']:
                    j.add(op='done', source=l['source'], target=target)
                    done[l['source']] = target
                    continue
                if os.path.getsize(p) > l['bytes']:
                    raise AppError('changed_after_interruption', file=target)
                os.unlink(p)
            j.add(op='removed', source=l['source'], target=target)
    return done


def copy(src, photos, target, l, journal):
    """Creates `target` and writes `src` into it, checking the content. FileExistsError when the name is taken."""
    p = os.path.join(photos, target)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, 'wb') as g:
        # Logged after the creation: a file created by someone else is never deleted when resuming.
        journal.add(op='created', source=l['source'], target=target, bytes=l['bytes'], md5=l['md5'])
        try:
            x = hashlib.md5()
            with open(src, 'rb') as f:
                for b in iter(lambda: f.read(BLOCK), b''):
                    x.update(b)
                    g.write(b)
            g.flush()
            os.fsync(g.fileno())
            if x.hexdigest() != l['md5']:
                raise AppError('source_changed', file=l['source'])
        except BaseException:
            os.unlink(p)
            journal.add(op='removed', source=l['source'], target=target)
            raise
    if l['timestamp']:
        os.utime(p, (l['timestamp'],) * 2)
    journal.add(op='done', source=l['source'], target=target)


def ingest(imp, progress=lambda done, total, folder: None, stopped=lambda: False):
    """Copies the "approved" events. Returns the summary."""
    photos = os.path.realpath(imp.cfg.photos)
    done = resume(imp, photos)
    events = [e for e in imp.events if imp.status(e) == 'approved']
    total = sum(1 for e in events for i in imp.by_event[e] if imp.destination(i))
    summary, count, names = collections.Counter(), 0, {}
    with Journal(imp.path('journal.jsonl')) as journal, Journal(imp.cfg.registry) as registry:
        for e in events:
            for i in imp.by_event[e]:
                l, d = imp.files[i], imp.destination(i)
                if not d:
                    registry.add(md5=l['md5'], outcome='excluded', import_=imp.name)
                    summary['excluded'] += 1
                    continue
                if stopped():
                    summary['stopped'] = 1
                    return summary
                count += 1
                progress(count, total, d)
                if l['source'] not in done:
                    absolute = os.path.join(photos, d)
                    os.makedirs(absolute, exist_ok=True)
                    if os.path.commonpath([os.path.realpath(absolute), photos]) != photos:
                        raise AppError('outside_library', folder=d)
                    # Case-insensitive comparison: SMB does not distinguish IMG.jpg from img.JPG.
                    taken = names.setdefault(d, {n.lower(): n for n in os.listdir(absolute)})
                    t, x = os.path.splitext(l['name'])
                    k = 1
                    while True:
                        name = l['name'] if k == 1 else f'{t}_{k}{x}'
                        k += 1
                        if name.lower() in taken:
                            there = os.path.join(absolute, taken[name.lower()])
                            if os.path.isfile(there) and os.path.getsize(there) == l['bytes'] and md5(there) == l['md5']:
                                summary['already_there'] += 1
                                break
                            continue
                        taken[name.lower()] = name
                        try:
                            copy(os.path.join(imp.source, l['source']), photos, f'{d}/{name}', l, journal)
                        except FileExistsError:
                            continue
                        summary['copied'] += 1
                        summary['renamed'] += name != l['name']
                        break
                registry.add(md5=l['md5'], outcome='imported', import_=imp.name)
            imp.mark_imported(e)
            summary['events'] += 1
        for e in imp.events:
            if imp.status(e) == 'skipped':
                for i in imp.by_event[e]:
                    registry.add(md5=imp.files[i]['md5'], outcome='skipped', import_=imp.name)
    return summary
