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
  if (!sites.length) {
    box.append(el('p', 'No base data yet. Open or reload APEX with this extension enabled.'));
    return;
  }
  // Production and workforce only load when their screens are opened, so they can predate this visit.
  const mark = have => (have ? (have === 'old' ? ['old', 'no'] : ['saved', 'ok']) : ['missing', 'no']);
  // Snapshots from before 0.5.1 have no session time. The site list is a poor stand-in: building resends it.
  const visit = s.loadedAt.session ?? s.loadedAt.sites;
  const age = at => at && (at < visit ? 'old' : true);
  const stores = Object.values(s.stores);
  const table = document.createElement('table');
  table.append(row('th', ['Base', 'Stock', 'Production', 'Workforce']));
  let missing = false;
  for (const site of sites) {
    const id = site.siteId;
    const have = [stores.some(x => x.addressableId === id), age(s.loadedAt.production[id]), age(s.loadedAt.workforces[id])];
    missing ||= have.some(x => x !== true);
    table.append(row('td', [PrunLocal.planetName(site), ...have.map(mark)]));
  }
  const contracts = age(s.loadedAt.contracts);
  const count = Object.keys(s.contracts ?? {}).length;
  box.append(table, contracts
    ? el('p', `Contracts: ${count} open or active${contracts === 'old' ? ', from an earlier visit' : ''}`)
    : el('p', 'Contracts: not loaded yet. Reload APEX, or open CONTS in the game.'));
  box.append(el('p', `Last update: ${new Date(s.updatedAt).toLocaleString()}`));
  if (autosave?.error === 'USER_CANCELED') {
    box.append(el('p', 'Auto-save is off because a save was cancelled. In Chrome settings > Downloads, turn off "Ask where to save each file", then reload this extension.', 'no'));
  } else if (autosave?.error) box.append(el('p', `Auto-save failed: ${autosave.error}`, 'no'));
  else if (autosave?.id) box.append(el('p', `Auto-saved: ${new Date(autosave.at).toLocaleString()}`));
  else box.append(el('p', 'Auto-save: waiting for the first save.'));
  if (missing) box.append(el('p', "For anything missing or old, open that base's production or workforce screen in the game.", 'no'));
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
