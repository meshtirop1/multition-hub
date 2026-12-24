/* The traffic of the street on the Transport page: who drives and walks where, and who waits for whom.
   It draws nothing, see street-view.js. Ten units are one metre. Traffic keeps left, as in Kenya, so the
   roundabout runs clockwise. */
(() => {
  const MIDDLE = 310; // The main road lies on this line, from left to right.
  const ROUND = { x: 400, y: MIDDLE, ring: 78 };
  const CROSS = { x: 930, y: MIDDLE };
  const LANE = 19;
  const STOP = 84; // From the middle of the crossroads to the line where cars wait.
  const ZEBRAS = [130, 665]; // Crossings without lights, on the main road.
  const EDGE = { left: -170, right: 1450, top: -170, bottom: 790 };
  const GREEN = 11;
  const AMBER = 2;
  const WALK = 6;

  const KINDS = {
    car: { length: 44, width: 19, height: 14, share: 40, pull: 62 },
    suv: { length: 47, width: 21, height: 18, share: 18, pull: 58 },
    matatu: { length: 56, width: 21, height: 23, share: 14, pull: 55 },
    bus: { length: 98, width: 25, height: 30, share: 6, pull: 38 },
    lorry: { length: 80, width: 24, height: 29, share: 6, pull: 36 },
    motorbike: { length: 23, width: 9, height: 19, share: 24, pull: 85 },
  };

  const turned = ([x, y], quarters) => {
    for (let turn = 0; turn < quarters % 4; turn += 1) [x, y] = [-y, x];
    return [x, y];
  };

  const measured = (points, limit) => {
    const steps = [0];
    for (let i = 1; i < points.length; i += 1) {
      steps.push(steps[i - 1] + Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]));
    }
    return { points, steps, length: steps[steps.length - 1], limit, vehicles: [] };
  };

  const bend = (a, b, c, d) => Array.from({ length: 25 }, (_, i) => {
    const t = i / 24;
    const u = 1 - t;
    return [0, 1].map((n) => u * u * u * a[n] + 3 * u * u * t * b[n] + 3 * u * t * t * c[n] + t * t * t * d[n]);
  });

  const arc = (from, to) => Array.from({ length: 17 }, (_, i) => {
    const angle = ((from + ((to - from) * i) / 16) * Math.PI) / 180;
    return [ROUND.ring * Math.cos(angle), ROUND.ring * Math.sin(angle)];
  });

  const buildRoads = () => {
    const roads = {};
    const add = (name, centre, quarters, points, limit) => {
      const placed = points.map((point) => turned(point, quarters)).map(([x, y]) => [centre.x + x, centre.y + y]);
      roads[name] = Object.assign(measured(placed, limit), { name });
    };
    // Arms are numbered clockwise: 0 left, 1 top, 2 right, 3 bottom. Everything is described for arm 0 and turned.
    const far = (centre) => [centre.x - EDGE.left, centre.y - EDGE.top, EDGE.right - centre.x, EDGE.bottom - centre.y];
    const joint = CROSS.x - STOP - ROUND.x;
    for (let arm = 0; arm < 4; arm += 1) {
      const roundFar = arm === 2 ? joint : far(ROUND)[arm];
      add(`round in ${arm}`, ROUND, arm, [[-roundFar, -LANE], [-128, -LANE]], 92);
      add(`round enter ${arm}`, ROUND, arm, bend([-128, -LANE], [-98, -LANE], [-79, -20], [-66.1, -41.3]), 46);
      add(`round leave ${arm}`, ROUND, arm, bend([-66.1, 41.3], [-79, 20], [-98, LANE], [-128, LANE]), 52);
      add(`round on ${arm}`, ROUND, 0, arc(212 + 90 * arm, 238 + 90 * arm), 50);
      add(`round pass ${arm}`, ROUND, 0, arc(148 + 90 * arm, 212 + 90 * arm), 50);
      const crossFar = far(CROSS)[arm];
      if (arm !== 0) {
        add(`cross in ${arm}`, CROSS, arm, [[-crossFar, -LANE], [-STOP, -LANE]], 92);
        add(`cross out ${arm}`, CROSS, arm, [[-STOP, LANE], [-crossFar, LANE]], 92);
      }
      if (arm !== 2) add(`round out ${arm}`, ROUND, arm, [[-128, LANE], [-far(ROUND)[arm], LANE]], 92);
      add(`cross left ${arm}`, CROSS, arm, bend([-STOP, -LANE], [-40, -LANE], [-LANE, -40], [-LANE, -STOP]), 42);
      add(`cross straight ${arm}`, CROSS, arm, [[-STOP, -LANE], [STOP, -LANE]], 80);
      add(`cross right ${arm}`, CROSS, arm, bend([-STOP, -LANE], [-9, -LANE], [LANE, 9], [LANE, STOP]), 46);
    }
    // One road joins the two places, with a name on each side.
    add('cross in 0', ROUND, 0, [[128, -LANE], [joint, -LANE]], 92);
    roads['round out 2'] = roads['cross in 0'];
    roads['cross out 0'] = roads['round in 2'];
    return roads;
  };

  const pointOn = (road, at) => {
    const { points, steps } = road;
    let i = 1;
    while (i < steps.length - 1 && steps[i] < at) i += 1;
    const part = (at - steps[i - 1]) / (steps[i] - steps[i - 1]);
    return [0, 1].map((n) => points[i - 1][n] + (points[i][n] - points[i - 1][n]) * part);
  };

  const SIDE = 54;
  const CORNER = 61;

  const buildPaths = () => {
    const spots = {};
    const link = (a, b, extra = {}) => {
      spots[a].next.push({ to: b, ...extra });
      spots[b].next.push({ to: a, ...extra });
    };
    const spot = (name, x, y, end = false) => { spots[name] = { name, x, y, end, next: [] }; };
    for (const [up, side] of [['n', -1], ['s', 1]]) {
      const y = MIDDLE + side * SIDE;
      const out = side < 0 ? -40 : 660;
      spot(`${up} left`, -40, y, true);
      spot(`${up} zebra 0`, ZEBRAS[0], y);
      spot(`${up} round a`, ROUND.x - 110, y);
      spot(`${up} round b`, ROUND.x - 86, MIDDLE + side * 86);
      spot(`${up} round c`, ROUND.x - SIDE, MIDDLE + side * 110);
      spot(`${up} round far 1`, ROUND.x - SIDE, out, true);
      spot(`${up} round far 2`, ROUND.x + SIDE, out, true);
      spot(`${up} round d`, ROUND.x + SIDE, MIDDLE + side * 110);
      spot(`${up} round e`, ROUND.x + 86, MIDDLE + side * 86);
      spot(`${up} round f`, ROUND.x + 110, y);
      spot(`${up} zebra 1`, ZEBRAS[1], y);
      spot(`${up} cross a`, CROSS.x - CORNER, MIDDLE + side * CORNER);
      spot(`${up} cross far 1`, CROSS.x - SIDE, out, true);
      spot(`${up} cross far 2`, CROSS.x + SIDE, out, true);
      spot(`${up} cross b`, CROSS.x + CORNER, MIDDLE + side * CORNER);
      spot(`${up} right`, 1320, y, true);
      for (const [a, b] of [
        ['left', 'zebra 0'], ['zebra 0', 'round a'], ['round a', 'round b'], ['round b', 'round c'], ['round c', 'round far 1'],
        ['round far 2', 'round d'], ['round d', 'round e'], ['round e', 'round f'], ['round f', 'zebra 1'], ['zebra 1', 'cross a'],
        ['cross a', 'cross far 1'], ['cross far 2', 'cross b'], ['cross b', 'right'],
      ]) link(`${up} ${a}`, `${up} ${b}`);
      link(`${up} cross a`, `${up} cross b`, { lights: true });
    }
    link('n zebra 0', 's zebra 0', { zebra: 0 });
    link('n zebra 1', 's zebra 1', { zebra: 1 });
    link('n cross a', 's cross a', { lights: true });
    link('n cross b', 's cross b', { lights: true });
    return spots;
  };

  const create = ({ vehicles: most = 18, people: crowd = 22, random = Math.random } = {}) => {
    const roads = buildRoads();
    const spots = buildPaths();
    const street = { roads, vehicles: [], people: [], honks: [], time: 0, light: { turn: 0, colour: 'green', since: 0 } };
    const pick = (list) => list[Math.floor(random() * list.length)];
    const shares = Object.entries(KINDS).flatMap(([kind, { share }]) => Array(share).fill(kind));
    const starts = ['round in 0', 'round in 1', 'round in 3', 'cross in 1', 'cross in 2', 'cross in 3'];
    let spawnIn = 0;
    let lastHonk = 0;
    let count = 0;

    const routeFrom = (start) => {
      const route = [start];
      let [place, , arm] = start.split(' ');
      arm = Number(arm);
      for (let visits = 0; visits < 2; visits += 1) {
        const right = place === 'round' ? 0.25 : 0.1;
        const turn = random() < right ? 3 : pick([1, 2, 2]);
        const out = (arm + turn) % 4;
        if (place === 'round') {
          route.push(`round enter ${arm}`);
          for (let at = arm; ; at = (at + 1) % 4) {
            route.push(`round on ${at}`);
            const next = (at + 1) % 4;
            if (next === out) break;
            route.push(`round pass ${next}`);
          }
          route.push(`round leave ${out}`, out === 2 ? 'cross in 0' : `round out ${out}`);
          if (out !== 2) return route;
          [place, arm] = ['cross', 0];
        } else {
          route.push(`cross ${{ 1: 'left', 2: 'straight', 3: 'right' }[turn]} ${arm}`, out === 0 ? 'round in 2' : `cross out ${out}`);
          if (out !== 0) return route;
          [place, arm] = ['round', 2];
        }
      }
      return route;
    };

    const addVehicle = (start, at = 0) => {
      const kind = pick(shares);
      const shape = KINDS[kind];
      const lane = roads[start].vehicles;
      if (lane.some((other) => Math.abs(other.at - at) < 40 + Math.max(other.shape.length, shape.length))) return;
      count += 1;
      const vehicle = {
        id: count, kind, shape, at, step: 0, route: routeFrom(start).map((name) => roads[name]), speed: 60,
        look: random(), hurry: 0.85 + random() * 0.3, waits: 0, brakes: false, signal: 0,
      };
      street.vehicles.push(vehicle);
      lane.push(vehicle);
    };

    // A place on the way of a vehicle, counted back from its nose. It can lie on the road it came from.
    const placeOf = (vehicle, back) => {
      let { step } = vehicle;
      let at = vehicle.at - back;
      while (at < 0 && step > 0) {
        step -= 1;
        at += vehicle.route[step].length;
      }
      return pointOn(vehicle.route[step], at);
    };
    street.pose = (vehicle) => {
      const { length } = vehicle.shape;
      const [fx, fy] = placeOf(vehicle, length * 0.18);
      const [bx, by] = placeOf(vehicle, length * 0.82);
      return { x: (fx + bx) / 2, y: (fy + by) / 2, heading: Math.atan2(fy - by, fx - bx) };
    };

    const arms = () => (street.light.turn === 0 ? [0, 2] : [1, 3]);
    street.lightOf = (arm) => (street.light.turn < 2 && arms().includes(arm) ? street.light.colour : 'red');
    street.walking = () => street.light.turn === 2 && street.light.colour === 'green';

    const boxIsEmpty = () => Object.values(roads).every(({ name, vehicles }) => !/^cross (left|straight|right)/.test(name) || !vehicles.length)
      && street.vehicles.every((v) => !(v.step > 0 && /^cross (left|straight|right)/.test(v.route[v.step - 1].name) && v.at < v.shape.length - 34));

    const runLights = (dt) => {
      const { light } = street;
      light.since += dt;
      const next = (colour) => { light.colour = colour; light.since = 0; };
      // Green ends early when nobody uses it any more.
      const idle = light.turn < 2 && light.since > 3.5 && arms().every((arm) => {
        const road = roads[`cross in ${arm}`];
        return road.vehicles.every((vehicle) => road.length - vehicle.at > 170);
      });
      if (light.colour === 'green' && (idle || light.since > (light.turn === 2 ? WALK : GREEN))) next(light.turn === 2 ? 'red' : 'amber');
      else if (light.colour === 'amber' && light.since > AMBER) next('red');
      else if (light.colour === 'red' && light.since > 0.8 && boxIsEmpty() && !street.people.some((person) => person.onLights)) {
        light.turn = (light.turn + 1) % 3;
        if (light.turn === 2 && !street.people.some((person) => person.way.lights && !person.moves)) light.turn = 0;
        next('green');
      }
    };

    const goesTo = (vehicle, name) => vehicle.route[vehicle.step + 1]?.name === name;

    // Nobody drives into a junction that they cannot leave. That is what keeps a full street moving.
    const hasRoom = (road, room) => road.vehicles.every((other) => other.at - other.shape.length > (other.speed > 45 ? room / 2 : room));
    const ring = Object.values(roads).filter(({ name }) => /^round (enter|on|pass|leave)/.test(name));
    const leaves = (arm) => ({ route, step }) => route.slice(step).some(({ name }) => name === `round leave ${arm}`);
    const mayEnterRound = (arm, vehicle) => {
      // The zebra crossings are just behind two of the ways out, so there cars can queue back to the ring.
      for (const [out, road, line] of [[0, 'round out 0', 117], [2, 'cross in 0', 112]]) {
        if (!leaves(out)(vehicle)) continue;
        const others = ring.flatMap(({ vehicles }) => vehicles).filter(leaves(out));
        const needed = others.reduce((sum, other) => sum + other.shape.length + 12, vehicle.shape.length + 12);
        if (!hasRoom(roads[road], needed) || (needed > line && others.length)) return false;
      }
      const before = (arm + 3) % 4;
      const stays = (vehicle) => !vehicle.route.slice(vehicle.step + 1, vehicle.step + 4).some(({ name }) => name === `round leave ${arm}`);
      return !roads[`round pass ${arm}`].vehicles.length
        && !roads[`round on ${arm}`].vehicles.some((vehicle) => vehicle.at - vehicle.shape.length < 6)
        && !roads[`round on ${before}`].vehicles.some((vehicle) => stays(vehicle))
        && !roads[`round enter ${before}`].vehicles.some((vehicle) => vehicle.at > 10 && stays(vehicle))
        && !roads[`round pass ${before}`].vehicles.some((vehicle) => vehicle.at > 40 && stays(vehicle));
    };

    const mayCross = (vehicle, arm, left) => {
      const colour = street.lightOf(arm);
      if (colour === 'red') return false;
      const way = vehicle.route[vehicle.step + 1].name.split(' ')[1];
      // Who waited in front to turn right goes when the others have to stop.
      const lastChance = way === 'right' && left < 16 && vehicle.waits > 0.5;
      if (colour === 'amber' && !lastChance && (vehicle.speed * vehicle.speed) / 150 < left) return false;
      if (!hasRoom(vehicle.route[vehicle.step + 2], vehicle.shape.length + 14)) return false;
      const facing = (arm + 2) % 4;
      if (roads[`cross right ${facing}`].vehicles.length) return false;
      if (way !== 'right') return true;
      if (roads[`cross straight ${facing}`].vehicles.length || roads[`cross left ${facing}`].vehicles.length) return false;
      const lane = roads[`cross in ${facing}`];
      const first = lane.vehicles.reduce((found, other) => (!found || other.at > found.at ? other : found), null);
      return !first || colour === 'amber' || lane.length - first.at > 230 || first.route[first.step + 1].name.startsWith('cross right');
    };

    const zebraIsTaken = (zebra) => street.people.some((person) => person.zebra === zebra);

    // How far the vehicle can go, and how fast the thing in front of it moves.
    const ahead = (vehicle) => {
      let gap = Infinity;
      let speed = 0;
      let blocker = null;
      const see = (distance, itsSpeed, what) => { if (distance < gap) [gap, speed, blocker] = [distance, itsSpeed, what]; };
      let offset = -vehicle.at;
      for (let step = vehicle.step; step < vehicle.route.length && offset < 230; step += 1) {
        const road = vehicle.route[step];
        for (const other of road.vehicles) {
          if (other !== vehicle && offset + other.at > 0) see(offset + other.at - other.shape.length, other.speed, other);
        }
        // Whoever has just left for another road still has its tail on this one.
        if (step > vehicle.step) {
          for (const name of street.sideways[road.name] || []) {
            for (const other of street.vehicles) {
              const back = other.step - other.route.indexOf(roads[name]);
              if (back !== 0 && back !== 1) continue;
              const tail = other.at - other.shape.length + (back && other.step > 0 ? roads[name].length : 0);
              if (other.route[other.step - back] === roads[name] && tail < 30) see(offset + tail, other.speed, other);
            }
          }
        }
        const left = offset + road.length;
        const [place, part, arm] = road.name.split(' ');
        if (step === vehicle.step && part === 'in') {
          if (place === 'round' && left < 90 && !mayEnterRound(Number(arm), vehicle)) see(left, 0, 'round');
          if (place === 'cross' && !mayCross(vehicle, Number(arm), left)) see(left, 0, 'lights');
        }
        ZEBRAS.forEach((x, zebra) => {
          const [first, last] = [road.points[0], road.points[road.points.length - 1]];
          if (first[1] !== last[1] || (first[0] - x) * (last[0] - x) > 0) return;
          const middle = Math.abs(first[0] - x);
          const line = offset + middle - 25;
          if (line < -6 || (vehicle.speed * vehicle.speed) / 190 > line + 6) return;
          // A queue never stands on the stripes: wait in front of them until there is room behind them.
          const full = road.vehicles.some((other) => other !== vehicle && other.speed < 30 && other.at > middle - 18
            && other.at - other.shape.length < middle + 30 + vehicle.shape.length);
          if (full || zebraIsTaken(zebra)) see(Math.max(line, 0.5), 0, 'zebra');
        });
        offset += road.length;
      }
      return { gap, speed, blocker };
    };

    const drive = (vehicle, dt) => {
      const road = vehicle.route[vehicle.step];
      const { gap, speed, blocker } = ahead(vehicle);
      let limit = road.limit * vehicle.hurry;
      let offset = road.length - vehicle.at;
      for (let step = vehicle.step + 1; step < vehicle.route.length && offset < 120; step += 1) {
        limit = Math.min(limit, Math.sqrt((vehicle.route[step].limit * vehicle.hurry) ** 2 + 2 * 55 * Math.max(offset, 0)));
        offset += vehicle.route[step].length;
      }
      // The "intelligent driver model": keep a second of distance, brake softly for what is slower.
      const { pull } = vehicle.shape;
      const wanted = 9 + Math.max(0, vehicle.speed * 0.9 + (vehicle.speed * (vehicle.speed - speed)) / (2 * Math.sqrt(pull * 80)));
      let change = pull * (1 - (vehicle.speed / limit) ** 4 - (gap < Infinity ? (wanted / Math.max(gap, 0.5)) ** 2 : 0));
      change = Math.max(change, -260);
      vehicle.speed = Math.max(0, vehicle.speed + change * dt);
      if (gap < 3) vehicle.speed = 0;
      vehicle.brakes = change < -14 || (vehicle.speed < 2 && gap < 40);
      vehicle.waits = vehicle.speed < 4 ? vehicle.waits + dt : 0;
      const next = vehicle.route.slice(vehicle.step, vehicle.step + 3).map(({ name }) => name);
      const turning = next.find((name) => /^(cross (left|right)|round leave)/.test(name));
      vehicle.signal = turning && offset < 520 ? (turning.startsWith('cross right') ? 1 : -1) : 0;
      vehicle.at += vehicle.speed * dt;
      while (vehicle.at > vehicle.route[vehicle.step].length && vehicle.step < vehicle.route.length - 1) {
        const old = vehicle.route[vehicle.step];
        vehicle.at -= old.length;
        vehicle.step += 1;
        old.vehicles.splice(old.vehicles.indexOf(vehicle), 1);
        vehicle.route[vehicle.step].vehicles.push(vehicle);
      }
      // Someone behind a driver who sleeps, or at a full roundabout, loses patience.
      const annoyed = vehicle.waits > 2.5 && (typeof blocker === 'object' || blocker === 'round');
      if (street.time - lastHonk > 2.2 && random() < dt * (annoyed ? 0.22 : 0.006)) {
        lastHonk = street.time;
        street.honks.push({ vehicle, time: street.time });
      }
    };

    const addPerson = (name, along = 0) => {
      const from = spots[name];
      street.people.push({ from, way: pick(from.next), along, speed: 22 + random() * 12, look: random(), stride: random() * 6, side: random() * 14 - 7, x: from.x, y: from.y, waits: 0 });
    };

    const mayWalk = (person) => {
      const { way } = person;
      if (way.lights) return street.walking() && street.light.since < 2.4;
      if (way.zebra === undefined) return true;
      const x = ZEBRAS[way.zebra];
      person.zebra = way.zebra; // Cars see someone at the kerb and stop.
      if (person.waits < 0.5) return false;
      return street.vehicles.every((vehicle) => {
        const pose = street.pose(vehicle);
        if (Math.abs(pose.y - MIDDLE) > 40) return true;
        const toZebra = (x - pose.x) * Math.sign(Math.cos(pose.heading)) - vehicle.shape.length / 2;
        if (toZebra < -vehicle.shape.length - 17) return true;
        return toZebra > 12 && (vehicle.speed < 12 || toZebra > 60 + (vehicle.speed * vehicle.speed) / 90);
      });
    };

    const walk = (person, dt) => {
      const to = spots[person.way.to];
      const length = Math.hypot(to.x - person.from.x, to.y - person.from.y);
      const crossing = person.way.lights || person.way.zebra !== undefined;
      person.moves = person.along > 0 || mayWalk(person);
      if (!person.moves) person.waits += dt;
      else {
        person.waits = 0;
        const speed = crossing ? Math.max(person.speed, 29) : person.speed;
        person.along += speed * dt;
        person.stride += speed * dt * 0.42;
        if (crossing) person.onLights = Boolean(person.way.lights);
      }
      const part = Math.min(person.along / length, 1);
      const [ux, uy] = [(to.x - person.from.x) / length, (to.y - person.from.y) / length];
      const wantX = person.from.x + (to.x - person.from.x) * part - uy * person.side;
      const wantY = person.from.y + (to.y - person.from.y) * part + ux * person.side;
      const ease = Math.min(1, dt * 5);
      person.x += (wantX - person.x) * ease;
      person.y += (wantY - person.y) * ease;
      person.faces = ux || person.faces || 1;
      if (part < 1) return true;
      delete person.zebra;
      person.onLights = false;
      if (to.end) return false;
      const choices = to.next.filter((way) => way.to !== person.from.name);
      const crossings = choices.filter((way) => way.lights || way.zebra !== undefined);
      person.from = to;
      person.along = 0;
      person.way = crossings.length && random() < 0.6 ? pick(crossings) : pick(choices);
      return true;
    };

    // Roads that start at the same place, such as the ways out of the roundabout.
    street.sideways = {};
    for (const a of Object.values(roads)) {
      for (const b of Object.values(roads)) {
        if (a !== b && Math.hypot(a.points[0][0] - b.points[0][0], a.points[0][1] - b.points[0][1]) < 1) {
          (street.sideways[a.name] ||= []).push(b.name);
        }
      }
    }

    street.step = (dt) => {
      street.time += dt;
      runLights(dt);
      spawnIn -= dt;
      if (spawnIn < 0 && street.vehicles.length < most) {
        addVehicle(pick(starts));
        spawnIn = 0.35 + random() * 1.1;
      }
      // The first on each road moves first, so that nobody drives into a place that is just being left.
      for (const vehicle of [...street.vehicles].sort((a, b) => b.step - a.step || b.at - a.at)) drive(vehicle, dt);
      street.vehicles = street.vehicles.filter((vehicle) => {
        const road = vehicle.route[vehicle.step];
        const gone = vehicle.step === vehicle.route.length - 1 && vehicle.at >= road.length;
        if (gone) road.vehicles.splice(road.vehicles.indexOf(vehicle), 1);
        return !gone;
      });
      street.people = street.people.filter((person) => walk(person, dt));
      const ends = Object.values(spots).filter(({ end }) => end);
      if (street.people.length < crowd && random() < dt * 2) addPerson(pick(ends).name);
      street.honks = street.honks.filter(({ time }) => street.time - time < 1);
    };

    // Start with a street that is already busy.
    Object.values(spots).forEach(({ name }, i) => { if (i % 2 && street.people.length < crowd) addPerson(name); });
    for (let i = 0; i < 700; i += 1) street.step(1 / 20);
    return street;
  };

  window.multitionStreet = { create, KINDS, ROUND, CROSS, MIDDLE, ZEBRAS, STOP };
})();
