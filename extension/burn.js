// Days of supplies left per base. The same calculation as `burn` in prun.py: change both together.
globalThis.PrunBurn = (() => {
  const DAY = 86_400_000;
  const add = (map, ticker, n) => (map[ticker] = (map[ticker] ?? 0) + n);
  const millis = order => order.duration?.millis;

  // Estimates stock at `now` by playing the production queues forward from `start`. See `project` in prun.py.
  function project(lines, workers, stock, start, now) {
    const have = { ...stock };
    const state = lines.map(line => ({
      slots: line.capacity,
      // Halted orders keep their slot but never finish. Orders due before `start` are already in stock.
      running: line.orders
        .filter(o => o.started)
        .map(o => [o.halted ? Infinity : o.completion?.timestamp || Infinity, o])
        .filter(([end]) => end > start),
      queue: line.orders.filter(o => millis(o) && !o.started),
    }));
    for (let t = start; ; ) {
      for (const line of state) {
        while (line.queue.length && line.running.length < line.slots) {
          const order = line.queue[0];
          if (order.inputs.some(x => (have[x.material.ticker] ?? 0) < x.amount)) break;
          for (const x of order.inputs) add(have, x.material.ticker, -x.amount);
          line.queue.shift();
          if (order.recurring) line.queue.push(order);
          line.running.push([t + millis(order), order]);
        }
      }
      const end = Math.min(now, ...state.flatMap(line => line.running.map(([e]) => e)));
      for (const [ticker, perDay] of Object.entries(workers)) {
        have[ticker] = Math.max(0, (have[ticker] ?? 0) - (perDay * (end - t)) / DAY);
      }
      t = end;
      for (const line of state) {
        for (const [e, order] of line.running) {
          if (e <= t) for (const x of order.outputs) add(have, x.material.ticker, x.amount);
        }
        line.running = line.running.filter(([e]) => e > t);
      }
      if (t >= now) return have;
    }
  }

  const placeOf = address => address?.lines?.find(x => x.type === 'PLANET' || x.type === 'STATION')?.entity;

  // Where each ship is, or where it is going and when it lands. A flight that is past its arrival has landed.
  function fleet(s, now) {
    return Object.values(s.ships ?? {}).map(ship => {
      const flight = s.flights?.[ship.flightId];
      const flying = flight ? flight.arrival.timestamp > now : !!ship.flightId;
      const cargo = {};
      for (const { quantity: q } of s.stores[ship.idShipStore]?.items ?? []) if (q) add(cargo, q.material.ticker, q.amount);
      return {
        name: ship.name || ship.registration,
        flying,
        place: placeOf(flight?.destination ?? ship.address), // undefined if unknown
        arrival: flying ? flight?.arrival.timestamp : undefined,
        cargo,
      };
    });
  }

  // Cargo on your ships at this base or flying to it: [[days from now, { ticker: amount }]], soonest first.
  function incoming(s, siteId, now) {
    const here = placeOf(s.sites[siteId]?.address)?.naturalId;
    return fleet(s, now)
      .filter(x => here && x.place?.naturalId === here && (!x.flying || x.arrival))
      .map(x => [x.flying ? (x.arrival - now) / DAY : 0, x.cargo])
      .sort((a, b) => a[0] - b[0]);
  }

  // [{ ticker, perDay, have, days, coming }], soonest to run out first. `coming` is [[days from now, amount]].
  // `days` counts a delivery only if it lands before the stock runs out.
  function base(s, siteId, now) {
    const net = {};
    const workers = {};
    const have = {};
    for (const store of Object.values(s.stores)) {
      if (store.addressableId !== siteId) continue;
      for (const { quantity: q } of store.items ?? []) if (q) add(have, q.material.ticker, q.amount);
    }
    const all = Object.values(s.production);
    const lines = all.filter(x => x.siteId === siteId);
    const recurring = all.some(x => x.orders.some(o => o.recurring));
    for (const line of lines) {
      // The queue shows what the line will keep doing; if it is empty, use what is running now.
      let orders = line.orders.filter(o => !o.started && (o.recurring || !recurring));
      if (!orders.length) orders = line.orders.filter(o => o.started && !o.halted);
      orders = orders.filter(millis);
      const days = orders.reduce((sum, o) => sum + millis(o), 0) / DAY;
      for (const o of orders) {
        for (const x of o.inputs) add(net, x.material.ticker, (-x.amount * line.capacity) / days);
        for (const x of o.outputs) add(net, x.material.ticker, (x.amount * line.capacity) / days);
      }
    }
    for (const tier of s.workforces[siteId] ?? []) {
      if (tier.population <= 1 || tier.capacity === 0) continue;
      for (const need of tier.needs) {
        const { ticker } = need.material;
        add(net, ticker, -need.unitsPerInterval);
        add(workers, ticker, need.unitsPerInterval);
        add(have, ticker, need.remainingAllocation || 0);
      }
    }
    // An old queue can't be lined up with newer stock, so then only worker use is estimated.
    const old = (s.loadedAt.production[siteId] ?? 0) < (s.loadedAt.session || s.loadedAt.sites || 0);
    const est = project(old ? [] : lines, workers, have, s.updatedAt, now);
    const deliveries = incoming(s, siteId, now);
    return Object.entries(net)
      .filter(([, n]) => n < -0.01)
      .map(([ticker, n]) => {
        const have = est[ticker] ?? 0;
        const coming = deliveries.filter(([, cargo]) => cargo[ticker]).map(([at, cargo]) => [at, cargo[ticker]]);
        let days = have / -n;
        for (const [at, amount] of coming) if (at <= days) days += amount / -n;
        return { ticker, perDay: -n, have, days, coming };
      })
      .sort((a, b) => a.days - b.days);
  }

  return { base, fleet };
})();
