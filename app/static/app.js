'use strict';
// All user-provided text goes through textContent, never innerHTML.
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
let user = null, csrf = '', config = { allow_registration: true, min_password: 10 };
let limits = { max_video_mb: 200, max_image_mb: 10, retention_hours: 0 };
let registering = false, source = 'image', picked = null, previewUrl = null;
let cursor = null, userCursor = null, loadSeq = 0, pollTimer = 0, toastTimer = 0;
const jobs = new Map();                       // id -> { data, root }
const can = p => !!user && user.permissions.includes(p);

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(Boolean));
  return node;
}
function toast(text) {
  clearTimeout(toastTimer);
  $('#toast').textContent = text;
  toastTimer = setTimeout(() => { $('#toast').textContent = ''; }, 4000);
}

async function api(path, { method = 'GET', body, form, timeout = 20000 } = {}) {
  const headers = {};
  if (method !== 'GET') headers['X-CSRF-Token'] = csrf;
  if (body) headers['Content-Type'] = 'application/json';
  let r;
  try {
    r = await fetch(path, { method, headers, body: form || (body && JSON.stringify(body)), signal: AbortSignal.timeout(timeout) });
  } catch (e) {
    throw new Error(e.name === 'TimeoutError' ? 'The server took too long to answer.' : 'Cannot reach the server.');
  }
  const data = r.status === 204 ? null : await r.json().catch(() => null);
  if (!r.ok) {
    if (r.status === 401 && user) signedOut();
    const error = new Error(typeof data?.detail === 'string' ? data.detail : `Request failed (${r.status})`);
    error.status = r.status;
    throw error;
  }
  return data;
}

/* ---------- theme ---------- */
function labelTheme() {
  $('#theme').setAttribute('aria-label', `Switch to ${document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'} theme`);
}
$('#theme').onclick = () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('theme', next); } catch {}
  labelTheme();
};

/* ---------- views ---------- */
function show(view) {
  const swap = () => {
    for (const s of $$('main > section')) s.hidden = s.id !== 'view-' + view;
    for (const t of $$('.tab')) {
      if (t.dataset.view === view) t.setAttribute('aria-current', 'page'); else t.removeAttribute('aria-current');
    }
  };
  if (document.startViewTransition) document.startViewTransition(swap);
  else { swap(); const s = $('#view-' + view); s.classList.remove('enter'); void s.offsetWidth; s.classList.add('enter'); }
  if (view === 'admin') loadUsers(true);
}
for (const t of $$('.tab')) t.onclick = () => { location.hash = t.dataset.view; };
function route() {
  if (!user) return;
  let view = location.hash.slice(1);
  if (!['studio', 'account'].includes(view) && !(view === 'admin' && can('users:manage'))) view = 'studio';
  show(view);
}
addEventListener('hashchange', route);

/* ---------- sign in / register ---------- */
function setMode(register) {
  registering = register && config.allow_registration;
  $('#authSwitch').hidden = !config.allow_registration;
  $('#toLogin').setAttribute('aria-pressed', String(!registering));
  $('#toRegister').setAttribute('aria-pressed', String(registering));
  $('#authTitle').textContent = registering ? 'Create your account' : 'Welcome back';
  $('#authGo').textContent = registering ? 'Create account' : 'Sign in';
  $('#password').autocomplete = registering ? 'new-password' : 'current-password';
  $('#confirmWrap').hidden = $('#strength').hidden = !registering;
  clearErrors();
}
function clearErrors() {
  for (const id of ['#userErr', '#passErr', '#confErr', '#authMsg']) $(id).textContent = '';
  for (const i of $$('#authForm input')) i.removeAttribute('aria-invalid');
}
function fieldError(input, box, message) {
  $(box).textContent = message;
  if (message) $(input).setAttribute('aria-invalid', 'true'); else $(input).removeAttribute('aria-invalid');
  return !message;
}
function validate() {
  const name = $('#username').value.trim().toLowerCase(), pw = $('#password').value;
  let ok = fieldError('#username', '#userErr', !name ? 'Enter your username.'
    : registering && !/^[a-z0-9_.-]{3,32}$/.test(name) ? 'Use 3-32 letters, digits, dot, dash or underscore.' : '');
  ok = fieldError('#password', '#passErr', !pw ? 'Enter your password.'
    : registering && pw.length < config.min_password ? `Use at least ${config.min_password} characters.` : '') && ok;
  if (registering) ok = fieldError('#confirm', '#confErr', $('#confirm').value !== pw ? 'The passwords do not match.' : '') && ok;
  return ok;
}
$('#toLogin').onclick = () => setMode(false);
$('#toRegister').onclick = () => setMode(true);
$('#password').oninput = () => {
  const pw = $('#password').value;
  const score = !pw ? 0 : [pw.length >= config.min_password, pw.length >= 14, /[a-z]/.test(pw) && /[A-Z]/.test(pw), /[^a-zA-Z]/.test(pw)].filter(Boolean).length;
  $('#meter').value = score;
  $('#meterText').textContent = pw.length < config.min_password ? `${config.min_password - pw.length} more characters needed` : ['Weak', 'Weak', 'Fair', 'Good', 'Strong'][score];
};
for (const i of [$('#password'), $('#confirm')]) i.addEventListener('keyup', e => { $('#caps').hidden = !e.getModifierState?.('CapsLock'); });
for (const b of $$('[data-reveal]')) b.onclick = () => {
  const input = $('#' + b.dataset.reveal), reveal = input.type === 'password';
  input.type = reveal ? 'text' : 'password';
  if (b.dataset.reveal === 'password') $('#confirm').type = input.type;
  b.textContent = reveal ? 'Hide' : 'Show';
  b.setAttribute('aria-pressed', String(reveal));
};
$('#authForm').onsubmit = async e => {
  e.preventDefault();
  $('#authMsg').textContent = '';
  if (!validate()) { $('#authForm [aria-invalid=true]')?.focus(); return; }
  const go = $('#authGo'), label = go.textContent;
  go.disabled = true; go.textContent = 'Please wait…';
  try {
    const data = await api('/api/auth/' + (registering ? 'register' : 'login'), { method: 'POST',
      body: { username: $('#username').value, password: $('#password').value, remember: $('#remember').checked } });
    e.target.reset(); signedIn(data);
  } catch (err) { $('#authMsg').textContent = err.message; go.textContent = label; }
  go.disabled = false;
};

function signedIn(data) {
  user = data.user; csrf = data.csrf_token;
  $('#nav').hidden = $('#logout').hidden = false;
  $('#who').textContent = `${user.username} · ${user.role}`;
  $('#adminTab').hidden = !can('users:manage');
  $('#allWrap').hidden = !can('jobs:read_any');
  $('#create').hidden = !can('jobs:create');
  $('#studio').classList.toggle('readonly', !can('jobs:create'));
  route(); loadJobs(true);
}
function signedOut() {
  user = null; csrf = ''; clearTimeout(pollTimer); loadSeq++;
  jobs.clear(); $('#jobs').replaceChildren(); $('#users').replaceChildren();
  $('#create').reset(); $('#pwForm').reset(); $('#all').checked = false; setSource('image');
  $('#nav').hidden = $('#logout').hidden = true; $('#who').textContent = '';
  if ($('#viewer').open) $('#viewer').close();
  setMode(false); show('auth');
}
const signOut = path => async () => {
  try { await api(path, { method: 'POST' }); signedOut(); } catch (err) { if (user) toast(err.message); }
};
$('#logout').onclick = signOut('/api/auth/logout');
$('#logoutAll').onclick = signOut('/api/auth/logout-all');
$('#pwForm').onsubmit = async e => {
  e.preventDefault();
  const msg = $('#pwMsg'); msg.textContent = '';
  try {
    const data = await api('/api/auth/password', { method: 'POST',
      body: { current_password: $('#cur').value, new_password: $('#new').value } });
    csrf = data.csrf_token; e.target.reset(); msg.className = 'ok'; msg.textContent = 'Password changed.';
  } catch (err) { msg.className = 'err'; msg.textContent = err.message; }
};

/* ---------- create form ---------- */
const value = name => $(`#create input[name=${name}]:checked`).value;
const ACCEPT = { image: 'image/jpeg,image/png,image/webp,image/bmp,image/gif', video: '.mp4,.mov,.avi,.mkv,.webm,.m4v' };

function setSource(next) {
  source = next;
  for (const b of $$('[data-source]')) b.setAttribute('aria-pressed', String(b.dataset.source === next));
  setFile(null);
  $('#fileBox').hidden = next === 'text';
  $('#textBox').hidden = next !== 'text';
  $('#file').accept = ACCEPT[next] || '';
  syncForm();
}
function setFile(file) {
  picked = file;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = null;
  const image = file && source === 'image';
  $('#preview').hidden = !image;
  if (image) $('#preview').src = previewUrl = URL.createObjectURL(file);
  if (!file) $('#file').value = '';
  $('#dropTitle').textContent = file ? file.name : `Choose ${source === 'video' ? 'a video' : 'an image'} or drop it here`;
  $('#dropHint').textContent = source === 'video'
    ? `MP4, MOV, MKV, WebM or AVI, up to ${limits.max_video_mb} MB` : `JPG, PNG, WEBP, BMP or GIF, up to ${limits.max_image_mb} MB`;
}
function syncForm() {
  const text = source === 'text', palette = value('palette');
  $('#animBox').hidden = !(text && value('output') === 'video');
  $('#customBox').hidden = palette !== 'custom';
  $('#customDot').style.background = $('#custom_color').value;
  $('#filterHint').hidden = ['vivid', 'natural'].includes(palette) || $('#filter').value === 'none';
  $('#fitBox').hidden = text || $('#format').value === 'original';
  $('#colsOut').textContent = $('#cols').value;
  $('#secondsOut').textContent = $('#seconds').value;
}
for (const b of $$('[data-source]')) b.onclick = () => { setSource(b.dataset.source); $('#createMsg').textContent = ''; };
$('#create').addEventListener('input', syncForm);
$('#create').addEventListener('change', syncForm);
function pickFile(file) {
  if (!file) return setFile(null);
  const max = (source === 'video' ? limits.max_video_mb : limits.max_image_mb) * 1024 * 1024;
  if (file.size > max || !file.size) {
    setFile(null);
    $('#createMsg').textContent = file.size ? 'That file is too large.' : 'That file is empty.';
    return;
  }
  $('#createMsg').textContent = ''; setFile(file);
}
$('#file').onchange = () => pickFile($('#file').files[0]);
for (const type of ['dragenter', 'dragover']) $('#drop').addEventListener(type, e => { e.preventDefault(); $('#drop').classList.add('over'); });
for (const type of ['dragleave', 'drop']) $('#drop').addEventListener(type, e => { e.preventDefault(); $('#drop').classList.remove('over'); });
$('#drop').addEventListener('drop', e => pickFile(e.dataTransfer.files[0]));
$('#emptyCta').onclick = () => { if (can('jobs:create')) { setSource('text'); $('#text').focus(); } };

// XHR because fetch has no upload progress
function upload(form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/jobs');
    xhr.timeout = 600000;
    xhr.setRequestHeader('X-CSRF-Token', csrf);
    xhr.upload.onprogress = p => onProgress(p.loaded / p.total);
    xhr.onload = () => {
      let body = null;
      try { body = JSON.parse(xhr.responseText); } catch {}
      if (xhr.status === 202) return resolve(body);
      if (xhr.status === 401) signedOut();
      reject(new Error(typeof body?.detail === 'string' ? body.detail : `Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error('Cannot reach the server.'));
    xhr.ontimeout = () => reject(new Error('The upload took too long.'));
    xhr.send(form);
  });
}

$('#create').onsubmit = async e => {
  e.preventDefault();
  const msg = $('#createMsg'), words = $('#text').value.trim();
  msg.textContent = '';
  if (source === 'text' && !words) { msg.textContent = 'Type some words first.'; $('#text').focus(); return; }
  if (source !== 'text' && !picked) { msg.textContent = `Choose ${source === 'video' ? 'a video' : 'an image'} first.`; return; }
  const output = source === 'text' ? value('output') : source;
  const form = new FormData();
  form.append('source', source);
  form.append('output', output);
  form.append('options', JSON.stringify({
    cols: Number($('#cols').value), palette: value('palette'), custom_color: $('#custom_color').value,
    background: value('background'), filter: $('#filter').value, invert: $('#invert').checked,
    charset: $('#charset').value, format: $('#format').value, fit: $('#fit').value,
    ...(source === 'text' && { text: words, animation: $('#animation').value, seconds: Number($('#seconds').value) }),
  }));
  if (source !== 'text') form.append('file', picked);

  // optimistic: the card appears at once and is replaced or removed when the server answers
  const tempId = 'tmp-' + Math.random().toString(36).slice(2);
  const temp = { id: tempId, source, output, title: source === 'text' ? words : picked.name, status: 'uploading',
    progress: 0, files: [], options: { cols: Number($('#cols').value), palette: value('palette'), filter: $('#filter').value } };
  addJob(temp, true);
  $('#go').disabled = true;
  try {
    const job = await upload(form, fraction => { temp.progress = fraction * 100; paint(tempId); });
    if (jobs.has(tempId)) replaceJob(tempId, job); else addJob(job, true);
    if (source !== 'text') setFile(null);
    poll();
  } catch (err) { removeJob(tempId); msg.textContent = err.message; }
  $('#go').disabled = false;
};

/* ---------- library ---------- */
const LABEL = { uploading: 'Uploading', queued: 'Waiting in queue', processing: 'Converting' };

function makeCard() {
  const root = el('article', { className: 'card job' },
    el('button', { type: 'button', className: 'media' }), el('h3'), el('div', { className: 'meta' }),
    el('div', { className: 'actions' }));
  return root;
}
function paint(id) {
  const entry = jobs.get(id);
  if (!entry) return;
  const { data: job, root } = entry;
  const [media, title, meta, actions] = root.children;
  root.classList.toggle('failed', job.status === 'failed');
  title.textContent = title.title = job.title;
  meta.textContent = [job.source === 'text' ? 'words' : job.source, job.options.palette,
    job.options.filter !== 'none' && job.options.filter, `${job.options.cols} chars`, $('#all').checked && job.owner].filter(Boolean).join(' · ');
  media.disabled = job.status !== 'done';
  if (root.dataset.status !== job.status) {              // rebuild only when the state changes
    root.dataset.status = job.status;
    media.replaceChildren();
    actions.replaceChildren();
    if (job.status === 'done') {
      media.setAttribute('aria-label', `Open ${job.title}`);
      media.append(el('img', { loading: 'lazy', decoding: 'async', alt: '', src: job.thumb,
        width: job.width || 4, height: job.height || 3 }));
      if (job.output === 'video') media.append(el('span', { className: 'play', textContent: '▶ Play' }));
      media.onclick = () => openViewer(entry.data);
      actions.append(el('a', { className: 'btn primary', download: '', textContent: 'Download',
        href: `/api/jobs/${job.id}/file/${job.files[0]}?download=true` }));
    } else {
      media.removeAttribute('aria-label');
      media.append(el('div', { className: 'state' }, el('div'), job.status !== 'failed' && el('div', { className: 'bar' }, el('i'))));
    }
    if (job.status !== 'uploading' && can('jobs:delete')) {
      actions.append(el('button', { type: 'button', className: 'btn danger', textContent: 'Delete', onclick: () => deleteJob(entry.data.id) }));
    }
  }
  if (job.status !== 'done') {
    const state = media.firstChild;
    state.firstChild.textContent = job.status === 'failed' ? (job.error || 'Conversion failed.')
      : `${LABEL[job.status]}${job.progress > 0 ? ` ${Math.round(job.progress)}%` : '…'}`;
    const bar = state.querySelector('.bar i');
    if (bar) bar.style.transform = `scaleX(${job.progress / 100})`;
  }
}
function addJob(data, first = false) {
  if (jobs.has(data.id)) { jobs.get(data.id).data = data; paint(data.id); return; }
  const root = makeCard();
  jobs.set(data.id, { data, root });
  first ? $('#jobs').prepend(root) : $('#jobs').append(root);
  paint(data.id); updateEmpty();
}
function replaceJob(oldId, data) {
  const entry = jobs.get(oldId);
  if (!entry) return;
  jobs.delete(oldId);
  entry.data = data;
  jobs.set(data.id, entry);
  paint(data.id);
}
function removeJob(id) {
  jobs.get(id)?.root.remove();
  jobs.delete(id);
  updateEmpty();
}
function updateEmpty() {
  $('#empty').hidden = jobs.size > 0;
  $('#emptyText').textContent = can('jobs:create') ? 'Pick an image, a video or a few words, then press Create.' : 'Your role can view work but not create it.';
  $('#emptyCta').hidden = !can('jobs:create');
}
async function deleteJob(id) {
  const entry = jobs.get(id);
  if (!entry || !confirm(`Delete "${entry.data.title}"?`)) return;
  const next = entry.root.nextSibling;
  removeJob(id);                                          // optimistic
  try {
    await api('/api/jobs/' + id, { method: 'DELETE' });
    if (!jobs.size && cursor) loadJobs(true);
  } catch (err) {
    if (err.status === 404 || !user) return;
    jobs.set(id, entry);                                  // roll back
    $('#jobs').insertBefore(entry.root, next?.isConnected ? next : null);
    updateEmpty(); toast(`Not deleted: ${err.message}`);
  }
}
const skeletonCard = () => el('div', { className: 'card job skeleton' },
  el('div', { className: 'media shimmer' }), el('div', { className: 'line shimmer' }),
  el('div', { className: 'line short shimmer' }), el('div', { className: 'btnline shimmer' }));

async function loadJobs(reset) {
  if (!user) return;
  if (reset) { loadSeq++; cursor = null; clearTimeout(pollTimer); jobs.clear(); $('#jobs').replaceChildren(); }
  const seq = loadSeq;
  $('#more').disabled = true; $('#empty').hidden = $('#libError').hidden = true; $('#libMsg').textContent = '';
  const skeletons = Array.from({ length: reset ? 6 : 3 }, skeletonCard);
  $('#jobs').append(...skeletons);
  try {
    const q = new URLSearchParams({ limit: 12 });
    if ($('#all').checked) q.set('everyone', 'true');
    if (cursor) q.set('cursor', cursor);
    const page = await api('/api/jobs?' + q);
    if (seq !== loadSeq) return;
    skeletons.forEach(s => s.remove());
    page.items.forEach(j => addJob(j));
    cursor = page.next_cursor;
    $('#more').hidden = !cursor;
    updateEmpty(); poll();
  } catch (err) {
    if (seq !== loadSeq) return;
    skeletons.forEach(s => s.remove());
    $('#libMsg').textContent = err.message;
    $('#libError').hidden = jobs.size > 0;
  }
  $('#more').disabled = false;
}
$('#more').onclick = () => loadJobs(false);
$('#retry').onclick = () => loadJobs(true);
$('#all').onchange = () => loadJobs(true);

// one request for every unfinished job
function poll(delay = 1200) {
  clearTimeout(pollTimer);
  const active = () => [...jobs.values()].filter(e => ['queued', 'processing'].includes(e.data.status)).map(e => e.data.id).slice(0, 50);
  if (!active().length) return;
  const seq = loadSeq;
  pollTimer = setTimeout(async () => {
    const ids = active();
    try {
      const list = await api('/api/jobs/status?ids=' + ids.join(','));
      if (seq !== loadSeq) return;
      const found = new Set(list.map(j => j.id));
      list.forEach(j => { if (jobs.has(j.id)) addJob(j); });
      ids.filter(id => !found.has(id)).forEach(removeJob);
      poll();
    } catch { if (user) poll(5000); }
  }, delay);
}

/* ---------- viewer ---------- */
function openViewer(job) {
  const base = `/api/jobs/${job.id}/file`;
  $('#viewTitle').textContent = job.title; $('#viewMsg').textContent = '';
  const media = job.output === 'video'
    ? el('video', { controls: true, autoplay: true, loop: job.source === 'text', playsInline: true, src: `${base}/mp4` })
    : el('img', { alt: `ASCII art of ${job.title}`, src: `${base}/png` });
  $('#viewMedia').replaceChildren(media);
  const links = job.files.map(kind => el('a', { className: 'btn', download: '', textContent: `Download ${kind.toUpperCase()}`, href: `${base}/${kind}?download=true` }));
  if (job.files.includes('txt')) {
    links.push(el('button', { type: 'button', className: 'btn', textContent: 'Copy text', onclick: async () => {
      try {
        const r = await fetch(`${base}/txt`, { signal: AbortSignal.timeout(20000) });
        if (!r.ok) throw new Error();
        await navigator.clipboard.writeText(await r.text());
        $('#viewMsg').textContent = 'Text copied.';
      } catch { $('#viewMsg').textContent = 'Could not copy. Download the TXT file instead.'; }
    } }), el('a', { className: 'btn', target: '_blank', rel: 'noopener', textContent: 'Open web page', href: `${base}/html` }));
  }
  $('#viewActions').replaceChildren(...links);
  $('#viewer').showModal();
}
$('#close').onclick = () => $('#viewer').close();
$('#viewer').addEventListener('close', () => $('#viewMedia').replaceChildren());

/* ---------- admin ---------- */
function userRow(u) {
  const row = el('tr');
  const draw = () => {
    const self = u.id === user.id, path = '/api/admin/users/' + u.id;
    const change = async patch => {                       // optimistic with rollback
      const before = { ...u };
      Object.assign(u, patch); draw(); $('#adminMsg').textContent = '';
      try { Object.assign(u, await api(path, { method: 'PATCH', body: patch })); }
      catch (err) { Object.assign(u, before); $('#adminMsg').textContent = err.message; }
      draw();
    };
    const role = el('select', { disabled: self, ariaLabel: `Role of ${u.username}` },
      ...['viewer', 'user', 'admin'].map(r => el('option', { value: r, textContent: r, selected: r === u.role })));
    role.onchange = () => change({ role: role.value });
    const actions = el('div', { className: 'actions' });
    if (self) actions.append(el('span', { className: 'mut', textContent: 'You' }));
    else actions.append(
      el('button', { type: 'button', className: 'btn', textContent: u.is_active ? 'Disable' : 'Enable', onclick: () => change({ is_active: !u.is_active }) }),
      el('button', { type: 'button', className: 'btn danger', textContent: 'Delete', onclick: async () => {
        if (!confirm(`Delete ${u.username} and everything they made?`)) return;
        const next = row.nextSibling;
        row.remove();
        try { await api(path, { method: 'DELETE' }); }
        catch (err) { $('#users').insertBefore(row, next?.isConnected ? next : null); $('#adminMsg').textContent = err.message; }
      } }));
    const cell = (label, ...content) => { const td = el('td', {}, ...content); td.dataset.label = label; return td; };
    row.replaceChildren(cell('User', u.username), cell('Role', role), cell('Status', u.is_active ? 'Active' : 'Disabled'),
      cell('Items', String(u.jobs ?? 0)), el('td', {}, actions));
  };
  draw();
  return row;
}
async function loadUsers(reset) {
  if (reset) { userCursor = null; $('#users').replaceChildren(); }
  $('#adminMsg').textContent = ''; $('#moreUsers').disabled = true;
  const skeletons = Array.from({ length: 4 }, () => el('tr', {}, el('td', { colSpan: 5 }, el('div', { className: 'btnline shimmer' }))));
  $('#users').append(...skeletons);
  try {
    const page = await api('/api/admin/users' + (userCursor ? '?cursor=' + encodeURIComponent(userCursor) : ''));
    skeletons.forEach(s => s.remove());
    $('#users').append(...page.items.map(userRow));
    userCursor = page.next_cursor;
    $('#moreUsers').hidden = !userCursor;
  } catch (err) { skeletons.forEach(s => s.remove()); $('#adminMsg').textContent = err.message; }
  $('#moreUsers').disabled = false;
}
$('#moreUsers').onclick = () => loadUsers(false);

/* ---------- start ---------- */
(async () => {
  labelTheme();
  try { config = await api('/api/auth/config'); } catch {}
  try { limits = await api('/api/limits'); } catch {}
  setSource('image');
  try { signedIn(await api('/api/auth/me')); } catch (err) {
    setMode(false); show('auth');
    if (err.status !== 401) $('#authMsg').textContent = err.message;
  }
})();
