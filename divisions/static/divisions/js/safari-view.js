/* The scene on the Tourism page: from the savanna, past a lodge under palms, to the beach and the sea.
   The safari cars wait when the elephants want to cross. */
(() => {
  const kit = window.multitionScene;
  if (!kit) return;
  const {
    WIDE, TAU, seeded, shade, box, disc, grain, stand, shadowOf, tree, palm, onGround, upright, boxShadow, solid,
    drawPerson, strollers, route, animal, drawAnimal, PICKUP, pickup, spot, glow, clouds, start,
  } = kit;
  const DEEP = 612;
  const LOOP = route([[120, 104], [330, 62], [560, 104], [712, 214], [690, 372], [556, 520], [320, 562], [116, 486], [52, 300]], { closed: true });
  const WALK = route([[352, 404], [420, 418], [520, 440], [612, 470], [692, 514], [722, 562], [672, 596], [580, 602]]);
  const POOL = { x: 350, y: 346, w: 78, h: 40 };
  const coast = (y) => 1004 + 24 * Math.sin(y / 92) + 10 * Math.sin(y / 37 + 1);
  // Where the way of the elephants meets the track: how far along each of the two.
  const MEET = (() => {
    let best = { far: Infinity };
    for (let car = 0; car < LOOP.length; car += 3) for (let walk = 0; walk < WALK.length; walk += 3) {
      const [a, b] = [LOOP.at(car), WALK.at(walk)];
      const far = Math.hypot(a.x - b.x, a.y - b.y);
      if (far < best.far) best = { far, car, walk };
    }
    return best;
  })();
  const CLEAR = 92; // A car this near to the crossing is on it.

  /* What happens ---------------------------------------------------------------- */
  const HERD = [[0, 1], [48, 0.94], [84, 0.56], [122, 1.04], [158, 0.5]].map(([behind, size]) => ({ behind, size }));
  const TAIL = HERD[HERD.length - 1].behind;

  const create = (small) => {
    const random = seeded(Math.floor(Math.random() * 1e9));
    const giraffes = strollers(random, small ? 2 : 3, (i) => [[190, 140, 70, 60], [330, 128, 80, 70], [470, 150, 70, 50]][i], () => ({ speed: 9 }));
    const zebras = strollers(random, small ? 4 : 7, (i) => [118 + (i % 2) * 66, 250 + Math.floor(i / 2) * 50, 44, 26], () => ({ speed: 9 }));
    const gazelles = strollers(random, small ? 4 : 7, (i) => [486 + (i % 3) * 48, 238 + Math.floor(i / 3) * 40, 30, 22], () => ({ speed: 13 }));
    const guests = strollers(random, small ? 5 : 9, (i) => [coast(60 + i * 62) - 60, 40 + i * 62, 10, 40], () => ({ speed: 10 }));
    const camels = Array.from({ length: 2 }, (_, i) => ({ y: 200 + i * 52, stride: i * 2, down: 0, moves: true, look: i }));
    const state = {
      time: 0, giraffes: giraffes.all, zebras: zebras.all, gazelles: gazelles.all, guests: guests.all, camels, camelsGo: 1, walking: 0,
      cars: [0, 1].map((i) => ({ at: MEET.car + LOOP.length * (0.32 + i * 0.5), speed: 30, look: 0, colour: ['#c9b58a', '#6d7a4c'][i], stop: 0 })),
      herd: { at: TAIL, out: true, rest: 5, crossing: false, elephants: HERD.map((one, i) => ({ ...one, stride: i * 1.7, look: i / 5, faces: 1, moves: false })) },
      boats: [{ x: 1120, y: 130, vx: 2.6, size: 1 }, { x: 1214, y: 420, vx: -2.2, size: 1.2 }],
      balloon: { x: 160, burn: 0, next: 4 }, flock: { x: -200, rest: 6 },
      step(dt) {
        state.time += dt;
        for (const one of [giraffes, zebras, gazelles, guests]) one.step(dt);

        // How far each car has to go to the crossing. Less than nothing means that it is past it.
        const ahead = ({ at }) => { const left = (((MEET.car - at) % LOOP.length) + LOOP.length) % LOOP.length; return left > LOOP.length / 2 ? left - LOOP.length : left; };
        const { herd } = state;
        const last = herd.at - TAIL;
        const front = herd.out ? herd.at : last;
        const before = herd.out ? MEET.walk - front : front - MEET.walk;
        const past = herd.out ? last - MEET.walk : MEET.walk - herd.at;
        herd.rest -= dt;
        herd.crossing = herd.crossing && past < 52;
        let go = herd.rest <= 0;
        if (go && !herd.crossing && before > 0 && before < 74) {
          if (state.cars.some((car) => Math.abs(ahead(car)) < CLEAR)) go = false;
          else herd.crossing = true;
        }
        if (go) {
          herd.at += (herd.out ? 13 : -13) * dt;
          if (herd.at > WALK.length || herd.at < TAIL) { herd.at = Math.max(TAIL, Math.min(WALK.length, herd.at)); herd.out = !herd.out; herd.rest = 15; herd.crossing = false; }
        }
        herd.elephants.forEach((one) => {
          const place = WALK.at(herd.at - one.behind);
          Object.assign(one, { x: place.x, y: place.y, moves: go, faces: (Math.cos(place.heading) < 0) === herd.out ? -1 : 1 });
          if (go) one.stride += dt * (3.1 / Math.sqrt(one.size));
        });

        state.cars.forEach((car, i) => {
          const other = state.cars[1 - i];
          const gap = (((other.at - car.at) % LOOP.length) + LOOP.length) % LOOP.length;
          const left = ahead(car);
          car.stop -= dt;
          // Now and then the driver stops, so that the guests can take pictures.
          if (car.stop < -24 && random() < dt * 0.09 && Math.abs(left) > 150) car.stop = 5 + random() * 4;
          const wait = (herd.crossing && left > CLEAR - 20 && left < CLEAR + 16) || gap < 96 || car.stop > 0;
          car.speed = wait ? Math.max(0, car.speed - 52 * dt) : Math.min(33, car.speed + 15 * dt);
          car.at += car.speed * dt;
        });

        const { balloon, flock } = state;
        balloon.x += 7 * dt; if (balloon.x > WIDE + 120) balloon.x = -180;
        balloon.next -= dt; balloon.burn = Math.max(0, balloon.burn - dt);
        if (balloon.next < 0) { balloon.burn = 1.5; balloon.next = 7 + random() * 6; }
        flock.rest -= dt; if (flock.rest < 0) flock.x += 58 * dt;
        if (flock.x > WIDE + 200) { flock.x = -200; flock.rest = 12 + random() * 14; }
        for (const boat of state.boats) { boat.x += boat.vx * dt; if (boat.x > 1238 || boat.x < 1104) { boat.vx *= -1; boat.x = Math.max(1104, Math.min(1238, boat.x)); } }
        if (camels[1].y > 560) state.camelsGo = -1; if (camels[0].y < 70) state.camelsGo = 1;
        for (const camel of camels) { camel.y += state.camelsGo * 11 * dt; camel.stride += dt * 3; }
      },
    };
    state.step(0);
    return state;
  };

  /* The land --------------------------------------------------------------------- */
  const along = (c, shift) => { for (let y = -10; y <= DEEP + 10; y += 6) c.lineTo(coast(y) + shift(y), y); };
  const ground = (c, random) => {
    const land = c.createLinearGradient(0, 0, 960, 120);
    land.addColorStop(0, '#c7a75a'); land.addColorStop(0.55, '#c2a456'); land.addColorStop(0.8, '#9ba052'); land.addColorStop(0.93, '#8f9a50'); land.addColorStop(1, '#ecd9ae');
    c.fillStyle = land; c.fillRect(0, 0, WIDE, DEEP);
    for (let i = 0; i < 130; i += 1) { c.fillStyle = `hsla(${34 + random() * 30} 46% ${34 + random() * 30}% / .16)`; c.beginPath(); c.ellipse(random() * 860, random() * DEEP, 20 + random() * 80, 10 + random() * 30, random() - 0.5, 0, TAU); c.fill(); }
    const green = c.createRadialGradient(POOL.x, POOL.y, 40, POOL.x, POOL.y, 170); green.addColorStop(0, 'rgba(98,122,52,.75)'); green.addColorStop(1, 'rgba(98,122,52,0)');
    c.fillStyle = green; c.fillRect(POOL.x - 170, POOL.y - 170, 340, 340);
    c.fillStyle = c.createPattern(grain(random, 'rgba(98,68,24,.24)', 'rgba(255,236,170,.24)', 5200), 'repeat'); c.fillRect(0, 0, 940, DEEP);
    // Tufts of dry grass.
    c.lineCap = 'round';
    for (let i = 0; i < 1500; i += 1) {
      const [x, y] = [random() * 860, random() * DEEP];
      c.strokeStyle = `hsla(${38 + random() * 26} 48% ${30 + random() * 36}% / .6)`; c.lineWidth = 0.7;
      c.beginPath(); for (let k = -1; k < 2; k += 1) { c.moveTo(x + k, y); c.lineTo(x + k * 2.6 + 0.6, y - 4 - random() * 5); } c.stroke();
    }
    // The track, with two lines where the wheels go, and the way the elephants made.
    const line = (way, colour, wide, shift = 0) => { c.strokeStyle = colour; c.lineWidth = wide; c.lineJoin = 'round'; c.beginPath(); for (let d = 0; d <= way.length; d += 8) { const p = way.at(d); c.lineTo(p.x - Math.sin(p.heading) * shift, p.y + Math.cos(p.heading) * shift); } c.stroke(); };
    line(WALK, 'rgba(158,112,62,.22)', 34); line(WALK, 'rgba(158,112,62,.2)', 18);
    line(LOOP, 'rgba(160,108,60,.45)', 42); line(LOOP, '#bd8a57', 34);
    line(LOOP, 'rgba(110,68,34,.36)', 5, -8); line(LOOP, 'rgba(110,68,34,.36)', 5, 8); line(LOOP, 'rgba(196,170,96,.42)', 4);
    // Water for the animals.
    for (const [more, colour] of [[20, '#a88653'], [11, '#8a6a40'], [4, '#6b5a3c'], [0, '#4b8391']]) { c.fillStyle = colour; c.beginPath(); for (let a = 0; a < TAU; a += 0.2) { const r = 1 + 0.09 * Math.sin(a * 3 + 1) + 0.05 * Math.sin(a * 5); c.lineTo(POOL.x + Math.cos(a) * (POOL.w + more) * r, POOL.y + Math.sin(a) * (POOL.h + more) * r); } c.closePath(); c.fill(); }
    const deep = c.createRadialGradient(POOL.x, POOL.y, 4, POOL.x, POOL.y, 76); deep.addColorStop(0, 'rgba(24,74,98,.7)'); deep.addColorStop(1, 'rgba(24,74,98,0)'); c.fillStyle = deep; c.beginPath(); c.ellipse(POOL.x, POOL.y, POOL.w - 5, POOL.h - 5, 0, 0, TAU); c.fill();
    // Beach and sea.
    c.save();
    c.beginPath(); along(c, () => -106); c.lineTo(WIDE, DEEP); c.lineTo(WIDE, 0); c.closePath(); c.clip();
    const sand = c.createLinearGradient(870, 0, 1010, 0); sand.addColorStop(0, '#dcc594'); sand.addColorStop(0.3, '#f0dfb8'); sand.addColorStop(1, '#f6e9c9');
    c.fillStyle = sand; c.fillRect(840, 0, 460, DEEP);
    c.fillStyle = c.createPattern(grain(random, 'rgba(130,96,50,.17)', 'rgba(255,255,255,.3)', 4200), 'repeat'); c.fillRect(840, 0, 460, DEEP);
    for (let i = 0; i < 260; i += 1) { const y = random() * DEEP; const x = coast(y) - 12 - random() * 84; box(c, x, y, 2.6, 1.6, 0.8, 'rgba(150,112,64,.26)'); }
    c.restore();
    for (const [shift, colour] of [[-9, 'rgba(176,140,90,.35)'], [0, '#a9e2d8'], [12, '#79d3cd'], [34, '#4bbfc4'], [66, '#2ba5b8'], [112, '#1b88a8'], [170, '#146f95']]) {
      c.fillStyle = colour; c.beginPath(); along(c, (y) => shift + Math.sin(y / 31 + shift) * shift * 0.07); c.lineTo(WIDE + 60, DEEP + 10); c.lineTo(WIDE + 60, -10); c.closePath(); c.fill();
    }
    for (let i = 0; i < 26; i += 1) { const y = random() * DEEP; c.fillStyle = `rgba(18,84,92,${0.1 + random() * 0.12})`; c.beginPath(); c.ellipse(coast(y) + 50 + random() * 90, y, 8 + random() * 20, 5 + random() * 11, random(), 0, TAU); c.fill(); }
    // The pool of the lodge, with its deck.
    box(c, 800, 268, 88, 62, 8, '#cbb48c'); for (let x = 806; x < 886; x += 6) { c.fillStyle = 'rgba(110,78,42,.24)'; c.fillRect(x, 268, 1, 62); }
    box(c, 810, 278, 66, 40, 16, '#eef3ef'); box(c, 813, 281, 60, 34, 13, '#37b6cf'); box(c, 820, 286, 34, 8, 4, 'rgba(255,255,255,.3)');
    // A path of stones from the huts to the beach.
    for (let i = 0; i < 26; i += 1) disc(c, 800 + i * 5.4, 222 + Math.sin(i / 3) * 9 + (i % 2) * 7, 3.4, i % 3 ? '#d9cba8' : '#c4b48e');
  };

  // A tree with a flat top.
  const acacia = (c0, random, x, y, size) => {
    shadowOf(c0, () => { c0.beginPath(); c0.ellipse(x + size * 1.05, y + size * 0.62, size * 1.5, size * 0.72, 0.12, 0, TAU); c0.fill(); });
    return stand(x, y, size * 1.9, size * 2.5, size * 3.8, size * 2.7, (c) => {
      c.strokeStyle = '#5a4630'; c.lineCap = 'round';
      const branch = (a, b, m, w) => { c.lineWidth = w; c.beginPath(); c.moveTo(a[0], a[1]); c.quadraticCurveTo(m[0], m[1], b[0], b[1]); c.stroke(); };
      branch([0, 0], [size * 0.06, -size * 0.8], [size * 0.12, -size * 0.4], size * 0.15);
      for (const reach of [-1.15, -0.6, 0.05, 0.65, 1.2]) branch([size * 0.06, -size * 0.72], [reach * size, -size * 1.55], [reach * size * 0.5, -size * 1.05], size * 0.07);
      for (let i = 0; i < 260; i += 1) {
        const part = i / 260;
        const a = random() * TAU;
        const r = Math.sqrt(random());
        disc(c, Math.cos(a) * r * size * 1.5, -size * (1.5 + part * 0.34) + Math.sin(a) * r * size * 0.4, size * (0.08 + random() * 0.1), `hsl(${72 + random() * 20} ${32 + random() * 14}% ${17 + part * 22 + random() * 8}%)`);
      }
    });
  };

  const bush = (c0, random, x, y, size) => {
    shadowOf(c0, () => { c0.beginPath(); c0.ellipse(x + size * 0.5, y + size * 0.2, size * 1.2, size * 0.5, 0.2, 0, TAU); c0.fill(); });
    return stand(x, y, size * 1.4, size * 1.3, size * 2.8, size * 1.6, (c) => { for (let i = 0; i < 46; i += 1) { const a = random() * TAU; const r = Math.sqrt(random()) * size; disc(c, Math.cos(a) * r, -size * 0.42 + Math.sin(a) * r * 0.42 - (i / 46) * size * 0.2, size * (0.13 + random() * 0.14), `hsl(${62 + random() * 26} 34% ${22 + (i / 46) * 20 + random() * 6}%)`); } });
  };

  // A round hut under a roof of palm leaves.
  const hut = (c0, random, x, y, size) => {
    shadowOf(c0, () => { c0.beginPath(); c0.ellipse(x + size * 0.7, y + size * 0.1, size * 1.3, size * 0.8, 0.3, 0, TAU); c0.fill(); });
    return stand(x, y, size * 1.4, size * 2.5, size * 2.8, size * 2.9, (c) => {
      const wall = c.createLinearGradient(-size * 0.8, 0, size * 0.8, 0); wall.addColorStop(0, '#f2e6cb'); wall.addColorStop(0.4, '#e2cfa8'); wall.addColorStop(1, '#a98f66');
      c.fillStyle = wall; c.beginPath(); c.moveTo(-size * 0.8, -size * 0.8); c.lineTo(-size * 0.8, -size * 0.1); c.quadraticCurveTo(0, size * 0.36, size * 0.8, -size * 0.1); c.lineTo(size * 0.8, -size * 0.8); c.fill();
      box(c, -size * 0.18, -size * 0.6, size * 0.36, size * 0.72, 1.2, '#4c3322'); for (const at of [-0.58, 0.36]) { box(c, size * at, -size * 0.48, size * 0.22, size * 0.24, 0.6, '#33505f'); }
      c.fillStyle = 'rgba(40,26,12,.34)'; c.beginPath(); c.ellipse(0, -size * 0.52, size * 0.86, size * 0.3, 0, 0, Math.PI); c.fill();
      const edge = (a) => [Math.cos(a) * size * 1.18, -size * 0.66 + Math.sin(a) * size * 0.46];
      for (let i = 0; i < 520; i += 1) {
        const a = -0.35 + random() * (Math.PI + 0.7);
        const [px, py] = edge(a);
        const from = random() * 0.8;
        const light = 40 + Math.cos(a + 0.9) * -11 + random() * 13;
        const top = [0, -size * 2.05];
        c.strokeStyle = `hsl(${36 + random() * 7} 38% ${light}%)`; c.lineWidth = 1.5;
        c.beginPath(); c.moveTo(top[0] + (px - top[0]) * from, top[1] + (py - top[1]) * from); c.lineTo(top[0] + (px - top[0]) * Math.min(1.04, from + 0.32), top[1] + (py - top[1]) * Math.min(1.04, from + 0.32)); c.stroke();
      }
      disc(c, 0, -size * 2.05, size * 0.12, '#6a5030');
    });
  };

  const parasol = (c0, x, y, colour) => {
    shadowOf(c0, () => { c0.beginPath(); c0.ellipse(x + 11, y + 5, 14, 9, 0, 0, TAU); c0.fill(); });
    box(c0, x - 15, y + 5, 9, 20, 2, '#ffffff'); box(c0, x - 14, y + 5, 7, 20, 1, colour); box(c0, x + 3, y + 5, 9, 20, 2, '#ffffff'); box(c0, x + 4, y + 5, 7, 20, 1, '#5fb4c9');
    return stand(x, y, 16, 32, 32, 34, (c) => {
      box(c, -0.7, -20, 1.4, 20, 0.4, '#8a7355');
      for (let i = 0; i < 10; i += 1) { c.fillStyle = i % 2 ? '#fbf7ec' : colour; c.beginPath(); c.moveTo(0, -25); c.ellipse(0, -19, 14, 8.4, 0, (i / 10) * TAU, ((i + 1) / 10) * TAU); c.fill(); }
      c.fillStyle = 'rgba(255,255,255,.25)'; c.beginPath(); c.moveTo(0, -25); c.ellipse(0, -19, 14, 8.4, 0, 3.3, 4.7); c.fill(); disc(c, 0, -25, 1.1, '#6b5638');
    });
  };

  const town = (c, random) => {
    const things = [];
    for (const [x, y, size] of [[60, 74, 25], [226, 232, 24], [430, 232, 27], [600, 196, 22], [652, 62, 26], [764, 128, 22], [768, 384, 26], [646, 330, 21], [446, 516, 23], [208, 498, 22], [30, 420, 23], [58, 590, 25], [430, 34, 19]]) things.push(acacia(c, random, x, y, size));
    for (let i = 0; i < 30; i += 1) { const place = [random() * 780, 20 + random() * 580]; const free = LOOP.points.every(([x, y]) => Math.hypot(x - place[0], y - place[1]) > 30) && WALK.points.every(([x, y]) => Math.hypot(x - place[0], y - place[1]) > 34) && Math.hypot((place[0] - POOL.x) / 1.6, place[1] - POOL.y) > 70; if (free) things.push(bush(c, random, ...place, 6 + random() * 6)); }
    things.push(hut(c, random, 826, 96, 26), hut(c, random, 794, 186, 24), hut(c, random, 856, 200, 25), hut(c, random, 812, 454, 24));
    for (const [x, y, size] of [[886, 58, 17], [902, 150, 19], [770, 250, 16], [896, 262, 18], [884, 354, 20], [912, 420, 17], [860, 492, 19], [908, 540, 21], [838, 584, 18], [780, 40, 16]]) things.push(palm(c, random, x, y, size));
    things.push(tree(c, random, 846, 390, 16), tree(c, random, 780, 320, 14));
    [[60, '#c8372d'], [128, '#8a2c58'], [212, '#2c7fb0'], [372, '#e8982d'], [440, '#c8372d'], [510, '#2c7fb0'], [580, '#8a2c58']].forEach(([y, colour]) => things.push(parasol(c, coast(y) - 80, y, colour)));
    for (let i = 0; i < 9; i += 1) { const a = 3.5 + i * 0.27; things.push(bush(c, random, POOL.x + Math.cos(a) * 92, POOL.y + Math.sin(a) * 54, 5 + random() * 3)); }
    return things;
  };

  /* Animals ---------------------------------------------------------------------- */
  const GIRAFFE = {
    name: 'giraffe',
    long: 25, tall: 12, leg: 21, neck: 29, head: 6.4, coat: '#d9a758', dark: '#a87a3a', thick: 2.3, lean: 0.36, base: 3.3, tilt: 0.3, nose: '#b98a52',
    marks: (c, top, tall, long) => { c.fillStyle = '#8a4e22'; for (let y = -34; y < 16; y += 4.3) for (let x = -long * 0.6; x < long; x += 4.6) { const [px, py] = [x + ((y * 5.3) % 3), top + y + ((x * 3.7) % 2)]; c.beginPath(); c.moveTo(px - 1.7, py - 1.2); c.lineTo(px + 0.4, py - 1.8); c.lineTo(px + 1.8, py - 0.2); c.lineTo(px + 0.8, py + 1.7); c.lineTo(px - 1.4, py + 1.2); c.fill(); } },
    horns: (c, head) => { c.strokeStyle = '#6b4524'; c.lineWidth = 0.9; for (const x of [-0.6, 0.6]) { c.beginPath(); c.moveTo(x, -head * 0.3); c.lineTo(x - 0.4, -head * 0.78); c.stroke(); disc(c, x - 0.4, -head * 0.8, 0.7, '#2c1c10'); } },
  };
  const ZEBRA = {
    name: 'zebra',
    long: 21, tall: 9.6, leg: 9, neck: 7, head: 5.4, coat: '#f3f0e8', dark: '#b8b2a6', thick: 1.9, lean: 0.85, base: 3, tilt: 0.55, nose: '#25211e',
    marks: (c, top, tall, long) => { c.strokeStyle = '#1d1a18'; c.lineWidth = 1.15; for (let x = -long * 0.56; x < long * 1.1; x += 2.5) { c.beginPath(); c.moveTo(x, top - 12); c.quadraticCurveTo(x + 1.8, top + tall * 0.3, x - 0.6, top + tall * 1.05); c.stroke(); } },
    horns: (c, head) => { c.strokeStyle = '#1d1a18'; c.lineWidth = 1.7; c.beginPath(); c.moveTo(0, -head * 0.36); c.lineTo(-head * 0.9, -head * 0.1); c.stroke(); c.lineWidth = 0.6; for (const x of [0.25, 0.5, 0.75]) { c.beginPath(); c.moveTo(head * x, -head * 0.36); c.lineTo(head * x, head * 0.3); c.stroke(); } },
  };
  const GAZELLE = {
    name: 'gazelle',
    long: 13, tall: 5.4, leg: 7.6, neck: 5, head: 3.4, coat: '#c98f4e', dark: '#f1e4cb', thick: 1, lean: 0.6, base: 1.5, tilt: 0.4, nose: '#4a3220',
    marks: (c, top, tall, long) => { c.fillStyle = '#3a2718'; c.fillRect(-long * 0.42, top + tall * 0.58, long * 0.84, 1.1); c.fillStyle = '#f6eedd'; c.fillRect(-long * 0.6, top + tall * 0.78, long * 1.2, 2); },
    horns: (c, head) => { c.strokeStyle = '#2b1d12'; c.lineWidth = 0.6; c.beginPath(); c.moveTo(0, -head * 0.3); c.quadraticCurveTo(-1.6, -head * 1.1, 0, -head * 1.6); c.stroke(); },
  };
  const CAMEL = {
    name: 'camel',
    long: 26, tall: 10, leg: 17, neck: 11, head: 6, coat: '#c79c62', dark: '#8f6b3c', thick: 2.4, lean: 1.05, base: 2.6, tilt: 0.1, nose: '#a97e4a',
  };
  const elephant = (state, one) => {
    const drinks = !one.moves && state.herd.out ? 1 : 0;
    const wave = Math.sin(state.time * 1.7 + one.look * 11);
    return {
      long: 42, tall: 22, leg: 15, neck: 5, head: 15, coat: '#8c8780', dark: '#5f5b56', thick: 7.6, lean: 1.25, base: 8, tilt: 0.55, hoof: '#4f4b46', nose: '#8c8780',
      horns: (c, head) => {
        // The head hangs at an angle, so turn it back before the trunk and the ear.
        c.rotate(-0.55);
        c.fillStyle = '#8c8780'; c.beginPath(); c.ellipse(head * 0.32, head * 0.1, head * 0.56, head * 0.6, 0, 0, TAU); c.fill();
        c.strokeStyle = '#837e77'; c.lineCap = 'round';
        const [reach, low] = [head * 0.95 + wave * 1.6 + drinks * 5, head * 1.9 - drinks * 1.4];
        let last = [head * 0.72, head * 0.26];
        for (let k = 1; k <= 12; k += 1) { const t = k / 12; const p = [head * 0.72 + (reach - head * 0.72) * Math.sin(t * 1.6) + t * t * 2.4, head * 0.26 + (low - head * 0.26) * t]; c.lineWidth = head * (0.42 - t * 0.27); c.beginPath(); c.moveTo(...last); c.lineTo(...p); c.stroke(); last = p; }
        if (one.size > 0.7) { c.strokeStyle = '#f4ecd8'; c.lineWidth = 1.5; c.beginPath(); c.moveTo(head * 0.66, head * 0.5); c.quadraticCurveTo(head * 0.9, head * 0.95, head * 1.3, head * 0.82); c.stroke(); }
        disc(c, head * 0.56, -head * 0.06, 0.8, '#1c1713');
        const flap = 1 - Math.max(0, Math.sin(state.time * 2.1 + one.look * 17)) * 0.28;
        c.save(); c.translate(head * 0.2, -head * 0.12); c.scale(flap, 1); c.fillStyle = '#6f6a64'; c.beginPath(); c.moveTo(0, -head * 0.42); c.bezierCurveTo(-head * 0.95, -head * 0.7, -head * 1.05, head * 0.3, -head * 0.4, head * 0.86); c.bezierCurveTo(-head * 0.1, head * 0.62, head * 0.06, head * 0.3, 0, -head * 0.42); c.fill();
        c.fillStyle = 'rgba(190,164,150,.24)'; c.beginPath(); c.ellipse(-head * 0.42, 0, head * 0.28, head * 0.46, 0.2, 0, TAU); c.fill(); c.restore();
      },
    };
  };
  const beast = (kind, one, size, rx) => ({
    x: one.x, y: one.y, shadow: (c) => spot(c, one.x + rx * 0.45, one.y + rx * 0.2, rx, rx * 0.34),
    draw: (c) => drawAnimal(c, kind.name, kind, one, size),
  });

  const drawBoat = (c, { x, y, size, vx }, time) => {
    const tip = Math.sin(time * 1.1 + size * 9) * 0.05;
    spot(c, x + 8, y + 5, 26 * size, 7 * size, 0.2);
    upright(c, x, y, Math.sin(time * 1.4 + size * 5) * 1.2);
    c.scale(Math.sign(vx) * size, size); c.rotate(tip);
    c.strokeStyle = 'rgba(255,255,255,.6)'; c.lineWidth = 1.2; c.beginPath(); c.moveTo(20, 2.4); c.quadraticCurveTo(0, 6, -34, 4.4); c.stroke();
    c.fillStyle = '#5a3a24'; c.beginPath(); c.moveTo(-20, -5); c.quadraticCurveTo(-18, 3.4, -6, 3.6); c.lineTo(10, 3.4); c.quadraticCurveTo(19, 1, 24, -7); c.quadraticCurveTo(2, -3, -20, -5); c.fill();
    c.strokeStyle = '#d8b06a'; c.lineWidth = 1.2; c.beginPath(); c.moveTo(-20, -5); c.quadraticCurveTo(2, -3, 24, -7); c.stroke();
    box(c, 1, -39, 1.6, 36, 0.4, '#6b4b2e');
    const sail = c.createLinearGradient(-18, 0, 14, 0); sail.addColorStop(0, '#fffdf5'); sail.addColorStop(1, '#dccfb0');
    c.fillStyle = sail; c.beginPath(); c.moveTo(16, -10); c.quadraticCurveTo(4, -40, -14, -54); c.quadraticCurveTo(-26, -28, -19, -9); c.quadraticCurveTo(0, -4, 16, -10); c.fill();
    c.strokeStyle = 'rgba(120,96,56,.35)'; c.lineWidth = 0.6; for (const t of [0.3, 0.6]) { c.beginPath(); c.moveTo(-14 - 7 * t, -54 + 42 * t); c.quadraticCurveTo(-14 + 9 * t, -48 + 43 * t, -14 + 27 * t, -54 + 44 * t); c.stroke(); }
    c.strokeStyle = '#6b4b2e'; c.lineWidth = 1.1; c.beginPath(); c.moveTo(17, -9); c.quadraticCurveTo(4, -40, -15, -55); c.stroke();
    disc(c, -11, -8.6, 2, '#5b3a26'); box(c, -13, -7.2, 4, 4, 1, '#c8372d');
  };

  const under = (c, state) => {
    const { time } = state;
    clouds(c, time, [[260, 180, 190, 7], [900, 460, 220, 8]]);
    // Water runs up the sand and back, and foam comes in behind it.
    const wash = 7 + 7 * Math.sin(time * 0.7);
    onGround(c, 0, 0);
    c.fillStyle = 'rgba(178,232,224,.6)'; c.beginPath(); along(c, (y) => -wash + Math.sin(y / 17 + time * 0.6) * 2.4); for (let y = DEEP + 10; y >= -10; y -= 12) c.lineTo(coast(y) + 14, y); c.fill();
    c.lineJoin = 'round';
    c.strokeStyle = 'rgba(255,255,255,.88)'; c.lineWidth = 3; c.beginPath(); along(c, (y) => -wash + Math.sin(y / 17 + time * 0.6) * 2.4); c.stroke();
    for (let k = 0; k < 4; k += 1) {
      const p = (time * 0.055 + k / 4) % 1;
      const out = 118 * (1 - p);
      c.strokeStyle = `rgba(255,255,255,${0.72 * Math.sin(p * Math.PI) ** 0.8})`; c.lineWidth = 1 + p * 3.6;
      c.setLineDash([60 + k * 14, 16 - p * 12, 34, 10]); c.lineDashOffset = k * 41;
      c.beginPath(); along(c, (y) => out + Math.sin(y / 26 + k * 2 + time * 0.25) * (3 + out * 0.05)); c.stroke();
    }
    c.setLineDash([]);
    for (let i = 0; i < 80; i += 1) {
      const y = (i * 97.3) % DEEP;
      const x = coast(y) + 20 + ((i * 53.7) % 230);
      const shine = Math.sin(time * 1.9 + i * 2.4);
      if (shine > 0.2) { c.fillStyle = `rgba(255,255,255,${shine * 0.46})`; c.fillRect(x, y, 5 + (i % 4) * 2, 1.2); }
    }
    for (let i = 0; i < 3; i += 1) { const p = (time * 0.22 + i / 3) % 1; c.strokeStyle = `rgba(214,240,244,${0.5 * (1 - p)})`; c.lineWidth = 1; c.beginPath(); c.ellipse(POOL.x + [20, -34, 44][i], POOL.y + [20, -6, 4][i], 4 + p * 20, 2.6 + p * 12, 0, 0, TAU); c.stroke(); }
    const { x } = state.balloon;
    onGround(c, x + BALLOON * 0.5, 330 + BALLOON * 0.32); c.fillStyle = 'rgba(20,24,34,.2)'; c.beginPath(); c.ellipse(0, 0, 38, 34, 0, 0, TAU); c.fill();
  };

  const BALLOON = 190;
  const FLAMINGOS = Array.from({ length: 13 }, (_, i) => ({ x: POOL.x - 62 + i * 8.6 + Math.sin(i * 5) * 3, y: POOL.y - 25 - Math.sin((i / 12) * Math.PI) * 9 + ((i * 7) % 5) * 3.4, look: i }));
  const drawFlamingo = (c, { x, y, look }, time) => {
    const down = Math.max(0, Math.sin(time * 0.8 + look * 2.3)) ** 0.5;
    upright(c, x, y); c.scale(look % 3 ? 1.1 : -1.1, 1.1);
    c.strokeStyle = '#d9778a'; c.lineWidth = 0.6; c.beginPath(); c.moveTo(-0.4, -9); c.lineTo(-0.4, 0); c.moveTo(0.6, -9); c.lineTo(0.8, 0); c.stroke();
    c.translate(0, -3); c.fillStyle = '#f29aae'; c.beginPath(); c.ellipse(0, -7.4, 3.6, 2.2, -0.2, 0, TAU); c.fill(); c.fillStyle = '#dd6680'; c.beginPath(); c.ellipse(-1.2, -7.2, 2.4, 1.2, -0.2, 0, TAU); c.fill();
    c.strokeStyle = '#f29aae'; c.lineWidth = 1; c.beginPath(); c.moveTo(2.6, -8); c.bezierCurveTo(6.4, -9 + down * 3, 1.6 + down * 4, -14 + down * 6, 4 + down * 1.4, -15.6 + down * 16); c.stroke();
    box(c, 4 + down * 1.4, -16 + down * 16, 2, 1, 0.4, '#2b2020');
  };

  const actors = (state) => [
    ...state.giraffes.map((one) => beast(GIRAFFE, { ...one, down: 0.04 + one.down * 0.12 }, 1, 20)),
    ...state.zebras.map((one) => beast(ZEBRA, one, 1, 13)),
    ...state.gazelles.map((one) => beast(GAZELLE, one, 1, 8)),
    // The trunks and the ears never stop, so the elephants are painted anew each time.
    ...state.herd.elephants.map((one) => ({ ...beast(CAMEL, one, 1, 28 * one.size), draw(c) { upright(c, one.x, one.y); c.scale(one.faces * one.size, one.size); animal(c, elephant(state, one), one); } })),
    ...state.camels.map((one) => {
      const place = { ...one, x: coast(one.y) - 23, faces: -1 };
      const seen = beast(CAMEL, place, 1, 17);
      return { ...seen, draw(c) {
        upright(c, place.x, place.y); c.scale(-1, 1);
        c.fillStyle = '#b98d54'; c.beginPath(); c.ellipse(-2, -27, 7.4, 7, 0, Math.PI, TAU); c.fill();
        seen.draw(c);
        upright(c, place.x, place.y); c.scale(-1, 1);
        box(c, -8, -31, 11, 9, 2.4, one.look ? '#2c7fb0' : '#c8372d'); box(c, -8, -25, 11, 1.4, 0.4, '#f0c65a');
      } };
    }),
    ...state.cars.map((car) => {
      const pose = LOOP.at(car.at);
      const bump = Math.abs(Math.sin(car.at * 0.21)) * 0.7;
      return { x: pose.x, y: pose.y + Math.abs(Math.cos(pose.heading)) * 6, shadow: (c) => boxShadow(c, PICKUP, pose), draw(c) {
        if (car.speed > 6) for (let i = 0; i < 6; i += 1) { const age = (state.time * 0.8 + i / 6) % 1; upright(c, pose.x - Math.cos(pose.heading) * (24 + age * 34), pose.y - Math.sin(pose.heading) * (24 + age * 34), age * 13); disc(c, 0, 0, 4 + age * 11, `rgba(214,176,122,${0.26 * (1 - age)})`); }
        solid(c, `safari${car.colour}`, PICKUP, pickup(car.colour, { guests: true }), pose, bump);
        if (car.speed < 1 && Math.sin(state.time * 5 + car.at) > 0.985) { upright(c, pose.x, pose.y, 18); glow(c, 4, 0, 13, 'rgba(255,255,255,0.95)'); }
      } };
    }),
    ...state.guests.map((person) => ({ x: person.x, y: person.y, draw: (c) => drawPerson(c, { ...person, hat: person.look > 0.6 }) })),
    ...state.boats.map((boat) => ({ x: boat.x, y: boat.y, draw: (c) => drawBoat(c, boat, state.time) })),
    ...FLAMINGOS.map((bird) => ({ x: bird.x, y: bird.y, draw: (c) => drawFlamingo(c, bird, state.time) })),
  ];

  const above = (c, state) => {
    const { balloon, flock, time } = state;
    upright(c, balloon.x, 330, BALLOON + Math.sin(time * 0.5) * 6);
    // The basket, the ropes, the flame and the balloon itself.
    c.strokeStyle = '#4a3b2a'; c.lineWidth = 0.7; for (const x of [-7, -3, 3, 7]) { c.beginPath(); c.moveTo(x, 50); c.lineTo(x * 1.9, 30); c.stroke(); }
    box(c, -7.5, 50, 15, 10, 2, '#8a5f33'); for (let k = 0; k < 4; k += 1) { c.fillStyle = 'rgba(50,30,12,.3)'; c.fillRect(-7.5, 52 + k * 2.2, 15, 0.7); }
    for (const [x, colour] of [[-4, '#5b3a26'], [0.4, '#e0b795'], [4.4, '#7a4e31']]) { disc(c, x, 47, 1.9, colour); box(c, x - 2, 48.4, 4, 2.4, 0.8, colour === '#e0b795' ? '#2c5f9e' : '#efece2'); }
    const shape = new Path2D(); shape.moveTo(-9, 32); shape.bezierCurveTo(-20, 18, -40, 8, -40, -12); shape.bezierCurveTo(-40, -36, -21, -50, 0, -50); shape.bezierCurveTo(21, -50, 40, -36, 40, -12); shape.bezierCurveTo(40, 8, 20, 18, 9, 32); shape.closePath();
    c.save(); c.clip(shape);
    const colours = ['#8a2c58', '#f0a63a', '#fbf3e2', '#c8372d', '#f0a63a', '#fbf3e2', '#c8372d', '#f0a63a', '#8a2c58'];
    colours.forEach((colour, i) => {
      const at = (k) => Math.sin(((k / colours.length) - 0.5) * Math.PI) * 42;
      c.fillStyle = colour; c.beginPath(); c.moveTo(0, -52); c.bezierCurveTo(at(i) * 1.1, -46, at(i) * 1.12, 2, at(i) * 0.2, 34); c.lineTo(at(i + 1) * 0.2, 34); c.bezierCurveTo(at(i + 1) * 1.12, 2, at(i + 1) * 1.1, -46, 0, -52); c.fill();
    });
    const light = c.createRadialGradient(-15, -28, 4, 0, -10, 52); light.addColorStop(0, 'rgba(255,255,255,.42)'); light.addColorStop(0.45, 'rgba(255,255,255,0)'); light.addColorStop(1, 'rgba(40,14,30,.42)');
    c.fillStyle = light; c.fillRect(-44, -54, 88, 92);
    if (balloon.burn > 0) glow(c, 0, 26, 44, `rgba(255,196,90,${0.55 * Math.min(1, balloon.burn)})`);
    c.restore();
    if (balloon.burn > 0) { const tall = 11 + Math.sin(time * 40) * 2.4; c.fillStyle = 'rgba(255,170,50,.9)'; c.beginPath(); c.moveTo(-2.2, 42); c.quadraticCurveTo(0, 42 - tall * 1.9, 2.2, 42); c.fill(); c.fillStyle = 'rgba(255,246,200,.95)'; c.beginPath(); c.moveTo(-1.1, 42); c.quadraticCurveTo(0, 42 - tall, 1.1, 42); c.fill(); }
    // Birds on their way, in the shape of a V.
    for (let i = -4; i <= 4; i += 1) {
      const [x, y] = [flock.x - Math.abs(i) * 15, 420 + i * 15 - (flock.x * 0.16)];
      const wing = Math.sin(time * 6.5 + i) * 4;
      spot(c, x + 48, y + 34, 4, 1.8, 0.16);
      upright(c, x, y, 95); c.fillStyle = '#fbfaf5';
      // Two bent wings and a small body.
      for (const side of [-1, 1]) { c.beginPath(); c.moveTo(1.4, 0); c.quadraticCurveTo(side * 3 + 1, -2.6 - wing, side * 8.4 - 1.4, -wing * 0.9 + 1.4); c.quadraticCurveTo(side * 3, -0.6 - wing * 0.7, -1.4, 0.7); c.fill(); }
      c.beginPath(); c.ellipse(0.3, 0.4, 3, 1, 0.1, 0, TAU); c.fill();
    }
  };

  /* Sound ------------------------------------------------------------------------ */
  const tune = (sound) => {
    sound.stream('lowpass', 380, 0.1);
    const insects = sound.stream('bandpass', 5200, 0.006, { q: 9, rough: 1 });
    const sea = sound.stream('lowpass', 900, 0, { x: 0.8, rough: 0.35 });
    const burner = sound.stream('bandpass', 620, 0, { q: 0.5, rough: 0.6 });
    const cars = [sound.engine(230), sound.engine(230)];
    const next = { bird: 0, elephant: 5, gull: 3 };
    const due = (name, state, from, more) => { if (state.time < next[name]) return false; next[name] = state.time + from + Math.random() * more; return true; };
    return (state, sideOf) => {
      const now = sound.audio.currentTime;
      const near = (x) => { const side = sideOf(x); return [Math.max(0, 1.25 - Math.max(0, Math.abs(side) - 0.6)), Math.max(-1, Math.min(1, side))]; };
      const shore = near(1040);
      sea.side.pan.setTargetAtTime(shore[1] * 0.8, now, 0.2);
      sea.gain.gain.setTargetAtTime((0.05 + 0.13 * (0.5 + 0.5 * Math.sin(state.time * 0.7 - 0.6)) ** 2) * (0.12 + shore[0]), now, 0.2);
      insects.gain.gain.setTargetAtTime((0.07 + 0.05 * Math.sin(state.time * 1.1)) * near(300)[0], now, 0.3);
      const flame = near(state.balloon.x);
      burner.side.pan.setTargetAtTime(flame[1], now, 0.2);
      burner.gain.gain.setTargetAtTime(state.balloon.burn > 0 ? 0.13 * flame[0] : 0, now, 0.08);
      state.cars.forEach((car, i) => { const [loud, side] = near(LOOP.at(car.at).x); cars[i].run(30 + car.speed * 0.9, (0.022 + car.speed * 0.0011) * loud, side, 240 + car.speed * 3); });
      if (due('bird', state, 0.9, 2.6)) {
        const [tone, x] = [1500 + Math.random() * 1900, Math.random() * 1.8 - 0.9];
        for (let i = 0; i < 2 + Math.random() * 3; i += 1) sound.call([[0, tone], [0.07, tone * 1.18], [0.17, tone * 0.86]], { loud: 0.02, x, from: i * 0.24, soft: 0.012 });
      }
      if (due('elephant', state, 13, 14)) {
        const [loud, side] = near(state.herd.elephants[0].x);
        if (loud > 0.1) for (const part of [1, 1.5, 2.02]) sound.call([[0, 260 * part], [0.14, 470 * part], [0.55, 540 * part], [0.85, 430 * part], [1.15, 300 * part]], { wave: 'sawtooth', loud: 0.036 * loud / part, x: side, cut: 2500, shake: 30, soft: 0.04 });
      }
      if (due('gull', state, 5, 7)) { const [loud, side] = near(1100); for (let i = 0; i < 3; i += 1) sound.call([[0, 1150], [0.09, 1560], [0.3, 980]], { wave: 'triangle', loud: 0.024 * loud, x: side, from: i * 0.38, soft: 0.02 }); }
    };
  };

  start('safari', { seed: 44, create, ground, town, under, actors, above, tune, carAt: (car) => LOOP.at(car.at) });
})();
