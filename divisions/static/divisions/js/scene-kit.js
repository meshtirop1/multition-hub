/* What the living scenes on the division pages share: the camera, light and shadow, houses, trees and people,
   the sound and the two buttons. Each scene is a file of its own that calls ``multitionScene.start``.
   No pictures and no recordings are loaded. Without these files the page shows a still drawing. */
(() => {
  const WIDE = 1280; // A scene is 1280 units wide and 611 deep. Ten units are one metre.
  const HIGH = 440;
  const FLAT = 0.72; // The camera looks down at an angle: the ground gets shorter,
  const TALL = 0.7; // and what stands up shows its height.
  const TAU = Math.PI * 2;
  const view = { scale: 1, camera: { x: 0, y: 0 } }; // Pixels of the canvas for one unit, and what is in the corner.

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

  // Each thing: where its foot is, and a picture with that foot at (left, top).
  const stand = (x, y, left, top, w, h, draw) => {
    const picture = sheet(w * view.scale, h * view.scale);
    const c = picture.getContext('2d');
    c.scale(view.scale, view.scale);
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

  const onGround = (c, x, y, z = 0, heading = 0) => {
    c.setTransform(view.scale, 0, 0, view.scale, -view.camera.x * view.scale, -view.camera.y * view.scale);
    c.translate(x, y * FLAT - z * TALL);
    c.scale(1, FLAT);
    if (heading) c.rotate(heading);
  };

  // A place where something stands up straight, such as a person. Up is minus y, in units.
  const upright = (c, x, y, z = 0) => {
    c.setTransform(view.scale, 0, 0, view.scale, -view.camera.x * view.scale, -view.camera.y * view.scale);
    c.translate(x, y * FLAT - z * TALL);
  };

  const boxShadow = (c, { length, width, height }, { x, y, heading }) => {
    const [ox, oy] = [height * 0.5, height * 0.32];
    const [cos, sin] = [Math.cos(-heading), Math.sin(-heading)];
    onGround(c, x, y, 0, heading);
    c.fillStyle = 'rgba(14,18,26,.34)';
    c.beginPath();
    for (let i = 0; i <= 4; i += 1) {
      const [dx, dy] = [(ox * i) / 4, (oy * i) / 4];
      c.roundRect(-length / 2 + dx * cos - dy * sin, -width / 2 + dx * sin + dy * cos, length, width, 4);
    }
    c.fill();
  };

  // Thin slices on top of each other, so that a thing looks solid from every side.
  const THIN = 1.2;
  let layers = new Map();
  const solid = (c, key, { length, width, height }, slice, { x, y, heading }, z = 0) => {
    const [w, h] = [length + 6, width + 6];
    if (!layers.has(key)) {
      const made = [];
      for (let at = 0; at < height; at += THIN) {
        const picture = sheet(w * view.scale, h * view.scale);
        const p = picture.getContext('2d');
        p.scale(view.scale, view.scale);
        p.translate(w / 2, h / 2);
        slice(p, at);
        made.push(picture);
      }
      layers.set(key, made);
    }
    onGround(c, x, y, z, heading);
    const here = c.getTransform();
    layers.get(key).forEach((picture, i) => {
      c.setTransform(here.a, here.b, here.c, here.d, here.e, here.f - i * THIN * TALL * view.scale);
      c.drawImage(picture, -w / 2, -h / 2, w, h);
    });
  };

  /* People ------------------------------------------------------------------- */
  const SKIN = ['#5b3a26', '#7a4e31', '#4a2f20', '#8d5d3b', '#a9744d'];
  const CLOTHES = ['#c8372d', '#2c5f9e', '#f0b429', '#efece2', '#3c7d4e', '#7c3f86', '#e07b39', '#30353b', '#4fa3a5'];
  const drawPerson = (c, person) => {
    const n = Math.floor(person.look * 997);
    upright(c, person.x, person.y);
    c.fillStyle = 'rgba(14,18,26,.32)'; c.beginPath(); c.ellipse(5, 2.5, 7, 1.7, 0.4, 0, TAU); c.fill();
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
    if (person.extra) person.extra(c, swing, SKIN[n % 5]);
    if (n % 4 === 1 && !person.extra) box(c, -4, -13, 2.4, 5, 1, '#3a2c22');
    if (n % 5 === 2 && !person.extra) box(c, 2.2, -8, 3, 4, 0.6, '#d9d2c0');
    disc(c, 0.2, -15.8, 2.2, SKIN[n % 5]);
    if (person.hat) { c.fillStyle = '#e6cf94'; c.beginPath(); c.ellipse(0, -16.8, 4.6, 1.5, 0, 0, TAU); c.fill(); box(c, -2.1, -19.4, 4.2, 2.8, 1.3, '#d6b974'); return; }
    c.fillStyle = n % 7 === 0 ? '#e8e2d2' : '#17120f'; c.beginPath(); c.arc(0, -16.3, 2.2, Math.PI, TAU); c.fill();
  };

  // Animals and people that rest, then stroll to another place in their area: [x, y, width, height],
  // or a function that gives everyone an area of their own.
  const strollers = (random, amount, area, more = () => ({})) => {
    const somewhere = (i) => { const [x, y, w, h] = typeof area === 'function' ? area(i) : area; return [x + random() * w, y + random() * h]; };
    const all = Array.from({ length: amount }, (_, i) => {
      const [x, y] = somewhere(i);
      return { x, y, to: [x, y], rest: random() * 9, stride: random() * 6, look: random(), faces: random() < 0.5 ? -1 : 1, speed: 9, moves: false, down: random() < 0.6 ? 1 : 0, ...more(i) };
    });
    const step = (dt) => {
      all.forEach((one, i) => {
        one.moves = false;
        one.rest -= dt;
        one.down += ((one.rest > 1 && (one.look + one.rest * 0.07) % 1 < 0.7 ? 1 : 0) - one.down) * Math.min(1, dt * 1.6);
        if (one.rest > 0) return;
        const [dx, dy] = [one.to[0] - one.x, one.to[1] - one.y];
        const far = Math.hypot(dx, dy);
        if (far < 2) { one.to = somewhere(i); one.rest = 3 + random() * 11; return; }
        one.moves = true;
        if (Math.abs(dx) > 3) one.faces = Math.sign(dx);
        one.x += (dx / far) * one.speed * dt;
        one.y += (dy / far) * one.speed * dt;
        one.stride += one.speed * dt * 0.3;
      });
    };
    return { all, step };
  };

  // A way through the scene as a smooth line. ``at(distance)`` gives the place and where it leads.
  const route = (corners, { closed = false, smooth = true } = {}) => {
    const corner = (i) => corners[closed ? (i + corners.length) % corners.length : Math.max(0, Math.min(corners.length - 1, i))];
    const points = [];
    const parts = closed ? corners.length : corners.length - 1;
    for (let i = 0; i < parts; i += 1) {
      const [a, b, c, d] = [corner(i - 1), corner(i), corner(i + 1), corner(i + 2)];
      const steps = smooth ? 24 : 1;
      for (let k = 0; k < steps; k += 1) {
        const t = k / steps;
        points.push([0, 1].map((n) => 0.5 * (2 * b[n] + (c[n] - a[n]) * t + (2 * a[n] - 5 * b[n] + 4 * c[n] - d[n]) * t * t + (3 * b[n] - a[n] - 3 * c[n] + d[n]) * t * t * t)));
      }
    }
    points.push(corner(closed ? 0 : corners.length - 1));
    const lengths = [0];
    for (let i = 1; i < points.length; i += 1) lengths.push(lengths[i - 1] + Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]));
    const length = lengths[lengths.length - 1];
    const place = (distance) => {
      const far = closed ? ((distance % length) + length) % length : Math.max(0, Math.min(length, distance));
      let [low, high] = [0, lengths.length - 1];
      while (high - low > 1) { const middle = (low + high) >> 1; if (lengths[middle] <= far) low = middle; else high = middle; }
      const part = (far - lengths[low]) / (lengths[high] - lengths[low] || 1);
      return [0, 1].map((n) => points[low][n] + (points[high][n] - points[low][n]) * part);
    };
    const at = (distance) => {
      const [x, y] = place(distance);
      const [back, front] = [place(distance - 3), place(distance + 3)];
      return { x, y, heading: Math.atan2(front[1] - back[1], front[0] - back[0]) };
    };
    return { length, at, points };
  };

  // A house with a pitched roof of iron sheets.
  const cottage = (c0, { x, y, w, d, h, wall, roof, doors = [0.5], windows = [], wide = 12 }) => {
    shadowOf(c0, () => {
      const [sx, sy] = [h * 0.75, h * 0.45];
      c0.beginPath();
      for (const [px, py] of [[x, y + d], [x + sx, y + d + sy], [x + w + sx, y + d + sy], [x + w + sx, y + sy], [x + w, y]]) c0.lineTo(px, py);
      c0.fill();
    });
    const up = h * TALL;
    const deep = d * FLAT;
    const ridge = up + deep * 0.5 + d * 0.2;
    return stand(x, y + d, 8, ridge + 6, w + 16, ridge + 10, (c) => {
      const front = c.createLinearGradient(0, -up, 0, 0);
      front.addColorStop(0, shade(wall, 0.72)); front.addColorStop(0.3, wall); front.addColorStop(1, shade(wall, 0.82));
      c.fillStyle = front; c.fillRect(0, -up, w, up);
      for (const at of doors) { box(c, at * w - wide / 2, -up * 0.78, wide, up * 0.78, 0.4, '#4a3527'); box(c, at * w - 0.4, -up * 0.78, 0.8, up * 0.78, 0, 'rgba(0,0,0,.35)'); }
      for (const at of windows) { box(c, at * w - 6, -up * 0.72, 12, up * 0.4, 0.4, '#f1ece0'); box(c, at * w - 5, -up * 0.72 + 1, 10, up * 0.4 - 2, 0.3, '#33505f'); }
      c.fillStyle = shade(roof, 0.6); c.fillRect(-4, -up - deep, w + 8, deep * 0.6);
      const sheets = c.createLinearGradient(0, -ridge, 0, -up + 3);
      sheets.addColorStop(0, shade(roof, 1.22)); sheets.addColorStop(1, shade(roof, 0.92));
      c.fillStyle = sheets; c.fillRect(-4, -ridge, w + 8, ridge - up + 3);
      for (let at = -4; at < w + 4; at += 3) { c.fillStyle = 'rgba(0,0,0,.13)'; c.fillRect(at, -ridge, 1, ridge - up + 3); }
      c.fillStyle = 'rgba(0,0,0,.28)'; c.fillRect(-4, -up + 2, w + 8, 1.4);
      c.fillStyle = shade(roof, 1.4); c.fillRect(-4, -ridge - 0.8, w + 8, 1.6);
    });
  };

  // An animal on four legs, seen from the side. It looks to the right and stands on (0, 0).
  const animal = (c, o, { stride = 0, moves = false, down = 0 }) => {
    const { long, tall, leg, neck, head, coat, dark, marks } = o;
    const top = -(leg + tall);
    const swing = (phase) => (moves ? Math.sin(stride + phase) * leg * 0.34 : 0);
    const legs = (offset, colour, phase) => {
      c.strokeStyle = colour; c.lineCap = 'round';
      for (const [x, turn] of [[-long * 0.36, phase], [long * 0.33, phase + 2.2]]) {
        const foot = x + offset + swing(turn);
        c.lineWidth = o.thick; c.beginPath(); c.moveTo(x + offset, top + tall * 0.72); c.quadraticCurveTo(x + offset + swing(turn) * 0.2 + 0.4, -leg * 0.55, foot, 0); c.stroke();
        c.lineWidth = o.thick * 1.1; c.strokeStyle = o.hoof || '#2a221c'; c.beginPath(); c.moveTo(foot, -0.8); c.lineTo(foot, 0); c.stroke(); c.strokeStyle = colour;
      }
    };
    legs(long * 0.07, dark, Math.PI);
    c.strokeStyle = dark; c.lineWidth = o.thick * 0.36; c.beginPath(); c.moveTo(-long * 0.48, top + tall * 0.25); c.quadraticCurveTo(-long * 0.6, top + tall * 0.6, -long * 0.53 + Math.sin(stride * 0.7 + 1) * 1.2, top + tall * 1.15); c.stroke();
    // Neck and head: up, or down in the grass.
    const from = [long * 0.4, top + tall * 0.34];
    const up = [long * 0.4 + neck * o.lean, top + tall * 0.3 - neck];
    const low = [long * 0.52 + neck * 0.42, Math.min(-head * 0.4, top + tall * 0.4 + neck * 1.1)];
    const nose = [0, 1].map((n) => up[n] + (low[n] - up[n]) * down);
    const shape = new Path2D();
    for (const [x, y, rx, ry] of [[-0.03, 0.5, 0.5, 0.5], [0.3, 0.47, 0.2, 0.5], [-0.32, 0.44, 0.19, 0.46]]) {
      shape.moveTo(long * (x + rx), top + tall * y);
      shape.ellipse(long * x, top + tall * y, long * rx, tall * ry, 0, 0, TAU);
    }
    const across = Math.atan2(nose[1] - from[1], nose[0] - from[0]) + Math.PI / 2;
    const [wide, thin] = [o.base, o.base * 0.52];
    const throat = new Path2D();
    throat.moveTo(from[0] - long * 0.1 + Math.cos(across) * wide * 0.2, from[1] - tall * 0.22);
    throat.lineTo(nose[0] - Math.cos(across) * thin, nose[1] - Math.sin(across) * thin);
    throat.lineTo(nose[0] + Math.cos(across) * thin, nose[1] + Math.sin(across) * thin);
    throat.lineTo(from[0] + long * 0.07, from[1] + tall * 0.34);
    throat.closePath();
    const light = c.createLinearGradient(0, top, 0, -leg * 0.6);
    light.addColorStop(0, shade(coat, 1.16)); light.addColorStop(0.55, coat); light.addColorStop(1, dark);
    c.fillStyle = light; c.fill(throat); c.fill(shape);
    if (marks) for (const part of [throat, shape]) { c.save(); c.clip(part); marks(c, top, tall, long); c.restore(); }
    legs(0, coat, 0);
    c.save();
    c.translate(nose[0], nose[1]);
    c.rotate(down * 0.75 + (o.tilt || 0.25));
    c.fillStyle = coat; c.beginPath(); c.ellipse(head * 0.45, 0, head * 0.78, head * 0.4, 0, 0, TAU); c.fill();
    c.fillStyle = o.nose || dark; c.beginPath(); c.ellipse(head * 1.03, head * 0.04, head * 0.26, head * 0.3, 0, 0, TAU); c.fill();
    c.fillStyle = dark; c.beginPath(); c.ellipse(-head * 0.2, -head * 0.32, head * 0.34, head * 0.14, -0.7, 0, TAU); c.fill();
    disc(c, head * 0.36, -head * 0.12, Math.max(0.4, head * 0.075), '#120d0a');
    if (o.horns) o.horns(c, head);
    c.restore();
  };

  // The same, but each position of the legs and the neck is painted once and used again, which is many times faster.
  let frames = new Map();
  const STEPS = 12;
  const drawAnimal = (c, key, kind, { x, y, faces = 1, stride = 0, moves = false, down = 0 }, size = 1) => {
    const step = moves ? Math.floor((((stride % TAU) + TAU) % TAU) / TAU * STEPS) : -1;
    const low = Math.round(down * 6);
    const name = `${key} ${size} ${step} ${low}`;
    const [left, top] = [kind.long * 0.8, kind.leg + kind.tall + kind.neck + kind.head * 1.7];
    const [w, h] = [left + kind.long * 0.6 + kind.neck + kind.head * 2.4, top + 3];
    let picture = frames.get(name);
    if (!picture) {
      picture = sheet(w * size * view.scale, h * size * view.scale);
      const p = picture.getContext('2d');
      p.scale(view.scale * size, view.scale * size);
      p.translate(left, top);
      animal(p, kind, { stride: (Math.max(0, step) / STEPS) * TAU, moves, down: low / 6 });
      frames.set(name, picture);
    }
    upright(c, x, y);
    c.scale(faces * size, size);
    c.drawImage(picture, -left, -top, w, h);
  };

  // A pickup, or with ``guests`` a safari car with open sides.
  const PICKUP = { length: 46, width: 21, height: 19 };
  const pickup = (colour, { guests = false, load = '' } = {}) => (c, z) => {
    const [l, w] = [23, 10.5];
    const wheels = () => { for (const x of [13.5, -13]) for (const side of [-1, 1]) box(c, x - 4.6, side * w - (side > 0 ? 3.4 : 0), 9.2, 3.4, 1, '#17191b'); };
    if (z < 3) { box(c, -l + 2, -w + 2, 42, 17, 2, '#1b1d20'); wheels(); return; }
    if (z < 10) {
      box(c, -l, -w, 46, 21, 4, shade(colour, 0.6 + z * 0.045));
      if (z < 6) wheels();
      if (z > 5 && z < 7.6) for (const side of [-1, 1]) { box(c, l - 2.2, side * 7 - 2, 2.4, 4, 0.8, '#fbf6dc'); box(c, -l - 0.1, side * 8 - 1.5, 1.6, 3, 0.5, '#8e1512'); }
      if (z > 8.4) { box(c, -l + 2, -w + 2, 22, 17, 1.4, guests ? '#3c342a' : '#26292c'); if (load) box(c, -l + 3.5, -w + 3.5, 19, 14, 1.4, load); }
      return;
    }
    if (guests) {
      if (z < 15.5) {
        box(c, 5 - (z - 10) * 0.4, -w + 1.2, 2, 18.6, 0.8, '#243541');
        [[-16, -4.6], [-16, 4.6], [-8, -4.6], [-8, 4.6], [0, 4.6], [0, -4.6]].forEach(([x, y], i) => {
          if (z < 13.4) box(c, x - 2.2, y - 3, 4.4, 6, 1.8, ['#e9e4d4', '#c8372d', '#4fa3a5', '#f0b429', '#7a8b52', '#2c5f9e'][i]);
          else disc(c, x, y, 2.4, i % 3 === 1 ? '#e6cf94' : ['#5b3a26', '#c99a78', '#e0b795'][i % 3]);
        });
      }
      for (const x of [-21, -4, 5]) for (const side of [-w + 1, w - 2.4]) box(c, x, side, 1.4, 1.4, 0.3, shade(colour, 0.7));
      if (z > 17) box(c, -22, -w + 0.6, 30, 19.8, 2, shade(colour, 1.18));
      return;
    }
    const up = (z - 10) / 9;
    if (load && z < 15) box(c, -l + 3.5 + up * 3, -w + 3.5 + up * 3, 19 - up * 6, 14 - up * 6, 2, shade(load, 1 + up * 0.25));
    box(c, -1 + up * 0.6, -w + 1 + up * 1.2, 14 - up * 3.4, 19 - up * 2.4, 2.4, z > 17.4 ? shade(colour, 1.1) : '#1f2c37');
  };

  // Something round that throws a soft shadow, and light that glows.
  const spot = (c, x, y, rx, ry, dark = 0.3) => { onGround(c, x, y); c.fillStyle = `rgba(14,18,26,${dark})`; c.beginPath(); c.ellipse(0, 0, rx, ry, 0.35, 0, TAU); c.fill(); };
  const glow = (c, x, y, size, colour) => {
    const light = c.createRadialGradient(x, y, 0, x, y, size);
    light.addColorStop(0, colour); light.addColorStop(1, colour.replace(/[\d.]+\)$/, '0)'));
    c.fillStyle = light; c.fillRect(x - size, y - size, 2 * size, 2 * size);
  };

  // Shadows of clouds that drift over the land.
  const clouds = (c, time, list) => list.forEach(([x, y, size, speed]) => {
    const at = ((x + time * speed + size) % (WIDE + 2 * size)) - size;
    onGround(c, at, y);
    const soft = c.createRadialGradient(0, 0, size * 0.25, 0, 0, size);
    soft.addColorStop(0, 'rgba(20,30,40,.15)'); soft.addColorStop(1, 'rgba(20,30,40,0)');
    c.fillStyle = soft; c.fillRect(-size, -size, 2 * size, 2 * size);
  });

  /* Sound -------------------------------------------------------------------- */
  const makeSound = () => {
    const sound = { wanted: false, get on() { return this.wanted && this.audio?.state === 'running'; } };
    const now = () => sound.audio.currentTime;
    sound.filter = (type, frequency, q = 0.7) => { const node = sound.audio.createBiquadFilter(); node.type = type; node.frequency.value = frequency; node.Q.value = q; return node; };
    sound.level = (value) => { const node = sound.audio.createGain(); node.gain.value = value; return node; };
    sound.place = (x) => { const node = sound.audio.createStereoPanner(); node.pan.value = Math.max(-1, Math.min(1, x)); return node; };
    sound.chain = (...nodes) => { nodes.reduce((a, b) => (a.connect(b), b)); return nodes[nodes.length - 1]; };
    // Endless noise, as of wind, water or tyres.
    sound.noise = (seconds, rough = 0) => {
      const { audio } = sound;
      const buffer = audio.createBuffer(1, audio.sampleRate * seconds, audio.sampleRate);
      const data = buffer.getChannelData(0);
      for (let i = 0, last = 0; i < data.length; i += 1) {
        const white = Math.random() * 2 - 1;
        last = (last + 0.03 * white) / 1.03;
        data[i] = last * 6 * (1 - rough) + white * rough;
      }
      const source = Object.assign(audio.createBufferSource(), { buffer, loop: true });
      source.start();
      return source;
    };
    // An endless noise behind a filter. Change ``gain`` and ``side`` while it plays.
    sound.stream = (type, frequency, loud, { q, x = 0, rough = 0 } = {}) => {
      const [gain, side] = [sound.level(loud), sound.place(x)];
      sound.chain(sound.noise(4, rough), sound.filter(type, frequency, q), gain, side, sound.out);
      return { gain, side };
    };
    // An engine that runs all the time. ``run`` sets how fast it turns, how loud it is and where.
    sound.engine = (cut) => {
      const [engine, rough, tone, gain, side] = [sound.audio.createOscillator(), sound.audio.createOscillator(), sound.filter('lowpass', cut), sound.level(0), sound.place(0)];
      engine.type = 'sawtooth'; rough.type = 'square';
      engine.connect(tone); rough.connect(tone);
      sound.chain(tone, gain, side, sound.out);
      engine.start(); rough.start();
      return { run(turns, loud, x, brighter = cut) {
        engine.frequency.setTargetAtTime(turns, now(), 0.14); rough.frequency.setTargetAtTime(turns * 0.501, now(), 0.14);
        tone.frequency.setTargetAtTime(brighter, now(), 0.14); gain.gain.setTargetAtTime(loud, now(), 0.25);
        side.pan.setTargetAtTime(Math.max(-1, Math.min(1, x)), now(), 0.1);
      } };
    };
    // One voice: ``path`` is a list of [seconds, frequency], so a voice can glide.
    sound.call = (path, { wave = 'sine', loud = 0.05, x = 0, cut = 6000, from = 0, shake = 0, soft = 0.02 } = {}) => {
      const start = now() + from + 0.01;
      const end = start + path[path.length - 1][0];
      const [pipe, gain] = [sound.audio.createOscillator(), sound.level(0)];
      pipe.type = wave;
      pipe.frequency.setValueAtTime(path[0][1], start);
      path.forEach(([at, frequency]) => pipe.frequency.linearRampToValueAtTime(frequency, start + at));
      if (shake) {
        const [wobble, depth] = [sound.audio.createOscillator(), sound.level(shake)];
        wobble.frequency.value = 22; sound.chain(wobble, depth); depth.connect(pipe.frequency); wobble.start(start); wobble.stop(end + 0.3);
      }
      sound.chain(pipe, sound.filter('lowpass', cut), gain, sound.place(x), sound.out);
      gain.gain.setTargetAtTime(loud, start, soft); gain.gain.setTargetAtTime(0, end, soft * 2);
      pipe.start(start); pipe.stop(end + soft * 14);
    };
    // A short rush of air or water.
    sound.puff = (type, frequency, long, { loud = 0.05, x = 0, from = 0, soft = 0.01 } = {}) => {
      const start = now() + from + 0.01;
      const gain = sound.level(0);
      const source = sound.noise(Math.max(0.3, Math.min(long + 0.3, 2)), 1);
      sound.chain(source, sound.filter(type, frequency), gain, sound.place(x), sound.out);
      gain.gain.setTargetAtTime(loud, start, soft); gain.gain.setTargetAtTime(0, start + long, soft * 3);
      source.stop(start + long + soft * 20);
    };
    sound.set = async (play, begin) => {
      if (play && !sound.audio) {
        sound.audio = new AudioContext();
        sound.out = sound.level(0.8);
        sound.chain(sound.out, sound.audio.createDynamicsCompressor(), sound.audio.destination);
        begin();
      }
      if (sound.audio) await (play ? sound.audio.resume() : sound.audio.suspend());
    };
    return sound;
  };

  /* Running ------------------------------------------------------------------
     A scene has: ``create(small)``, the state with ``step(seconds)`` and ``time``; ``ground(c, random, state)`` for
     what never moves; ``town(c, random, state)`` for what stands still, with its shadows on the ground; ``under``
     for what moves on the ground; ``actors(state)`` for everything that moves among the standing things, each with
     x, y, ``draw`` and perhaps ``shadow``; ``above`` for the sky; and ``tune(sound)``, which gives the function that
     keeps the sound in step. */
  const start = (name, scene) => {
    const root = document.querySelector(`[data-scene="${name}"]`);
    const canvas = root?.querySelector('canvas');
    const pen = canvas?.getContext('2d', { alpha: false });
    if (!pen?.roundRect) return;
    const sound = makeSound();
    let state = null;
    let ground = null;
    let things = [];
    let playing = !matchMedia('(prefers-reduced-motion: reduce)').matches;
    let visible = false;
    let frame = 0;
    let last = 0;
    let pan = 0;
    let follow = null;
    let nextSound = 0;

    const draw = () => {
      // On a narrow screen the camera moves slowly from side to side.
      const seen = canvas.width / view.scale;
      const room = WIDE - seen;
      view.camera = { x: room > 2 ? room * (0.5 - 0.5 * Math.cos(pan)) : 0, y: (HIGH - canvas.height / view.scale) / 2 };
      const { x: left } = view.camera;
      pen.setTransform(1, 0, 0, 1, 0, 0);
      pen.drawImage(ground, -left * view.scale, -view.camera.y * view.scale);
      scene.under?.(pen, state);
      const actors = scene.actors(state).filter(({ x, reach = 70 }) => x > left - reach && x < left + seen + reach);
      actors.forEach((actor) => actor.shadow?.(pen));
      [...actors, ...things].sort((a, b) => a.y - b.y).forEach((thing) => {
        if (thing.draw) { thing.draw(pen); return; }
        pen.setTransform(view.scale, 0, 0, view.scale, -left * view.scale, -view.camera.y * view.scale);
        pen.drawImage(thing.picture, thing.at[0], thing.at[1], thing.size[0], thing.size[1]);
      });
      scene.above?.(pen, state);
    };

    const resize = () => {
      const { width, height } = root.getBoundingClientRect();
      if (!width || !height) return;
      const dense = Math.min(window.devicePixelRatio || 1, 2);
      const size = [Math.round(width * dense), Math.round(height * dense)];
      if (ground && canvas.width === size[0] && canvas.height === size[1]) return;
      [canvas.width, canvas.height] = size;
      view.scale = Math.max(size[0] / WIDE, size[1] / HIGH);
      view.camera = { x: 0, y: 0 };
      layers = new Map();
      frames = new Map();
      const random = seeded(scene.seed);
      ground = sheet(WIDE * view.scale, HIGH * view.scale);
      const c = ground.getContext('2d', { alpha: false });
      const flat = () => c.setTransform(view.scale, 0, 0, view.scale * FLAT, 0, 0);
      flat();
      scene.ground(c, random, state);
      flat();
      things = scene.town(c, random, state, flat);
      draw();
    };

    const tick = (now) => {
      frame = requestAnimationFrame(tick);
      const passed = Math.min(0.1, (now - last) / 1000);
      last = now;
      for (let left = passed; left > 0.0001; left -= 1 / 30) state.step(Math.min(left, 1 / 30));
      pan += passed * 0.09;
      draw();
      if (sound.on && state.time > nextSound) {
        nextSound = state.time + 0.05;
        const seen = canvas.width / view.scale;
        follow(state, (x) => ((x - view.camera.x) / seen) * 2 - 1);
      }
    };

    const buttons = { play: root.querySelector('[data-scene-play]'), sound: root.querySelector('[data-scene-sound]') };
    const update = () => {
      const run = playing && visible && !document.hidden;
      if (run && !frame) { last = performance.now(); frame = requestAnimationFrame(tick); }
      if (!run && frame) { cancelAnimationFrame(frame); frame = 0; }
      sound.set(run && sound.wanted, () => { follow = scene.tune(sound); });
      buttons.play.textContent = playing ? 'Pause' : 'Play';
      buttons.sound.textContent = sound.wanted ? 'Sound off' : 'Sound on';
    };
    buttons.play.addEventListener('click', () => { playing = !playing; update(); });
    buttons.sound.addEventListener('click', () => { sound.wanted = !sound.wanted; if (sound.wanted) playing = true; update(); });
    document.addEventListener('visibilitychange', update);

    // Nothing is worked out before the scene comes near the screen.
    new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      if (visible && !state) {
        state = scene.create(innerWidth < 700);
        root.classList.add('is-live');
        new ResizeObserver(resize).observe(root);
        resize();
      }
      update();
    }, { rootMargin: '100px' }).observe(root);
  };

  window.multitionScene = {
    WIDE, FLAT, TALL, TAU, view, seeded, shade, box, disc, sheet, grain, stand, shadowOf, building, tree, palm, onGround, upright, boxShadow,
    solid, drawPerson, strollers, route, cottage, animal, drawAnimal, PICKUP, pickup, spot, glow, clouds, start,
  };
})();
