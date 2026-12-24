/* Runs the traffic of the Transport page without drawing it: node street.js <street-traffic.js>
   Prints what went wrong, or nothing. Called by divisions/tests_scenes.py. */
const { readFileSync } = require('fs');
const { runInNewContext } = require('vm');

const page = { window: {}, Math };
runInNewContext(readFileSync(process.argv[2], 'utf8'), page);
const { create } = page.window.multitionStreet;

const seeded = (seed) => () => {
  seed = (seed + 0x6D2B79F5) | 0;
  let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};
const corners = ({ x, y, heading }, { length, width }) => {
  const [cos, sin, l, w] = [Math.cos(heading), Math.sin(heading), length / 2 - 1, width / 2 - 1];
  return [[l, w], [l, -w], [-l, -w], [-l, w]].map(([a, b]) => [x + a * cos - b * sin, y + a * sin + b * cos]);
};
const touch = (a, b) => [a, b].every((shape) => shape.every((point, i) => {
  const next = shape[(i + 1) % 4];
  const [nx, ny] = [next[1] - point[1], point[0] - next[0]];
  const [first, second] = [a, b].map((all) => all.map(([x, y]) => x * nx + y * ny));
  return Math.max(...first) > Math.min(...second) && Math.max(...second) > Math.min(...first);
}));

const faults = new Set();
for (const seed of [1, 2, 3]) {
  const street = create({ random: seeded(seed) });
  const seen = new Set();
  for (let step = 0; step < 90 * 30; step += 1) {
    street.step(1 / 30);
    if (step % 5) continue;
    const placed = street.vehicles.map((vehicle) => [vehicle, corners(street.pose(vehicle), vehicle.shape)]);
    placed.forEach(([vehicle, shape], i) => {
      seen.add(vehicle.id);
      if (vehicle.waits > 120) faults.add(`street ${seed}: a ${vehicle.kind} waits for ever`);
      for (const [other, otherShape] of placed.slice(i + 1)) if (touch(shape, otherShape)) faults.add(`street ${seed}: ${vehicle.kind} and ${other.kind} touch`);
      for (const { x, y } of street.people) {
        if (vehicle.speed > 5 && touch(shape, corners({ x, y, heading: 0 }, { length: 8, width: 8 }))) faults.add(`street ${seed}: ${vehicle.kind} hits a person`);
      }
    });
  }
  if (seen.size < 25) faults.add(`street ${seed}: only ${seen.size} vehicles came by`);
}
if (faults.size) console.log([...faults].join('\n'));
