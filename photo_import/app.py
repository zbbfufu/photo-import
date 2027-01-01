"""API and interface. Settings: see config.py."""
import asyncio
import collections
import json
import os
import threading
import time
import traceback

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import config, edits, ingest, plan, state, thumbnails
from .errors import AppError

CFG = config.load()
config.prepare(CFG)


class AsciiJSON(JSONResponse):
    def render(self, content):  # ASCII: a badly encoded file name must not break the page
        return json.dumps(content).encode()


def same_origin(request: Request):
    """Another site cannot add this header without CORS permission: protects against forged requests."""
    if request.method not in ('GET', 'HEAD') and request.headers.get('x-photo-import') != '1':
        raise HTTPException(403, 'Missing X-Photo-Import header')


app = FastAPI(title='photo-import', default_response_class=AsciiJSON, dependencies=[Depends(same_origin)])
_imports, _lock = {}, threading.Lock()


@app.exception_handler(AppError)
def refused(_, exc):
    return AsciiJSON(exc.as_dict(), 409)


@app.middleware('http')
async def headers(request, call_next):
    r = await call_next(request)
    r.headers['Content-Security-Policy'] = "default-src 'self'; frame-ancestors 'none'"
    r.headers['X-Content-Type-Options'] = 'nosniff'
    return r


def open_import(name):
    with _lock:
        if name not in _imports:
            _imports[name] = state.Import(CFG, name)
        return _imports[name]


class Task:
    """Only one long task at a time."""

    def __init__(self):
        self.lock = threading.Lock()
        self.info = {'active': False}
        self.stop = threading.Event()

    def start(self, kind, name, fn):
        with self.lock:
            if self.info['active']:
                raise AppError('task_running')
            self.stop.clear()
            self.info = {'active': True, 'kind': kind, 'import': name, 'step': 'starting', 'folder': '', 'done': 0, 'total': 0, 'started': time.time()}
        threading.Thread(target=self._run, args=(fn,), daemon=True).start()

    def _run(self, fn):
        try:
            self.info['summary'] = fn(self)
        except AppError as e:
            self.info['error'] = e.as_dict()
        except OSError as e:
            self.info['error'] = AppError('file', error=str(e)).as_dict()
        except Exception as e:
            traceback.print_exc()
            self.info['error'] = AppError('unexpected', error=repr(e)).as_dict()
        finally:
            self.info['active'] = False


task = Task()


def unlocked(name):
    if task.info['active'] and task.info['import'] == name and task.info['kind'] != 'compare':
        raise AppError('import_locked')


@app.get('/health')
def health():
    missing = [v for v in config.LOCATIONS if not os.path.isdir(getattr(CFG, v.lower()))]
    if missing:
        raise HTTPException(503, 'Missing folder: ' + ', '.join(missing))
    return {'ok': True}


@app.get('/api/imports')
def imports():
    res = []
    for n in sorted(os.listdir(CFG.imports), reverse=True) if os.path.isdir(CFG.imports) else []:
        if state.NAME.match(n) and os.path.isdir(os.path.join(CFG.imports, n)):
            i = open_import(n)
            res.append({'name': n, 'planned': i.planned, 'statuses': collections.Counter(i.status(e) for e in i.events)})
    return res


@app.get('/api/task')
def read_task():
    return task.info


@app.post('/api/task/stop')
def stop_task():
    task.stop.set()
    return {}


@app.get('/api/folders')
def folders():
    """Existing folders, for input completion."""
    res = []
    for y in sorted(os.listdir(CFG.photos)):
        p = os.path.join(CFG.photos, y)
        if y.isdigit() and os.path.isdir(p):
            res += [f'{y}/{x.name}' for x in sorted(os.scandir(p), key=lambda x: x.name) if x.is_dir() and x.name[0] not in '.@#']
    return res


@app.post('/api/imports/{name}/plan')
def make_plan(name: str):
    i = open_import(name)

    def fn(t):
        seen = {l['md5'] for l in state.read_jsonl(CFG.registry)}
        f, e = plan.build(i.source, CFG, plan.Hashes(CFG.hashes), seen, step=lambda s: t.info.update(step=s))
        i.save_plan(f, e)
        return {'events': len(e), 'files': sum(l['action'] == 'copy' for l in f)}
    task.start('plan', name, fn)
    return {}


def event_summary(i, e):
    v = i.events[e]
    idx = i.by_event[e]
    return dict(v, proposed=v['folder'], folder=i.folder(e), status=i.status(e), files=len(idx),
                kept=sum(i.destination(k) is not None for k in idx), bytes=sum(i.files[k]['bytes'] for k in idx),
                partner=sum(i.files[k]['partner'] for k in idx),
                sample=[k for k in idx[::max(1, len(idx) // 4)]][:4])


@app.get('/api/imports/{name}')
def import_detail(name: str):
    i = open_import(name)
    left_out = collections.Counter(l['reason'] for l in i.files if not l['event'])
    return {'name': name, 'planned': i.planned, 'events': [event_summary(i, e) for e in i.events], 'left_out': left_out}


def original_of(i, k):
    """Original of an edited version, and what becomes of it: left out (with the reason), imported, excluded or to be imported."""
    if k not in i.originals:
        return None
    n = i.originals[k]
    l = i.files[n]
    fate = l['reason'] if not l['event'] else 'imported' if i.status(l['event']) == 'imported' else 'excluded' if i.destination(n) is None else 'kept'
    return {'n': n, 'name': l['name'], 'fate': fate, 'kind': edits.known_kind(CFG.thumbnails, i.files[k], l)}


@app.get('/api/imports/{name}/edits')
def edited_versions(name: str):
    """Edited versions still to be decided: those of the events neither imported nor skipped."""
    i = open_import(name)
    return [{'n': k, 'name': i.files[k]['name'], 'date': i.files[k]['date'], 'bytes': i.files[k]['bytes'], 'folder': i.folder(i.files[k]['event']),
             'event': i.files[k]['event'], 'excluded': i.destination(k) is None, 'original': original_of(i, k)}
            for k in sorted(i.originals) if i.files[k]['event'] and i.status(i.files[k]['event']) in ('pending', 'approved')]


@app.post('/api/imports/{name}/edits/compare')
def compare_edits(name: str):
    i = open_import(name)

    def fn(t):
        todo = [(i.files[k], i.files[n]) for k, n in i.originals.items() if i.files[k]['event']]
        for start in range(0, len(todo), 2):  # two at a time: leaves room for the thumbnails of the page
            if t.stop.is_set():
                return {'stopped': 1}
            t.info.update(done=start, total=len(todo))
            for f in [thumbnails.pool.submit(edits.compare, i.source, CFG.thumbnails, e, o) for e, o in todo[start:start + 2]]:
                f.result()
        return {}
    task.start('compare', name, fn)
    return {}


@app.get('/api/imports/{name}/events/{e}')
def event_detail(name: str, e: str):
    i = open_import(name)
    if e not in i.events:
        raise HTTPException(404)
    r = event_summary(i, e)
    r['photos'] = [dict({x: i.files[k][x] for x in ('name', 'date', 'reason', 'detail', 'partner')}, n=k,
                        video=thumbnails.is_video(i.files[k]['name']), excluded=i.destination(k) is None,
                        folder=i.decisions['files'].get(str(k), {}).get('folder') or '', original=original_of(i, k))
                   for k in i.by_event[e]]
    return r


class EventChange(BaseModel):
    folder: str | None = None
    status: str | None = None


@app.patch('/api/imports/{name}/events/{e}')
def change_event(name: str, e: str, c: EventChange):
    unlocked(name)
    i = open_import(name)
    i.change_event(e, c.folder, c.status)
    return event_summary(i, e)


class FilesChange(BaseModel):
    files: list[int]
    excluded: bool | None = None
    folder: str | None = None


@app.post('/api/imports/{name}/files')
def change_files(name: str, c: FilesChange):
    unlocked(name)
    i = open_import(name)
    e = i.change_files(c.files, c.excluded, c.folder)
    return event_summary(i, e) if e else {}


@app.post('/api/imports/{name}/ingest')
def start_ingest(name: str):
    i = open_import(name)
    if not any(i.status(e) == 'approved' for e in i.events):
        raise AppError('nothing_approved')
    task.start('ingest', name, lambda t: ingest.ingest(
        i, lambda done, total, folder: t.info.update(done=done, total=total, folder=folder), t.stop.is_set))
    return {}


def source_file(name, n):
    i = open_import(name)
    if not 0 <= n < len(i.files):
        raise HTTPException(404)
    return os.path.join(i.source, i.files[n]['source']), i.files[n]


@app.get('/api/imports/{name}/image/{n}/{size}')
async def image(name: str, n: int, size: str):  # async: waiting thumbnails must not use up the threads of the other requests
    if size not in thumbnails.SIZES:
        raise HTTPException(404)
    src, l = source_file(name, n)
    try:
        p = await asyncio.get_running_loop().run_in_executor(thumbnails.pool, thumbnails.render, src, CFG.thumbnails, l['md5'], size)
    except Exception:  # unknown format or damaged file: the interface shows the name instead
        raise HTTPException(415, 'No preview')
    return FileResponse(p, media_type='image/webp', headers={'Cache-Control': 'private, max-age=604800'})


@app.get('/api/imports/{name}/original/{n}')
def original(name: str, n: int):
    src, l = source_file(name, n)
    return FileResponse(src, filename=l['name'], content_disposition_type='inline')


STATIC = os.path.join(os.path.dirname(__file__), 'static')


@app.get('/')
def home():
    return FileResponse(os.path.join(STATIC, 'index.html'), headers={'Cache-Control': 'no-cache'})


@app.get('/static/{f}')
def static(f: str):
    if f not in ('app.js', 'style.css', 'en.json', 'fr.json'):
        raise HTTPException(404)
    return FileResponse(os.path.join(STATIC, f), headers={'Cache-Control': 'no-cache'})
