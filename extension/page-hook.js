// Runs in the game page. Listens to messages the game already receives.
// Never sends, changes or blocks anything: the game developers forbid automated
// server requests, so keep it that way.
(() => {
  const WANTED = /^(SITE_|STORAGE_|WORKFORCE_|PRODUCTION_|WAREHOUSE_|CONTRACTS_CONTRACTS?$|ACCOUNTING_(CASH_BALANCES|BOOKINGS)$|SHIP_(SHIPS|DATA|FLIGHT_FLIGHTS?|FLIGHT_FLIGHT_ENDED)$|COMEX_TRADER_ORDER(S|_ADDED|_UPDATED|_REMOVED)$)/;
  const QUICK = /"(SITE_|STORAGE_|WORKFORCE_|PRODUCTION_|WAREHOUSE_|CONTRACTS_CONTRACT|ACCOUNTING_CASH|ACCOUNTING_BOOKINGS|SHIP_|COMEX_TRADER_ORDER|USER_DATA)/;
  let companyContext;

  const post = (type, data) =>
    window.postMessage({ source: 'prun-local', type, data }, window.location.origin);

  // The game can switch to e.g. a government context; ignore data seen there.
  function inCompanyContext() {
    const current = window.location.hash.match(/context=([^&]*)/)?.[1];
    return !current || !companyContext || current === companyContext;
  }

  function handle(message) {
    if (!message?.messageType || !message.payload) return;
    if (message.messageType === 'ACTION_COMPLETED') return handle(message.payload.message);
    if (message.messageType === 'USER_DATA') {
      // Only the context id is used, and it stays in this page.
      companyContext = message.payload.contexts?.find(c => c.type === 'COMPANY')?.id;
      return;
    }
    if (WANTED.test(message.messageType) && inCompanyContext()) {
      post(message.messageType, message.payload);
    }
  }

  // Engine.IO packets are split by \x1e. "40" = connected, "42[...]" = event.
  function read(raw) {
    if (typeof raw !== 'string') return;
    for (const packet of raw.split('\x1e')) {
      if (packet.startsWith('40')) {
        post('CONNECTED', {});
      } else if (packet.startsWith('42') && QUICK.test(packet)) {
        try {
          const [name, message] = JSON.parse(packet.slice(packet.indexOf('[')));
          if (name === 'event') handle(message);
        } catch (e) {
          console.warn('[PrUn Local] could not read a message', e);
        }
      }
    }
  }

  window.WebSocket = new Proxy(window.WebSocket, {
    construct(target, args, newTarget) {
      const ws = Reflect.construct(target, args, newTarget);
      ws.addEventListener('message', e => read(e.data));
      return ws;
    },
  });

  // Socket.IO may start over HTTP polling before it upgrades to a WebSocket.
  window.XMLHttpRequest = new Proxy(window.XMLHttpRequest, {
    construct(target, args, newTarget) {
      const xhr = Reflect.construct(target, args, newTarget);
      xhr.addEventListener('load', () => {
        const isText = xhr.responseType === '' || xhr.responseType === 'text';
        if (isText && /[?&]EIO=/.test(xhr.responseURL)) read(xhr.responseText);
      });
      return xhr;
    },
  });
})();
