// Linked trading tiles. Off unless turned on in the popup.
//
// Clicking a material row in a docked `CX <exchange>` tile switches the docked CXPC, CXOB and CXPO tiles
// to that material. Clicking a row in a docked CXL tile switches the docked CX tile to that exchange.
//
// Tiles are switched the way you would by hand: gear, type the command, submit. Nothing here touches the
// game's connection, and nothing runs without a real click (no page load, timer or hover triggers).
// It never fills in or submits an order.
//
// The switching steps are adapted from Refined PrUn (MIT), see THIRD_PARTY_NOTICES.md.
(() => {
  const SETTING = 'linkTiles';
  const EXCHANGES = 'AI1|CI1|CI2|IC1|NC1|NC2';
  const TICKER = new RegExp(`^[A-Z0-9]{1,4}\\.(?:${EXCHANGES})$`);
  const EXCHANGE = new RegExp(`(?<![A-Z0-9.])(?:${EXCHANGES})(?![A-Z0-9])`, 'g');
  const FOLLOWERS = ['CXPC', 'CXOB', 'CXPO'];

  // The game's class names look like "TileFrame__cmd___AbC123". The last part changes between releases.
  const cls = name => `[class*="${name}___"]`;
  const FRAME = cls('TileFrame__frame');
  // These already do something in the game when clicked, so leave them alone.
  const OWN_ACTION = `button, a, input, select, textarea, label, ${cls('Button__btn')}, ${cls('Link__link')}, ${cls('MaterialIcon__container')}`;
  const ROW_LIMIT = `tbody, thead, table, ${cls('TileFrame__body')}, ${FRAME}`;

  let enabled = false;
  chrome.storage.local.get(SETTING).then(x => (enabled = x[SETTING] === true));
  chrome.storage.onChanged.addListener(changes => {
    if (changes[SETTING]) enabled = changes[SETTING].newValue === true;
  });

  // ---------- reading the page ----------

  const commandOf = frame => frame.querySelector(cls('TileFrame__cmd'))?.textContent.trim().toUpperCase() ?? '';
  const isDocked = frame => !frame.closest(cls('Window__window')) && !frame.closest(cls('Window__body'));
  const isShown = frame => frame.isConnected && frame.getClientRects().length > 0;

  function dockedTiles(name) {
    return [...document.querySelectorAll(FRAME)].filter(
      x => commandOf(x).split(/\s+/)[0] === name && isDocked(x) && isShown(x),
    );
  }

  // Every piece of text in an element, plus whole elements in case the page splits "AL.AI1" into parts.
  function texts(root) {
    const found = [root, ...root.querySelectorAll('*')].map(x => x.textContent.trim());
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) found.push(walker.currentNode.data.trim());
    return found;
  }

  const tickersIn = root => new Set(texts(root).filter(x => TICKER.test(x)));
  function exchangesIn(root) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const found = new Set();
    while (walker.nextNode()) for (const [code] of walker.currentNode.data.matchAll(EXCHANGE)) found.add(code);
    return found;
  }

  // Climbs from the clicked spot to the nearest element naming exactly one match, without leaving the row.
  function rowValue(target, find) {
    for (let x = target; x && !x.matches(ROW_LIMIT); x = x.parentElement) {
      const found = find(x);
      if (found.size) return found.size === 1 ? [...found][0] : undefined;
    }
  }

  const hasTypedOrder = frame => [...frame.querySelectorAll('input, textarea')].some(
    x => !['hidden', 'checkbox', 'radio', 'button', 'submit'].includes(x.type) && x.value.trim() !== '',
  );

  // ---------- switching a tile ----------

  function waitFor(root, find, ms = 3000) {
    return new Promise(resolve => {
      const check = () => {
        const x = find();
        if (x) done(x);
      };
      const observer = new MutationObserver(check);
      const timeout = setTimeout(() => done(undefined), ms);
      function done(x) {
        observer.disconnect();
        clearTimeout(timeout);
        resolve(x);
      }
      observer.observe(root, { childList: true, subtree: true, characterData: true });
      check();
    });
  }

  async function press(element) {
    for (const [Type, name] of [
      [PointerEvent, 'pointerdown'], [MouseEvent, 'mousedown'],
      [PointerEvent, 'pointerup'], [MouseEvent, 'mouseup'], [MouseEvent, 'click'],
    ]) {
      element.dispatchEvent(new Type(name, { bubbles: true, cancelable: true }));
      if (name === 'mousedown') await new Promise(r => setTimeout(r));
    }
  }

  // Content scripts see the browser's own `value` property, not React's override, so React notices the change.
  function type(input, value) {
    input.value = value;
    input.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: true }));
    input.dispatchEvent(new Event('change', { bubbles: true, cancelable: true }));
  }

  async function switchTile(frame, command) {
    const tile = frame.closest(cls('Tile__tile')) ?? frame.parentElement;
    const gear = [...frame.querySelectorAll(cls('TileControls__control'))].find(x => x.textContent.trim() === ':');
    if (!gear) return false;
    await press(gear);
    const input = await waitFor(tile, () => tile.querySelector(`input${cls('PanelSelector__input')}`));
    if (!input?.form || !tile.isConnected) return false;
    type(input, command);
    input.form.requestSubmit();
    return !!(await waitFor(tile, () => [...tile.querySelectorAll(FRAME)].some(x => commandOf(x) === command)));
  }

  // ---------- notices ----------

  let notice;
  function show(text) {
    notice?.remove();
    const box = Object.assign(document.createElement('div'), { textContent: text, id: 'prun-local-notice' });
    box.setAttribute('role', 'status');
    box.style.cssText =
      'position:fixed;bottom:32px;left:50%;transform:translateX(-50%);z-index:99999;padding:6px 12px;' +
      'background:#222;color:#f7a600;border:1px solid #555;font:12px/1.4 sans-serif;pointer-events:none';
    document.body.append(box);
    notice = box;
    setTimeout(() => box.remove(), 5000);
  }

  // ---------- clicks ----------

  let latest = 0;
  let queue = Promise.resolve();

  // One tile at a time. A newer click replaces whatever an older one had not started yet.
  function link(names, parameter) {
    // After an extension update, this old copy no longer hears about setting changes, so it must not act.
    if (!chrome.runtime?.id) return show('PrUn Local was updated. Reload APEX to link tiles again.');
    const id = ++latest;
    queue = queue
      .then(async () => {
        const problems = [];
        for (const name of names) {
          const command = `${name} ${parameter}`;
          for (const frame of dockedTiles(name)) {
            if (id !== latest || !enabled) return;
            if (!isShown(frame) || commandOf(frame) === command) continue;
            if (name === 'CXPO' && hasTypedOrder(frame)) {
              problems.push('CXPO not switched: it has an order typed in.');
            } else if (!(await switchTile(frame, command))) {
              problems.push(`${name} did not switch to ${parameter}.`);
            }
          }
        }
        if (problems.length) show(problems.join(' '));
      })
      .catch(e => console.warn('[PrUn Local] could not link tiles', e));
  }

  document.addEventListener(
    'click',
    e => {
      if (!enabled || !e.isTrusted || e.button !== 0 || !(e.target instanceof Element)) return;
      if (e.target.closest(OWN_ACTION)) return;
      const frame = e.target.closest(FRAME);
      if (!frame || !isDocked(frame)) return;
      const name = commandOf(frame).split(/\s+/)[0];
      if (name === 'CX') {
        const ticker = rowValue(e.target, tickersIn);
        if (ticker) link(FOLLOWERS, ticker);
      } else if (name === 'CXL') {
        const exchange = rowValue(e.target, exchangesIn);
        if (exchange) link(['CX'], exchange);
      }
    },
    true,
  );
})();
