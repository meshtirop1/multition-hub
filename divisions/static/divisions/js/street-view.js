/* Draws the street of street-traffic.js as a drone would film it, and makes its sounds. No pictures and no
   recordings are loaded: everything is drawn and played by this file. Without it the page shows a still drawing. */
(() => {
  const root = document.querySelector('[data-street]');
  const plan = window.multitionStreet;
  const canvas = root?.querySelector('canvas');
  const pen = canvas?.getContext('2d', { alpha: false });
  if (!pen || !plan || !pen.roundRect) return;

  const { KINDS, ROUND, CROSS, MIDDLE, ZEBRAS, STOP } = plan;
  const WIDE = 1280;
  const HIGH = 440;
  const FLAT = 0.72; // The camera looks down at an angle: the ground gets shorter,
  const TALL = 0.7; // and what stands up shows its height.
  const HALF = 38; // Half the width of a road.
  const WALKWAY = 28;
  const RING = 110;
  const TAU = Math.PI * 2;

  // The same town at every visit.
  const seeded = (seed) => () => {
    seed = (seed + 0x6D2B79F5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  const shade = (hex, by) => {
    const n = parseInt(hex.slice(1), 16);
    return `rgb(${[n >> 16, (n >> 8) & 255, n & 255].map((c) => Math.round(Math.min(255, by > 1 ? c + (255 - c) * (by - 1) : c * by))).join()})`;
  };
  const box = (c, x, y, w, h, r, fill) => { c.fillStyle = fill; c.beginPath(); c.roundRect(x, y, w, h, r); c.fill(); };
  const disc = (c, x, y, r, fill) => { c.fillStyle = fill; c.beginPath(); c.arc(x, y, r, 0, TAU); c.fill(); };
  const sheet = (w, h) => Object.assign(document.createElement('canvas'), { width: Math.max(1, Math.ceil(w)), height: Math.max(1, Math.ceil(h)) });

  let scale = 1; // Pixels of the canvas for one unit of the street.
  let camera = { x: 0, y: 0 };
  let ground = null;
  let things = [];
  let layers = new Map();

  /* The ground ------------------------------------------------------------- */
  const grain = (random, dark, light, amount) => {
    const tile = sheet(160, 160);
    const c = tile.getContext('2d');
    for (let i = 0; i < amount; i += 1) {
      c.fillStyle = random() < 0.5 ? dark : light;
      const size = 0.6 + random() * 1.1;
      c.fillRect(random() * 160, random() * 160, size, size);
    }
    return tile;
  };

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

  /* What stands on the ground ------------------------------------------------ */
  // Each thing: where its foot is, and a picture with that foot at (left, top).
  const stand = (x, y, left, top, w, h, draw) => {
    const picture = sheet(w * scale, h * scale);
    const c = picture.getContext('2d');
    c.scale(scale, scale);
    c.translate(left, top);
    draw(c);
    return { y, picture, at: [x - left, y * FLAT - top], size: [w, h] };
  };
  const shadowOf = (c, draw) => { c.save(); c.fillStyle = 'rgba(18,24,34,.3)'; draw(); c.restore(); };

  const building = (c0, random, { x, y, w, d, h, wall, roof, shop, glass }) => {
    shadowOf(c0, () => {
      const [sx, sy] = [h * 0.5, h * 0.32];
      c0.beginPath();
      for (const [px, py] of [[x, y + d], [x + sx, y + d + sy], [x + w + sx, y + d + sy], [x + w + sx, y + sy], [x + w, y]]) c0.lineTo(px, py);
      c0.fill();
    });
    const up = h * TALL;
    const deep = d * FLAT;
    return stand(x, y + d, 6, up + deep + 14, w + 12, up + deep + 18, (c) => {
      const front = c.createLinearGradient(0, -up, 0, 0);
      front.addColorStop(0, shade(wall, 1.06)); front.addColorStop(1, shade(wall, 0.78));
      c.fillStyle = front; c.fillRect(0, -up, w, up);
      const floors = Math.max(1, Math.round((h - (shop ? 26 : 6)) / 24));
      const floorUp = (up - (shop ? 18 : 3)) / floors;
      for (let floor = 0; floor < floors; floor += 1) {
        const top = -up + floor * floorUp + floorUp * 0.24;
        if (glass) {
          box(c, 3, top - 2, w - 6, floorUp * 0.78, 0.5, '#36566b');
          for (let at = 3; at < w - 8; at += 11) box(c, at + 0.6, top - 1.4, 9.8, floorUp * 0.7, 0.4, `hsl(203 ${28 + random() * 22}% ${34 + random() * 26}%)`);
        } else {
          for (let at = 8; at < w - 12; at += 19) {
            box(c, at - 1, top - 1, 12, floorUp * 0.56 + 2, 0.6, shade(wall, 1.35));
            box(c, at, top, 10, floorUp * 0.56, 0.4, random() < 0.16 ? '#e9c987' : `hsl(207 24% ${22 + random() * 18}%)`);
            c.fillStyle = 'rgba(255,255,255,.22)'; c.fillRect(at + 1, top + 0.8, 3, floorUp * 0.42);
            if (random() < 0.3) box(c, at - 2, top + floorUp * 0.56, 14, 2.4, 0.3, shade(wall, 0.55));
          }
        }
      }
      if (shop) {
        c.fillStyle = '#2b3138'; c.fillRect(3, -15, w - 6, 15);
        const part = (w - 6) / shop.length;
        shop.forEach(([name, colour], i) => {
          const left = 3 + i * part;
          box(c, left + 3, -11, part * 0.52, 11, 0.4, '#7fa3b4'); box(c, left + 3, -11, part * 0.52, 3, 0.4, 'rgba(255,255,255,.35)');
          box(c, left + part * 0.64, -11.5, part * 0.24, 11.5, 0.4, '#4a3527');
          for (let s = 0; s < part - 2; s += 5) { c.fillStyle = (s / 5) % 2 ? '#f3efe6' : colour; c.fillRect(left + 1 + s, -16, Math.min(5, part - 2 - s), 6); }
          box(c, left + 1, -24, part - 2, 8, 0.6, colour);
          c.fillStyle = '#fff'; c.font = '700 6.4px "PT Sans", sans-serif'; c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText(name, left + part / 2, -19.8, part - 6);
        });
      }
      // The roof with its edge, tanks and fans.
      c.fillStyle = shade(roof, 0.62); c.fillRect(-1.5, -up - deep - 1.5, w + 3, deep + 4);
      c.fillStyle = shade(roof, 1.12); c.fillRect(0, -up - deep, w, deep);
      c.fillStyle = roof; c.fillRect(3, -up - deep + 3, w - 6, deep - 5);
      c.fillStyle = 'rgba(20,24,30,.25)'; c.fillRect(3, -up - deep + 3, w - 6, 3.4); c.fillRect(3, -up - deep + 3, 4, deep - 5);
      c.fillStyle = c.createPattern(grain(random, 'rgba(20,20,20,.09)', 'rgba(255,255,255,.09)', 1500), 'repeat'); c.fillRect(3, -up - deep + 3, w - 6, deep - 5);
      for (let i = 0; i < w / 42; i += 1) {
        const px = 14 + random() * (w - 34);
        const py = -up - deep + 13 + random() * Math.max(1, deep - 28);
        if (random() < 0.5) {
          c.fillStyle = 'rgba(15,18,24,.32)'; c.beginPath(); c.ellipse(px + 6, py + 3, 8, 5, 0, 0, TAU); c.fill();
          const tank = random() < 0.5 ? '#23272c' : '#2f6f9f';
          c.fillStyle = shade(tank, 0.8); c.fillRect(px - 6, py - 9, 12, 10); c.beginPath(); c.ellipse(px, py + 1, 6, 3.6, 0, 0, TAU); c.fill();
          c.fillStyle = shade(tank, 1.25); c.beginPath(); c.ellipse(px, py - 9, 6, 3.6, 0, 0, TAU); c.fill();
        } else {
          box(c, px + 3, py + 1, 13, 7, 0.5, 'rgba(15,18,24,.3)');
          box(c, px - 1, py - 6, 14, 11, 0.6, '#9da3a6'); box(c, px, py - 6, 12, 6, 0.6, '#d6dadb'); disc(c, px + 6, py - 3, 2.3, '#6c7376');
        }
      }
    });
  };

  const tree = (c0, random, x, y, size) => {
    shadowOf(c0, () => { c0.beginPath(); c0.ellipse(x + size * 0.8, y + size * 0.5, size * 1.05, size * 0.85, 0.3, 0, TAU); c0.fill(); });
    const hue = 84 + random() * 28;
    return stand(x, y, size * 1.5, size * 2.6, size * 3, size * 2.8, (c) => {
      c.strokeStyle = '#55402c'; c.lineWidth = size * 0.17; c.lineCap = 'round'; c.beginPath(); c.moveTo(0, 0); c.lineTo(0, -size * 1.1); c.stroke();
      for (let i = 0; i < 170; i += 1) {
        const part = i / 170;
        const a = random() * TAU;
        const r = Math.sqrt(random()) * size * (1.08 - part * 0.3);
        const [px, py] = [Math.cos(a) * r - part * size * 0.16, -size * (1.05 + part * 0.42) + Math.sin(a) * r * 0.72];
        disc(c, px, py, size * (0.12 + random() * 0.13), `hsl(${hue + random() * 14} ${34 + random() * 16}% ${15 + part * 23 + random() * 7}%)`);
      }
    });
  };

  const palm = (c0, random, x, y, size) => {
    shadowOf(c0, () => { c0.beginPath(); c0.ellipse(x + size * 1.1, y + size * 0.6, size * 0.8, size * 0.5, 0.3, 0, TAU); c0.fill(); });
    return stand(x, y, size * 1.4, size * 3, size * 2.8, size * 3.1, (c) => {
      c.lineCap = 'round';
      for (let i = 0; i < 9; i += 1) { c.strokeStyle = i % 2 ? '#8a7355' : '#76603f'; c.lineWidth = size * 0.16 - i * 0.14; c.beginPath(); c.moveTo(i * 0.25, -i * size * 0.2); c.lineTo(i * 0.25 + 0.2, -(i + 1) * size * 0.2); c.stroke(); }
      for (let i = 0; i < 15; i += 1) {
        const a = (i / 15) * TAU + random() * 0.3;
        c.strokeStyle = `hsl(${88 + random() * 22} 40% ${20 + (i % 5) * 5}%)`; c.lineWidth = size * 0.13;
        c.beginPath(); c.moveTo(2, -size * 1.85); c.quadraticCurveTo(2 + Math.cos(a) * size * 0.7, -size * 2.2 + Math.sin(a) * size * 0.25, 2 + Math.cos(a) * size * 1.15, -size * 1.75 + Math.sin(a) * size * 0.6); c.stroke();
      }
    });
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

  /* Vehicles: thin slices on top of each other, so they look solid from every side -------------------------- */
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

  const THIN = 1.2;
  const layersOf = (kind, look) => {
    const key = `${kind}${Math.floor(look * 90)}`;
    if (!layers.has(key)) {
      const { length, width, height } = KINDS[kind];
      const [w, h] = [length + 6, width + 6];
      const made = [];
      for (let z = 0; z < height; z += THIN) {
        const picture = sheet(w * scale, h * scale);
        const c = picture.getContext('2d');
        c.scale(scale, scale);
        c.translate(w / 2, h / 2);
        slice(kind, look, z, c);
        made.push(picture);
      }
      layers.set(key, { made, w, h });
    }
    return layers.get(key);
  };

  const onGround = (c, x, y, z = 0, heading = 0) => {
    c.setTransform(scale, 0, 0, scale, -camera.x * scale, -camera.y * scale);
    c.translate(x, y * FLAT - z * TALL);
    c.scale(1, FLAT);
    if (heading) c.rotate(heading);
  };

  const drawShadow = (c, { kind }, pose) => {
    const { length, width, height } = KINDS[kind];
    const [ox, oy] = [height * 0.5, height * 0.32];
    const [cos, sin] = [Math.cos(-pose.heading), Math.sin(-pose.heading)];
    onGround(c, pose.x, pose.y, 0, pose.heading);
    c.fillStyle = 'rgba(14,18,26,.34)';
    c.beginPath();
    for (let i = 0; i <= 4; i += 1) {
      const [dx, dy] = [(ox * i) / 4, (oy * i) / 4];
      c.roundRect(-length / 2 + dx * cos - dy * sin, -width / 2 + dx * sin + dy * cos, length, width, 4);
    }
    c.fill();
  };

  const drawVehicle = (c, vehicle, pose, time) => {
    const { made, w, h } = layersOf(vehicle.kind, vehicle.look);
    onGround(c, pose.x, pose.y, 0, pose.heading);
    const here = c.getTransform();
    made.forEach((picture, i) => {
      c.setTransform(here.a, here.b, here.c, here.d, here.e, here.f - i * THIN * TALL * scale);
      c.drawImage(picture, -w / 2, -h / 2, w, h);
    });
    if (!vehicle.shape) return;
    const { length, width } = vehicle.shape;
    const side = vehicle.kind === 'motorbike' ? 0 : width / 2 - 3.6;
    onGround(c, pose.x, pose.y, vehicle.kind === 'motorbike' ? 8 : 6, pose.heading);
    const glow = (x, y, size, colour) => {
      const light = c.createRadialGradient(x, y, 0, x, y, size);
      light.addColorStop(0, colour); light.addColorStop(1, colour.replace(/[\d.]+\)$/, '0)'));
      c.fillStyle = light; c.fillRect(x - size, y - size, 2 * size, 2 * size);
    };
    if (vehicle.brakes) for (const y of side ? [-side, side] : [0]) { glow(-length / 2, y, 8, 'rgba(255,38,24,.85)'); box(c, -length / 2 - 0.3, y - 1.8, 2, 3.6, 0.6, '#ff4a35'); }
    if (vehicle.signal && time % 0.8 < 0.45) for (const x of [length / 2 - 2, -length / 2 + 1]) glow(x, vehicle.signal * (width / 2 - 1), 6.5, 'rgba(255,166,28,.95)');
  };

  /* People and traffic lights ------------------------------------------------ */
  const SKIN = ['#5b3a26', '#7a4e31', '#4a2f20', '#8d5d3b', '#a9744d'];
  const CLOTHES = ['#c8372d', '#2c5f9e', '#f0b429', '#efece2', '#3c7d4e', '#7c3f86', '#e07b39', '#30353b', '#4fa3a5'];
  const drawPerson = (c, person) => {
    const n = Math.floor(person.look * 997);
    onGround(c, person.x, person.y);
    c.fillStyle = 'rgba(14,18,26,.32)'; c.beginPath(); c.ellipse(5, 3.4, 7, 2.4, 0.55, 0, TAU); c.fill();
    c.setTransform(scale, 0, 0, scale, -camera.x * scale, -camera.y * scale);
    c.translate(person.x, person.y * FLAT);
    c.scale(Math.sign(person.faces || 1) * 1.05, 1.05);
    const swing = person.moves ? Math.sin(person.stride) * 2.5 : 0;
    const trousers = ['#23303f', '#4b4034', '#1d1f22', '#6b6f73'][n % 4];
    const top = CLOTHES[n % CLOTHES.length];
    const skirt = n % 3 === 0;
    c.lineCap = 'round'; c.lineWidth = 2; c.strokeStyle = skirt ? SKIN[n % 5] : trousers;
    c.beginPath(); c.moveTo(-0.6, -7); c.lineTo(-0.8 - swing, 0); c.moveTo(0.6, -7); c.lineTo(0.8 + swing, 0); c.stroke();
    if (skirt) { c.fillStyle = shade(top, 0.86); c.beginPath(); c.moveTo(-1.8, -9); c.lineTo(1.8, -9); c.lineTo(3.2, -2.8); c.lineTo(-3.2, -2.8); c.fill(); }
    c.lineWidth = 1.5; c.strokeStyle = SKIN[n % 5]; c.beginPath(); c.moveTo(-1.8, -12); c.lineTo(-2.4 + swing * 0.8, -7.4); c.moveTo(1.8, -12); c.lineTo(2.4 - swing * 0.8, -7.4); c.stroke();
    box(c, -2.5, -13.6, 5, 7.2, 1.7, top); box(c, -2.5, -13.6, 2, 7.2, 1.4, 'rgba(255,255,255,.16)');
    if (n % 4 === 1) box(c, -4, -13, 2.4, 5, 1, '#3a2c22');
    if (n % 5 === 2) box(c, 2.2, -8, 3, 4, 0.6, '#d9d2c0');
    disc(c, 0.2, -15.8, 2.2, SKIN[n % 5]);
    c.fillStyle = n % 7 === 0 ? '#e8e2d2' : '#17120f'; c.beginPath(); c.arc(0, -16.3, 2.2, Math.PI, TAU); c.fill();
  };

  const POLES = [[0, -STOP - 2, -HALF - 7], [1, HALF + 7, -STOP - 2], [2, STOP + 2, HALF + 7], [3, -HALF - 7, STOP + 2]].map(([arm, x, y]) => ({ arm, x: CROSS.x + x, y: CROSS.y + y }));
  const drawPole = (c, { arm, x, y }, street) => {
    const colour = street.lightOf(arm);
    onGround(c, x, y);
    c.strokeStyle = 'rgba(14,18,26,.3)'; c.lineWidth = 2; c.beginPath(); c.moveTo(0, 0); c.lineTo(17, 11); c.stroke();
    c.setTransform(scale, 0, 0, scale, -camera.x * scale, -camera.y * scale);
    c.translate(x, y * FLAT);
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
    c.setTransform(scale, 0, 0, scale, -camera.x * scale, -camera.y * scale);
    c.translate(pose.x + Math.cos(pose.heading) * vehicle.shape.length * 0.5, pose.y * FLAT + Math.sin(pose.heading) * vehicle.shape.length * 0.36 - vehicle.shape.height * TALL - 4);
    c.strokeStyle = `rgba(255,255,255,${0.95 * (1 - age)})`; c.lineWidth = 1.9; c.lineCap = 'round';
    for (let i = 0; i < 3; i += 1) { c.beginPath(); c.arc(0, 0, 5 + i * 4.6 + age * 4, -1.2 * Math.PI / 2 - 0.55, -1.2 * Math.PI / 2 + 1.1); c.stroke(); }
  };

  /* Sound -------------------------------------------------------------------- */
  const sound = (() => {
    let audio = null;
    let out = null;
    let hum = null;
    let hiss = null;
    let voices = [];
    const HORNS = { car: [415, 523], suv: [349, 440], matatu: [466, 587, 698], bus: [185, 233], lorry: [147, 185], motorbike: [590, 640] };

    const noise = (seconds) => {
      const buffer = audio.createBuffer(1, audio.sampleRate * seconds, audio.sampleRate);
      const data = buffer.getChannelData(0);
      for (let i = 0, last = 0; i < data.length; i += 1) { last = (last + 0.03 * (Math.random() * 2 - 1)) / 1.03; data[i] = last * 6; }
      const source = Object.assign(audio.createBufferSource(), { buffer, loop: true });
      source.start();
      return source;
    };
    const filter = (type, frequency, q = 0.7) => { const node = audio.createBiquadFilter(); node.type = type; node.frequency.value = frequency; node.Q.value = q; return node; };
    const level = (value) => { const node = audio.createGain(); node.gain.value = value; return node; };
    const chain = (...nodes) => { nodes.reduce((a, b) => (a.connect(b), b)); return nodes[nodes.length - 1]; };
    const place = (x) => { const node = audio.createStereoPanner(); node.pan.value = x; return node; };

    const start = () => {
      audio = new AudioContext();
      out = level(0.8);
      chain(out, audio.createDynamicsCompressor(), audio.destination);
      hum = level(0.2);
      chain(noise(4), filter('lowpass', 260), hum, out);
      hiss = level(0);
      chain(noise(3), filter('bandpass', 1100, 0.5), hiss, out);
      voices = Array.from({ length: 7 }, () => {
        const voice = { engine: audio.createOscillator(), rough: audio.createOscillator(), tone: filter('lowpass', 200), gain: level(0), side: place(0), id: 0 };
        voice.engine.type = 'sawtooth'; voice.rough.type = 'square';
        voice.engine.connect(voice.tone); voice.rough.connect(voice.tone);
        chain(voice.tone, voice.gain, voice.side, out);
        voice.engine.start(); voice.rough.start();
        return voice;
      });
    };

    const horn = (vehicle, x, near) => {
      const tones = HORNS[vehicle.kind];
      const now = audio.currentTime;
      const blasts = vehicle.kind === 'matatu' ? [[0, 0.13], [0.17, 0.13], [0.34, 0.34]] : vehicle.kind === 'motorbike' ? [[0, 0.09], [0.15, 0.12]] : Math.random() < 0.5 ? [[0, 0.42]] : [[0, 0.12], [0.2, 0.3]];
      blasts.forEach(([from, long], i) => {
        const gain = level(0);
        chain(gain, filter('lowpass', 2100), place(x), out);
        const loud = 0.1 * near;
        gain.gain.setTargetAtTime(loud, now + from, 0.012); gain.gain.setTargetAtTime(0, now + from + long, 0.03);
        for (const tone of vehicle.kind === 'matatu' ? [tones[i]] : tones) {
          const pipe = audio.createOscillator();
          pipe.type = vehicle.kind === 'motorbike' ? 'square' : 'sawtooth';
          pipe.frequency.value = tone * (0.97 + vehicle.look * 0.06);
          pipe.connect(gain); pipe.start(now + from); pipe.stop(now + from + long + 0.25);
        }
      });
    };

    const beep = (x) => {
      const now = audio.currentTime;
      const gain = level(0);
      const pipe = audio.createOscillator();
      pipe.frequency.value = 1180;
      chain(pipe, gain, place(x), out);
      gain.gain.setTargetAtTime(0.028, now, 0.004); gain.gain.setTargetAtTime(0, now + 0.06, 0.01);
      pipe.start(now); pipe.stop(now + 0.2);
    };

    const follow = (vehicles, sideOf) => {
      const now = audio.currentTime;
      const total = vehicles.reduce((sum, { vehicle }) => sum + vehicle.speed, 0);
      hum.gain.setTargetAtTime(0.16 + Math.min(0.3, total / 3200), now, 0.4);
      hiss.gain.setTargetAtTime(Math.min(0.12, total / 9000), now, 0.4);
      const loud = { motorbike: 0.05, lorry: 0.06, bus: 0.06, matatu: 0.035, suv: 0.02, car: 0.018 };
      const chosen = vehicles.filter(({ x }) => Math.abs(sideOf(x)) < 1.15).sort((a, b) => loud[b.vehicle.kind] - loud[a.vehicle.kind]).slice(0, voices.length);
      const free = voices.filter((voice) => !chosen.some(({ vehicle }) => vehicle.id === voice.id));
      for (const { vehicle, x } of chosen) {
        let voice = voices.find(({ id }) => id === vehicle.id);
        if (!voice) { voice = free.pop(); voice.id = vehicle.id; voice.gain.gain.setTargetAtTime(0, now, 0.05); }
        const bike = vehicle.kind === 'motorbike';
        const heavy = vehicle.kind === 'bus' || vehicle.kind === 'lorry';
        const turns = (bike ? 62 : heavy ? 26 : 38) + (vehicle.speed % 38) * (bike ? 1.9 : heavy ? 0.6 : 0.9);
        voice.engine.frequency.setTargetAtTime(turns, now, 0.14);
        voice.rough.frequency.setTargetAtTime(turns * 0.501, now, 0.14);
        voice.tone.frequency.setTargetAtTime((bike ? 620 : heavy ? 210 : 260) + vehicle.speed * 2.4, now, 0.14);
        voice.gain.gain.setTargetAtTime(loud[vehicle.kind] * (0.5 + vehicle.speed / 110), now, 0.3);
        voice.side.pan.setTargetAtTime(Math.max(-1, Math.min(1, sideOf(x))), now, 0.1);
      }
      free.forEach((voice) => { voice.id = 0; voice.gain.gain.setTargetAtTime(0, now, 0.2); });
    };

    return {
      wanted: false,
      get on() { return this.wanted && audio?.state === 'running'; },
      async set(play) {
        if (play && !audio) start();
        if (audio) await (play ? audio.resume() : audio.suspend());
      },
      horn, beep, follow,
    };
  })();

  /* Running ------------------------------------------------------------------ */
  let street = null;
  let last = 0;
  let playing = !matchMedia('(prefers-reduced-motion: reduce)').matches;
  let visible = false;
  let frame = 0;
  let pan = 0;
  let nextSound = 0;
  let nextBeep = 0;
  const heard = new WeakSet();

  const resize = () => {
    const { width, height } = root.getBoundingClientRect();
    if (!width || !height) return;
    const dense = Math.min(window.devicePixelRatio || 1, 2);
    const size = [Math.round(width * dense), Math.round(height * dense)];
    if (ground && canvas.width === size[0] && canvas.height === size[1]) return;
    [canvas.width, canvas.height] = size;
    scale = Math.max(size[0] / WIDE, size[1] / HIGH);
    layers = new Map();
    const random = seeded(20);
    ground = sheet(WIDE * scale, HIGH * scale);
    const c = ground.getContext('2d', { alpha: false });
    c.setTransform(scale, 0, 0, scale * FLAT, 0, 0);
    paintGround(c, random, street);
    things = buildTown(c, random);
    parked.forEach((car) => drawShadowAtRest(c, car));
    things.push(...parked.map((car) => ({ y: car.y + 12, car })));
    draw();
  };
  const drawShadowAtRest = (c, car) => { camera = { x: 0, y: 0 }; drawShadow(c, car, car); c.setTransform(scale, 0, 0, scale * FLAT, 0, 0); };

  function draw() {
    // On a narrow screen the camera moves slowly between the roundabout and the crossroads.
    const seen = canvas.width / scale;
    const room = WIDE - seen;
    camera = { x: room > 2 ? room * (0.5 - 0.5 * Math.cos(pan)) : 0, y: (HIGH - canvas.height / scale) / 2 };
    const c = pen;
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.drawImage(ground, -camera.x * scale, -camera.y * scale);
    const inView = (x, far) => x > camera.x - far && x < camera.x + seen + far;
    const vehicles = street.vehicles.map((vehicle) => ({ vehicle, ...street.pose(vehicle) })).filter(({ x }) => inView(x, 70));
    vehicles.forEach((found) => drawShadow(c, found.vehicle, found));
    const order = [
      ...vehicles.map((found) => ({ y: found.y + Math.abs(Math.cos(found.heading)) * found.vehicle.shape.width * 0.3, go: () => drawVehicle(c, found.vehicle, found, street.time) })),
      ...street.people.filter(({ x }) => inView(x, 12)).map((person) => ({ y: person.y, go: () => drawPerson(c, person) })),
      ...POLES.map((pole) => ({ y: pole.y, go: () => drawPole(c, pole, street) })),
      ...things.map((thing) => ({ y: thing.y, go: () => {
        if (thing.car) { drawVehicle(c, thing.car, thing.car, 0); return; }
        c.setTransform(scale, 0, 0, scale, -camera.x * scale, -camera.y * scale);
        c.drawImage(thing.picture, thing.at[0], thing.at[1], thing.size[0], thing.size[1]);
      } })),
    ].sort((a, b) => a.y - b.y);
    order.forEach(({ go }) => go());
    for (const { vehicle, time } of street.honks) {
      const found = vehicles.find((item) => item.vehicle === vehicle);
      if (found) drawHonk(c, vehicle, found, Math.min(1, street.time - time));
    }
    return vehicles;
  }

  const listen = (vehicles) => {
    if (!sound.on) return;
    const seen = canvas.width / scale;
    const sideOf = (x) => ((x - camera.x) / seen) * 2 - 1;
    for (const honk of street.honks) {
      if (heard.has(honk)) continue;
      heard.add(honk);
      const found = vehicles.find(({ vehicle }) => vehicle === honk.vehicle);
      if (found) sound.horn(honk.vehicle, Math.max(-1, Math.min(1, sideOf(found.x))), 1);
    }
    if (street.time > nextSound) { nextSound = street.time + 0.1; sound.follow(vehicles, sideOf); }
    if (street.walking() && street.time > nextBeep) { nextBeep = street.time + 0.32; sound.beep(Math.max(-1, Math.min(1, sideOf(CROSS.x)))); }
  };

  const tick = (now) => {
    frame = requestAnimationFrame(tick);
    const passed = Math.min(0.1, (now - last) / 1000);
    last = now;
    for (let left = passed; left > 0.0001; left -= 1 / 30) street.step(Math.min(left, 1 / 30));
    pan += passed * 0.09;
    listen(draw());
  };

  const buttons = { play: root.querySelector('[data-street-play]'), sound: root.querySelector('[data-street-sound]') };
  const update = () => {
    const run = playing && visible && !document.hidden;
    if (run && !frame) { last = performance.now(); frame = requestAnimationFrame(tick); }
    if (!run && frame) { cancelAnimationFrame(frame); frame = 0; }
    sound.set(run && sound.wanted);
    buttons.play.textContent = playing ? 'Pause' : 'Play';
    buttons.sound.textContent = sound.wanted ? 'Sound off' : 'Sound on';
  };
  buttons.play.addEventListener('click', () => { playing = !playing; update(); });
  buttons.sound.addEventListener('click', () => { sound.wanted = !sound.wanted; if (sound.wanted) playing = true; update(); });
  document.addEventListener('visibilitychange', update);

  // Nothing is worked out before the street comes near the screen.
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    if (visible && !street) {
      street = plan.create(innerWidth < 700 ? { vehicles: 15, people: 16 } : {});
      root.classList.add('is-live');
      new ResizeObserver(resize).observe(root);
      resize();
    }
    update();
  }, { rootMargin: '100px' }).observe(root);
})();
