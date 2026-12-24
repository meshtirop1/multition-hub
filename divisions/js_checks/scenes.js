/* Runs the farm and the safari without drawing them: node scenes.js <scene-kit.js> <farm-view.js> <safari-view.js>
   Prints what went wrong, or nothing. Called by divisions/tests_scenes.py. */
const { readFileSync } = require('fs');
const { createContext, runInContext } = require('vm');

const faults = new Set();
const far = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
const STEP = 1 / 30;

for (const seed of [1, 2, 3, 4]) {
  const scenes = {};
  const page = createContext({ window: {}, keep: (name, scene) => { scenes[name] = scene; } });
  runInContext(`{ let n = ${seed}; Math.random = () => { n = (n * 48271) % 2147483647; return n / 2147483647; }; }`, page);
  const [kit, ...views] = process.argv.slice(2).map((file) => readFileSync(file, 'utf8'));
  runInContext(kit, page);
  runInContext('window.multitionScene.start = keep;', page);
  views.forEach((view) => runInContext(view, page));

  const farm = scenes.farm.create(false);
  const lanes = new Set();
  for (let i = 0; i < 420 / STEP; i += 1) {
    farm.step(STEP);
    const tractor = farm.way.at(farm.along);
    if (tractor.x < 20 || tractor.x > 520 || tractor.y < 20 || tractor.y > 310) faults.add(`farm ${seed}: the tractor leaves its field`);
    if (Math.abs(Math.sin(tractor.heading)) < 0.05) lanes.add(`${farm.round} ${Math.round(tractor.y)}`);
    for (const one of [...farm.cows, ...farm.hens, ...farm.people, ...farm.farmer]) {
      if (far(one, tractor) < 34) faults.add(`farm ${seed}: somebody walks in front of the tractor`);
      if (Math.abs(one.y - 344) < 26) faults.add(`farm ${seed}: somebody walks on the track`);
    }
    if (![tractor.x, tractor.y, ...farm.egrets.flatMap(({ x, y, z }) => [x, y, z])].every(Number.isFinite)) faults.add(`farm ${seed}: a place is not a number`);
  }
  if (lanes.size < 9 || farm.round < 1) faults.add(`farm ${seed}: the field is never finished (${lanes.size} lanes)`);

  const safari = scenes.safari.create(false);
  const starts = safari.cars.map(({ at }) => at);
  let crossings = 0;
  let waited = 0;
  let before = false;
  for (let i = 0; i < 420 / STEP; i += 1) {
    safari.step(STEP);
    const { crossing, elephants } = safari.herd;
    if (crossing && !before) crossings += 1;
    before = crossing;
    waited = crossing ? waited + STEP : 0;
    if (waited > 60) faults.add(`safari ${seed}: the elephants stand on the track`);
    const cars = safari.cars.map(scenes.safari.carAt);
    if (far(...cars) < 60) faults.add(`safari ${seed}: the cars touch`);
    cars.forEach((car) => {
      for (const elephant of elephants) if (far(car, elephant) < 23 + 24 * elephant.size) faults.add(`safari ${seed}: a car touches an elephant`);
      for (const one of [...safari.zebras, ...safari.gazelles, ...safari.giraffes, ...safari.guests]) if (far(car, one) < 26) faults.add(`safari ${seed}: a car touches an animal or a guest`);
    });
  }
  if (crossings < 2) faults.add(`safari ${seed}: the elephants crossed only ${crossings} times`);
  safari.cars.forEach(({ at }, i) => { if (at - starts[i] < 4000) faults.add(`safari ${seed}: car ${i + 1} hardly moves (${Math.round(at - starts[i])})`); });
}
if (faults.size) console.log([...faults].join('\n'));
