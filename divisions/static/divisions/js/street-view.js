/* The street on the Transport page. street-traffic.js says who drives where, this file draws it and plays its sounds. */
(() => {
  const plan = window.multitionStreet;
  const kit = window.multitionScene;
  if (!plan || !kit) return;
  const { KINDS, ROUND, CROSS, MIDDLE, ZEBRAS, STOP } = plan;
  const { FLAT, TALL, TAU, shade, box, disc, grain, stand, shadowOf, building, tree, palm, onGround, upright, boxShadow, solid, drawPerson, glow, start } = kit;
  const HALF = 38; // Half the width of a road.
  const WALKWAY = 28;
  const RING = 110;

  const roadShape = (c, extra) => {
    c.beginPath();
    c.rect(-200, MIDDLE - HALF - extra, 1700, 2 * (HALF + extra));
    for (const { x } of [ROUND, CROSS]) c.rect(x - HALF - extra, -200, 2 * (HALF + extra), 1100);
    c.moveTo(ROUND.x + RING + extra, ROUND.y);
    c.arc(ROUND.x, ROUND.y, RING + extra, 0, TAU);
    // Round corners at the crossroads and where the roads meet the roundabout.
    for (const [sx, sy] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
      const from = HALF + extra;
      const to = from + 22;
      c.moveTo(CROSS.x + sx * from, CROSS.y + sy * from);
      c.lineTo(CROSS.x + sx * to, CROSS.y + sy * from);
      c.quadraticCurveTo(CROSS.x + sx * from, CROSS.y + sy * from, CROSS.x + sx * from, CROSS.y + sy * to);
      c.closePath();
    }
  };

  const zebra = (c, x, y, across) => {
    c.save();
    c.translate(x, y);
    if (across) c.rotate(Math.PI / 2);
    for (let at = -HALF + 5; at < HALF - 5; at += 11) box(c, -15, at, 30, 6, 0.5, 'rgba(244,243,236,.93)');
    c.restore();
  };

  const arrow = (c, x, y, turn) => {
    c.save();
    c.translate(x, y);
    c.rotate(turn);
    c.fillStyle = 'rgba(240,239,232,.75)';
    c.beginPath();
    for (const [px, py] of [[-14, -1.3], [2, -1.3], [2, -4.5], [14, 0], [2, 4.5], [2, 1.3], [-14, 1.3]]) c.lineTo(px, py);
    c.fill();
    c.restore();
  };

  const parked = [];
  const paintGround = (c, random, street) => {
    c.fillStyle = '#6f8a4a';
    c.fillRect(-200, -200, 1700, 1100);
    c.fillStyle = c.createPattern(grain(random, 'rgba(38,58,20,.28)', 'rgba(196,205,120,.2)', 5200), 'repeat');
    c.fillRect(-200, -200, 1700, 1100);
    for (let i = 0; i < 60; i += 1) {
      c.fillStyle = random() < 0.5 ? 'rgba(150,120,70,.13)' : 'rgba(50,82,28,.16)';
      c.beginPath();
      c.ellipse(random() * 1280, random() * 611, 14 + random() * 46, 10 + random() * 30, 0, 0, TAU);
      c.fill();
    }
    // Paved yards of the houses and the car park.
    const paving = grain(random, 'rgba(60,50,40,.1)', 'rgba(255,255,255,.1)', 2600);
    for (const [x, y, w, h, colour] of [[-60, -20, 380, 264, '#b9ab95'], [468, -20, 392, 264, '#b7afa3'], [998, -20, 340, 264, '#bbb1a0'], [998, 376, 340, 260, '#b5aa98']]) {
      c.fillStyle = colour; c.fillRect(x, y, w, h);
      c.fillStyle = c.createPattern(paving, 'repeat'); c.fillRect(x, y, w, h);
    }
    box(c, 560, 404, 290, 230, 5, '#55565a');
    c.fillStyle = c.createPattern(paving, 'repeat'); c.fillRect(560, 404, 290, 230);
    c.fillStyle = '#55565a'; c.fillRect(690, 370, 34, 40);

    // Kerb and sidewalk slabs.
    roadShape(c, WALKWAY + 2); c.fillStyle = '#8b8478'; c.fill();
    roadShape(c, WALKWAY); c.fillStyle = '#c9c0b1'; c.fill();
    c.save();
    roadShape(c, WALKWAY); c.clip();
    c.strokeStyle = 'rgba(92,82,68,.3)'; c.lineWidth = 0.7; c.beginPath();
    for (let x = -200; x < 1500; x += 9) { c.moveTo(x, -200); c.lineTo(x, 900); }
    for (let y = -200; y < 900; y += 9) { c.moveTo(-200, y); c.lineTo(1500, y); }
    c.stroke();
    for (let i = 0; i < 1500; i += 1) {
      c.fillStyle = `rgba(${random() < 0.5 ? '90,78,62' : '255,250,238'},${random() * 0.14})`;
      c.fillRect(Math.floor(random() * 188) * 9 - 200, Math.floor(random() * 122) * 9 - 200, 9, 9);
    }
    c.restore();
    roadShape(c, 3.2); c.fillStyle = '#eeeae0'; c.fill();
    // Kerbs painted black and white, as in Kenyan towns.
    c.save(); roadShape(c, 1.6); c.setLineDash([12, 12]); c.strokeStyle = '#26282b'; c.lineWidth = 3.2; c.stroke(); c.restore();

    roadShape(c, 0); c.fillStyle = '#57595c'; c.fill();
    c.save();
    roadShape(c, 0); c.clip();
    c.fillStyle = c.createPattern(grain(random, 'rgba(12,13,15,.13)', 'rgba(205,205,200,.09)', 9000), 'repeat');
    c.fillRect(-200, -200, 1700, 1100);
    // Darker where the wheels go, repaired patches and a few cracks.
    for (const road of Object.values(street.roads)) {
      c.beginPath();
      road.points.forEach(([x, y]) => c.lineTo(x, y));
      c.strokeStyle = 'rgba(16,17,19,.13)'; c.lineWidth = 17; c.stroke();
      c.strokeStyle = 'rgba(120,120,118,.09)'; c.lineWidth = 6; c.stroke();
    }
    for (let i = 0; i < 26; i += 1) {
      const flat = random() < 0.7;
      const [x, y] = flat ? [random() * 1280, MIDDLE - HALF + random() * 60] : [(random() < 0.5 ? ROUND.x : CROSS.x) - 34 + random() * 50, random() * 611];
      box(c, x, y, 12 + random() * 34, 7 + random() * 12, 1.5, `rgba(24,25,28,${0.1 + random() * 0.16})`);
      c.strokeStyle = 'rgba(15,15,17,.2)'; c.lineWidth = 0.4; c.beginPath(); c.moveTo(x, y);
      const slope = random() * 5 - 2.5;
      for (let k = 1; k < 5; k += 1) c.lineTo(x + k * 5, y + k * slope + (random() - 0.5) * 2.5);
      c.stroke();
    }
    c.restore();

    // Markings.
    c.strokeStyle = 'rgba(243,241,232,.88)'; c.lineWidth = 1.7;
    const line = (dash, ...points) => { c.setLineDash(dash); c.beginPath(); points.forEach(([x, y]) => c.lineTo(x, y)); c.stroke(); };
    const middle = (from, to) => line([15, 13], [from, MIDDLE], [to, MIDDLE]);
    middle(-60, ZEBRAS[0] - 28); middle(ZEBRAS[0] + 28, ROUND.x - 140); middle(ROUND.x + 140, ZEBRAS[1] - 28); middle(ZEBRAS[1] + 28, CROSS.x - STOP - 34); middle(CROSS.x + STOP + 34, 1320);
    for (const [x, near] of [[ROUND.x, 140], [CROSS.x, STOP + 34]]) { line([15, 13], [x, -60], [x, MIDDLE - near]); line([15, 13], [x, MIDDLE + near], [x, 680]); }
    for (let arm = 0; arm < 4; arm += 1) {
      c.save(); c.translate(CROSS.x, CROSS.y); c.rotate((arm * Math.PI) / 2);
      line([], [-STOP - 34, 0], [-STOP, 0]);
      c.lineWidth = 3.4; line([], [-STOP + 1, -HALF + 2], [-STOP + 1, -1]); c.lineWidth = 1.7;
      c.restore();
      c.save(); c.translate(ROUND.x, ROUND.y); c.rotate((arm * Math.PI) / 2);
      c.lineWidth = 2.6; line([6, 5], [-116, -HALF + 2], [-116, -2]); c.lineWidth = 1.7;
      // The small island that keeps the two directions apart.
      c.setLineDash([]);
      c.fillStyle = '#c9c0b1'; c.beginPath(); c.moveTo(-138, 0); c.lineTo(-112, -5); c.quadraticCurveTo(-109, 0, -112, 5); c.closePath(); c.fill(); c.stroke();
      c.restore();
      zebra(c, CROSS.x + (arm % 2 ? 0 : (arm - 1) * 61), CROSS.y + (arm % 2 ? (arm - 2) * 61 : 0), arm % 2 === 1);
    }
    c.setLineDash([]);
    for (const x of ZEBRAS) {
      zebra(c, x, MIDDLE);
      c.lineWidth = 2; line([3, 3], [x - 23, MIDDLE - HALF + 2], [x - 23, MIDDLE - 1]); line([3, 3], [x + 23, MIDDLE + 1], [x + 23, MIDDLE + HALF - 2]);
    }
    c.setLineDash([]);
    arrow(c, 772, MIDDLE - 19, 0); arrow(c, 1100, MIDDLE + 19, Math.PI); arrow(c, CROSS.x + 19, 160, Math.PI / 2); arrow(c, CROSS.x - 19, 470, -Math.PI / 2);

    // The island of the roundabout.
    c.save(); c.translate(ROUND.x, ROUND.y);
    disc(c, 0, 0, 51, '#a78f79'); disc(c, 0, 0, 47, '#eeeae0');
    c.beginPath(); c.arc(0, 0, 46, 0, TAU); c.setLineDash([12, 12]); c.strokeStyle = '#26282b'; c.lineWidth = 3; c.stroke(); c.setLineDash([]);
    disc(c, 0, 0, 43.5, '#5f8a3a');
    c.fillStyle = c.createPattern(grain(random, 'rgba(38,58,20,.3)', 'rgba(210,220,130,.22)', 5200), 'repeat'); c.beginPath(); c.arc(0, 0, 43.5, 0, TAU); c.fill();
    for (let i = 0; i < 90; i += 1) { const a = (i / 90) * TAU; disc(c, Math.cos(a) * (31 + random() * 5), Math.sin(a) * (31 + random() * 5), 1.6, ['#e8503a', '#f4c23c', '#ffffff', '#d5488b'][i % 4]); }
    disc(c, 0, 0, 17, '#cfc6b6'); disc(c, 0, 0, 14.5, '#4c9ab0'); disc(c, -3, -3, 9, '#7fc0d0');
    c.restore();

    // The car park.
    c.strokeStyle = 'rgba(243,241,232,.8)'; c.lineWidth = 1.4; c.beginPath();
    for (let x = 574; x <= 838; x += 24) { c.moveTo(x, 416); c.lineTo(x, 466); c.moveTo(x, 516); c.lineTo(x, 566); }
    c.stroke();
    parked.length = 0;
    for (let row = 0; row < 2; row += 1) {
      for (let i = 0; i < 11; i += 1) {
        if (random() < 0.3 || (row === 0 && i > 4 && i < 7)) continue;
        parked.push({ kind: random() < 0.35 ? 'suv' : 'car', look: random(), x: 586 + i * 24, y: 441 + row * 100, heading: random() < 0.5 ? Math.PI / 2 : -Math.PI / 2 });
      }
    }
  };

  const lamp = (c0, x, y, reach) => {
    shadowOf(c0, () => { c0.strokeStyle = 'rgba(18,24,34,.28)'; c0.lineWidth = 1.8; c0.beginPath(); c0.moveTo(x, y); c0.lineTo(x + 27, y + 17); c0.stroke(); });
    return stand(x, y, 26, 48, 52, 50, (c) => {
      c.strokeStyle = '#3c444b'; c.lineWidth = 2; c.lineCap = 'round'; c.beginPath(); c.moveTo(0, 0); c.lineTo(0, -39); c.quadraticCurveTo(0, -44, reach * 6, -44); c.lineTo(reach * 15, -43); c.stroke();
      box(c, reach > 0 ? 11 : -20, -45, 9, 3.6, 1.4, '#e8e6da');
    });
  };

  const shelter = (c0) => {
    shadowOf(c0, () => { c0.fillRect(566, 250, 62, 20); });
    return stand(556, 250, 2, 32, 66, 36, (c) => {
      box(c, 2, -18, 58, 14, 0.6, 'rgba(140,182,196,.6)'); box(c, 8, -7, 44, 3, 1, '#7a4a2a');
      c.fillStyle = '#39424a'; for (const x of [1, 59]) c.fillRect(x, -20, 2, 20);
      box(c, -1, -28, 64, 10, 1, '#a8430a'); c.fillStyle = '#fff'; c.font = '700 6.6px "PT Sans", sans-serif'; c.textAlign = 'center'; c.fillText('BUS STOP', 31, -20.6);
    });
  };

  const buildTown = (c, random) => {
    const houses = [
      { x: -50, y: 40, w: 178, d: 130, h: 92, wall: '#c98d5c', roof: '#a9a39a', shop: [['DUKA', '#1f7a4d'], ['CAFE', '#a8430a'], ['CHEMIST', '#1d6fa5']] },
      { x: 146, y: 62, w: 152, d: 118, h: 58, wall: '#e2d6bd', roof: '#9b5a40', shop: [['BAKERY', '#b8322a'], ['BOOKS', '#2e4d8f']] },
      { x: 500, y: 26, w: 150, d: 124, h: 128, wall: '#8d9ba5', roof: '#9ea3a6', glass: true },
      { x: 672, y: 52, w: 176, d: 128, h: 66, wall: '#ddb98a', roof: '#b3aca0', shop: [['HOTEL', '#7a2a55'], ['PHONES', '#0b6668'], ['SALON', '#c4542a']] },
      { x: 1012, y: 34, w: 136, d: 136, h: 112, wall: '#d9cdb8', roof: '#a49d92', shop: [['BANK', '#163f63'], ['TAILOR', '#93581c']] },
      { x: 1166, y: 50, w: 170, d: 130, h: 74, wall: '#b56a4a', roof: '#8d8f92', shop: [['MARKET', '#3d6b1f'], ['REPAIRS', '#333a40']] },
      { x: 1046, y: 470, w: 128, d: 150, h: 40, wall: '#e6dcc6', roof: '#a4563c' },
      { x: 1196, y: 456, w: 130, d: 170, h: 46, wall: '#c9b79a', roof: '#97999b' },
    ];
    const list = houses.map((house) => building(c, random, house));
    const trees = [[322, 214, 17], [312, 40, 20], [482, 200, 15], [1000, 222, 13], [872, 26, 15], [40, 420, 24], [98, 470, 20], [190, 432, 26], [250, 520, 22], [150, 556, 25], [44, 566, 22], [292, 436, 18], [306, 590, 20], [492, 440, 21], [530, 520, 19], [486, 590, 22], [1018, 420, 17], [1100, 432, 16], [1180, 430, 17], [1262, 424, 18], [866, 590, 15], [212, 612, 20]];
    trees.forEach(([x, y, size]) => list.push(tree(c, random, x, y, size)));
    [[ROUND.x - 21, ROUND.y - 14, 19], [ROUND.x + 23, ROUND.y - 10, 17], [ROUND.x + 2, ROUND.y + 30, 18], [546, 398, 19], [852, 398, 18]].forEach(([x, y, size]) => list.push(palm(c, random, x, y, size)));
    for (const x of [56, 232, 590, 744, 1052, 1210]) { list.push(lamp(c, x, MIDDLE - 63, 1)); list.push(lamp(c, x + 40, MIDDLE + 66, -1)); }
    list.push(shelter(c));
    return list;
  };

  /* Vehicles ----------------------------------------------------------------- */
  const PAINT = ['#f1f1ee', '#d9dcde', '#8f979d', '#2a2e33', '#8e1f22', '#1f4c7d', '#b9b3a4', '#f4f4f2', '#3c5a48', '#c9641e'];
  const slice = (kind, look, z, c) => {
    const { length, width, height } = KINDS[kind];
    const [l, w] = [length / 2, width / 2];
    const colour = PAINT[Math.floor(look * PAINT.length)];
    const wheels = (places, size) => places.forEach((x) => { box(c, x - size / 2, -w + 0.2, size, 3.4, 1, '#15171a'); box(c, x - size / 2, w - 3.6, size, 3.4, 1, '#15171a'); });
    const lights = (front, back) => {
      for (const side of [-1, 1]) { box(c, front - 2.4, side * (w - 4) - 2, 2.6, 4, 0.8, '#fbf6dc'); box(c, back - 0.2, side * (w - 3.6) - 1.8, 1.8, 3.6, 0.6, '#8e1512'); }
    };
    if (kind === 'motorbike') {
      const shirt = ['#d8e04a', '#f08a24', '#2f6fb0', '#b3262b'][Math.floor(look * 40) % 4];
      if (z < 6) box(c, -10.5, -1.1, 21, 2.2, 1, z < 1 ? '#15171a' : '#24272b');
      if (z >= 4 && z < 9) { box(c, -8, -2, 15, 4, 1.8, ['#a51d20', '#1b3f7a', '#202327'][Math.floor(look * 70) % 3]); if (z > 7) { box(c, 5, -4.6, 1.5, 9.2, 0.6, '#1c1e21'); box(c, 8, -1.3, 2, 2.6, 0.8, '#fbf6dc'); } }
      if (z >= 7 && z < 15.5) {
        const lean = (z - 7) * 0.1;
        c.fillStyle = shade(shirt, 0.72 + z * 0.022); c.beginPath(); c.ellipse(-1 + lean, 0, 3, 4.1, 0, 0, TAU); c.fill();
        if (z > 10 && z < 13) { box(c, 0, -5, 6, 1.7, 0.8, shade(shirt, 0.9)); box(c, 0, 3.3, 6, 1.7, 0.8, shade(shirt, 0.9)); }
        if (look > 0.45) { c.fillStyle = ['#7a3b6d', '#e7e2d6', '#365f4b'][Math.floor(look * 90) % 3]; c.beginPath(); c.ellipse(-7, 0, 2.8, 3.9, 0, 0, TAU); c.fill(); }
      }
      if (z >= 15.5) { const r = z > height - 1.5 ? 2 : 2.9; disc(c, 0, 0, r, look > 0.5 ? '#f2f2ef' : '#1d2126'); if (look > 0.45) disc(c, -7, 0, r, '#c7332c'); }
      return;
    }
    const long = kind === 'bus' || kind === 'lorry';
    if (z < 2.5) { box(c, -l + 2, -w + 1.6, length - 4, width - 3.2, 3, '#1b1d20'); wheels(long ? [l - 17, -l + 26, -l + 16] : [l - 9.5, -l + 9.5], long ? 10 : 8.6); return; }
    if (kind === 'car' || kind === 'suv') {
      const belt = kind === 'suv' ? 10 : 8;
      if (z < belt) {
        const pull = z < 4 ? 0.8 : 0;
        box(c, -l + pull, -w + pull / 2, length - 2 * pull, width - pull, 5.6, shade(colour, 0.62 + (z / belt) * 0.4));
        if (z < 4.4) wheels([l - 9.5, -l + 9.5], 8.4);
        if (z > 3.6 && z < 6.6) lights(l, -l);
        if (z > belt - 1.4) {
          c.fillStyle = shade(colour, 1.12); c.beginPath(); c.roundRect(-l + 1.4, -w + 1.2, length - 2.8, width - 2.4, 4.6); c.fill();
          c.strokeStyle = shade(colour, 0.72); c.lineWidth = 0.5; c.beginPath(); c.moveTo(l - 13, -w + 4); c.lineTo(l - 2.5, -w + 5); c.moveTo(l - 13, w - 4); c.lineTo(l - 2.5, w - 5); c.stroke();
          for (const side of [-1, 1]) box(c, 6.5, side * (w + 0.4) - 1, 2.4, 2, 0.6, shade(colour, 0.7));
        }
        return;
      }
      const up = (z - belt) / (height - belt);
      const front = (kind === 'suv' ? 10 : 9) - up * 6.5;
      const back = kind === 'suv' ? -l + 2.6 + up * 1.6 : -l + 6 + up * 5;
      const thin = 1.5 + up * 1.7;
      if (z < height - 1.6) {
        box(c, back, -w + thin, front - back, width - 2 * thin, 3, `hsl(205 26% ${15 + up * 12}%)`);
        c.fillStyle = shade(colour, 0.88); for (const side of [-1, 1]) c.fillRect((front + back) / 2 - 0.9, side * (w - thin) - 0.6, 1.8, 1.2);
      } else {
        box(c, back + 0.4, -w + thin, front - back - 0.8, width - 2 * thin, 2.8, shade(colour, 1.05));
        const shine = c.createLinearGradient(0, -w, 0, w); shine.addColorStop(0, 'rgba(255,255,255,.42)'); shine.addColorStop(0.55, 'rgba(255,255,255,0)');
        box(c, back + 0.4, -w + thin, front - back - 0.8, width - 2 * thin, 2.8, shine);
      }
      return;
    }
    if (kind === 'lorry') {
      const load = ['#d8d4c8', '#2f6b4f', '#b8562a', '#e9e7e1'][Math.floor(look * 40) % 4];
      if (z < 6) { box(c, -l, -w + 2, length - 3, width - 4, 1, '#2a2d31'); wheels([l - 14, -l + 24, -l + 14], 10); if (z > 4) lights(l, -l); }
      if (z < 24) {
        const glass = z > 13 && z < 20;
        box(c, l - 20, -w + 1.2, 20 - Math.max(0, z - 13) * 0.35, width - 2.4, 2.6, glass ? '#1f2d38' : shade(colour, 0.7 + z * 0.018));
        if (glass) box(c, l - 20, -w + 1.2, 6, width - 2.4, 1, shade(colour, 1));
      }
      if (z >= 5) {
        box(c, -l, -w, length - 22.5, width, 1, shade(load, z > height - 1.6 ? 1.1 : 0.66 + z * 0.011));
        if (z > height - 1.6) { c.strokeStyle = shade(load, 0.8); c.lineWidth = 0.6; c.beginPath(); for (let x = -l + 6; x < l - 24; x += 7) { c.moveTo(x, -w + 1); c.lineTo(x, w - 1); } c.stroke(); }
      }
      return;
    }
    // Bus and matatu: a long box with a band of windows.
    const bus = kind === 'bus';
    const body = bus ? ['#1d5f9b', '#a8322a', '#2d7a4b'][Math.floor(look * 30) % 3] : '#f3f2ec';
    const stripe = bus ? '#f3efe4' : ['#f2c31b', '#3fa14a', '#d8432f'][Math.floor(look * 30) % 3];
    const [low, high] = bus ? [13, 23] : [11, 18];
    const nose = Math.max(0, z - low) * (bus ? 0.12 : 0.55);
    if (z < low) {
      box(c, -l, -w, length, width, bus ? 3 : 4.4, z > low - 4.5 && z < low - 1.8 ? stripe : shade(body, 0.66 + (z / low) * 0.32));
      if (z < 5) wheels(bus ? [l - 18, -l + 22] : [l - 11, -l + 11], bus ? 11 : 9);
      if (z > 4 && z < 8) lights(l, -l);
    } else if (z < high) {
      box(c, -l + 0.4, -w + 0.3, length - 0.8 - nose, width - 0.6, bus ? 2.4 : 3.6, '#1d2a34');
      c.fillStyle = body; for (let x = -l + 3; x < l - nose - 8; x += bus ? 11.5 : 12) for (const side of [-w + 0.2, w - 1.6]) c.fillRect(x, side, 1.6, 1.4);
    } else {
      box(c, -l + 0.4, -w + 0.4, length - 0.8 - nose, width - 0.8, bus ? 2.6 : 3.4, shade(body, z > height - 1.6 ? 1.14 : 0.92));
      if (z > height - 1.6) {
        if (bus) { box(c, -8, -6, 24, 12, 1.4, '#dfe3e4'); for (let x = -5; x < 14; x += 4) box(c, x, -4.6, 1.4, 9.2, 0.3, '#9aa3a8'); box(c, -l + 14, -4, 9, 8, 1, shade(body, 0.86)); box(c, l - 22, -4, 9, 8, 1, shade(body, 0.86)); }
        else { c.strokeStyle = '#7d8286'; c.lineWidth = 0.9; c.beginPath(); for (let x = -l + 9; x < 11; x += 5) { c.moveTo(x, -w + 3); c.lineTo(x, w - 3); } c.moveTo(-l + 8, -w + 3); c.lineTo(11, -w + 3); c.moveTo(-l + 8, w - 3); c.lineTo(11, w - 3); c.stroke(); if (look > 0.4) { box(c, -l + 11, -5, 13, 8, 1.4, '#7a5b3a'); box(c, -5, -3, 9, 8, 1.4, '#35598a'); } }
      }
    }
  };

  const drawVehicle = (c, vehicle, pose, time) => {
    solid(c, `${vehicle.kind}${Math.floor(vehicle.look * 90)}`, KINDS[vehicle.kind], (p, z) => slice(vehicle.kind, vehicle.look, z, p), pose);
    if (!vehicle.shape) return;
    const { length, width } = vehicle.shape;
    const side = vehicle.kind === 'motorbike' ? 0 : width / 2 - 3.6;
    onGround(c, pose.x, pose.y, vehicle.kind === 'motorbike' ? 8 : 6, pose.heading);
    if (vehicle.brakes) for (const y of side ? [-side, side] : [0]) { glow(c, -length / 2, y, 8, 'rgba(255,38,24,.85)'); box(c, -length / 2 - 0.3, y - 1.8, 2, 3.6, 0.6, '#ff4a35'); }
    if (vehicle.signal && time % 0.8 < 0.45) for (const x of [length / 2 - 2, -length / 2 + 1]) glow(c, x, vehicle.signal * (width / 2 - 1), 6.5, 'rgba(255,166,28,.95)');
  };

  /* Traffic lights ------------------------------------------------------------ */
  const POLES = [[0, -STOP - 2, -HALF - 7], [1, HALF + 7, -STOP - 2], [2, STOP + 2, HALF + 7], [3, -HALF - 7, STOP + 2]].map(([arm, x, y]) => ({ arm, x: CROSS.x + x, y: CROSS.y + y }));
  const drawPole = (c, { arm, x, y }, street) => {
    const colour = street.lightOf(arm);
    onGround(c, x, y);
    c.strokeStyle = 'rgba(14,18,26,.3)'; c.lineWidth = 2; c.beginPath(); c.moveTo(0, 0); c.lineTo(17, 11); c.stroke();
    upright(c, x, y);
    box(c, -1.2, -24, 2.4, 24, 0.6, '#3b4248'); box(c, -2.4, -2, 4.8, 2.6, 0.8, '#2a2f34');
    box(c, -5.4, -46, 10.8, 25, 2.2, '#f0d22e'); box(c, -4.5, -45.2, 9, 23.4, 1.8, '#15181b');
    [['red', '#ff3b2f', '#4a1512'], ['amber', '#ffb321', '#4a3410'], ['green', '#2fe06d', '#0f3d20']].forEach(([name, on, off], i) => {
      const at = -41.4 + i * 7.9;
      if (name === colour) { const glow = c.createRadialGradient(0, at, 0, 0, at, 12); glow.addColorStop(0, `${on}bb`); glow.addColorStop(1, `${on}00`); c.fillStyle = glow; c.fillRect(-12, at - 12, 24, 24); }
      disc(c, 0, at, 3.1, name === colour ? on : off);
    });
    const walk = street.walking();
    box(c, 5.8, -29, 6.4, 8, 1, '#15181b'); disc(c, 9, -25, 2.2, walk ? '#2fe06d' : '#e2382c');
  };

  const drawHonk = (c, vehicle, pose, age) => {
    upright(c, pose.x, pose.y, vehicle.shape.height + 6);
    c.translate(Math.cos(pose.heading) * vehicle.shape.length * 0.5, Math.sin(pose.heading) * vehicle.shape.length * 0.36);
    c.strokeStyle = `rgba(255,255,255,${0.95 * (1 - age)})`; c.lineWidth = 1.9; c.lineCap = 'round';
    for (let i = 0; i < 3; i += 1) { c.beginPath(); c.arc(0, 0, 5 + i * 4.6 + age * 4, -1.2 * Math.PI / 2 - 0.55, -1.2 * Math.PI / 2 + 1.1); c.stroke(); }
  };

  /* Sound -------------------------------------------------------------------- */
  const HORNS = { car: [415, 523], suv: [349, 440], matatu: [466, 587, 698], bus: [185, 233], lorry: [147, 185], motorbike: [590, 640] };
  const LOUD = { motorbike: 0.05, lorry: 0.06, bus: 0.06, matatu: 0.035, suv: 0.02, car: 0.018 };

  const horn = (sound, { kind, look }, x) => {
    const tones = HORNS[kind].map((tone) => tone * (0.97 + look * 0.06));
    const how = { x, loud: 0.1, cut: 2100, soft: 0.012, wave: kind === 'motorbike' ? 'square' : 'sawtooth' };
    if (kind === 'matatu') { tones.forEach((tone, i) => sound.call([[i === 2 ? 0.34 : 0.13, tone]], { ...how, from: i * 0.17 })); return; }
    const blasts = kind === 'motorbike' ? [[0, 0.09], [0.15, 0.12]] : Math.random() < 0.5 ? [[0, 0.42]] : [[0, 0.12], [0.2, 0.3]];
    for (const [from, long] of blasts) tones.forEach((tone) => sound.call([[long, tone]], { ...how, from }));
  };

  const tune = (sound) => {
    const hum = sound.stream('lowpass', 260, 0.2);
    const hiss = sound.stream('bandpass', 1100, 0, { q: 0.5 });
    const voices = Array.from({ length: 7 }, () => ({ id: 0, engine: sound.engine(200) }));
    const heard = new WeakSet();
    let nextBeep = 0;
    return (street, sideOf) => {
      const now = sound.audio.currentTime;
      const vehicles = street.vehicles.map((vehicle) => ({ vehicle, side: sideOf(street.pose(vehicle).x) })).filter(({ side }) => Math.abs(side) < 1.15);
      const total = vehicles.reduce((sum, { vehicle }) => sum + vehicle.speed, 0);
      hum.gain.gain.setTargetAtTime(0.16 + Math.min(0.3, total / 3200), now, 0.4);
      hiss.gain.gain.setTargetAtTime(Math.min(0.12, total / 9000), now, 0.4);
      const chosen = vehicles.sort((a, b) => LOUD[b.vehicle.kind] - LOUD[a.vehicle.kind]).slice(0, voices.length);
      const free = voices.filter(({ id }) => !chosen.some(({ vehicle }) => vehicle.id === id));
      for (const { vehicle: { id, kind, speed }, side } of chosen) {
        let voice = voices.find((one) => one.id === id);
        if (!voice) { voice = free.pop(); voice.id = id; }
        const bike = kind === 'motorbike';
        const heavy = kind === 'bus' || kind === 'lorry';
        const turns = (bike ? 62 : heavy ? 26 : 38) + (speed % 38) * (bike ? 1.9 : heavy ? 0.6 : 0.9);
        voice.engine.run(turns, LOUD[kind] * (0.5 + speed / 110), side, (bike ? 620 : heavy ? 210 : 260) + speed * 2.4);
      }
      free.forEach((voice) => { voice.id = 0; voice.engine.run(30, 0, 0); });
      for (const honk of street.honks) {
        if (heard.has(honk)) continue;
        heard.add(honk);
        const found = vehicles.find(({ vehicle }) => vehicle === honk.vehicle);
        if (found) horn(sound, honk.vehicle, found.side);
      }
      if (street.walking() && street.time > nextBeep) { nextBeep = street.time + 0.32; sound.call([[0.06, 1180]], { loud: 0.028, x: sideOf(CROSS.x), soft: 0.005 }); }
    };
  };

  start('street', {
    seed: 20,
    create: (small) => plan.create(small ? { vehicles: 15, people: 16 } : {}),
    ground: paintGround,
    town(c, random, street, flat) {
      const things = buildTown(c, random);
      for (const car of parked) {
        boxShadow(c, KINDS[car.kind], car);
        flat();
        things.push({ y: car.y + 12, draw: (pen) => drawVehicle(pen, car, car, 0) });
      }
      return things;
    },
    actors: (street) => [
      ...street.vehicles.map((vehicle) => {
        const pose = street.pose(vehicle);
        return {
          x: pose.x, y: pose.y + Math.abs(Math.cos(pose.heading)) * vehicle.shape.width * 0.3,
          shadow: (c) => boxShadow(c, vehicle.shape, pose), draw: (c) => drawVehicle(c, vehicle, pose, street.time),
        };
      }),
      ...street.people.map((person) => ({ x: person.x, y: person.y, reach: 12, draw: (c) => drawPerson(c, person) })),
      ...POLES.map((pole) => ({ x: pole.x, y: pole.y, draw: (c) => drawPole(c, pole, street) })),
    ],
    above: (c, street) => street.honks.forEach(({ vehicle, time }) => drawHonk(c, vehicle, street.pose(vehicle), Math.min(1, street.time - time))),
    tune,
  });
})();
