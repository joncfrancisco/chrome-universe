// Saves the snapshot to Downloads/prun-snapshot-auto.json while you play, replacing the last copy.
// Soon after new data arrives, then at most every 5 minutes. Only reads extension storage; never talks to the game.
// If cloud sync is set up (cloud.js), the same snapshot also goes to your own bucket.
importScripts('cloud.js');
const KEY = 'snapshot';
const LOG = 'autosave'; // { at, updatedAt, id, pending, error }
const RETRY = 'cloud-retry';
const MINUTE = 60_000;

const read = async key => (await chrome.storage.local.get(key))[key];

async function schedule() {
  const snapshot = await read(KEY);
  const log = (await read(LOG)) ?? {};
  if (!Object.keys(snapshot?.sites ?? {}).length || snapshot.updatedAt === log.updatedAt) return;
  // Cancelled: Chrome is set to ask where to save each file. Don't keep opening dialogs; reloading the extension retries.
  if (log.error === 'USER_CANCELED' && !(await read('cloud'))) return;
  if (await chrome.alarms.get(LOG)) return;
  chrome.alarms.create(LOG, { when: Math.max(Date.now() + MINUTE, (log.at ?? 0) + 5 * MINUTE) });
}

function dataUrl(text) {
  let binary = '';
  for (const byte of new TextEncoder().encode(text)) binary += String.fromCharCode(byte);
  return 'data:application/json;base64,' + btoa(binary);
}

// Chrome's download pop-up is hidden only while our own file is written, so other downloads still show.
const showDownloads = enabled => chrome.downloads.setUiOptions({ enabled }).catch(() => {});

async function save() {
  const { replaceStores, ...snapshot } = (await read(KEY)) ?? {};
  if (!Object.keys(snapshot.sites ?? {}).length) return;
  upload();
  const log = (await read(LOG)) ?? {};
  if (log.error === 'USER_CANCELED') {
    return chrome.storage.local.set({ [LOG]: { ...log, at: Date.now(), updatedAt: snapshot.updatedAt } });
  }
  const next = { ...log, at: Date.now(), updatedAt: snapshot.updatedAt, error: null };
  await showDownloads(false);
  try {
    next.pending = await chrome.downloads.download({
      url: dataUrl(JSON.stringify({ ...snapshot, exportedAt: Date.now() })),
      filename: 'prun-snapshot-auto.json',
      conflictAction: 'overwrite',
      saveAs: false,
    });
  } catch (e) {
    next.error = String(e.message ?? e);
  }
  await chrome.storage.local.set({ [LOG]: next });
  if (!next.pending) return showDownloads(true);
  finish(next.pending);
  setTimeout(showDownloads, 10_000, true); // in case it never finishes
}

// Tries again later if the bucket could not be reached. A refused key is not retried; the popup shows it.
async function upload(options) {
  await PrunCloud.upload(options);
  if ((await read('cloudLog'))?.retry) chrome.alarms.create(RETRY, { delayInMinutes: 5 });
}

// Records the result and drops our entry from Chrome's download list (the file stays).
async function finish(id) {
  const log = await read(LOG);
  if (log?.pending !== id) return;
  const [item] = await chrome.downloads.search({ id });
  if (!item || item.state === 'in_progress') return;
  const ok = item.state === 'complete';
  await chrome.downloads.erase({ id });
  await showDownloads(true);
  await chrome.storage.local.set({
    [LOG]: { ...log, pending: null, id: ok ? id : log.id, error: ok ? null : item.error ?? 'stopped' },
  });
}

showDownloads(true); // in case the last run was cut off mid-save
chrome.storage.onChanged.addListener(changes => {
  if (changes[KEY]?.newValue) schedule();
});
chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name === LOG) save();
  if (alarm.name === RETRY) upload({ late: true });
});
chrome.downloads.onChanged.addListener(change => {
  if (change.state) finish(change.id);
});
// Catch up on anything not saved before Chrome closed.
chrome.runtime.onStartup.addListener(schedule);
chrome.runtime.onInstalled.addListener(async () => {
  await chrome.storage.local.set({ [LOG]: { ...(await read(LOG)), error: null, updatedAt: null } });
  schedule();
});
