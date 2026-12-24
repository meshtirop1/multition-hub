/* The farm on the Agriculture page. A tractor works its field lane by lane, a drone looks for dry patches in the maize. */
(() => {
  const kit = window.multitionScene;
  if (!kit) return;
  const {
    WIDE, FLAT, TALL, TAU, view, seeded, shade, box, disc, sheet, grain, stand, shadowOf, tree, onGround, upright, boxShadow, solid,
    drawPerson, strollers, route, cottage, drawAnimal, PICKUP, pickup, spot, clouds, start,
  } = kit;
  const DEEP = 612;
  const LANES = 9;
  const LANE = 28;
  const FIELD = { x: 66, y: 34, w: 400, h: LANES * LANE };
  const MAIZE = { x: 604, y: 40, w: 300, h: 250 };
  const PATCH = { x: 752, y: 172, w: 56, h: 40 };
  const TRACK = 344;
  const PADDOCK = { x: 34, y: 400, w: 356, h: 186 };
  const BEDS = { x: 772, y: 408, w: 470, rows: 7, step: 26 };
  const SPRINKLERS = [[862, 473], [1010, 525], [1160, 447]];
  const TRACTOR = { length: 42, width: 24, height: 27 };
  const PLOUGH = { length: 18, width: 28, height: 6 };
  const HITCH = 31; // From the middle of the tractor to the plough.

  /* What happens ---------------------------------------------------------------- */
  // Every other lane first, because a tractor cannot turn into the lane beside it.
  const ORDER = [0, 2, 4, 6, 8, 5, 7, 3, 1];
  const laneY = (lane) => FIELD.y + (lane + 0.5) * LANE;
  const fieldRoute = (round) => {
    const order = round % 2 ? ORDER.map((lane) => LANES - 1 - lane) : ORDER;
    const next = laneY(round % 2 ? ORDER[0] : LANES - 1 - ORDER[0]);
    const corners = [];
    const lanes = order.map((lane, i) => {
      const right = (i + round) % 2 === 0;
      const [from, to] = right ? [FIELD.x, FIELD.x + FIELD.w] : [FIELD.x + FIELD.w, FIELD.x];
      const y = laneY(lane);
      const after = i + 1 < order.length ? laneY(order[i + 1]) : next;
      const down = Math.sign(after - y);
      const bend = Math.min(26, Math.abs(after - y) / 2);
      corners.push([from, y]);
      const out = right ? 1 : -1;
      for (let k = 0; k <= 8; k += 1) { const a = (k / 8) * (Math.PI / 2); corners.push([to + out * Math.sin(a) * bend, y + down * (1 - Math.cos(a)) * bend]); }
      for (let k = 0; k < 8; k += 1) { const a = (k / 8) * (Math.PI / 2); corners.push([to + out * Math.cos(a) * bend, after - down * (1 - Math.sin(a)) * bend]); }
      return { lane, right };
    });
    corners.push([lanes[lanes.length - 1].right ? FIELD.x + FIELD.w : FIELD.x, next]);
    const way = route(corners, { smooth: false });
    let from = 0;
    way.points.forEach(([x, y], i) => {
      const lane = lanes[Math.floor(i / 18)];
      if (i % 18 === 0 && lane) { lane.from = from; lane.y = y; }
      if (i + 1 < way.points.length) from += Math.hypot(way.points[i + 1][0] - x, way.points[i + 1][1] - y);
    });
    return { ...way, lanes };
  };

  const create = (small) => {
    const random = seeded(Math.floor(Math.random() * 1e9));
    const flight = route([[640, 70], [860, 70], [880, 100], [860, 130], [650, 130], [630, 160], [650, 190], [860, 190], [880, 225], [850, 255], [650, 255], [560, 200], [580, 100]], { closed: true });
    const cows = strollers(random, small ? 5 : 8, (i) => [PADDOCK.x + 24 + (i % 4) * 84, PADDOCK.y + 34 + Math.floor(i / 4) * 78, 56, 54], (i) => ({ speed: 7, size: i % 5 === 4 ? 0.62 : 1, coat: i % 4 }));
    const hens = strollers(random, 9, [436, 506, 262, 72], () => ({ speed: 16 }));
    const people = strollers(random, small ? 4 : 6, (i) => [BEDS.x + 10 + (i % 2) * 235, BEDS.y + (i + 0.5) * BEDS.step - 2, 215, 4], (i) => ({ speed: 11, hat: i % 3 !== 1, hoe: i % 2 === 0 }));
    const farmer = strollers(random, 1, [560, 480, 120, 22], () => ({ speed: 12, hat: true }));
    const state = {
      time: 0, round: 0, way: fieldRoute(0), along: 60, speed: 24, flight, flown: 0, seen: 0, cows: cows.all, hens: hens.all, people: people.all, farmer: farmer.all,
      egrets: Array.from({ length: 9 }, (_, i) => ({ x: 60 + i * 9, y: 60, z: 0, from: null, part: 1, side: (random() - 0.5) * 26, back: 62 + i * 13, look: random(), faces: 1 })),
      truck: { x: -80, right: true, rest: 6 },
      step(dt) {
        state.time += dt;
        const { heading } = state.way.at(state.along);
        const turning = Math.abs(Math.sin(heading)) > 0.05;
        state.speed += ((turning ? 19 : 27) - state.speed) * Math.min(1, dt * 1.5);
        state.along += state.speed * dt;
        if (state.along >= state.way.length) { state.along -= state.way.length; state.round += 1; state.way = fieldRoute(state.round); }
        state.flown += 38 * dt;
        const drone = flight.at(state.flown);
        const near = Math.hypot(drone.x - PATCH.x, drone.y - PATCH.y) < 78;
        state.seen = Math.max(0, Math.min(1, state.seen + (near ? dt * 1.6 : -dt * 0.09)));
        for (const one of [cows, hens, people, farmer]) one.step(dt);
        // White egrets look for insects in the fresh soil and fly after the plough.
        for (const bird of state.egrets) {
          if (bird.part < 1) {
            bird.part = Math.min(1, bird.part + dt / bird.long);
            const ease = bird.part * bird.part * (3 - 2 * bird.part);
            bird.x = bird.from[0] + (bird.to[0] - bird.from[0]) * ease;
            bird.y = bird.from[1] + (bird.to[1] - bird.from[1]) * ease;
            bird.z = Math.sin(Math.PI * bird.part) * bird.high;
            continue;
          }
          bird.z = 0;
          const place = state.way.at(Math.max(0, state.along - bird.back));
          const to = [place.x - Math.sin(place.heading) * bird.side, place.y + Math.cos(place.heading) * bird.side];
          const far = Math.hypot(to[0] - bird.x, to[1] - bird.y);
          if (far > 34 + bird.look * 26) Object.assign(bird, { from: [bird.x, bird.y], to, part: 0, long: 0.5 + far / 90, high: 8 + far * 0.2, faces: Math.sign(to[0] - bird.x) || 1 });
        }
        const { truck } = state;
        truck.rest -= dt;
        if (truck.rest <= 0) truck.x += (truck.right ? 62 : -62) * dt;
        if (truck.x > WIDE + 90 || truck.x < -90) { truck.right = truck.x < 0; truck.x = truck.right ? -80 : WIDE + 80; truck.rest = 9 + random() * 10; }
      },
    };
    return state;
  };
  const truckPose = ({ truck }) => ({ x: truck.x, y: TRACK + (truck.right ? -9 : 9), heading: truck.right ? 0 : Math.PI });

  /* The land --------------------------------------------------------------------- */
  let soils = [];
  const paintSoils = (random) => {
    // Three looks of the same field: stubble, fresh furrows, and young plants.
    soils = ['#b79a5c', '#6a4a30', '#7a5a3b'].map((colour, kind) => {
      const picture = sheet(FIELD.w * view.scale, FIELD.h * FLAT * view.scale);
      const c = picture.getContext('2d');
      c.scale(view.scale, view.scale * FLAT);
      c.fillStyle = colour; c.fillRect(0, 0, FIELD.w, FIELD.h);
      for (let y = 0; y < FIELD.h; y += 3.5) {
        const furrow = kind === 1 ? [0.62, 1.16] : kind === 2 ? [0.82, 1.06] : [0.86, 1.12];
        c.fillStyle = shade(colour, furrow[0]); c.fillRect(0, y, FIELD.w, 1.3);
        c.fillStyle = shade(colour, furrow[1]); c.fillRect(0, y + 1.6, FIELD.w, 0.8);
      }
      c.fillStyle = c.createPattern(grain(random, 'rgba(40,24,10,.2)', 'rgba(255,235,190,.16)', 4200), 'repeat'); c.fillRect(0, 0, FIELD.w, FIELD.h);
      if (kind === 2) for (let y = 4; y < FIELD.h; y += 7) for (let x = 2; x < FIELD.w; x += 5) disc(c, x + random() * 1.6, y + random(), 1.1 + random() * 0.7, `hsl(${92 + random() * 18} 48% ${32 + random() * 14}%)`);
      return picture;
    });
  };

  const ground = (c, random) => {
    const grass = c.createLinearGradient(0, 0, WIDE, DEEP);
    grass.addColorStop(0, '#7d9648'); grass.addColorStop(0.5, '#6f8c41'); grass.addColorStop(1, '#7b9a48');
    c.fillStyle = grass; c.fillRect(0, 0, WIDE, DEEP);
    for (let i = 0; i < 90; i += 1) { c.fillStyle = `hsla(${68 + random() * 30} 45% ${26 + random() * 26}% / .13)`; c.beginPath(); c.ellipse(random() * WIDE, random() * DEEP, 24 + random() * 70, 12 + random() * 34, random(), 0, TAU); c.fill(); }
    c.fillStyle = c.createPattern(grain(random, 'rgba(38,58,20,.26)', 'rgba(206,215,128,.2)', 5200), 'repeat'); c.fillRect(0, 0, WIDE, DEEP);
    // Tracks of red earth with the marks of wheels.
    const track = (x, y, w, h, across) => {
      box(c, x - 3, y - 3, w + 6, h + 6, 6, 'rgba(118,84,46,.5)'); box(c, x, y, w, h, 5, '#b98458');
      for (const at of [0.2, 0.34, 0.66, 0.8]) { c.fillStyle = 'rgba(96,58,30,.3)'; if (across) c.fillRect(x, y + h * at - 1.6, w, 3.2); else c.fillRect(x + w * at - 1.6, y, 3.2, h); }
      c.fillStyle = c.createPattern(grain(random, 'rgba(80,44,20,.2)', 'rgba(255,226,190,.18)', 4200), 'repeat'); c.fillRect(x, y, w, h);
    };
    track(534, -10, 30, 350, false);
    track(-10, TRACK - 19, WIDE + 20, 38, true);
    box(c, 424, 372, 288, 218, 26, 'rgba(118,84,46,.4)'); box(c, 428, 368, 280, 218, 24, '#bd9063');
    c.fillStyle = c.createPattern(grain(random, 'rgba(80,44,20,.17)', 'rgba(255,226,190,.16)', 4200), 'repeat'); c.fillRect(428, 368, 280, 214);
    // The headland where the tractor turns, the maize soil and the vegetable beds.
    box(c, FIELD.x - 56, FIELD.y - 10, FIELD.w + 112, FIELD.h + 20, 10, 'rgba(140,108,62,.55)');
    box(c, MAIZE.x - 6, MAIZE.y - 14, MAIZE.w + 12, MAIZE.h + 14, 6, '#6d5232');
    box(c, BEDS.x - 10, BEDS.y - 10, BEDS.w + 20, BEDS.rows * BEDS.step + 6, 6, '#8a6742');
    for (let row = 0; row < BEDS.rows; row += 1) {
      const y = BEDS.y + row * BEDS.step;
      box(c, BEDS.x, y - 6, BEDS.w, 14, 3, '#5a3f28');
      for (let x = BEDS.x + 6; x < BEDS.x + BEDS.w - 4; x += 9) {
        const kind = (row + Math.floor((x - BEDS.x) / 160)) % 3;
        const hue = [96, 118, 78][kind];
        disc(c, x + 1.6, y + 2, 4.4, 'rgba(24,20,10,.4)');
        for (let i = 0; i < 6; i += 1) { const a = (i / 6) * TAU + random(); disc(c, x + Math.cos(a) * 2.2, y + Math.sin(a) * 2.2, 2.3, `hsl(${hue + random() * 8} ${42 + random() * 14}% ${26 + i * 3 + random() * 6}%)`); }
        disc(c, x, y, 1.8, kind === 2 ? '#c9d77a' : `hsl(${hue} 48% 52%)`);
      }
    }
    for (const [x, y] of SPRINKLERS) { const wet = c.createRadialGradient(x, y, 6, x, y, 78); wet.addColorStop(0, 'rgba(30,22,14,.32)'); wet.addColorStop(1, 'rgba(30,22,14,0)'); c.fillStyle = wet; c.fillRect(x - 80, y - 80, 160, 160); }
    paintSoils(random);
  };

  const inPatch = (x, y) => Math.hypot((x - PATCH.x) / PATCH.w, (y - PATCH.y) / PATCH.h);
  const maizeRow = (random, y) => stand(MAIZE.x, y, 8, 26, MAIZE.w + 16, 34, (c) => {
    c.lineCap = 'round';
    for (let x = 2; x < MAIZE.w; x += 7) {
      const at = x + random() * 2;
      const dry = inPatch(MAIZE.x + at, y) + random() * 0.25 < 1.05;
      const tall = (dry ? 11 : 18) + random() * 4;
      const colour = (light) => (dry ? `hsl(${44 + random() * 10} 42% ${light + 12}%)` : `hsl(${94 + random() * 16} 44% ${light}%)`);
      c.fillStyle = 'rgba(16,24,8,.34)'; c.beginPath(); c.ellipse(at + 4, 2, 7, 2, 0, 0, TAU); c.fill();
      c.strokeStyle = colour(26); c.lineWidth = 1.2; c.beginPath(); c.moveTo(at, 0); c.lineTo(at, -tall); c.stroke();
      for (let k = 0; k < 6; k += 1) {
        const side = k % 2 ? 1 : -1;
        const from = -tall * (0.18 + k * 0.13);
        c.strokeStyle = colour(24 + k * 4 + random() * 5); c.lineWidth = 1.5; c.beginPath(); c.moveTo(at, from); c.quadraticCurveTo(at + side * 3.4, from - 4, at + side * (6 + random() * 2), from + (dry ? 4 : 1.4)); c.stroke();
      }
      c.strokeStyle = dry ? '#a98a4a' : '#dcc878'; c.lineWidth = 0.8; for (const lean of [-1.6, 0, 1.6]) { c.beginPath(); c.moveTo(at, -tall); c.lineTo(at + lean, -tall - 3.4); c.stroke(); }
    }
  });

  const fence = (c0, x, y, w) => {
    shadowOf(c0, () => { c0.fillRect(x, y + 3, w, 1.6); for (let at = 0; at <= w; at += 22) c0.fillRect(x + at, y, 5, 3); });
    return stand(x, y, 3, 14, w + 6, 16, (c) => {
      for (const up of [9.4, 5]) box(c, 0, -up, w, 1.5, 0.5, '#a58560');
      for (let at = 0; at <= w + 1; at += 22) { box(c, at - 1.2, -12, 2.4, 12, 0.6, '#7b5d3e'); box(c, at - 1.2, -12, 0.9, 12, 0.4, '#b1916a'); }
    });
  };
  const post = (x, y, next) => stand(x, y, 3, 14, 6, 30, (c) => {
    for (const up of [9.4, 5]) box(c, -0.6, -up, 1.3, next * FLAT, 0.3, '#97785a');
    box(c, -1.2, -12, 2.4, 12, 0.6, '#7b5d3e');
  });

  const greenhouse = (c0, random, x, y, w) => {
    const [d, h] = [48, 30];
    shadowOf(c0, () => { c0.beginPath(); c0.roundRect(x + 4, y + 8, w + 12, d + 4, 8); c0.fill(); });
    const high = d * FLAT * 0.78 + h * TALL;
    return stand(x, y + d, 6, high + 4, w + 12, high + 8, (c) => {
      const skin = c.createLinearGradient(0, -high, 0, 0);
      skin.addColorStop(0, '#dfe8e2'); skin.addColorStop(0.28, '#fbfdfa'); skin.addColorStop(0.7, '#c6d6cb'); skin.addColorStop(1, '#93aa9b');
      c.fillStyle = skin; c.beginPath(); c.roundRect(0, -high, w, high, [9, 9, 2, 2]); c.fill();
      c.save(); c.clip();
      for (let at = 5; at < w; at += 6) for (const row of [0.2, 0.42, 0.62]) disc(c, at + random() * 2, -high * row, 3.4, `hsla(${100 + random() * 30} 40% 38% / .26)`);
      c.restore();
      c.strokeStyle = 'rgba(96,116,106,.55)'; c.lineWidth = 0.7;
      for (let at = 0; at <= w; at += 17) { c.beginPath(); c.moveTo(at, 0); c.lineTo(at, -high + 1); c.stroke(); }
      c.fillStyle = 'rgba(255,255,255,.5)'; c.fillRect(4, -high * 0.8, w - 8, 2.4);
      box(c, w * 0.5 - 8, -15, 16, 15, 0.6, '#5f7a6b'); box(c, w * 0.5 - 6.5, -13.5, 13, 13.5, 0.4, '#38493f');
    });
  };

  const tank = (c0, x, y) => {
    shadowOf(c0, () => { c0.beginPath(); c0.ellipse(x + 30, y + 16, 24, 12, 0.5, 0, TAU); c0.fill(); });
    return stand(x, y, 20, 62, 40, 66, (c) => {
      c.strokeStyle = '#5d646a'; c.lineWidth = 1.8;
      for (const at of [-11, 11]) { c.beginPath(); c.moveTo(at, 0); c.lineTo(at * 0.85, -30); c.stroke(); }
      c.lineWidth = 1; c.beginPath(); c.moveTo(-11, -2); c.lineTo(9.6, -28); c.moveTo(11, -2); c.lineTo(-9.6, -28); c.stroke();
      const side = c.createLinearGradient(-13, 0, 13, 0); side.addColorStop(0, '#2b5f86'); side.addColorStop(0.35, '#69a5cc'); side.addColorStop(1, '#234c6b');
      c.fillStyle = side; c.beginPath(); c.roundRect(-13, -54, 26, 25, 2); c.fill();
      c.fillStyle = '#87bbdb'; c.beginPath(); c.ellipse(0, -54, 13, 5.4, 0, 0, TAU); c.fill(); disc(c, 0, -55, 3, '#3a6e93');
    });
  };

  const bale = (c0, x, y) => {
    shadowOf(c0, () => { c0.beginPath(); c0.ellipse(x + 9, y + 3, 15, 7, 0.3, 0, TAU); c0.fill(); });
    return stand(x, y, 13, 18, 28, 22, (c) => {
      box(c, -9, -13, 19, 14, 5, '#c39a48'); for (let i = 0; i < 6; i += 1) { c.fillStyle = 'rgba(120,84,30,.3)'; c.fillRect(-6 + i * 2.8, -13, 0.7, 14); }
      disc(c, -8, -6, 7, '#dcb866'); c.strokeStyle = 'rgba(130,92,34,.6)'; c.lineWidth = 0.7; for (const r of [2, 3.8, 5.5]) { c.beginPath(); c.arc(-8, -6, r, 0, TAU); c.stroke(); }
    });
  };

  const town = (c, random) => {
    const things = [];
    for (let y = MAIZE.y; y <= MAIZE.y + MAIZE.h - 6; y += 15) things.push(maizeRow(random, y));
    things.push(greenhouse(c, random, 954, 44, 268), greenhouse(c, random, 954, 128, 268), greenhouse(c, random, 954, 212, 268));
    things.push(cottage(c, { x: 440, y: 386, w: 118, d: 66, h: 40, wall: '#e8dcc0', roof: '#9b4a34', doors: [0.5], windows: [0.18, 0.82], wide: 11 }));
    things.push(cottage(c, { x: 586, y: 380, w: 104, d: 74, h: 52, wall: '#8f5a3a', roof: '#8d979c', doors: [0.5], wide: 34 }));
    things.push(tank(c, 572, 462), bale(c, 676, 486), bale(c, 698, 494), bale(c, 684, 504));
    things.push(fence(c, PADDOCK.x, PADDOCK.y, PADDOCK.w), fence(c, PADDOCK.x, PADDOCK.y + PADDOCK.h, PADDOCK.w));
    for (const x of [PADDOCK.x, PADDOCK.x + PADDOCK.w]) for (let i = 1; i < 9; i += 1) things.push(post(x, PADDOCK.y + (i * PADDOCK.h) / 9, PADDOCK.h / 9));
    shadowOf(c, () => c.fillRect(PADDOCK.x + 306, PADDOCK.y + 20, 40, 14));
    things.push(stand(PADDOCK.x + 304, PADDOCK.y + 28, 4, 14, 48, 18, (p) => { box(p, 0, -9, 38, 9, 1.4, '#8c9296'); box(p, 0, -12, 38, 6, 2.6, '#b9bfc2'); box(p, 2, -11, 34, 4, 1.8, '#4f94b4'); box(p, 5, -10.4, 12, 1, 0.5, 'rgba(255,255,255,.6)'); }));
    for (const [x, y, size] of [[20, 380, 19], [412, 604, 21], [730, 398, 20], [736, 470, 16], [732, 548, 22], [584, 40, 15], [586, 240, 17], [928, 306, 18], [1254, 60, 17], [1256, 172, 21], [1258, 300, 18], [14, 602, 24], [1000, 312, 14], [1130, 314, 15], [20, 20, 17]]) things.push(tree(c, random, x, y, size));
    for (const [x, y] of SPRINKLERS) things.push(stand(x, y, 5, 14, 10, 16, (p) => { box(p, -0.9, -10, 1.8, 10, 0.4, '#4c555b'); box(p, -3, -12, 6, 2.4, 1, '#c8372d'); }));
    return things;
  };

  /* What moves ------------------------------------------------------------------- */
  const tractor = (c, z) => {
    const wheel = (x, r, across, thick) => {
      const half = Math.sqrt(Math.max(0, r * r - (z - r) ** 2));
      if (half < 0.8) return;
      for (const side of [-1, 1]) { const top = side * across - thick / 2; box(c, x - half, top, half * 2, thick, 1, '#1a1c1e'); if (Math.abs(z - r) < r * 0.5) box(c, x - half * 0.5, top - 0.2, half, thick + 0.4, 1, '#d9a62e'); }
    };
    wheel(-10, 9, 9.4, 5); wheel(13, 5.4, 8, 3.4);
    const red = '#b8322a';
    if (z > 4 && z < 8) box(c, -15, -4, 34, 8, 1, '#2c2f32');
    if (z >= 8 && z < 15.5) { box(c, -1, -4.8, 21, 9.6, 2.4, shade(red, 0.74 + (z - 8) * 0.05)); if (z > 10 && z < 13) box(c, 18.6, -3.6, 1.6, 7.2, 0.6, '#f6f0d0'); }
    if (z >= 9 && z < 12) for (const side of [-1, 1]) box(c, -17, side * 9 - 3, 13, 6, 2, shade(red, 0.95));
    if (z >= 15 && z < 23) disc(c, 9, 3, 1.1, '#26292c');
    if (z >= 11 && z < 24) { box(c, -14, -6.6, 13.4, 13.2, 1.6, z < 14 ? shade(red, 0.8) : '#23333d'); if (z > 14) for (const [x, y] of [[-14, -6.6], [-2, -6.6], [-14, 5.2], [-2, 5.2]]) box(c, x, y, 1.4, 1.4, 0.3, '#15181a'); }
    if (z >= 24) box(c, -15.4, -7.8, 16, 15.6, 2.6, z > 25.4 ? '#e6dfd0' : shade(red, 0.9));
  };
  const plough = (c, z) => {
    if (z > 4) { box(c, -2, -14, 4, 28, 1, '#2f6f4a'); box(c, 0, -1.4, 9, 2.8, 0.6, '#3a4045'); return; }
    for (let y = -12; y <= 12; y += 4) { c.save(); c.translate(-3 + (y % 8 ? 0 : 5), y); c.rotate(0.5); box(c, -3, -0.8, 6, 1.6, 0.6, z > 2 ? '#c3c9cc' : '#7c8387'); c.restore(); }
  };

  const COATS = [{ coat: '#f0ede4', dark: '#a9a294', spots: '#23201e' }, { coat: '#9a5a30', dark: '#5f341a' }, { coat: '#2a2624', dark: '#141110' }, { coat: '#d9b98a', dark: '#94744a' }].map(({ spots, ...colours }) => ({
    long: 25, tall: 12, leg: 7.4, neck: 3, head: 6, thick: 2.6, lean: 1.5, base: 5, tilt: 0.45, nose: '#c9a08c', ...colours,
    marks: spots && ((c, top, tall) => { c.fillStyle = spots; for (const [x, y, rx, ry] of [[-8, 3, 4.6, 4], [1, 6.4, 4, 3.4], [7, 2, 3.4, 3.6], [-2, 1, 2.4, 1.8], [12, 2, 3, 3]]) { c.beginPath(); c.ellipse(x, top + (y * tall) / 10, rx, ry, 0.4, 0, TAU); c.fill(); } }),
    horns: (c, head) => { c.strokeStyle = '#e4d9c0'; c.lineWidth = 0.9; c.lineCap = 'round'; c.beginPath(); c.moveTo(-0.2, -head * 0.34); c.quadraticCurveTo(-0.2, -head * 0.62, 1.1, -head * 0.68); c.stroke(); },
  }));
  const drawCow = (c, cow) => {
    drawAnimal(c, `cow${cow.coat}`, COATS[cow.coat], cow, cow.size);
  };
  const HENS = ['#a5482a', '#efe9dc', '#5b3522'];
  const drawHen = (c, { x, y, look, faces, moves, down, stride }) => {
    const colour = HENS[Math.floor(look * 3)];
    spot(c, x + 2, y + 1, 4, 2);
    upright(c, x, y); c.scale(faces, 1);
    c.strokeStyle = '#d99a2b'; c.lineWidth = 0.6; const s = moves ? Math.sin(stride * 3) : 0.5; c.beginPath(); c.moveTo(0, -2); c.lineTo(s, 0); c.moveTo(0.4, -2); c.lineTo(-s + 0.4, 0); c.stroke();
    c.fillStyle = colour; c.beginPath(); c.ellipse(0, -3.4, 3.2, 2.2, -0.1, 0, TAU); c.fill(); c.beginPath(); c.moveTo(-2, -4); c.lineTo(-5, -6.6); c.lineTo(-3, -2.6); c.fill();
    const peck = down * (0.5 + 0.5 * Math.sin(stride * 40 + look * 9 + x)) * (moves ? 0 : 1);
    disc(c, 3 + peck, -6 + peck * 4, 1.3, colour); disc(c, 3 + peck, -7.4 + peck * 4, 0.7, '#d0281f'); box(c, 4 + peck, -6.2 + peck * 4, 1.2, 0.7, 0.2, '#e0a52f');
  };
  const drawEgret = (c, { x, y, z, faces, look, part }, time) => {
    spot(c, x + 2 + z * 0.4, y + 1 + z * 0.3, 4, 1.8, 0.26);
    upright(c, x, y, z); c.scale(faces * 0.95, 0.95);
    if (part < 1) {
      const wing = Math.sin(time * 13 + look * 9) * 5;
      c.fillStyle = '#fff'; c.beginPath(); c.ellipse(0, -4, 4.6, 1.5, -0.1, 0, TAU); c.fill();
      c.fillStyle = '#eef0ee'; c.beginPath(); c.moveTo(-2, -4.6); c.lineTo(-1, -4.6 - wing); c.lineTo(2.6, -4.4); c.fill();
      return;
    }
    const down = Math.max(0, Math.sin(time * 1.3 + look * 20)) ** 6;
    c.strokeStyle = '#3a3a34'; c.lineWidth = 0.5; c.beginPath(); c.moveTo(-0.4, -4); c.lineTo(-0.4, 0); c.moveTo(0.6, -4); c.lineTo(0.6, 0); c.stroke();
    c.fillStyle = '#fdfdfb'; c.beginPath(); c.ellipse(0, -5, 3.3, 1.8, -0.35, 0, TAU); c.fill();
    c.strokeStyle = '#fdfdfb'; c.lineWidth = 1; c.beginPath(); c.moveTo(2, -6); c.quadraticCurveTo(3.8, -8, 3 + down * 2, -10 + down * 9); c.stroke();
    box(c, 3 + down * 2, -10.4 + down * 9, 2.4, 0.7, 0.2, '#e0a52f');
  };
  const hoe = (c, swing) => { c.strokeStyle = '#8a6a44'; c.lineWidth = 0.9; c.beginPath(); c.moveTo(1, -9); c.lineTo(6.4, -1.5 + swing * 0.5); c.stroke(); box(c, 5.4, -2.2 + swing * 0.5, 2.4, 1.6, 0.2, '#6b7378'); };

  const under = (c, state) => {
    const reach = state.along - HITCH;
    const [old, fresh] = [soils[state.round % 3], soils[(state.round + 1) % 3]];
    onGround(c, FIELD.x, FIELD.y);
    c.drawImage(old, 0, 0, FIELD.w, FIELD.h);
    state.way.lanes.forEach(({ from, y, right }) => {
      const done = Math.max(0, Math.min(FIELD.w, reach - from));
      if (done <= 0) return;
      const left = right ? 0 : FIELD.w - done;
      const top = y - LANE / 2 - FIELD.y;
      const k = [fresh.width / FIELD.w, fresh.height / FIELD.h];
      c.drawImage(fresh, left * k[0], top * k[1], done * k[0], LANE * k[1], left, top, done, LANE);
    });
    clouds(c, state.time, [[200, 130, 170, 7], [760, 420, 210, 9], [1250, 240, 150, 6]]);
  };

  const actors = (state) => {
    const pose = state.way.at(state.along);
    const back = state.way.at(state.along - HITCH);
    const truck = truckPose(state);
    return [
      { x: pose.x, y: pose.y + 6, shadow: (c) => boxShadow(c, TRACTOR, pose), draw(c) {
        for (let i = 0; i < 6; i += 1) { const age = (state.time * 0.7 + i / 6) % 1; upright(c, back.x - Math.cos(back.heading) * (8 + age * 26), back.y - Math.sin(back.heading) * (8 + age * 26), age * 12); disc(c, Math.sin(i * 7) * 9, 0, 4 + age * 9, `rgba(196,160,112,${0.2 * (1 - age)})`); }
        const parts = [() => solid(c, 'plough', PLOUGH, plough, back), () => solid(c, 'tractor', TRACTOR, tractor, pose)];
        (back.y > pose.y + 4 ? parts.reverse() : parts).forEach((part) => part());
        for (let i = 0; i < 4; i += 1) { const age = (state.time * 1.1 + i / 4) % 1; upright(c, pose.x + Math.cos(pose.heading) * 9 - age * 7, pose.y + Math.sin(pose.heading) * 9, 25 + age * 17); disc(c, 0, 0, 1.4 + age * 4, `rgba(70,72,76,${0.3 * (1 - age)})`); }
      } },
      { x: truck.x, y: truck.y + 6, shadow: (c) => boxShadow(c, PICKUP, truck), draw: (c) => solid(c, 'truck', PICKUP, pickup('#e8e6df', { load: '#5c8a3c' }), truck) },
      ...state.cows.map((cow) => ({ x: cow.x, y: cow.y, shadow: (c) => spot(c, cow.x + 7, cow.y + 3, 17 * cow.size, 6 * cow.size), draw: (c) => drawCow(c, cow) })),
      ...state.hens.map((hen) => ({ x: hen.x, y: hen.y, draw: (c) => drawHen(c, hen) })),
      ...state.egrets.map((bird) => ({ x: bird.x, y: bird.y, draw: (c) => drawEgret(c, bird, state.time) })),
      ...[...state.people, ...state.farmer].map((person) => ({ x: person.x, y: person.y, draw: (c) => drawPerson(c, person.hoe ? { ...person, extra: (p, swing) => hoe(p, person.moves ? swing : Math.sin(state.time * 3 + person.look * 9) * 3) } : { ...person, extra: () => {} }) })),
    ];
  };

  const HOVER = 62;
  const above = (c, state) => {
    // Water that falls in an arc, a little later further out, so the jet bends as it turns.
    for (const [i, [x, y]] of SPRINKLERS.entries()) {
      for (const side of [0, Math.PI]) {
        for (let k = 0; k < 46; k += 1) {
          const part = ((k + state.time * 60) % 46) / 46;
          const a = state.time * 1.25 + i * 2 + side - part * 0.55;
          const far = part * 68;
          upright(c, x + Math.cos(a) * far, y + Math.sin(a) * far, 15 + part * 34 - part * part * 49);
          disc(c, Math.sin(k * 5) * part * 3, Math.cos(k * 3) * part * 2, 0.7 + part * 0.8, `rgba(236,248,255,${0.85 - part * 0.5})`);
        }
      }
    }
    // What the drone found, marked the way our labelling tool marks it.
    if (state.seen > 0.02) {
      const [w, h] = [PATCH.w * 2 + 14, PATCH.h * 2 * FLAT + 16];
      upright(c, PATCH.x, PATCH.y);
      c.globalAlpha = Math.min(1, state.seen * 1.4);
      const grow = 1 + (1 - Math.min(1, state.seen * 1.4)) * 0.16; c.scale(grow, grow);
      c.strokeStyle = '#fff'; c.lineWidth = 1.8; c.strokeRect(-w / 2, -h / 2 - 8, w, h);
      box(c, -w / 2 - 0.9, -h / 2 - 24, 62, 17, 0, '#fff');
      c.fillStyle = '#24430f'; c.font = '700 11px "PT Sans", sans-serif'; c.textAlign = 'left'; c.textBaseline = 'middle'; c.fillText('Dry patch', -w / 2 + 6, -h / 2 - 15);
      c.globalAlpha = 1;
    }
    const drone = state.flight.at(state.flown);
    spot(c, drone.x + HOVER * 0.5, drone.y + HOVER * 0.32, 13, 9, 0.26);
    const hover = HOVER + Math.sin(state.time * 1.7) * 2;
    upright(c, drone.x, drone.y);
    const beam = c.createLinearGradient(0, -hover * TALL, 0, 0); beam.addColorStop(0, 'rgba(226,255,140,.42)'); beam.addColorStop(1, 'rgba(226,255,140,.08)');
    c.fillStyle = beam; c.beginPath(); c.moveTo(0, -hover * TALL); c.lineTo(-32, 0); c.ellipse(0, 0, 32, 15, 0, Math.PI, 0, true); c.closePath(); c.fill();
    onGround(c, drone.x, drone.y, hover, drone.heading + Math.PI / 4);
    c.strokeStyle = '#2a2e32'; c.lineWidth = 2.6; c.beginPath(); c.moveTo(-13, 0); c.lineTo(13, 0); c.moveTo(0, -13); c.lineTo(0, 13); c.stroke();
    for (const [x, y] of [[-13, 0], [13, 0], [0, -13], [0, 13]]) {
      disc(c, x, y, 8.4, 'rgba(220,228,234,.42)'); disc(c, x, y, 1.8, '#15181a');
      const a = state.time * 41 + x + y; c.strokeStyle = 'rgba(30,34,38,.6)'; c.lineWidth = 1.2; c.beginPath(); c.moveTo(x - Math.cos(a) * 8, y - Math.sin(a) * 8); c.lineTo(x + Math.cos(a) * 8, y + Math.sin(a) * 8); c.stroke();
    }
    box(c, -5.6, -5.6, 11.2, 11.2, 3.6, '#eef1f2'); box(c, -3, -3, 6, 6, 2, '#c3cace');
    disc(c, 0, 0, 1.5, Math.sin(state.time * 6) > 0 ? '#ff4a3d' : '#7a1d18');
  };

  /* Sound ------------------------------------------------------------------------ */
  const tune = (sound) => {
    sound.stream('lowpass', 420, 0.12);
    const [diesel, rotors, lorry] = [sound.engine(240), sound.engine(1500), sound.engine(260)];
    const next = { bird: 0, cow: 3, cock: 6, water: 0, hen: 2 };
    const due = (name, state, from, more) => { if (state.time < next[name]) return false; next[name] = state.time + from + Math.random() * more; return true; };
    return (state, sideOf) => {
      const near = (x) => { const side = sideOf(x); return [Math.max(0, 1.25 - Math.max(0, Math.abs(side) - 0.6)), Math.max(-1, Math.min(1, side))]; };
      const tractorAt = near(state.way.at(state.along).x);
      diesel.run(27 + state.speed * 0.36 + Math.sin(state.time * 2) * 0.6, 0.075 * tractorAt[0], tractorAt[1], 330);
      const droneAt = near(state.flight.at(state.flown).x);
      rotors.run(188 + Math.sin(state.time * 3) * 7, 0.013 * droneAt[0], droneAt[1], 1400);
      const truckAt = near(state.truck.x);
      lorry.run(52, state.truck.rest > 0 ? 0 : 0.03 * truckAt[0], truckAt[1], 300);
      if (due('water', state, 0.26, 0.02)) for (const [x] of SPRINKLERS) { const [loud, side] = near(x); if (loud > 0.05) sound.puff('highpass', 4200, 0.07, { loud: 0.022 * loud, x: side }); }
      if (due('bird', state, 0.7, 2.6)) {
        const [tone, x, times] = [2600 + Math.random() * 1700, Math.random() * 1.8 - 0.9, 2 + Math.floor(Math.random() * 4)];
        for (let i = 0; i < times; i += 1) sound.call([[0, tone], [0.04, tone * 1.25], [0.1, tone * 0.9]], { loud: 0.022, x, from: i * 0.15, soft: 0.008 });
      }
      if (due('cow', state, 9, 12)) {
        const cow = state.cows[Math.floor(Math.random() * state.cows.length)];
        const [loud, side] = near(cow.x);
        const tone = (cow.size < 1 ? 190 : 118) * (0.94 + cow.look * 0.12);
        if (loud > 0.1) for (const part of [1, 1.51]) sound.call([[0, tone * part * 0.8], [0.3, tone * part * 1.12], [1, tone * part], [1.5, tone * part * 0.72]], { wave: 'sawtooth', loud: 0.07 * loud, x: side, cut: 620, soft: 0.09 });
      }
      if (due('cock', state, 21, 18)) {
        const [loud, side] = near(560);
        [[0, 0.14, 620, 760], [0.2, 0.14, 700, 880], [0.4, 0.75, 960, 700]].forEach(([from, long, a, b]) => sound.call([[0, a], [long * 0.3, Math.max(a, b)], [long, b * 0.86]], { wave: 'sawtooth', loud: 0.03 * loud, x: side, from, cut: 2700, shake: 14, soft: 0.02 }));
      }
      if (due('hen', state, 1.8, 3)) { const [loud, side] = near(560); for (let i = 0; i < 3; i += 1) sound.call([[0, 520], [0.05, 610], [0.09, 430]], { wave: 'triangle', loud: 0.022 * loud, x: side, from: i * 0.21, soft: 0.01 }); }
    };
  };

  start('farm', { seed: 31, create, ground, town, under, actors, above, tune });
})();
