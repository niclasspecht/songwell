'use strict';

const $ = (id) => document.getElementById(id);
const STATES = {
  queued: 'Waiting', searching: 'Searching', waiting: 'Waiting for the other side', downloading: 'Downloading',
  importing: 'Adding to the library', done: 'In your library', failed: 'Failed',
};
let status = null;
let timer = 0;

// Everything from the server is inserted as text, never as HTML.
function el(tag, properties = {}, ...children) {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children.filter((child) => child !== null && child !== undefined && child !== ''));
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch('api/' + path, options);
  } catch {
    throw new Error('The server cannot be reached.');
  }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) showLogin();
  if (!response.ok) throw new Error(data.error || `Error ${response.status}`);
  return data;
}

function showLogin() {
  clearTimeout(timer);
  status = null;
  $('main').hidden = true;
  $('login').hidden = false;
}

function notice(text) {
  $('notice').textContent = text;
  $('notice').hidden = !text;
}

const time = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
const megabytes = (bytes) => (bytes / 1e6).toFixed(1);

// --- Status -------------------------------------------------------------------

async function refresh() {
  clearTimeout(timer);
  try {
    const first = !status;
    status = await api('status');
    $('login').hidden = true;
    $('main').hidden = false;
    if (first) fillForms();
    showStatus();
    if (first) await route();
    const web = status.youtube.ready && status.source !== 'soulseek';
    if (web) notice('');
    else notice(status.soulseek.configured ? '' : status.admin
      ? 'One step is left: enter a Soulseek login below, so that new music can be downloaded.'
      : 'New music cannot be downloaded yet, because the administrator has not set up Soulseek.');
    if (first && status.admin && !status.soulseek.configured) $('soulseek-section').open = true;
  } catch (error) {
    if (status) notice(error.message);
    else if ($('login').hidden) { showLogin(); $('login-error').textContent = error.message; }
  }
  if (status) timer = setTimeout(refresh, status.jobs.some((job) => !['done', 'failed'].includes(job.state)) ? 1500 : 6000);
}

function showStatus() {
  $('jobs').replaceChildren(...status.jobs.slice(0, 60).map(jobRow));
  $('no-jobs').hidden = status.jobs.length > 0;
  $('version').textContent = `Songwell ${status.version} · ${(status.free / 1e9).toFixed(0)} GB free`;
  const { soulseek } = status;
  $('soulseek-state').textContent = soulseek.connected ? `connected${soulseek.share ? `, sharing ${soulseek.files} files` : ''}` : soulseek.configured ? 'not connected' : 'not set up';
  $('soulseek-state').classList.toggle('on', soulseek.connected);
  showSourceHint();
  if (status.activity) {
    $('activity').replaceChildren(...status.activity.map((item) => el('li', { className: item.level === 'INFO' ? '' : 'error' },
      `${new Date(item.time * 1000).toLocaleTimeString()}  ${item.text}`)));
  }
}

const SOURCES = {
  soulseek: 'Best quality, but rare songs may be missing.',
  fallback: 'Best quality first. Songs that nobody shares come from YouTube.',
  instant: 'New songs play after a few seconds. If Soulseek has a better file, that one stays in your library.',
  youtube: 'Quickest and smallest, about 3 MB per song.',
};

function showSourceHint() {
  if (!status.admin) return;
  const source = $('settings').elements.source.value;
  const { ready, refused } = status.youtube;
  const web = !ready ? 'YouTube is not available on this server. Run “songwell setup” to add it.'
    : refused ? 'YouTube refuses this server at the moment, so SoundCloud is used instead.'
      : 'YouTube has medium quality (AAC, about 130 kbit/s), and its terms do not allow downloads.';
  $('source-hint').textContent = source === 'soulseek' ? SOURCES[source] : `${SOURCES[source]} ${web}`;
}

function jobRow(job) {
  const running = !['done', 'failed'].includes(job.state);
  let info = STATES[job.state];
  if (job.state === 'searching' && job.from) info += ` on ${job.from}`;
  if (job.state === 'downloading' && !job.size) info += ` from ${job.from}`;
  else if (job.state === 'downloading') info += ` · ${megabytes(job.bytes)} of ${megabytes(job.size)} MB from ${job.from}`;
  if (job.state === 'failed') info = job.error;
  const row = el('li', {},
    el('span', { className: 'title' }, job.title),
    el('span', { className: `info ${job.state}` }, `${job.artist} · ${info}`),
    job.state === 'downloading' && job.size ? el('progress', { max: job.size, value: job.bytes, ariaLabel: `Progress of ${job.title}` }) : null);
  if (running) row.append(actionButton('Cancel', () => api('cancel', { song: job.id })));
  else if (job.state === 'failed') row.append(actionButton('Try again', () => api('add', { song: job.id })));
  return row;
}

function actionButton(text, action, className = '') {
  const button = el('button', { type: 'button', className }, text);
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      await action(button);
      await refresh();
    } catch (error) {
      notice(error.message);
      button.disabled = false;
    }
  });
  return button;
}

function fillForms() {
  $('address').textContent = location.origin;
  $('user').textContent = status.user;
  for (const id of ['soulseek-section', 'settings-section', 'activity-section']) $(id).hidden = !status.admin;
  if (!status.admin) return;
  for (const [name, value] of Object.entries(status.settings)) {
    const field = $('settings').elements[name];
    if (field.type === 'checkbox') field.checked = value; else field.value = value;
  }
  $('soulseek').elements.username.value = status.soulseek.username;
  $('soulseek').elements.share.checked = status.soulseek.share;
}

// --- Search and browsing ------------------------------------------------------

function cover(kind, id) {
  return el('img', { src: `api/cover?kind=${kind}&id=${encodeURIComponent(id)}`, alt: '', loading: 'lazy' });
}

function card(kind, item, title, info) {
  const button = el('button', { type: 'button', className: kind === 'artist' ? 'card round' : 'card' },
    cover(kind, item.id), el('strong', {}, title), el('span', { className: 'muted' }, info));
  button.addEventListener('click', () => { location.hash = `${kind}/${item.id}`; });
  return el('li', {}, button);
}

const albumCards = (albums) => el('ul', { className: 'grid' },
  ...albums.map((album) => card('album', album, album.title, [album.artist, album.date.slice(0, 4)].filter(Boolean).join(' · '))));

function songRow(song, number) {
  const running = song.state && !['done', 'failed'].includes(song.state);
  const row = el('li', {},
    el('span', { className: 'title' }, (number && song.track ? `${song.track}. ` : '') + song.title),
    el('span', { className: 'info' }, [song.artist, number ? '' : song.album, time(song.duration)].filter(Boolean).join(' · ')));
  if (song.state === 'done' || running) row.append(el('span', { className: `info side ${song.state}` }, STATES[song.state]));
  else if (status.may_add) {
    row.append(actionButton('Add', async (button) => {
      await api('add', { song: song.id });
      button.textContent = 'Added';
    }));
  }
  return row;
}

const section = (title, content) => el('div', {}, el('h2', {}, title), content);
const songList = (songs, number) => el('ul', { className: 'rows' }, ...songs.map((song) => songRow(song, number)));

async function route() {
  const [kind, value] = location.hash.slice(1).split(/\/(.*)/s);
  const results = $('results');
  if (!value) { results.replaceChildren(); return; }
  const wanted = location.hash;
  results.replaceChildren(el('p', { className: 'muted' }, 'Loading…'));
  let nodes = [];
  try {
    const text = decodeURIComponent(value);
    if (kind === 'search') {
      $('search').elements.q.value = text;
      const found = await api('search?q=' + encodeURIComponent(text));
      nodes = [
        found.songs.length ? section('Songs', songList(found.songs)) : null,
        found.albums.length ? section('Albums', albumCards(found.albums)) : null,
        found.artists.length ? section('Artists', el('ul', { className: 'grid' },
          ...found.artists.map((artist) => card('artist', artist, artist.name, `${artist.albums} releases`)))) : null,
      ].filter(Boolean);
      if (!nodes.length) nodes = [el('p', { className: 'muted' }, 'Nothing found. Try fewer or other words.')];
    } else if (kind === 'album') {
      const album = await api('album?id=' + encodeURIComponent(text));
      const missing = album.songs.filter((song) => !song.state || song.state === 'failed').length;
      nodes = [el('div', { className: 'hero' }, cover('album', album.id), el('div', {},
        el('h2', {}, album.title),
        el('a', { href: `#artist/${album.artist_id}` }, album.artist),
        el('p', { className: 'muted' }, [album.date.slice(0, 4), album.genre, `${album.songs.length} songs`].filter(Boolean).join(' · ')),
        status.may_add && missing ? actionButton(missing === album.songs.length ? 'Add album' : `Add ${missing} missing`, async () => {
          await api('add', { album: album.id });
          await route();
        }, 'primary') : null)), songList(album.songs, true)];
    } else if (kind === 'artist') {
      const artist = await api('artist?id=' + encodeURIComponent(text));
      nodes = [el('div', { className: 'hero' }, cover('artist', artist.id), el('div', {}, el('h2', {}, artist.name))),
        section('Popular songs', songList(artist.songs)), section('Releases', albumCards(artist.albums))];
    }
  } catch (error) {
    nodes = [el('p', { className: 'error' }, error.message)];
  }
  if (location.hash === wanted) results.replaceChildren(...nodes);
}

// --- Forms ----------------------------------------------------------------------

$('login').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  $('login-error').textContent = '';
  try {
    await api('login', { username: form.elements.username.value, password: form.elements.password.value });
    form.reset();
    await refresh();
  } catch (error) {
    $('login-error').textContent = error.message;
  }
});

$('logout').addEventListener('click', async () => {
  await api('logout', {}).catch(() => {});
  showLogin();
});

$('search').addEventListener('submit', (event) => {
  event.preventDefault();
  const text = event.target.elements.q.value.trim();
  if (text) location.hash = 'search/' + encodeURIComponent(text);
});

function saveForm(id, collect) {
  $(id).addEventListener('submit', async (event) => {
    event.preventDefault();
    const message = event.target.querySelector('[role=status]');
    message.className = '';
    message.textContent = 'Saving…';
    try {
      await api(id, collect(event.target.elements));
      message.textContent = 'Saved.';
      setTimeout(refresh, 4000);
    } catch (error) {
      message.className = 'error';
      message.textContent = error.message;
    }
  });
}

saveForm('settings', (fields) => ({
  source: fields.source.value, online_search: fields.online_search.checked, lyrics: fields.lyrics.checked, quality: fields.quality.value,
  who: fields.who.value, min_free_gb: Number(fields.min_free_gb.value),
}));
saveForm('soulseek', (fields) => ({
  username: fields.username.value, password: fields.password.value, share: fields.share.checked,
}));

$('settings').elements.source.addEventListener('change', showSourceHint);
window.addEventListener('hashchange', route);
refresh();
