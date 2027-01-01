import importlib
import json
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageEnhance

from photo_import import config, edits, ingest, state
from photo_import.errors import AppError

T0 = 1655632800  # 19 June 2022, 12:00 in Paris
H = {'X-Photo-Import': '1'}
API = '/api/imports/sample'


def write(p, content):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)


@pytest.fixture
def env(tmp_path, monkeypatch):
    work, photos = tmp_path / 'work', tmp_path / 'photos'
    g = work / 'imports' / 'sample' / 'Takeout' / 'Google\u00a0Photos'

    def media(d, n, c, ts, js=None, origin='mobileUpload'):
        write(g / d / n, c)
        if ts:
            write(g / d / (js or n + '.json'), json.dumps({'photoTakenTime': {'timestamp': str(ts)}, 'googlePhotosOrigin': {origin: {}}}).encode())
    for i in range(25):
        media('Photos from 2022', f'a{i}.jpg', b'x%d' % i, T0 + i)
    media('Photos from 2022', 'new.jpg', b'new', T0 - 86400 * 40, 'new.jpg.supplemental-metadata.json')
    media('Photos from 2022', 'new(1).jpg', b'new1', T0 - 86400 * 41, 'new.jpg.supplemental-metadata(1).json')
    media('Photos from 2022', 'new-modifié.jpg', b'edit', None)
    media('Photos from 2022', 'IMG-20220101-WA0001.jpg', b'wa', T0 - 86400 * 100)
    media('Photos from 2022', 'nodate.jpg', b'nodate', None)
    media('Photos from 2022', '20220301_101010.mp4', b'small', T0 - 86400 * 110)
    media('Photos from 2022', 'V.MP', b'VID', None)
    media('Photos from 2022', 'V.MP.jpg', b'JPGVID', T0 - 86400 * 50)
    media('Photos from 2012', 'p.jpg', b'same', 1336813200)
    media('Photos from 2012', 'q.jpg', b'q', 1336813300)
    media('Fête', 'a1.jpg', b'x1', T0 + 1)
    media('Corbeille', 'z.jpg', b'trash', T0)
    write(photos / '2012/2012-05-12_13_week-end/renamed.jpg', b'same')
    write(photos / '2022/2022-Q1_misc/20220301_101010.mp4', b'muchbigger')
    write(photos / '2022/2022-05_misc/NEW.jpg', b'other')
    for v in ('imports', 'state', 'thumbnails'):
        monkeypatch.setenv(v.upper(), str(work / v))
    monkeypatch.setenv('PHOTOS', str(photos))
    monkeypatch.setenv('TZ', 'Europe/Paris')
    for v in (*config.LABELS, 'EVENT_MIN_FILES'):
        monkeypatch.delenv(v, raising=False)
    from photo_import import app
    importlib.reload(app)
    return TestClient(app.app), photos, work, g


def wait(c):
    for _ in range(200):
        t = c.get('/api/task').json()
        if not t['active']:
            return t
        time.sleep(0.02)
    raise AssertionError('task stuck')


def make_plan(c, api=API):
    assert c.post(api + '/plan', headers=H).status_code == 200
    assert 'error' not in wait(c)
    return {e['proposed']: e for e in c.get(api).json()['events']}


def content(photos):
    return {str(p.relative_to(photos)): p.read_bytes() for p in photos.rglob('*') if p.is_file()}


def test_plan(env):
    c, photos, *_ = env
    before = content(photos)
    e = make_plan(c)
    assert e['2022/2022-06-19_unnamed']['files'] == 25
    assert e['2022/2022-04_misc']['files'] == 1  # one folder per month
    assert e['2022/2022-05_misc']['files'] == 3
    assert e['2022/2022-03_misc/to_sort']['files'] == 1
    assert e['2012/2012-05-12_13_week-end']['files'] == 1
    assert (e['2022/undated']['files'], e['2022/undated']['kept']) == (1, 0)
    assert c.get(API).json()['left_out'] == {'already_in_library': 1, 'compressed_version': 1, 'video_in_photo': 1}
    assert content(photos) == before


def test_labels(env, monkeypatch):
    for v, x in (('MISC', 'divers'), ('TO_SORT', 'a_trier'), ('UNNAMED', 'a_nommer'), ('UNDATED', 'a_dater')):
        monkeypatch.setenv('LABEL_' + v, x)
    from photo_import import app
    importlib.reload(app)
    c = TestClient(app.app)
    e = make_plan(c)
    assert set(e) == {'2012/2012-05-12_13_week-end', '2022/2022-06-19_a_nommer', '2022/2022-04_divers',
                      '2022/2022-05_divers', '2022/2022-03_divers/a_trier', '2022/a_dater'}
    r = c.patch(f'{API}/events/{e["2022/2022-06-19_a_nommer"]["id"]}', headers=H, json={'status': 'approved'})
    assert (r.status_code, r.json()['code']) == (409, 'name_first')


def test_event_threshold(env, monkeypatch):
    from photo_import import app
    for n, folder in ((25, '2022/2022-06-19_unnamed'), (26, '2022/2022-06_misc')):  # 25 files that day
        monkeypatch.setenv('EVENT_MIN_FILES', str(n))
        importlib.reload(app)
        assert make_plan(TestClient(app.app))[folder]['files'] == 25


def test_ingest_and_registry(env):
    c, photos, work, _ = env
    e = make_plan(c)
    party, april, misc, to_sort = (e[k]['id'] for k in ('2022/2022-06-19_unnamed', '2022/2022-04_misc', '2022/2022-05_misc', '2022/2022-03_misc/to_sort'))
    u = API + '/events/'
    assert c.patch(u + party, headers=H, json={'status': 'approved'}).status_code == 409  # not named yet
    for bad in ('../x/y', '2022/../../etc', '2022', '/etc/passwd', '2022/.cache', '2022/a:b', '2022/a/../b'):
        assert c.patch(u + party, headers=H, json={'folder': bad}).status_code == 409, bad
    assert c.patch(u + party, headers=H, json={'folder': '2022/2022-06-19_pool', 'status': 'approved'}).status_code == 200
    for x in (april, misc):
        c.patch(u + x, headers=H, json={'status': 'approved'})
    c.patch(u + to_sort, headers=H, json={'status': 'skipped'})
    ph = c.get(u + party).json()['photos']
    c.post(API + '/files', headers=H, json={'files': [ph[0]['n']], 'excluded': True})
    c.post(API + '/files', headers=H, json={'files': [ph[1]['n']], 'folder': '2022/2022-06-19_pool/games'})
    games = next(e for e in c.get(API).json()['events'] if e['folder'] == '2022/2022-06-19_pool/games')
    assert (games['status'], games['files']) == ('pending', 1)
    c.patch(u + games['id'], headers=H, json={'status': 'approved'})
    before = content(photos)
    c.post(API + '/ingest', headers=H)
    s = wait(c)['summary']
    assert (s['copied'], s['excluded'], s['renamed'], s['events']) == (28, 1, 1, 4)
    after = content(photos)
    assert all(after[k] == v for k, v in before.items())
    assert len(after) == len(before) + 28
    assert after['2022/2022-06-19_pool/games/a1.jpg'] == b'x1' and after['2022/2022-05_misc/new_2.jpg'] == b'new'
    assert (photos / '2022/2022-06-19_pool/a3.jpg').stat().st_mtime == T0 + 3
    assert c.patch(u + party, headers=H, json={'status': 'pending'}).status_code == 409
    assert c.post(API + '/plan', headers=H).status_code == 200  # refused by the task
    assert wait(c)['error']['code'] == 'plan_frozen'
    # A later export with the same photos proposes neither those copied then deleted, nor the excluded or skipped ones.
    (photos / '2022/2022-06-19_pool/a3.jpg').unlink()
    (work / 'imports/sample').rename(work / 'imports/next')
    assert set(make_plan(c, '/api/imports/next')) == {'2022/undated', '2012/2012-05-12_13_week-end'}


def test_move_creates_an_event(env):
    c, photos, work, _ = env
    e = make_plan(c)
    party, misc = e['2022/2022-06-19_unnamed'], e['2022/2022-05_misc']
    u, trip = API + '/events/', '2022/2022-06-19_trip'
    events = lambda: {v['folder']: v for v in c.get(API).json()['events']}  # noqa: E731
    move = lambda files, folder: c.post(API + '/files', headers=H, json={'files': files, 'folder': folder})  # noqa: E731
    ph = [p['n'] for p in c.get(u + party['id']).json()['photos']]
    new = move(ph[:3], trip).json()
    assert (new['folder'], new['status'], new['files'], new['start']) == (trip, 'pending', 3, '2022-06-19')
    assert events()[party['folder']]['files'] == 22
    # The same folder again, from another event: joins the event instead of creating a second one.
    other = [p['n'] for p in c.get(u + misc['id']).json()['photos']]
    assert move(other, trip).json()['id'] == new['id']
    assert misc['folder'] not in events() and events()[trip]['files'] == 6  # emptied events are not listed
    assert [p['date'] for p in c.get(u + new['id']).json()['photos']] == sorted(p['date'] for p in c.get(u + new['id']).json()['photos'])
    assert len(state.Import(config.load(), 'sample').by_event[new['id']]) == 6  # kept after a restart
    move(other, '')  # back to the proposed event
    assert events()[misc['folder']] == misc and events()[trip]['files'] == 3
    move(ph[:3], party['folder'])
    assert events() == {v['folder']: v for v in e.values()}
    assert not state.Import(config.load(), 'sample').decisions['created']


def test_moved_photos_keep_the_days_of_the_plan(env):
    c, _, work, _ = env
    for f in (work / 'imports/sample').rglob('a?.jpg.json'):  # a party that goes on after midnight
        f.write_text(json.dumps({'photoTakenTime': {'timestamp': str(T0 - T0 % 86400 + 86400 + 1800)}}))
    v = make_plan(c)['2022/2022-06-19_unnamed']
    ph = c.get(API + '/events/' + v['id']).json()['photos']
    late = [p['n'] for p in ph if p['date'].startswith('2022-06-20')]
    new = c.post(API + '/files', headers=H, json={'files': late, 'folder': '2022/late'}).json()
    assert late and (new['start'], new['end']) == ('2022-06-19', '2022-06-19')


def test_same_name_merges(env):
    c, *_ = env
    e = make_plan(c)
    u, trip = API + '/events/', '2022/2022-06_trip'
    party, april, may = (e[k]['id'] for k in ('2022/2022-06-19_unnamed', '2022/2022-04_misc', '2022/2022-05_misc'))
    patch = lambda x, **b: c.patch(u + x, headers=H, json=b).json()  # noqa: E731
    k = c.get(u + may).json()['photos'][0]['n']
    c.post(API + '/files', headers=H, json={'files': [k], 'excluded': True})
    assert patch(party, folder=trip)['id'] == party
    assert patch(april, folder=trip, status='skipped')['id'] == april  # skipped: not merged
    r = patch(may, folder=trip, status='approved')  # joins an event still to be reviewed: not approved
    assert (r['id'], r['status'], r['files'], r['kept'], r['start']) == (party, 'pending', 28, 27, '2022-05-09')
    assert patch(april, status='pending')['files'] == 29  # no longer skipped: merged
    ids = [v['id'] for v in c.get(API).json()['events'] if v['folder'] == trip]
    assert ids == [party] and c.get(u + may).status_code == 404
    assert len(state.Import(config.load(), 'sample').by_event[party]) == 29


def test_same_name_in_older_versions(env):
    c, *_ = env
    e = make_plan(c)
    i = state.Import(config.load(), 'sample')
    a, b, d = (e[k]['id'] for k in ('2022/2022-06-19_unnamed', '2022/2022-04_misc', '2022/2022-05_misc'))
    i.decisions['events'] = {a: {'folder': '2022/t'}, b: {'folder': '2022/t'}, d: {'folder': '2022/t', 'status': 'approved'}}
    state.write_json(i.path('decisions.json'), i.decisions)
    for _ in range(2):
        i = state.Import(i.cfg, 'sample')
        assert sorted(len(i.by_event[x]) for x in i.events if i.folder(x) == '2022/t') == [3, 26]  # different status: left apart
        assert i.status(d) == 'approved'


def test_folders_of_older_versions(env):
    c, *_ = env
    e = make_plan(c)
    i = state.Import(config.load(), 'sample')
    k = i.by_event[e['2022/2022-06-19_unnamed']['id']][:2]
    i.decisions['files'] = {str(n): {'excluded': False, 'folder': '2022/2022-06-19_trip'} for n in k}
    state.write_json(i.path('decisions.json'), i.decisions)
    for _ in range(2):
        i = state.Import(i.cfg, 'sample')
        created, = i.decisions['created']
        assert i.by_event[created] == k and i.destination(k[0]) == '2022/2022-06-19_trip'
        assert len(i.by_event[e['2022/2022-06-19_unnamed']['id']]) == 23


def approved(env):
    c, photos, *_ = env
    e = make_plan(c)
    i = state.Import(config.load(), 'sample')
    i.change_event(e['2022/2022-06-19_unnamed']['id'], folder='2022/2022-06-19_x', status='approved')
    return i, str(photos)


def test_crash_then_resume(env, monkeypatch):
    i, photos = approved(env)
    real, n = os.fsync, [0]

    class Crash(BaseException):
        pass
    real_unlink = os.unlink

    def fsync(fd):
        n[0] += 1
        if n[0] == 12:
            raise Crash
        real(fd)
    monkeypatch.setattr(os, 'fsync', fsync)
    monkeypatch.setattr(os, 'unlink', lambda p: None)  # hard stop: no cleanup
    with pytest.raises(Crash):
        ingest.ingest(i)
    monkeypatch.setattr(os, 'fsync', real)
    monkeypatch.setattr(os, 'unlink', real_unlink)
    ingest.ingest(state.Import(i.cfg, 'sample'))
    assert sorted(os.listdir(os.path.join(photos, '2022/2022-06-19_x'))) == sorted(f'a{k}.jpg' for k in range(25))


def test_partial_file_redone(env):
    i, photos = approved(env)
    l = next(l for l in i.files if l['name'] == 'a7.jpg')
    target = '2022/2022-06-19_x/a7.jpg'
    write(Path(photos, target), b'x')
    with state.Journal(i.path('journal.jsonl')) as j:
        j.add(op='created', source=l['source'], target=target, bytes=l['bytes'], md5=l['md5'])
    with open(i.path('journal.jsonl'), 'a') as f:
        f.write('{"op": "do')  # line cut short
    assert ingest.ingest(i)['copied'] == 25
    assert Path(photos, target).read_bytes() == b'x7'


def test_source_changed_and_stop(env):
    i, photos = approved(env)
    assert ingest.ingest(i, stopped=lambda: True)['stopped']
    l = next(l for l in i.files if l['name'] == 'a0.jpg')
    Path(i.source, l['source']).write_bytes(b'zz')
    with pytest.raises(AppError) as x:
        ingest.ingest(i)
    assert x.value.code == 'source_changed'
    assert not os.path.exists(os.path.join(photos, '2022/2022-06-19_x/a0.jpg'))


def test_symlink_refused(env, tmp_path):
    i, photos = approved(env)
    (tmp_path / 'elsewhere').mkdir()
    os.symlink(tmp_path / 'elsewhere', os.path.join(photos, '2022/2022-06-19_x'))
    with pytest.raises(AppError) as x:
        ingest.ingest(i)
    assert x.value.code == 'outside_library'
    assert not os.listdir(tmp_path / 'elsewhere')


def test_http(env):
    c, _, _, g = env
    Image.new('RGB', (900, 600), 'teal').save(g / 'Photos from 2022/a0.jpg')
    e = make_plan(c)['2022/2022-06-19_unnamed']['id']
    ph = {p['name']: p['n'] for p in c.get(f'{API}/events/{e}').json()['photos']}
    assert c.get(f'{API}/image/{ph["a0.jpg"]}/thumbnail').headers['content-type'] == 'image/webp'
    assert c.get(f'{API}/image/{ph["a1.jpg"]}/thumbnail').status_code == 415
    assert c.get(f'{API}/original/{ph["a1.jpg"]}').content == b'x1'
    assert c.post(API + '/plan').status_code == 403
    assert c.get('/api/imports/..%2Fstate').status_code in (404, 409)
    assert c.get('/static/..%2Fapp.py').status_code == 404
    assert c.get('/').status_code == c.get('/health').status_code == c.get('/static/fr.json').status_code == 200


def test_edited_versions(env):
    c, photos, _, g = env
    d = g / 'Photos from 2022'
    photo = Image.radial_gradient('L').resize((900, 600)).convert('RGB')
    photo.paste((200, 40, 40), (0, 0, 300, 200))
    versions = {'same': photo, 'rotated': photo.transpose(Image.Transpose.ROTATE_90), 'cropped': photo.crop((0, 0, 500, 600)),
                'retouched': ImageEnhance.Brightness(photo).enhance(1.6)}
    for i, (kind, im) in enumerate(versions.items()):
        photo.save(d / f'{kind}.jpg', quality=90 - i)
        im.save(d / f'{kind}-edited.jpg', quality=70)
        for n in (kind, kind + '-edited'):
            write(d / f'{n}.jpg.json', json.dumps({'photoTakenTime': {'timestamp': str(T0 + 500)}}).encode())
    write(photos / '2022/2022-06-19_there/x.jpg', (d / 'same.jpg').read_bytes())
    make_plan(c)
    pairs = {p['name']: p for p in c.get(API + '/edits').json()}
    assert set(pairs) == {f'{k}-edited.jpg' for k in versions} | {'new-modifié.jpg'}
    assert pairs['same-edited.jpg']['original']['fate'] == 'already_in_library' and pairs['same-edited.jpg']['original']['kind'] is None
    c.post(API + '/edits/compare', headers=H)
    assert 'error' not in wait(c)
    pairs = {p['name']: p for p in c.get(API + '/edits').json()}
    assert {n: p['original']['kind'] for n, p in pairs.items()} == {f'{k}-edited.jpg': k for k in versions} | {'new-modifié.jpg': 'unknown'}
    p = pairs['cropped-edited.jpg']
    assert (p['excluded'], p['original']['fate']) == (False, 'kept')
    c.post(API + '/files', headers=H, json={'files': [p['n']], 'excluded': True})
    c.post(API + '/files', headers=H, json={'files': [p['original']['n']], 'excluded': True})
    p = next(x for x in c.get(API + '/edits').json() if x['n'] == p['n'])
    assert (p['excluded'], p['original']['fate']) == (True, 'excluded')
    photo = next(x for x in c.get(f'{API}/events/{p["event"]}').json()['photos'] if x['n'] == p['n'])
    assert photo['original']['n'] == p['original']['n']
    c.patch(f'{API}/events/{p["event"]}', headers=H, json={'status': 'skipped'})
    assert not any(x['event'] == p['event'] for x in c.get(API + '/edits').json())


def test_config(tmp_path):
    good = {v: str(tmp_path / v.lower()) for v in config.LOCATIONS}
    assert config.load(good).registry == str(tmp_path / 'state/registry.jsonl')
    config.prepare(config.load(good))
    assert sorted(x.name for x in tmp_path.iterdir()) == ['imports', 'state', 'thumbnails']  # PHOTOS is never created
    (tmp_path / 'photos').mkdir()
    (tmp_path / 'link').symlink_to(tmp_path / 'photos')
    for v, bad in (('STATE', None), ('IMPORTS', 'relative'), ('STATE', good['PHOTOS'] + '/.state'), ('THUMBNAILS', str(tmp_path / 'link/t')),
                   ('LABEL_MISC', 'a/b'), ('TZ', 'Europe/Nowhere'),
                   ('EVENT_MIN_FILES', '0'), ('EVENT_MIN_FILES', 'ten')):
        with pytest.raises(config.InvalidConfig, match=v):
            config.load({**good, v: bad})


def test_translations():
    src = Path(config.__file__).parent
    en, fr = (json.loads((src / f'static/{l}.json').read_text()) for l in ('en', 'fr'))
    assert en.keys() == fr.keys()

    def params(s):
        return set(re.findall(r'\{(\w+)\}', s))
    assert [k for k in en if params(en[k]) != params(fr[k])] == []
    python = ''.join(p.read_text() for p in src.glob('*.py'))
    page = ''.join((src / 'static' / f).read_text() for f in ('app.js', 'index.html'))
    used = {'error.' + x for x in re.findall(r"AppError\('(\w+)'", python)} | {'step.' + x for x in re.findall(r"step\('(\w+)'\)", python)}
    used |= {'left_out.' + x for x in re.findall(r"'skip', '(\w+)'", python)} | {'reason.' + x for x in re.findall(r"'check', '(\w+)'", python)}
    used |= set(re.findall(r"\bt\('([\w.]+\w)'", page)) | set(re.findall(r'data-i18n[a-z-]*="([\w.]+)"', page))
    used |= {k + s for k in re.findall(r"plural\('([\w.]+)'", page) for s in ('_one', '_other')}
    used |= {'kind.' + k for k in edits.KINDS} | {'fate.' + k[9:] for k in en if k.startswith('left_out.')} | {'fate.imported', 'task.compare', 'task.ingest'}
    assert used - en.keys() == set()
