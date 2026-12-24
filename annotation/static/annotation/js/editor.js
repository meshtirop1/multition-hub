/*
 * The labels, the picture and the boxes. Used for labelling and for the decision of a checker.
 *
 * Boxes are whole pixels of the picture. The drawing lies over the picture and has the same size, so a place on
 * the screen becomes a place in the picture by the size the drawing has at that moment. Zoom of the browser,
 * scrolling and pictures that are larger than the screen need no other care.
 */

const SVG = 'http://www.w3.org/2000/svg';
const MIN_SIDE = 2; // The server refuses smaller boxes.
const MAX_BOXES = 2000;
const TAP = 5; // Pixels on the screen. A shorter way is a tap and not a new box.
const REACH = 22; // Half of 44 pixels, for a finger on a corner.
const ZOOMS = [1, 1.5, 2, 3, 4, 6, 8, 12];
const UNDO_STEPS = 30;
const MANY = 150; // With more boxes than this the names are only in the list.
const CORNERS = [[0, 0], [1, 0], [1, 1], [0, 1]];

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

function make(name, attributes = {}) {
  const node = document.createElementNS(SVG, name);
  Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, value));
  return node;
}

function swatch(colour) {
  const node = make('svg', { class: 'ann-swatch', viewBox: '0 0 20 20', width: 20, height: 20, 'aria-hidden': 'true' });
  node.append(make('rect', { width: 20, height: 20, fill: colour }));
  return node;
}

function place(node, box) {
  node.setAttribute('x', box.x);
  node.setAttribute('y', box.y);
  node.setAttribute('width', box.w);
  node.setAttribute('height', box.h);
}

/* One box: a dark line with a light one and the colour of the label on it, to be seen on every picture. */
function drawn(box, colour) {
  const group = make('g');
  ['ann-line-dark', 'ann-line-light', 'ann-line'].forEach((look) => {
    const line = make('rect', { class: look, fill: 'none' });
    if (look === 'ann-line') line.setAttribute('stroke', colour);
    place(line, box);
    group.append(line);
  });
  return group;
}

/* A drawing that nobody changes, and the names below it. */
export function showAnswer(article, answer, names, width, height) {
  const count = Object.create(null); // A label can have the name of something every object has, like "constructor".
  const drawing = article.querySelector('[data-drawing]');
  if (answer.boxes) {
    drawing.setAttribute('viewBox', `0 0 ${width} ${height}`);
    answer.boxes.forEach((box) => {
      count[box.label] = (count[box.label] || 0) + 1;
      drawing.append(drawn(box, names[box.label].colour));
    });
  } else {
    count[answer.label] = 0;
  }
  const list = article.querySelector('[data-names]');
  Object.entries(count).forEach(([code, number]) => {
    const row = document.createElement('li');
    const words = document.createElement('span');
    words.textContent = number ? `${names[code].name}: ${number}` : names[code].name;
    row.append(swatch(names[code].colour), words);
    list.append(row);
  });
  if (!list.children.length) list.append(Object.assign(document.createElement('li'), { textContent: 'No boxes.' }));
}

export function createEditor(form, { onChange, say }) {
  const find = (name) => form.querySelector(`[data-${name}]`);
  const hasBoxes = form.dataset.kind === 'boxes';
  const choices = find('labels');
  const stage = find('stage');
  const sheet = find('sheet');
  const picture = find('picture');
  const text = find('text');
  const drawing = find('drawing');
  const list = find('list');
  const chosenPanel = find('chosen');
  let labels = [];
  let label = ''; // The code of the chosen label.
  let boxes = [];
  let chosen = -1;
  let earlier = [];
  let width = 1;
  let height = 1;
  let zoom = 0;
  let tool = 'draw';
  let grip = null; // What the pointer is doing.
  let held = 0; // How often a key repeated.

  const labelOf = (code) => labels.find((row) => row.code === code);
  const current = () => boxes[chosen];

  // ---------------------------------------------------------------- labels

  function chooseLabel(code) {
    if (!labelOf(code)) return;
    const radio = [...choices.querySelectorAll('input')].find((input) => input.value === code);
    radio.checked = true;
    label = code;
    if (!hasBoxes) changed();
    else if (current() && current().label !== code) change(chosen, { ...current(), label: code });
  }

  function showLabels() {
    choices.replaceChildren(...labels.map((row) => {
      const line = document.createElement('label');
      const radio = Object.assign(document.createElement('input'), { type: 'radio', name: 'ann-label', value: row.code });
      const name = Object.assign(document.createElement('span'), { textContent: row.name });
      line.append(radio, swatch(row.colour), name);
      if (row.key) line.append(Object.assign(document.createElement('kbd'), { textContent: row.key }));
      radio.addEventListener('change', () => chooseLabel(row.code));
      return line;
    }));
    if (!hasBoxes) return;
    find('chosen').querySelector('[data-field="label"]').replaceChildren(
      ...labels.map((row) => Object.assign(document.createElement('option'), { value: row.code, textContent: row.name })),
    );
  }

  // ---------------------------------------------------------------- boxes

  function changed() {
    onChange(answer());
  }

  function answer() {
    return hasBoxes ? { boxes: boxes.map((box) => ({ ...box })) } : { label };
  }

  function remember() {
    earlier.push(JSON.stringify(boxes));
    if (earlier.length > UNDO_STEPS) earlier.shift();
  }

  function fit(box) {
    const w = clamp(Math.round(box.w), MIN_SIDE, width);
    const h = clamp(Math.round(box.h), MIN_SIDE, height);
    return {
      label: box.label, x: clamp(Math.round(box.x), 0, width - w), y: clamp(Math.round(box.y), 0, height - h), w, h,
    };
  }

  /* Changes that follow each other quickly, such as a held key, are one step for Undo. */
  function change(index, box, { again = false } = {}) {
    if (!again) remember();
    boxes[index] = fit(box);
    showBox(index);
    showChosen();
    changed();
  }

  function add(box) {
    if (boxes.length >= MAX_BOXES) {
      say(`A picture can have ${MAX_BOXES} boxes at most.`, 'warning');
      return;
    }
    remember();
    boxes.push(fit(box));
    chosen = boxes.length - 1;
    showAll();
    changed();
  }

  function addInTheMiddle() {
    const frame = stage.getBoundingClientRect();
    const middle = at({ clientX: frame.left + frame.width / 2, clientY: frame.top + frame.height / 2 });
    const box = { label, w: width / 5, h: height / 5 };
    // Beside the last one, because two boxes must not be the same.
    const shift = (boxes.length % 10) * Math.max(1, Math.round(width / 100));
    add({ ...box, x: middle.x - box.w / 2 + shift, y: middle.y - box.h / 2 + shift });
  }

  function remove() {
    if (!current()) return;
    remember();
    boxes.splice(chosen, 1);
    chosen = -1;
    showAll();
    changed();
  }

  function undo() {
    if (!earlier.length) return;
    boxes = JSON.parse(earlier.pop());
    chosen = -1;
    showAll();
    changed();
  }

  function choose(index) {
    const before = chosen;
    chosen = index;
    [before, index].filter((number) => boxes[number]).forEach(showBox);
    if (current()) {
      label = current().label;
      [...choices.querySelectorAll('input')].forEach((input) => { input.checked = input.value === label; });
    }
    showChosen();
  }

  // ---------------------------------------------------------------- what is on the screen

  const describe = (box) => `${labelOf(box.label).name}, ${box.w} by ${box.h}`;

  function groupFor(index) {
    const box = boxes[index];
    const group = drawn(box, labelOf(box.label).colour);
    const inPixels = width / (drawing.getBoundingClientRect().width || width);
    if (index === chosen) {
      group.setAttribute('class', 'is-chosen');
      CORNERS.forEach(([right, down]) => group.append(make('circle', {
        class: 'ann-corner', cx: box.x + right * box.w, cy: box.y + down * box.h, r: 7 * inPixels,
      })));
    }
    if (boxes.length <= MANY) {
      const name = make('text', { class: 'ann-name', x: box.x + 5 * inPixels, y: box.y + 17 * inPixels, 'font-size': 15 * inPixels });
      name.textContent = `${index + 1} ${labelOf(box.label).name}`;
      group.append(name);
    }
    return group;
  }

  function showBox(index) {
    drawing.children[index].replaceWith(groupFor(index));
    const button = list.children[index].firstElementChild;
    button.lastElementChild.textContent = describe(boxes[index]);
    button.replaceChild(swatch(labelOf(boxes[index].label).colour), button.querySelector('svg'));
    button.setAttribute('aria-pressed', String(index === chosen));
  }

  function showAll() {
    drawing.replaceChildren(...boxes.map((_box, index) => groupFor(index)));
    list.replaceChildren(...boxes.map((box, index) => {
      const button = Object.assign(document.createElement('button'), { type: 'button' });
      button.append(
        Object.assign(document.createElement('strong'), { textContent: index + 1 }), swatch(labelOf(box.label).colour),
        Object.assign(document.createElement('span'), { textContent: describe(box) }),
      );
      button.setAttribute('aria-pressed', String(index === chosen));
      const row = document.createElement('li');
      row.append(button);
      return row;
    }));
    find('count').textContent = boxes.length ? `(${boxes.length})` : '';
    showChosen();
  }

  function showChosen() {
    chosenPanel.hidden = !current();
    find('undo').disabled = !earlier.length;
    if (!current()) return;
    chosenPanel.querySelectorAll('[data-field]').forEach((field) => {
      const name = field.dataset.field;
      field.value = current()[name];
      if (name === 'x' || name === 'w') field.max = width;
      if (name === 'y' || name === 'h') field.max = height;
      if (name !== 'label') field.min = name === 'w' || name === 'h' ? MIN_SIDE : 0;
    });
  }

  /* The whole picture fits the column and most of the window. Larger steps scroll inside the frame. */
  function resize() {
    if (!stage || width <= 1) return;
    const high = Math.max(240, window.innerHeight * 0.72);
    const full = Math.min(stage.clientWidth, (high * width) / height);
    const middle = [
      (stage.scrollLeft + stage.clientWidth / 2) / (sheet.offsetWidth || 1),
      (stage.scrollTop + stage.clientHeight / 2) / (sheet.offsetHeight || 1),
    ];
    const wide = Math.max(1, Math.floor(full * ZOOMS[zoom]));
    sheet.style.width = `${wide}px`;
    sheet.style.height = `${Math.max(1, Math.round((wide * height) / width))}px`;
    stage.scrollLeft = middle[0] * sheet.offsetWidth - stage.clientWidth / 2;
    stage.scrollTop = middle[1] * sheet.offsetHeight - stage.clientHeight / 2;
    if (hasBoxes) {
      drawing.replaceChildren(...boxes.map((_box, index) => groupFor(index)));
      form.querySelector('[data-zoom="out"]').disabled = zoom === 0;
      form.querySelector('[data-zoom="in"]').disabled = zoom === ZOOMS.length - 1;
    }
  }

  // ---------------------------------------------------------------- mouse, pen and finger

  function at(event) {
    const frame = drawing.getBoundingClientRect();
    return {
      x: clamp(((event.clientX - frame.left) / frame.width) * width, 0, width),
      y: clamp(((event.clientY - frame.top) / frame.height) * height, 0, height),
      pixel: width / frame.width, // One pixel of the screen, in pixels of the picture.
    };
  }

  function cornerAt(point) {
    const box = current();
    if (!box) return null;
    // On a small box the corners leave room in the middle to drag it.
    const reach = clamp(Math.min(box.w, box.h) / (3 * point.pixel), 8, REACH) * point.pixel;
    return CORNERS.find(([right, down]) => (
      Math.hypot(point.x - box.x - right * box.w, point.y - box.y - down * box.h) <= reach
    )) || null;
  }

  const inside = (box, point) => (
    point.x >= box.x && point.x <= box.x + box.w && point.y >= box.y && point.y <= box.y + box.h
  );

  function smallestAt(point) {
    let best = -1;
    boxes.forEach((box, index) => {
      if (inside(box, point) && (best < 0 || box.w * box.h < boxes[best].w * boxes[best].h)) best = index;
    });
    return best;
  }

  const between = (a, b) => ({
    x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(a.x - b.x), h: Math.abs(a.y - b.y),
  });

  function press(event) {
    if (grip) { // A second finger: this is not drawing.
      release(event, true);
      return;
    }
    if (tool !== 'draw' || event.button !== 0) return;
    const point = at(event);
    const corner = cornerAt(point);
    grip = { id: event.pointerId, from: point, screen: [event.clientX, event.clientY], moved: false, kind: 'draw' };
    if (corner) {
      const box = current();
      grip.kind = 'resize';
      grip.fixed = { x: box.x + (1 - corner[0]) * box.w, y: box.y + (1 - corner[1]) * box.h };
    } else if (current() && inside(current(), point)) {
      grip.kind = 'move';
    }
    grip.box = current();
    drawing.setPointerCapture(event.pointerId);
    stage.focus({ preventScroll: true });
    event.preventDefault();
  }

  function drag(event) {
    if (!grip || event.pointerId !== grip.id) return;
    const way = Math.hypot(event.clientX - grip.screen[0], event.clientY - grip.screen[1]);
    if (!grip.moved && way < TAP) return;
    const point = at(event);
    if (!grip.moved) {
      grip.moved = true;
      if (grip.kind === 'draw') {
        grip.preview = drawn({ x: 0, y: 0, w: 0, h: 0 }, labelOf(label).colour);
        drawing.append(grip.preview);
      } else {
        remember();
      }
    }
    if (grip.kind === 'draw') {
      grip.new = between(grip.from, point);
      [...grip.preview.children].forEach((line) => place(line, grip.new));
    } else if (grip.kind === 'move') {
      const { box, from } = grip;
      change(chosen, { ...box, x: box.x + point.x - from.x, y: box.y + point.y - from.y }, { again: true });
    } else {
      change(chosen, { ...grip.box, ...between(grip.fixed, point) }, { again: true });
    }
  }

  function release(event, stopped = false) {
    if (!grip || (!stopped && event.pointerId !== grip.id)) return;
    const done = grip;
    grip = null;
    done.preview?.remove();
    if (stopped) {
      if (done.moved && done.kind !== 'draw') undo();
    } else if (!done.moved) {
      choose(smallestAt(done.from));
    } else if (done.kind === 'draw') {
      add({ ...done.new, label });
    }
  }

  // ---------------------------------------------------------------- keys and buttons

  /* dx, dy, dw, dh in steps of about one pixel of the screen. */
  function nudge([dx, dy, dw, dh], { again = false } = {}) {
    const box = current();
    if (!box) return;
    const pixel = Math.max(1, Math.round(width / (drawing.getBoundingClientRect().width || width)));
    const step = pixel * (held > 25 ? 10 : held > 8 ? 4 : 1);
    change(chosen, {
      label: box.label, x: box.x + dx * step, y: box.y + dy * step,
      w: Math.min(box.w + dw * step, width - box.x), h: Math.min(box.h + dh * step, height - box.y),
    }, { again });
  }

  const ARROWS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };

  function onKey(event) {
    const typing = event.target.closest('textarea, select, input:not([type="radio"])');
    if (typing || event.altKey) return;
    if (event.ctrlKey || event.metaKey) {
      if (hasBoxes && event.key.toLowerCase() === 'z' && !event.shiftKey) {
        undo();
        event.preventDefault();
      }
      return;
    }
    const row = labels.find((one) => one.key === event.key);
    if (row) {
      chooseLabel(row.code);
      event.preventDefault();
      return;
    }
    if (!hasBoxes) return;
    if (event.key.toLowerCase() === 'n' && !event.repeat) {
      addInTheMiddle();
      event.preventDefault();
      return;
    }
    // Arrow keys belong to the labels while one of them has the focus.
    if (!current() || !(stage.contains(event.target) || list.contains(event.target))) return;
    if (ARROWS[event.key]) {
      const [x, y] = ARROWS[event.key];
      held = event.repeat ? held + 1 : 0;
      nudge(event.shiftKey ? [0, 0, x, y] : [x, y, 0, 0], { again: event.repeat });
    } else if (event.key === 'Delete' || event.key === 'Backspace') {
      remove();
      stage.focus({ preventScroll: true });
    } else if (event.key === 'Escape') {
      choose(-1);
    } else {
      return;
    }
    event.preventDefault();
  }

  form.addEventListener('keydown', onKey);
  if (hasBoxes) {
    drawing.addEventListener('pointerdown', press);
    drawing.addEventListener('pointermove', drag);
    drawing.addEventListener('pointerup', release);
    drawing.addEventListener('pointercancel', (event) => release(event, true));
    list.addEventListener('click', (event) => {
      const row = event.target.closest('li');
      if (row) choose([...list.children].indexOf(row));
    });
    find('add').addEventListener('click', addInTheMiddle);
    find('remove').addEventListener('click', () => {
      remove();
      find('add').focus();
    });
    find('undo').addEventListener('click', undo);
    form.querySelectorAll('[data-nudge]').forEach((button) => {
      button.addEventListener('click', () => {
        held = 0;
        nudge(button.dataset.nudge.split(' ').map(Number));
      });
    });
    chosenPanel.addEventListener('change', (event) => {
      const { field } = event.target.dataset;
      if (field === 'label') chooseLabel(event.target.value);
      else if (field) change(chosen, { ...current(), [field]: Number.parseInt(event.target.value, 10) || 0 });
    });
    // Enter in one of the numbers must not send the whole answer.
    chosenPanel.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && event.target.matches('input')) {
        event.preventDefault();
        event.target.dispatchEvent(new Event('change', { bubbles: true }));
      }
    });
    form.querySelectorAll('[data-tool]').forEach((button) => {
      button.addEventListener('click', () => {
        tool = button.dataset.tool;
        stage.dataset.mode = tool;
        form.querySelectorAll('[data-tool]').forEach((other) => {
          other.setAttribute('aria-pressed', String(other === button));
        });
      });
    });
    stage.dataset.mode = tool;
    form.querySelectorAll('[data-zoom]').forEach((button) => {
      button.addEventListener('click', () => {
        zoom = clamp(zoom + (button.dataset.zoom === 'in' ? 1 : -1), 0, ZOOMS.length - 1);
        resize();
      });
    });
  }
  if (stage) new ResizeObserver(resize).observe(stage);

  // ---------------------------------------------------------------- what the screens use

  /* Put in an answer from before, or one to start from. Labels the guide no longer has are left out. */
  function fill(before) {
    let left = 0;
    if (hasBoxes && Array.isArray(before?.boxes)) {
      remember();
      boxes = before.boxes.filter((box) => labelOf(box.label)).map(fit);
      left = before.boxes.length - boxes.length;
      chosen = -1;
      showAll();
    } else if (!hasBoxes && before?.label) {
      if (labelOf(before.label)) chooseLabel(before.label);
      else left = 1;
    }
    return left;
  }

  return {
    answer,
    fill,

    /* Whether the answer is complete, or the words that say what is missing. */
    missing: () => (hasBoxes || label ? '' : 'Choose a label first.'),

    isEmpty: () => hasBoxes && !boxes.length,

    /* Nothing of the picture or text stays on the page. */
    clear() {
      boxes = [];
      chosen = -1;
      earlier = [];
      grip = null;
      if (text) text.textContent = '';
      picture?.removeAttribute('src');
      if (hasBoxes) showAll();
    },

    /*
     * Show another picture or text. The old one is gone at once. An answer from before is put in before anything is
     * waited for, so that a quick key or finger can never write over it.
     */
    async load(task, before = null) {
      labels = task.labels;
      label = hasBoxes ? labels[0].code : '';
      boxes = [];
      chosen = -1;
      earlier = [];
      grip = null;
      zoom = 0;
      ({ width, height } = task);
      showLabels();
      if (hasBoxes) {
        drawing.setAttribute('viewBox', `0 0 ${width} ${height}`);
        chooseLabel(label);
        showAll();
      }
      if (before) fill(before);
      if (text) {
        text.textContent = '';
        const reply = await fetch(task.addresses.content, { credentials: 'same-origin', redirect: 'manual' });
        if (!reply.ok) throw new Error('No text');
        // As plain characters. Whatever a text holds, it never becomes part of the page.
        text.textContent = await reply.text();
        return;
      }
      picture.removeAttribute('src');
      picture.src = task.addresses.content;
      resize();
      await picture.decode();
    },
  };
}
