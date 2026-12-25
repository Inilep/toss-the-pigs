// Draws the page from api/status every few seconds. The server chooses the words
// (see snapshot.py); this file only lays them out.
//
// Titles, names and messages come from other services, and some of them, such as torrent
// names, from strangers. They are only ever added as text, never as HTML.

const POLL_MS = 5000;
const MAX_PROBLEMS = 5; // the rest fold away, so the board stays in view
const brokenPosters = new Set();
let last = null; // the last good answer
let lastAt = 0; // when it came, by this device's clock

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------- building and updating elements

const present = (children) => children.flat(Infinity).filter((child) => child || child === 0);

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    el.setAttribute(name, value === true ? '' : value);
  }
  el.append(...present(children));
  return el;
}

// Change `from` until it matches `to`, keeping elements in place so that focus,
// scrolling, loaded images and progress animations survive a refresh.
function morph(from, to) {
  if (from.nodeType === Node.TEXT_NODE) {
    if (from.data !== to.data) from.data = to.data;
    return;
  }
  for (const { name } of [...from.attributes]) {
    if (!to.hasAttribute(name) && name !== 'open') from.removeAttribute(name); // leave opened details open
  }
  for (const { name, value } of to.attributes) if (from.getAttribute(name) !== value) from.setAttribute(name, value);
  morphChildren(from, [...to.childNodes]);
}

function morphChildren(parent, wanted) {
  const keep = new Set(wanted.map((node) => node.dataset?.key));
  const byKey = new Map();
  for (const child of [...parent.children]) {
    const { key } = child.dataset;
    if (!key) continue;
    if (keep.has(key) && !byKey.has(key)) byKey.set(key, child);
    else child.remove(); // first, so that everything after it can stay where it is
  }
  let next = parent.firstChild;
  for (const node of wanted) {
    const key = node.dataset?.key;
    let match = null;
    if (key) {
      match = byKey.get(key) ?? null;
      byKey.delete(key); // two rows with the same key are still two rows
    } else if (next && !next.dataset?.key) match = next;
    if (match && match.nodeName === node.nodeName) {
      if (match === next) next = next.nextSibling;
      else parent.insertBefore(match, next);
      morph(match, node);
    } else {
      parent.insertBefore(node, next);
    }
  }
  while (next) {
    const after = next.nextSibling;
    next.remove();
    next = after;
  }
}

function fill(id, ...children) {
  const wanted = document.createDocumentFragment();
  wanted.append(...present(children));
  morphChildren($(id), [...wanted.childNodes]);
}

// Addresses come from settings and from other services: allow only ordinary web links.
const isWeb = (url) => /^https?:\/\//i.test(url ?? '');
const link = (url, ...children) =>
  isWeb(url) ? h('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, ...children) : children;

function icon(level) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('role', 'img');
  svg.setAttribute('aria-label', level === 'error' ? 'Problem' : 'Worth checking');
  path.setAttribute('fill-rule', 'evenodd');
  path.setAttribute('d', level === 'error'
    ? 'M3 1 1 3l5 5-5 5 2 2 5-5 5 5 2-2-5-5 5-5-2-2-5 5z'
    : 'M8 1 0 15h16zM7 6h2l-.3 4.5H7.300zM7 11.600h2v1.800H7z');
  svg.append(path);
  return svg;
}

// ---------------------------------------------------------------- rows

const unbroken = (label) => label.replace(/\b(S\d+|seasons?) (?=E?\d)/g, '$1\u00a0'); // "S1 E4" stays on one line
const title = (item) => h('h3', {}, link(item.url, item.title), item.label && h('span', {}, ` ${unbroken(item.label)}`));
const meter = (percent, label, thin) => h('progress', { class: thin && 'thin', max: 100, value: percent, 'aria-label': label });
const ends = (left, right) => h('p', { class: 'ends' }, h('span', {}, left), right && h('span', {}, right));

function poster(url) {
  if (!url || brokenPosters.has(url)) return h('span', { class: 'poster' });
  return h('img', { class: 'poster', src: url, alt: '', width: 48, height: 72, loading: 'lazy', referrerpolicy: 'no-referrer' });
}

const problem = (p) => h('li', { 'data-key': p.id },
  icon(p.level),
  h('h2', {}, p.title),
  h('p', {}, p.detail, p.when && h('span', { class: 'when' }, ` ${p.when}`)),
  isWeb(p.link?.url) && link(p.link.url, p.link.text));

const stream = (s) => h('li', { 'data-key': s.id, class: 'with-poster' },
  poster(s.poster),
  h('div', {},
    title(s),
    h('p', {}, h('b', {}, s.who), s.device && ` on ${s.device}`),
    s.percent !== null && meter(s.percent, 'Watched so far', true),
    ends(s.note, s.how)));

const download = (d) => h('li', { 'data-key': d.id, class: d.moving ? null : 'idle' },
  h('div', { class: 'line' }, title(d), h('span', { class: 'figure' }, d.figure)),
  meter(d.percent, 'Downloaded so far'),
  ends(d.note, d.who && `for ${d.who}`));

const request = (r) => h('li', { 'data-key': r.id, class: 'with-poster small' },
  poster(r.poster),
  h('div', { class: 'line' },
    h('div', {}, title(r), h('p', {}, r.who && h('b', {}, r.who), [r.who && r.when && ', ', r.when])),
    r.status && h('span', { class: 'status' }, r.status)));

const disk = (k) => h('li', { 'data-key': k.id, class: k.level },
  h('h3', {}, k.name), k.percent !== null && meter(k.percent, 'Used', true), h('p', { class: 'quiet' }, k.note));

// ---------------------------------------------------------------- sections

const rows = (part, row) => [
  part.items.length > 0 && h('ul', {}, part.items.map(row)),
  part.more && h('p', { class: 'more' }, link(part.more.url, part.more.text)),
];

function section(id, part, row, ...extra) {
  return part && h('section', { 'data-key': id, id },
    h('div', { class: 'heading' },
      h('h2', { class: part.items.length ? null : 'none' }, part.heading),
      part.aside && h('p', {}, part.aside)),
    rows(part, row),
    part.foot && h('p', { class: 'more quiet' }, part.foot),
    extra);
}

function setLevel(level, words, server) {
  document.body.dataset.level = level;
  fill('verdict', words);
  document.title = `${words} · ${server}`;
  const file = `static/icon-${{ error: 'error', offline: 'error', warning: 'warning' }[level] ?? 'ok'}.svg`;
  if ($('favicon').getAttribute('href') !== file) $('favicon').setAttribute('href', file);
}

function draw(s) {
  setLevel(s.level, s.verdict, s.server);
  fill('server', s.server);
  fill('services', s.services.map((x) => {
    const web = isWeb(x.url);
    return h(web ? 'a' : 'span',
      { 'data-key': x.id, class: x.state, href: web && x.url, target: web && '_blank', rel: web && 'noopener noreferrer', title: x.note },
      x.name, h('span', { class: 'sr' }, `: ${x.note}`));
  }));
  const extra = s.problems.slice(MAX_PROBLEMS);
  fill('problems',
    s.hint && h('li', { 'data-key': 'hint', class: 'hint' }, s.hint),
    s.problems.slice(0, MAX_PROBLEMS).map(problem),
    extra.length > 0 && h('li', { 'data-key': 'extra' },
      h('details', {}, h('summary', {}, `${extra.length} more`), h('ul', {}, extra.map(problem)))));
  fill('counts', ['watching', 'downloads', 'requests'].filter((id) => s[id]?.items.length)
    .map((id) => h('a', { 'data-key': id, href: `#${id}` }, s[id].heading)));
  fill('board',
    section('watching', s.watching, stream),
    section('downloads', s.downloads, download),
    section('requests', s.requests, request, s.requests?.open && [
      h('h3', { class: 'sub' }, s.requests.open.heading), rows(s.requests.open, request)]),
    section('space', s.space, disk));
  fill('foot',
    h('p', {}, `Updated ${new Date(s.now).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' })}`),
    s.updates && h('p', {}, s.updates),
    h('form', { method: 'post', action: 'sign-out' }, h('button', {}, 'Sign out')));
}

// ---------------------------------------------------------------- keeping it fresh

async function refresh() {
  const giveUp = new AbortController();
  const limit = setTimeout(() => giveUp.abort(), 15000);
  try {
    const answer = await fetch('api/status', { cache: 'no-store', signal: giveUp.signal });
    if (answer.status === 401) return location.replace('sign-in');
    if (!answer.ok) throw new Error(`status ${answer.status}`);
    last = await answer.json();
    lastAt = Date.now();
    draw(last);
  } catch (error) {
    console.warn('Could not refresh:', error);
    const then = last && new Date(last.now);
    const today = then?.toDateString() === new Date().toDateString();
    const time = then?.toLocaleString([], { weekday: today ? undefined : 'long', hour: 'numeric', minute: '2-digit' });
    setLevel('offline', "Can't reach the dashboard", last?.server ?? 'Plex dashboard');
    fill('problems', h('li', { 'data-key': 'hint', class: 'hint' }, time
      ? `What you see here is from ${time}. Check that the dashboard is still running.`
      : 'Check that the dashboard is still running, then reload this page.'));
  } finally {
    clearTimeout(limit);
  }
}

document.addEventListener('error', (event) => {
  if (event.target.tagName !== 'IMG') return;
  const url = event.target.getAttribute('src');
  brokenPosters.add(url);
  setTimeout(() => brokenPosters.delete(url), 60000); // perhaps only the connection was gone
  event.target.replaceWith(poster()); // and nothing else: the rest may be old news by now
}, true);

// Refresh while the page is on screen, and at once when it comes back into view.
let timer = null;
async function loop() {
  clearTimeout(timer);
  if (document.hidden) return;
  if (last && document.body.dataset.level !== 'offline' && Date.now() - lastAt > 60000) {
    setLevel('waiting', 'Checking', last.server); // back after a while: old news isn't "All good"
  }
  await refresh();
  clearTimeout(timer);
  timer = setTimeout(loop, POLL_MS);
}
document.addEventListener('visibilitychange', loop);
loop();
