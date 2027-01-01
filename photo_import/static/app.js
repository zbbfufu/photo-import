'use strict';
const $ = s => document.querySelector(s);
const view = { name: '', planned: null, leftOut: {}, events: [], event: null, filter: 'pending', selected: new Set(), last: null, message: null };
const STATUSES = ['pending', 'approved', 'skipped', 'imported'];
const el = (t, props = {}, ...children) => { const e = Object.assign(document.createElement(t), props); e.append(...children); return e; };
const url = (...p) => '/api/imports/' + [view.name, ...p].map(encodeURIComponent).join('/');

// Language: the one chosen with the button (kept in the browser), else the browser's first supported one, else English.
const LOCALES = { en: 'en-GB', fr: 'fr-FR' };
const texts = {};
let lang = [localStorage.getItem('language'), ...navigator.languages.map(l => l.split('-')[0])].find(l => Object.hasOwn(LOCALES, l)) || 'en';
const t = (key, params = {}) => (texts[lang][key] ?? texts.en[key] ?? key).replace(/\{(\w+)\}/g, (_, p) => params[p] ?? 0);
const plural = (key, n) => t(key + (new Intl.PluralRules(LOCALES[lang]).select(n) === 'one' ? '_one' : '_other'), { n });
const day = d => d ? new Date(d + 'T12:00').toLocaleDateString(LOCALES[lang], { day: 'numeric', month: 'short', year: 'numeric' }) : t('no_date');
function translate() {
  document.documentElement.lang = lang; document.title = t('title');
  for (const e of document.querySelectorAll('[data-i18n]')) e.textContent = t(e.dataset.i18n);
  for (const e of document.querySelectorAll('[data-i18n-label]')) e.ariaLabel = e.title = t(e.dataset.i18nLabel);
  for (const e of document.querySelectorAll('[data-i18n-placeholder]')) e.placeholder = t(e.dataset.i18nPlaceholder);
  $('#language').textContent = lang === 'en' ? 'FR' : 'EN';
  showMessage(); showList(); if (view.event) showEvent();
}
$('#language').onclick = () => { lang = lang === 'en' ? 'fr' : 'en'; localStorage.setItem('language', lang); translate(); };

const errorText = e => texts.en['error.' + e.code] ? t('error.' + e.code, e.params) : e.detail || e.message;
function showMessage() { const m = $('#message'), x = view.message; m.textContent = x ? x.text() : ''; m.classList.toggle('error', !!x?.error); m.hidden = !x; }
function say(text, error) { view.message = text && { text, error }; showMessage(); }
const fail = e => say(() => errorText(e), true);
async function api(u, method = 'GET', body) {
  const r = await fetch(u, { method, headers: { 'X-Photo-Import': '1', 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw j.code ? j : typeof j.detail === 'string' ? { detail: j.detail } : { code: 'http', params: { status: r.status } };
  return j;
}
const attempt = fn => async ev => { ev?.preventDefault?.(); try { say(null); await fn(ev); } catch (e) { fail(e); } };
const thumbnail = (n, alt) => { const i = el('img', { src: url('image', n, 'thumbnail'), loading: 'lazy', alt }); i.onerror = () => i.replaceWith(el('span', { className: 'none', textContent: alt || t('no_preview') })); return i; };

async function load() {
  const d = await api(url());
  view.events = d.events; view.planned = d.planned; view.leftOut = d.left_out;
  showList();
}
function showList() {
  const count = s => view.events.filter(e => e.status === s).length;
  $('#plan').textContent = t(view.planned ? 'plan.redo' : 'plan.make');
  $('#plan').disabled = !view.name || view.events.some(e => e.status === 'imported');
  const list = Object.entries(view.leftOut).map(([k, n]) => t('left_out.' + k, { n })).join(', ');
  $('#left-out').textContent = view.planned === false ? t('plan.missing') : list ? t('left_out', { list }) : '';
  $('#filters').replaceChildren(...STATUSES.map(s => {
    const b = el('button', { textContent: `${t('status.' + s)} (${count(s)})`, onclick: () => { view.filter = s; showList(); } });
    b.setAttribute('aria-pressed', s === view.filter); return b;
  }));
  const n = count('approved');
  $('#ingest').disabled = !n;
  $('#ingest').textContent = n ? plural('ingest.events', n) : t('ingest');
  $('#events').replaceChildren(...view.events.filter(e => e.status === view.filter).map(e => el('li', {}, el('button', { className: e.status, onclick: attempt(() => openEvent(e.id)) },
    el('span', { className: 'strip' }, ...e.sample.map(n => thumbnail(n, ''))),
    el('span', { className: 'text' }, el('b', { textContent: e.folder.split('/').slice(1).join('/') }),
      el('span', { textContent: `${day(e.start)}${e.end !== e.start ? ' – ' + day(e.end) : ''} · ${plural('files', e.kept)}` }))))));
}
async function openEvent(id, keepPosition) {
  view.event = await api(url('events', id));
  view.selected.clear(); view.last = null;
  $('#list').hidden = true; $('#detail').hidden = false;
  $('#folder').value = view.event.folder;
  showEvent(); if (!keepPosition) scrollTo(0, 0);
}
function note(p) {
  if (p.folder) return '→ ' + p.folder;
  return texts.en['reason.' + p.reason] ? t('reason.' + p.reason, p) : '';
}
function showEvent() {
  const e = view.event;
  $('#detail h2').textContent = e.folder;
  $('#info').replaceChildren([t('info.files', { kept: e.kept, files: e.files, size: Math.round(e.bytes / 1e6) }),
    e.partner && t('info.partner', { n: e.partner }), e.albums.length && t('info.albums', { list: e.albums.join(', ') }),
    e.people.length && t('info.people', { list: e.people.join(', ') })].filter(Boolean).join(' · '));
  if (e.gps) $('#info').append(' · ', el('a', { textContent: t('info.place'), target: '_blank', rel: 'noreferrer', href: `https://www.openstreetmap.org/?mlat=${e.gps[0]}&mlon=${e.gps[1]}#map=15/${e.gps[0]}/${e.gps[1]}` }));
  const frozen = e.status === 'imported';
  for (const b of ['#approve', '#skip', '#rename button', '#folder']) $(b).disabled = frozen;
  $('#approve').textContent = t(e.status === 'approved' ? 'approve.undo' : 'approve');
  $('#skip').textContent = t(e.status === 'skipped' ? 'skip.undo' : 'skip');
  $('#grid').replaceChildren(...e.photos.map((p, k) => {
    const c = el('input', { type: 'checkbox', disabled: frozen, checked: view.selected.has(p.n), ariaLabel: t('photo.select', p) });
    c.onclick = ev => {
      const from = ev.shiftKey && view.last !== null ? view.last : k;  // Shift: select a range
      const boxes = document.querySelectorAll('#grid input');
      for (let x = Math.min(from, k); x <= Math.max(from, k); x++) { boxes[x].checked = c.checked; view.selected[c.checked ? 'add' : 'delete'](e.photos[x].n); }
      view.last = k; showSelection();
    };
    const n = note(p);
    return el('figure', { className: p.excluded ? 'excluded' : '' }, el('button', { onclick: () => enlarge(p), ariaLabel: t('photo.enlarge', p) }, thumbnail(p.n, p.name)), el('label', {}, c),
      el('figcaption', {}, el('b', { textContent: p.name }), `${p.video ? '▶ ' : ''}${p.date.slice(0, 16)}${p.partner ? ' · ' + t('photo.partner') : ''}${n ? ' · ' + n : ''}`));
  }));
  showSelection();
}
function showSelection() { const n = view.selected.size; $('#selection').hidden = !n; $('#selection b').textContent = plural('selected', n); }
function enlarge(p) {
  $('#viewer div').replaceChildren(p.video ? el('video', { src: url('original', p.n), controls: true, autoplay: true }) : el('img', { src: url('image', p.n, 'preview'), alt: p.name }));
  $('#viewer p').textContent = `${p.name} · ${p.date}`; $('#viewer').showModal();
}
$('#close').onclick = () => $('#viewer').close(); $('#viewer').onclose = () => $('#viewer div').replaceChildren();
async function goBack() { $('#detail').hidden = true; $('#list').hidden = false; view.event = null; await load(); }
$('#back').onclick = attempt(goBack);
const patch = body => api(url('events', view.event.id), 'PATCH', body);
$('#rename').onsubmit = attempt(async () => { await patch({ folder: $('#folder').value }); await openEvent(view.event.id, true); });
const setStatus = s => attempt(async () => { // a name typed but not saved yet is taken into account
  const status = view.event.status === s ? 'pending' : s;
  await patch($('#folder').value !== view.event.folder ? { folder: $('#folder').value, status } : { status });
  await goBack();
});
$('#approve').onclick = setStatus('approved'); $('#skip').onclick = setStatus('skipped');
const changeFiles = body => attempt(async () => { await api(url('files'), 'POST', { files: [...view.selected], ...body() }); await openEvent(view.event.id, true); });
$('#exclude').onclick = changeFiles(() => ({ excluded: true })); $('#include').onclick = changeFiles(() => ({ excluded: false }));
$('#move').onclick = changeFiles(() => ({ folder: $('#other').value, excluded: false })); $('#deselect').onclick = attempt(() => openEvent(view.event.id, true));
$('#imports').onchange = attempt(async () => { view.name = $('#imports').value; await goBack(); });
$('#plan').onclick = attempt(async () => {
  if (view.events.some(e => e.status !== 'pending' || e.folder !== e.proposed) && !confirm(t('plan.confirm'))) return;
  await api(url('plan'), 'POST'); follow();
});
$('#ingest').onclick = attempt(async () => {
  const n = view.events.filter(e => e.status === 'approved').reduce((s, e) => s + e.kept, 0);
  if (confirm(plural('ingest.confirm', n))) { await api(url('ingest'), 'POST'); follow(); }
});
$('#stop').onclick = attempt(() => api('/api/task/stop', 'POST'));
let timer;
async function follow() {
  clearTimeout(timer);
  let k; try { k = await api('/api/task'); } catch { timer = setTimeout(follow, 5000); return; }
  $('#task').hidden = !k.active;
  if (k.active) {
    const p = $('#task progress'); if (k.total) { p.max = k.total; p.value = k.done; } else p.removeAttribute('value');
    $('#task span').textContent = k.kind === 'plan' ? t('task.plan', { step: t('step.' + k.step) }) : t('task.ingest', k);
    $('#stop').hidden = k.kind === 'plan'; follow.seen = true; timer = setTimeout(follow, 1000);
  } else if (follow.seen || k.started > Date.now() / 1000 - 5) {
    follow.seen = false; const s = k.summary || {};
    await goBack();
    if (k.error) fail(k.error); else say(() => t(k.kind === 'plan' ? 'plan.done' : s.stopped ? 'ingest.stopped' : 'ingest.done', s));
  }
}
attempt(async () => {
  await Promise.all(Object.keys(LOCALES).map(async l => { texts[l] = await api(`/static/${l}.json`); }));
  translate();
  const l = await api('/api/imports');
  $('#folders').replaceChildren(...(await api('/api/folders')).map(d => el('option', { value: d })));
  if (!l.length) return say(() => t('empty'));
  $('#imports').replaceChildren(...l.map(i => el('option', { value: i.name, textContent: i.name }))); view.name = l[0].name;
  await load(); follow();
})();
