'use strict';
const $ = s => document.querySelector(s);
const view = { name: '', planned: null, leftOut: {}, events: [], event: null, filter: 'pending', selected: new Set(), last: null, message: null, edits: [], folders: [], known: [], kind: '', newestFirst: localStorage.getItem('order') === 'newest' };
const KINDS = ['same', 'retouched', 'rotated', 'cropped', 'unknown'];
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
  showMessage(); showList(); showEdits(); if (view.event) showEvent();
}
$('#language').onclick = () => { lang = lang === 'en' ? 'fr' : 'en'; localStorage.setItem('language', lang); translate(); };

const errorText = e => texts.en['error.' + e.code] ? t('error.' + e.code, e.params) : e.detail || e.message;
function showMessage() { const m = $('#message'), x = view.message; m.textContent = x ? x.text() : ''; m.classList.toggle('error', !!x?.error); m.hidden = !x; }
function say(text, error) { view.message = text && { text, error }; showMessage(); }
$('#message').onclick = () => say(null);
const fail = e => say(() => errorText(e), true);
async function api(u, method = 'GET', body) {
  const r = await fetch(u, { method, headers: { 'X-Photo-Import': '1', 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw j.code ? j : typeof j.detail === 'string' ? { detail: j.detail } : { code: 'http', params: { status: r.status } };
  return j;
}
const attempt = fn => async ev => { ev?.preventDefault?.(); try { say(null); await fn(ev); } catch (e) { fail(e); } };
const thumbnail = (n, alt) => { const i = el('img', { src: url('image', n, 'thumbnail'), loading: 'lazy', alt }); i.onerror = () => i.replaceWith(el('span', { className: 'none', textContent: alt || t('no_preview') })); return i; };

// Suggestions: the folders of the library and those of the events still to be imported, nearest in time first. Not a
// <datalist>: on phones the browser unrolls it whole, over the keyboard.
async function loadFolders(d) {
  const open = (d || await api(url())).events.filter(e => e.status === 'pending' || e.status === 'approved').map(e => e.folder);
  view.known = [...new Set([...view.folders, ...open])].sort();
}
const plain = s => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
function folderTime(f) { const m = f.match(/(\d{4})-(\d\d)(?:-(\d\d))?/), y = f.match(/^\d{4}/); return m ? Date.UTC(m[1], m[2] - 1, m[3] || 15) : y ? Date.UTC(y[0], 6) : 0; }
function suggestions(input, box, day, onFocus) {
  const show = () => {
    const words = plain(input.value).split(/[\s_]+/).filter(Boolean), at = Date.parse(day() || '') || 0;
    const found = view.known.filter(f => f !== view.event.folder && f !== input.value && words.every(w => plain(f).includes(w)))
      .map(f => [Math.abs(folderTime(f) - at), f]).sort((a, b) => a[0] - b[0]).slice(0, 8);
    box.replaceChildren(...found.map(([, f]) => el('button', { type: 'button', textContent: f, onclick: () => { input.value = f; box.hidden = true; } })));
    box.hidden = !found.length; box.scrollTop = 0;
  };
  box.onpointerdown = ev => { if (ev.pointerType === 'mouse') ev.preventDefault(); };  // keeps the focus in the field
  input.oninput = show; if (onFocus) input.onfocus = show;
  for (const e of [input, box]) {
    e.addEventListener('focusout', ev => { if (ev.relatedTarget !== input && !box.contains(ev.relatedTarget)) box.hidden = true; });
    e.addEventListener('keydown', ev => { if (ev.key === 'Escape') box.hidden = true; });
  }
}
suggestions($('#folder'), $('#folder-suggestions'), () => view.event.start, false);
suggestions($('#other'), $('#other-suggestions'), () => view.event.photos.find(p => view.selected.has(p.n))?.date.slice(0, 10), true);
async function load() {
  const [d, edits] = await Promise.all([api(url()), api(url('edits'))]);
  view.edits = edits; view.events = d.events; view.planned = d.planned; view.leftOut = d.left_out;
  await loadFolders(d);
  showList();
}
// Undated events stay at the end in both orders.
const inOrder = l => l.sort((a, b) => !a.start - !b.start || (a.start || '').localeCompare(b.start || '') * (view.newestFirst ? -1 : 1));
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
  $('#open-edits').hidden = !view.edits.length; $('#open-edits').textContent = plural('edits.open', view.edits.length);
  const n = count('approved');
  $('#ingest').disabled = !n;
  $('#ingest').textContent = n ? plural('ingest.events', n) : t('ingest');
  $('#order').textContent = t(view.newestFirst ? 'order.newest' : 'order.oldest'); $('#order').hidden = !view.events.length;
  $('#events').replaceChildren(...inOrder(view.events.filter(e => e.status === view.filter)).map(e => el('li', {}, el('button', { className: e.status, onclick: attempt(() => openEvent(e.id)) },
    el('span', { className: 'strip' }, ...e.sample.map(n => thumbnail(n, ''))),
    el('span', { className: 'text' }, el('b', { textContent: e.folder }),
      el('span', { textContent: `${day(e.start)}${e.end !== e.start ? ' – ' + day(e.end) : ''} · ${plural('files', e.kept)}` }))))));
}
async function openEvent(id, keepPosition) {
  view.event = await api(url('events', id));
  view.selected.clear(); view.last = null;
  showOnly('#detail');
  $('#folder').value = view.event.folder;
  showEvent(); if (!keepPosition) scrollTo(0, 0);
}
function showOnly(id) { for (const s of ['#list', '#edits', '#detail']) $(s).hidden = s !== id; }
// Edited versions, side by side with their original.
async function openEdits() {
  view.edits = await api(url('edits')); view.event = null; view.kind = '';
  showOnly('#edits'); showEdits(); scrollTo(0, 0);
  if (view.edits.some(p => !p.original.kind)) { await api(url('edits', 'compare'), 'POST'); follow(); }
}
// Both versions are stacked at the same place: the original shows as long as the photo is held.
function holdToCompare(p) {
  const image = (n, name, className) => el('img', { src: url('image', n, 'preview'), alt: name, className, draggable: false });
  const b = el('button', { className: 'hold', autofocus: true }, image(p.n, p.name, 'edited'), image(p.original.n, p.original.name, 'original'),
    el('span', { className: 'edited', textContent: t('edits.hold') }), el('span', { className: 'original', textContent: t('edits.original') }));
  const show = on => b.classList.toggle('held', on);
  b.onpointerdown = ev => { if (ev.button === 0 && ev.isPrimary) { b.setPointerCapture(ev.pointerId); show(true); } };
  b.onpointerup = b.onpointercancel = b.onlostpointercapture = b.onblur = () => show(false);
  b.onkeydown = ev => { if (ev.key === ' ' || ev.key === 'Enter') { ev.preventDefault(); show(true); } };
  b.onkeyup = () => show(false);
  b.oncontextmenu = ev => ev.preventDefault();  // a long press opens the image menu on phones
  return b;
}
const shownEdits = () => view.edits.filter(p => !view.kind || p.original.kind === view.kind);
async function decide(list, excluded) { await api(url('files'), 'POST', { files: list, excluded }); view.edits = await api(url('edits')); showEdits(); }
function side(p, n, title, caption, state, action) {
  return el('figure', { className: state === 'excluded' ? 'excluded' : '' }, el('button', { onclick: () => enlarge(p), ariaLabel: t('photo.enlarge', p) }, thumbnail(n, title)),
    el('figcaption', {}, el('b', { textContent: caption }), title), ...(action ? [action] : []));
}
const choice = (n, excluded) => el('button', { className: 'choice', textContent: t(excluded ? 'edits.excluded' : 'edits.kept'), ariaPressed: String(!excluded), onclick: attempt(() => decide([n], !excluded)) });
function showEdits() {
  if ($('#edits').hidden) return;
  const count = k => view.edits.filter(p => !k || p.original.kind === k).length;
  $('#kinds').replaceChildren(...['', ...KINDS].filter(k => !k || count(k)).map(k => {
    const b = el('button', { textContent: `${t(k ? 'kind.' + k : 'edits.all')} (${count(k)})`, onclick: () => { view.kind = k; showEdits(); } });
    b.setAttribute('aria-pressed', k === view.kind); return b;
  }));
  const shown = shownEdits(), kept = shown.filter(p => !p.excluded).length;
  $('#edits-exclude').textContent = plural('edits.exclude', kept); $('#edits-exclude').disabled = !kept;
  $('#edits-include').textContent = plural('edits.include', shown.length - kept); $('#edits-include').disabled = kept === shown.length;
  $('#pairs').replaceChildren(...shown.map(p => {
    const o = p.original, fixed = !['kept', 'excluded'].includes(o.fate);
    return el('article', {}, el('p', { textContent: `${p.folder} · ${p.date.slice(0, 16)}${o.kind ? ' · ' + t('kind.' + o.kind) : ''}` }),
      el('div', {}, side(p, o.n, o.name, t('edits.original'), o.fate, fixed ? el('span', { className: 'choice', textContent: t('fate.' + o.fate) }) : choice(o.n, o.fate === 'excluded')),
        side(p, p.n, p.name, t('edits.edited'), p.excluded ? 'excluded' : '', choice(p.n, p.excluded))));
  }));
}
$('#order').onclick = () => { view.newestFirst = !view.newestFirst; localStorage.setItem('order', view.newestFirst ? 'newest' : 'oldest'); showList(); };
$('#open-edits').onclick = attempt(openEdits); $('#edits-back').onclick = attempt(() => goBack());
$('#edits-exclude').onclick = attempt(() => decide(shownEdits().filter(p => !p.excluded).map(p => p.n), true));
$('#edits-include').onclick = attempt(() => decide(shownEdits().filter(p => p.excluded).map(p => p.n), false));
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
      view.last = k; say(null); showSelection();
    };
    const n = note(p);
    return el('figure', { className: p.excluded ? 'excluded' : '' }, el('button', { onclick: () => enlarge(p), ariaLabel: t('photo.enlarge', p) }, thumbnail(p.n, p.name)), el('label', {}, c),
      el('figcaption', {}, el('b', { textContent: p.name }), `${p.video ? '▶ ' : ''}${p.date.slice(0, 16)}${p.partner ? ' · ' + t('photo.partner') : ''}${p.original ? ' · ' + t('photo.edited') : ''}${n ? ' · ' + n : ''}`));
  }));
  showSelection();
}
function showSelection() { const n = view.selected.size; $('#selection').hidden = !n; $('#selection b').textContent = plural('selected', n); }
function enlarge(p) {
  if (p.original) $('#viewer div').replaceChildren(holdToCompare(p));
  else $('#viewer div').replaceChildren(p.video ? el('video', { src: url('original', p.n), controls: true, autoplay: true }) : el('img', { src: url('image', p.n, 'preview'), alt: p.name }));
  $('#viewer p').textContent = `${p.name} · ${p.date}`; $('#viewer').showModal();
}
$('#close').onclick = () => $('#viewer').close(); $('#viewer').onclose = () => { if (!$('#viewer').open) $('#viewer div').replaceChildren(); };  // the event can come after another photo was opened
async function goBack() { showOnly('#list'); view.event = null; await load(); }
$('#back').onclick = attempt(goBack);
const patch = body => api(url('events', view.event.id), 'PATCH', body);
$('#rename').onsubmit = attempt(async () => { const id = view.event.id, e = await patch({ folder: $('#folder').value }); await openEvent(e.id, e.id === id); merged(id, e); });
// Renamed like another event: both are now one.
const merged = (id, e) => { if (e.id !== id) say(() => t('merged.' + e.status, { files: plural('files', e.files), folder: e.folder })); };
const setStatus = s => attempt(async () => { // a name typed but not saved yet is taken into account
  const status = view.event.status === s ? 'pending' : s;
  const id = view.event.id, e = await patch($('#folder').value !== view.event.folder ? { folder: $('#folder').value, status } : { status });
  await goBack(); merged(id, e);
});
$('#approve').onclick = setStatus('approved'); $('#skip').onclick = setStatus('skipped');
const changeFiles = body => attempt(async () => { await api(url('files'), 'POST', { files: [...view.selected], ...body() }); await openEvent(view.event.id, true); });
$('#exclude').onclick = changeFiles(() => ({ excluded: true })); $('#include').onclick = changeFiles(() => ({ excluded: false }));
$('#move').onclick = attempt(async () => {
  const files = [...view.selected], all = files.length === view.event.photos.length, folder = $('#other').value.trim();
  if (!folder) return $('#other').focus();
  const e = await api(url('files'), 'POST', { files, folder, excluded: false });
  $('#other').value = '';
  if (all && e.id !== view.event.id) await goBack(); else { await openEvent(view.event.id, true); await loadFolders(); }
  say(() => t('moved.' + e.status, { files: plural('files', files.length), folder: e.folder }));
});
$('#deselect').onclick = attempt(() => openEvent(view.event.id, true));
$('#imports').onchange = attempt(async () => { view.name = $('#imports').value; await goBack(); });
$('#plan').onclick = attempt(async () => {
  if (view.events.some(e => e.status !== 'pending' || e.folder !== e.proposed || e.type === 'created') && !confirm(t('plan.confirm'))) return;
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
    $('#task span').textContent = k.kind === 'plan' ? t('task.plan', { step: t('step.' + k.step) }) : t('task.' + k.kind, k);
    $('#stop').hidden = k.kind === 'plan'; follow.seen = true; timer = setTimeout(follow, 1000);
  } else if (follow.seen || k.started > Date.now() / 1000 - 5) {
    follow.seen = false; const s = k.summary || {};
    if (k.kind === 'compare') { view.edits = await api(url('edits')); showEdits(); if (k.error) fail(k.error); return; }
    await goBack();
    if (k.error) fail(k.error); else say(() => t(k.kind === 'plan' ? 'plan.done' : s.stopped ? 'ingest.stopped' : 'ingest.done', s));
  }
}
attempt(async () => {
  await Promise.all(Object.keys(LOCALES).map(async l => { texts[l] = await api(`/static/${l}.json`); }));
  translate();
  const l = await api('/api/imports');
  view.folders = await api('/api/folders');
  if (!l.length) return say(() => t('empty'));
  $('#imports').replaceChildren(...l.map(i => el('option', { value: i.name, textContent: i.name }))); view.name = l[0].name;
  await load(); follow();
})();
