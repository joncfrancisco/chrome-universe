const KEY = 'snapshot';
const $ = id => document.getElementById(id);
const el = (tag, text, cls) => Object.assign(document.createElement(tag), { textContent: text, className: cls ?? '' });

function row(tag, cells) {
  const tr = document.createElement('tr');
  tr.append(...cells.map(c => (Array.isArray(c) ? el(tag, ...c) : el(tag, c))));
  return tr;
}

async function render() {
  const { [KEY]: s, autosave } = await chrome.storage.local.get([KEY, 'autosave']);
  const sites = Object.values(s?.sites ?? {});
  $('download').disabled = $('clear').disabled = !s?.updatedAt;
  const box = $('status');
  box.replaceChildren();
  $('burn').replaceChildren();
  $('bufferBox').hidden = !sites.length;
  if (!sites.length) {
    box.append(el('p', 'No base data yet. Open or reload APEX with this extension enabled.'));
    return;
  }
  const cash = Object.entries(s.cash ?? {}).filter(([, n]) => n).map(([c, n]) => `${Math.floor(n).toLocaleString()} ${c}`);
  if (cash.length) box.append(el('p', `Cash: ${cash.join(', ')}`));
  if (s.loadedAt.contracts) box.append(el('p', `Contracts: ${Object.keys(s.contracts ?? {}).length} open or active`));
  box.append(el('p', `Last update: ${new Date(s.updatedAt).toLocaleString()}`));
  if (autosave?.error === 'USER_CANCELED') {
    box.append(el('p', 'Auto-save is off because a save was cancelled. In Chrome settings > Downloads, turn off "Ask where to save each file", then reload this extension.', 'no'));
  } else if (autosave?.error) box.append(el('p', `Auto-save failed: ${autosave.error}`, 'no'));
  else if (autosave?.id) box.append(el('p', `Auto-saved: ${new Date(autosave.at).toLocaleString()}`));
  else box.append(el('p', 'Auto-save: waiting for the first save.'));
  renderBurn(s, sites);
  renderBuffers(s);
}

const RESTOCK_DAYS = 7;
const round = n => (n < 10 ? n.toFixed(1) : Math.round(n).toLocaleString());

function renderBurn(s, sites) {
  for (const site of sites) {
    const rows = PrunBurn.base(s, site.siteId, Date.now());
    if (!rows.length) continue;
    const table = Object.assign(document.createElement('table'), { className: 'burn' });
    table.append(row('th', ['Item', 'Per day', 'Left', 'Days', `Buy for ${RESTOCK_DAYS} d`]));
    for (const x of rows) {
      const buy = Math.max(0, Math.ceil(RESTOCK_DAYS * x.perDay - x.have));
      const cls = x.days < 3 ? 'bad' : x.days < RESTOCK_DAYS ? 'no' : 'ok';
      table.append(row('td', [x.ticker, round(x.perDay), Math.round(x.have).toLocaleString(), [x.days.toFixed(1), cls], buy ? buy.toLocaleString() : '-']));
    }
    $('burn').append(el('h2', PrunLocal.planetName(site)), table);
  }
  if ($('burn').childElementCount) $('burn').append(el('p', 'Estimated for now. Leaves out goods in transit and anything bought or sold since the last update.', 'hint'));
}

let opened = false;
function renderBuffers(s) {
  const list = PrunLocal.buffers(s);
  $('buffers').replaceChildren(...list.map(({ command, name, parts }) => {
    const bad = Object.entries(parts).filter(([, x]) => x !== 'ok');
    const tr = row('td', [name, bad.length ? [bad.map(([part, x]) => `${part} ${x}`).join(', '), 'no'] : ['saved', 'ok']]);
    const copy = el('button', 'Copy', 'quiet copy');
    copy.onclick = () => navigator.clipboard.writeText(command).then(() => (copy.textContent = 'Copied'));
    const [first, last] = [document.createElement('td'), document.createElement('td')];
    first.append(el('code', command));
    last.append(copy);
    tr.prepend(first);
    tr.append(last);
    return tr;
  }));
  // Open the list by itself once if something needs loading; after that it stays as you left it.
  if (!opened && list.some(x => Object.values(x.parts).some(y => y !== 'ok'))) $('bufferBox').open = true;
  opened = true;
}

$('download').onclick = async () => {
  const { replaceStores, ...s } = (await chrome.storage.local.get(KEY))[KEY];
  const url = URL.createObjectURL(new Blob([JSON.stringify({ ...s, exportedAt: Date.now() })], { type: 'application/json' }));
  Object.assign(document.createElement('a'), { href: url, download: 'prun-snapshot.json' }).click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
};
$('clear').onclick = async () => {
  await chrome.storage.local.remove(KEY);
  render();
};
// Tab addresses would need another permission, so ask every tab; only a connected game tab answers.
chrome.tabs.query({}).then(async tabs => {
  const answers = await Promise.all(tabs.map(x => chrome.tabs.sendMessage(x.id, 'ping').catch(() => undefined)));
  $('reload').hidden = answers.includes('pong');
});
chrome.storage.local.get('linkTiles').then(x => ($('link').checked = x.linkTiles === true));
$('link').onchange = () => chrome.storage.local.set({ linkTiles: $('link').checked });
chrome.storage.onChanged.addListener(render);
render();

// ---------- cloud sync ----------

const form = $('cloud');
async function renderCloud() {
  const { cloud, cloudLog: log } = await chrome.storage.local.get(['cloud', 'cloudLog']);
  $('cloudOff').disabled = !cloud;
  const status = $('cloudStatus');
  status.className = log?.error && cloud ? 'no' : 'hint';
  if (!cloud) status.textContent = 'Off.';
  else if (!log) status.textContent = 'On. Nothing uploaded yet.';
  else if (log.error) status.textContent = `Upload failed: ${log.error}.${log.retry ? ' Trying again in a few minutes.' : ' Check the bucket and key.'}`;
  else status.textContent = `On. Uploaded: ${new Date(log.at).toLocaleString()}`;
}
chrome.storage.local.get('cloud').then(({ cloud }) => {
  for (const name of ['bucket', 'region', 'keyId']) if (cloud) form.elements[name].value = cloud[name];
  $('cloudBox').open = !!cloud || location.hash === '#sync';
  $('openTab').hidden = location.hash === '#sync';
});
form.onsubmit = async e => {
  e.preventDefault();
  const cloud = Object.fromEntries([...new FormData(form)].map(([k, v]) => [k, v.trim()]));
  form.elements.secret.value = '';
  await chrome.storage.local.remove('cloudLog');
  await chrome.storage.local.set({ cloud });
  $('cloudStatus').textContent = 'Uploading...';
  await PrunCloud.upload();
};
$('cloudOff').onclick = async () => {
  await chrome.storage.local.remove(['cloud', 'cloudLog']);
  form.reset();
};
chrome.storage.onChanged.addListener(renderCloud);
renderCloud();
