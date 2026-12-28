// Turns game messages into one snapshot of your company. No browser APIs, so it is testable.
globalThis.PrunLocal = (() => {
  const empty = () => ({
    format: 'prun-local',
    version: 1,
    updatedAt: null,
    sites: {}, // by siteId
    stores: {}, // by store id
    warehouses: {}, // by warehouseId
    workforces: {}, // by siteId
    production: {}, // by production line id
    contracts: {}, // by contract id, open and active ones only
    cash: {}, // amount by currency; never the transactions behind it
    ships: {}, // by ship id
    flights: {}, // by flight id, current ones only
    orders: {}, // your open exchange orders, by order id
    loadedAt: { session: null, sites: null, stores: null, contracts: null, cash: null, ships: null, flights: null, orders: null, workforces: {}, production: {} },
  });

  const byId = (items, key) => Object.fromEntries(items.map(x => [x[key], x]));
  // buildOptions is a large catalogue of every building, not your data.
  const slim = ({ buildOptions, ...site }) => site;

  // Contracts involve other players, so keep only what is needed to judge a deal. Finished ones are dropped.
  const LIVE = ['OPEN', 'CLOSED', 'PARTIALLY_FULFILLED', 'DEADLINE_EXCEEDED']; // CLOSED = accepted by both sides
  const pick = (from, keys) => Object.fromEntries(keys.filter(k => from[k] != null).map(k => [k, from[k]]));
  const slimContract = c => ({
    ...pick(c, ['id', 'localId', 'date', 'party', 'status', 'name', 'contractType', 'dueDate', 'extensionDeadline']),
    preamble: c.preamble ?? null, // null = the game sent none; missing = saved before 0.9.2
    partner: pick(c.partner ?? {}, ['name', 'code', 'countryCode']),
    conditions: (c.conditions ?? []).map(x =>
      pick(x, ['id', 'index', 'type', 'party', 'status', 'dependencies', 'deadline', 'deadlineDuration', 'quantity', 'pickedUp',
        'amount', 'weight', 'volume', 'address', 'destination', 'reputationChange', 'interest', 'repayment', 'total'])),
  });

  // Addresses also carry orbits, which are not needed.
  const slimAddress = a => a && { lines: a.lines.filter(x => x.entity).map(x => ({ type: x.type, entity: pick(x.entity, ['naturalId', 'name']) })) };
  const slimShip = x => ({
    ...pick(x, ['id', 'name', 'registration', 'flightId', 'condition', 'idShipStore', 'idStlFuelStore', 'idFtlFuelStore']),
    address: slimAddress(x.address),
  });
  const slimFlight = x => ({
    ...pick(x, ['id', 'shipId', 'departure', 'arrival']),
    origin: slimAddress(x.origin),
    destination: slimAddress(x.destination),
  });
  // `amount` is what is still open. Who you traded with is not kept.
  function putOrder(s, d) {
    const order = { ...s.orders[d.id], ...pick(d, ['id', 'type', 'amount', 'initialAmount', 'limit', 'status', 'created']) };
    if (d.exchange) order.exchange = d.exchange.code;
    if (d.material) order.ticker = d.material.ticker;
    if (order.status === 'FILLED') delete s.orders[d.id];
    else s.orders[d.id] = order;
  }

  function dropLines(s, keep) {
    for (const [id, line] of Object.entries(s.production)) if (!keep(line)) delete s.production[id];
  }

  function editOrders(s, lineId, edit) {
    const line = s.production[lineId];
    if (line) line.orders = edit(line.orders ?? []);
  }

  function editPlatforms(s, siteId, edit) {
    const site = s.sites[siteId];
    if (site) site.platforms = edit(site.platforms ?? []);
  }

  const handlers = {
    CONNECTED(s, d, now) {
      s.replaceStores = true;
      // Changes made while disconnected are missed, so anything loaded before this may be out of date.
      s.loadedAt.session = now;
    },
    SITE_SITES(s, d) {
      s.sites = byId(d.sites.map(slim), 'siteId');
      dropLines(s, line => s.sites[line.siteId]);
      for (const map of [s.workforces, s.loadedAt.workforces, s.loadedAt.production]) {
        for (const id of Object.keys(map)) if (!s.sites[id]) delete map[id];
      }
      s.loadedAt.sites = s.updatedAt;
    },
    SITE_SITE(s, d) {
      s.sites[d.siteId] = slim(d);
    },
    SITE_PLATFORM_BUILT(s, d) {
      editPlatforms(s, d.siteId, all => [...all.filter(x => x.id !== d.id), d]);
    },
    SITE_PLATFORM_UPDATED(s, d) {
      editPlatforms(s, d.siteId, all => all.map(x => (x.id === d.id ? { ...x, ...d } : x)));
    },
    SITE_PLATFORM_REMOVED(s, d) {
      editPlatforms(s, d.siteId, all => all.filter(x => x.id !== d.platformId));
    },
    STORAGE_STORAGES(s, d) {
      // The first list after connecting is the full one; later ones may be partial.
      const stores = byId(d.stores, 'id');
      s.stores = s.replaceStores ? stores : { ...s.stores, ...stores };
      delete s.replaceStores;
      s.loadedAt.stores = s.updatedAt;
    },
    STORAGE_CHANGE(s, d) {
      Object.assign(s.stores, byId(d.stores, 'id'));
      s.loadedAt.stores = s.updatedAt;
    },
    STORAGE_REMOVED(s, d) {
      for (const id of d.storeIds) delete s.stores[id];
    },
    WAREHOUSE_STORAGES(s, d) {
      s.warehouses = byId(d.storages, 'warehouseId');
    },
    WAREHOUSE_STORAGE(s, d) {
      s.warehouses[d.warehouseId] = d;
    },
    WAREHOUSE_STORAGE_REMOVED(s, d) {
      delete s.warehouses[d.warehouseId];
    },
    CONTRACTS_CONTRACTS(s, d) {
      s.contracts = byId(d.contracts.filter(c => LIVE.includes(c.status)).map(slimContract), 'id');
      s.loadedAt.contracts = s.updatedAt;
    },
    CONTRACTS_CONTRACT(s, d) {
      s.contracts ??= {}; // snapshots from before 0.6
      if (LIVE.includes(d.status)) s.contracts[d.id] = slimContract(d);
      else delete s.contracts[d.id];
    },
    ACCOUNTING_CASH_BALANCES(s, d) {
      s.cash = Object.fromEntries(d.currencyAccounts.map(x => [x.currencyBalance.currency, x.currencyBalance.amount]));
      s.loadedAt.cash = s.updatedAt;
    },
    // Sent when money moves. Only the new balance is kept. Without a full list first, it would be incomplete.
    ACCOUNTING_BOOKINGS(s, d) {
      if (!s.loadedAt.cash) return;
      for (const x of d.items) {
        if (x.accountCategory === 'LIQUID_ASSETS' || x.accountType === 1800) s.cash[x.balance.currency] = x.balance.amount;
      }
    },
    SHIP_SHIPS(s, d) {
      s.ships = byId(d.ships.map(slimShip), 'id');
      s.loadedAt.ships = s.updatedAt;
    },
    SHIP_DATA(s, d) {
      (s.ships ??= {})[d.id] = slimShip(d);
    },
    SHIP_FLIGHT_FLIGHTS(s, d) {
      s.flights = byId(d.flights.map(slimFlight), 'id');
      s.loadedAt.flights = s.updatedAt;
    },
    SHIP_FLIGHT_FLIGHT(s, d) {
      (s.flights ??= {})[d.id] = slimFlight(d);
    },
    SHIP_FLIGHT_FLIGHT_ENDED(s, d) {
      delete s.flights?.[d.id];
    },
    COMEX_TRADER_ORDERS(s, d) {
      s.orders = {};
      for (const x of d.orders) putOrder(s, x);
      s.loadedAt.orders = s.updatedAt;
    },
    COMEX_TRADER_ORDER_ADDED(s, d) {
      s.orders ??= {};
      putOrder(s, d);
    },
    COMEX_TRADER_ORDER_UPDATED(s, d) {
      if (s.orders?.[d.id]) putOrder(s, d);
    },
    COMEX_TRADER_ORDER_REMOVED(s, d) {
      delete s.orders?.[d.orderId];
    },
    WORKFORCE_WORKFORCES(s, d) {
      s.workforces[d.siteId] = d.workforces;
      s.loadedAt.workforces[d.siteId] = s.updatedAt;
    },
    WORKFORCE_WORKFORCES_UPDATED(s, d) {
      handlers.WORKFORCE_WORKFORCES(s, d);
    },
    PRODUCTION_PRODUCTION_LINES(s, d) {
      s.production = byId(d.productionLines, 'id');
      for (const id of Object.keys(s.sites)) s.loadedAt.production[id] = s.updatedAt;
      for (const line of d.productionLines) s.loadedAt.production[line.siteId] = s.updatedAt;
    },
    PRODUCTION_SITE_PRODUCTION_LINES(s, d) {
      dropLines(s, line => line.siteId !== d.siteId);
      Object.assign(s.production, byId(d.productionLines, 'id'));
      s.loadedAt.production[d.siteId] = s.updatedAt;
    },
    PRODUCTION_PRODUCTION_LINE(s, d) {
      s.production[d.id] = d;
    },
    PRODUCTION_PRODUCTION_LINE_ADDED(s, d) {
      s.production[d.id] = d;
    },
    PRODUCTION_PRODUCTION_LINE_UPDATED(s, d) {
      if (s.production[d.id]) s.production[d.id] = { ...s.production[d.id], ...d };
    },
    PRODUCTION_PRODUCTION_LINE_REMOVED(s, d) {
      delete s.production[d.productionLineId];
    },
    PRODUCTION_ORDER_ADDED(s, d) {
      editOrders(s, d.productionLineId, all => [...all.filter(x => x.id !== d.id), d]);
    },
    PRODUCTION_ORDER_UPDATED(s, d) {
      editOrders(s, d.productionLineId, all => all.map(x => (x.id === d.id ? { ...x, ...d } : x)));
    },
    PRODUCTION_ORDER_REMOVED(s, d) {
      editOrders(s, d.productionLineId, all => all.filter(x => x.id !== d.orderId));
    },
  };

  // Returns true if the message was used.
  function apply(state, type, data, now = Date.now()) {
    if (!Object.hasOwn(handlers, type)) return false;
    if (type !== 'CONNECTED') state.updatedAt = now;
    handlers[type](state, data, now);
    return true;
  }

  const planet = site => site.address?.lines?.find(l => l.type === 'PLANET')?.entity;

  function planetName(site) {
    const e = planet(site);
    if (!e) return site.siteId;
    return e.name && e.name !== e.naturalId ? `${e.name} (${e.naturalId})` : e.naturalId;
  }

  // The tiles that make the game load everything the snapshot needs, and whether it has. State is 'ok', 'old' or 'missing'.
  // Old = loaded before the game last connected, so changes may have been missed.
  function buffers(s) {
    // Snapshots from before 0.5.1 have no session time. The site list is a poor stand-in: building resends it.
    const visit = s.loadedAt.session ?? s.loadedAt.sites;
    const state = at => (!at ? 'missing' : at < visit ? 'old' : 'ok');
    const bases = Object.values(s.sites).map(site => ({
      command: `BS ${planet(site)?.naturalId ?? site.siteId}`,
      name: planetName(site),
      parts: {
        production: state(s.loadedAt.production[site.siteId]),
        workforce: state(s.loadedAt.workforces[site.siteId]),
        stock: Object.values(s.stores).some(x => x.addressableId === site.siteId) ? 'ok' : 'missing',
      },
    }));
    return [
      ...bases,
      { command: 'CXOS', name: 'Exchange orders', parts: { orders: state(s.loadedAt.orders) } },
      { command: 'FLT', name: 'Ships', parts: { ships: state(s.loadedAt.ships), flights: state(s.loadedAt.flights) } },
      { command: 'FINLA', name: 'Your cash', parts: { cash: state(s.loadedAt.cash) } },
      { command: 'CONTS', name: 'Contracts', parts: { contracts: state(s.loadedAt.contracts) } },
    ];
  }

  // Everything the company owns, small enough to keep for every day. Same as `summary` in prun.py: change both together.
  // Cash includes money held in buy orders. Goods include those in sell orders and inside running production.
  function summary(s) {
    if (!s.loadedAt.cash) return null;
    const [cash, goods, buildings] = [{ ...s.cash }, {}, {}];
    const add = (map, key, n) => (map[key] = (map[key] ?? 0) + n);
    for (const store of Object.values(s.stores)) {
      if (['CONSTRUCTION_STORE', 'UPKEEP_STORE'].includes(store.type)) continue; // given to a planet project or its upkeep
      for (const { quantity: q } of store.items ?? []) if (q) add(goods, q.material.ticker, q.amount);
    }
    for (const x of Object.values(s.orders ?? {})) {
      if (x.type === 'BUYING') add(cash, x.limit.currency, x.amount * x.limit.amount);
      else add(goods, x.ticker, x.amount);
    }
    for (const line of Object.values(s.production)) {
      for (const o of line.orders) if (o.started) for (const x of o.inputs) add(goods, x.material.ticker, x.amount);
    }
    for (const site of Object.values(s.sites)) for (const p of site.platforms ?? []) add(buildings, p.module.reactorTicker, 1);
    const { orders, session } = s.loadedAt;
    return { at: s.updatedAt, cash, goods, buildings, orders: !!orders && orders >= (session ?? 0) };
  }

  return { empty, apply, planetName, buffers, summary };
})();
