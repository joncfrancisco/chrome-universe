// Keeps the snapshot in this browser's extension storage.
const KEY = 'snapshot';
let state;
let timer;
const waiting = [];

function receive({ type, data }) {
  if (!state) return void waiting.push({ type, data });
  try {
    if (!PrunLocal.apply(state, type, data)) return;
  } catch (e) {
    console.warn('[PrUn Local] unexpected data in', type, e);
    return;
  }
  timer ??= setTimeout(() => {
    timer = undefined;
    if (!chrome.runtime?.id) return; // the extension was updated; this old copy can't save any more
    chrome.storage.local.set({ [KEY]: state });
  }, 500);
}

window.addEventListener('message', e => {
  if (e.source === window && e.origin === location.origin && e.data?.source === 'prun-local') {
    receive(e.data);
  }
});

chrome.storage.local.get(KEY).then(saved => {
  state = saved[KEY] ?? PrunLocal.empty();
  waiting.splice(0).forEach(receive);
});

// Lets the popup check that an open game tab runs this copy of the extension. After an update, tabs that
// were already open keep a disconnected old copy, which can't answer.
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message === 'ping') reply('pong');
});

// "Clear" in the popup also has to reset the copy held here.
chrome.storage.onChanged.addListener(changes => {
  if (changes[KEY] && !changes[KEY].newValue) state = PrunLocal.empty();
});
