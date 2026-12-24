/*
 * Website App JavaScript (website/static/website/js/website.js)
 * Owns public corporate website widgets: Beating Heart + ECG Monitor,
 * 24-Hour Glycemic Sandbox, Research Pillar Tabs, and Collaboration Strip.
 * Edit this file to customize behavior on the website Django app.
 */
document.addEventListener('DOMContentLoaded', () => {
  const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // =========================================================================
  // Modern Synchronized 3D Heart + Conduction + Lead-II ECG Engine (Homepage)
  // Educational synthetic waveform & biomechanics for research demonstration
  // =========================================================================
  const consoleEl = document.querySelector('.heart-modern-console');
  const ecgCanvas = document.getElementById('multition-ecg-canvas');
  const heartStage = document.querySelector('[data-heart-stage]');
  const cardiacPhaseEl = document.querySelector('[data-cardiac-phase]');
  const bpmReadout = document.querySelector('[data-bpm-readout]');
  const rrReadout = document.querySelector('[data-rr-readout]');
  const systoleBar = document.querySelector('[data-systole-bar]');
  const rhythmLabel = document.querySelector('[data-rhythm-label]');
  const rhythmRegularity = document.querySelector('[data-rhythm-regularity]');
  const prReadout = document.querySelector('[data-pr-readout]');
  const qrsReadout = document.querySelector('[data-qrs-readout]');
  const qtcReadout = document.querySelector('[data-qtc-readout]');
  const signalTag = document.querySelector('[data-ecg-signal-tag]');
  const rhythmCaption = document.querySelector('[data-rhythm-caption]');
  const pulseDot = document.querySelector('[data-pulse-dot]');

  if (ecgCanvas && ecgCanvas.getContext) {
    const ctx = ecgCanvas.getContext('2d');

    const RHYTHM_PRESETS = {
      normal: {
        bpm: 72,
        label: 'Normal Sinus',
        regularity: 'Regular R-R',
        pr: '160 ms',
        qrs: '88 ms',
        qtc: '410 ms',
        flowDuration: '1.08s',
        irregular: false,
        signalTag: 'P-QRS-T SYNTHETIC',
        caption:
          '<strong>Normal Sinus Rhythm (72 BPM):</strong> Upright P-wave precedes every narrow QRS complex with consistent R-R intervals and coordinated atrial-to-ventricular filling.',
      },
      resting: {
        bpm: 52,
        label: 'Sinus Bradycardia',
        regularity: 'Regular R-R',
        pr: '178 ms',
        qrs: '86 ms',
        qtc: '398 ms',
        flowDuration: '1.48s',
        irregular: false,
        signalTag: 'SLOW SINUS SYNTHETIC',
        caption:
          '<strong>Sinus Bradycardia (52 BPM):</strong> Normal P-QRS-T morphology with prolonged diastolic filling between beats, often observed in trained athletes or restful sleep, and evaluated clinically when symptomatic.',
      },
      tachycardia: {
        bpm: 122,
        label: 'Sinus Tachycardia',
        regularity: 'Regular R-R',
        pr: '132 ms',
        qrs: '82 ms',
        qtc: '432 ms',
        flowDuration: '0.64s',
        irregular: false,
        signalTag: 'RAPID SINUS SYNTHETIC',
        caption:
          '<strong>Sinus Tachycardia (122 BPM):</strong> Rapid regular rhythm (&gt;100 BPM) with intact P-waves and shortened diastole, studied in response to exercise, fever, anemia, or autonomic stress.',
      },
      arrhythmia: {
        bpm: 108,
        label: 'AFib-Style Pattern',
        regularity: 'Irregular R-R',
        pr: 'Absent',
        qrs: '84 ms',
        qtc: '418 ms',
        flowDuration: '0.82s',
        irregular: true,
        signalTag: 'F-WAVES / IRREGULAR',
        caption:
          '<strong>Irregular Arrhythmia Simulation (AFib-Style):</strong> No discrete P-waves; replaced by fine baseline fibrillatory (f) oscillations and irregularly irregular R-R intervals. Beat-to-beat irregularity is a primary research focus of Multition CardioAI.',
      },
    };

    // Deterministic irregularly-irregular beat duration multipliers (in seconds) for AFib educational mode
    const AFIB_CYCLE_SEQUENCE = [0.46, 0.72, 0.51, 0.84, 0.43, 0.64, 0.57, 0.78, 0.48, 0.69];

    let currentPresetKey = 'normal';
    let currentPreset = RHYTHM_PRESETS.normal;
    let isPaused = prefersReducedMotion;
    let showAnnotations = true;
    let ecgTheme = (consoleEl && consoleEl.getAttribute('data-ecg-theme')) || 'monitor';
    let audioEnabled = false;
    let audioCtx = null;

    let cursorX = 0;
    let beatElapsedSec = 0;
    let totalTimeSec = 0;
    let beatCounter = 0;
    let currentCycleSec = 60 / currentPreset.bpm;
    let beatAtrialFired = false;
    let beatSystoleFired = false;
    let beatDubFired = false;
    let lastTimestamp = null;
    let atrialTimer = null;
    let systoleTimer = null;

    const tracePoints = [];
    const traceMarkers = [];
    let width = 0;
    let height = 0;

    // Synthesize realistic S1 ("Lub") and S2 ("Dub") heart sounds via Web Audio API
    function playHeartSound(kind) {
      if (!audioEnabled || isPaused) return;
      try {
        const AudioCtor = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtor) return;
        if (!audioCtx) audioCtx = new AudioCtor();
        if (audioCtx.state === 'suspended') audioCtx.resume();

        const now = audioCtx.currentTime;
        const osc = audioCtx.createOscillator();
        const filter = audioCtx.createBiquadFilter();
        const gain = audioCtx.createGain();

        osc.type = 'triangle';
        filter.type = 'lowpass';

        if (kind === 'S1') {
          // Deep mitral/tricuspid closure ("Lub")
          osc.frequency.setValueAtTime(68, now);
          osc.frequency.exponentialRampToValueAtTime(36, now + 0.11);
          filter.frequency.setValueAtTime(140, now);
          gain.gain.setValueAtTime(0.0001, now);
          gain.gain.linearRampToValueAtTime(0.24, now + 0.018);
          gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.13);
        } else {
          // Crisp aortic/pulmonary valve closure ("Dub")
          osc.frequency.setValueAtTime(96, now);
          osc.frequency.exponentialRampToValueAtTime(52, now + 0.085);
          filter.frequency.setValueAtTime(190, now);
          gain.gain.setValueAtTime(0.0001, now);
          gain.gain.linearRampToValueAtTime(0.18, now + 0.012);
          gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.095);
        }

        osc.connect(filter);
        filter.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now);
        osc.stop(now + 0.15);
      } catch (_err) {
        // Ignore audio errors if browser blocks autoplay
      }
    }

    function nextCycleDuration(preset, index) {
      if (preset.irregular) {
        return AFIB_CYCLE_SEQUENCE[index % AFIB_CYCLE_SEQUENCE.length];
      }
      return 60 / preset.bpm;
    }

    function resizeCanvas() {
      const rect = ecgCanvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = Math.max(300, Math.floor(rect.width));
      height = Math.max(150, Math.floor(rect.height));
      ecgCanvas.width = width * dpr;
      ecgCanvas.height = height * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      tracePoints.length = width;
      traceMarkers.length = width;
      for (let i = 0; i < width; i++) {
        tracePoints[i] = null;
        traceMarkers[i] = null;
      }
      cursorX = 0;
      prefillStaticTrace();
      renderFrame();
    }

    // Physiological Lead-II P-QRS-T or AFib-style fibrillatory waveform
    function sampleEcgVoltage(phase, preset, absoluteTime) {
      const g = (center, spread, amp) => amp * Math.exp(-Math.pow((phase - center) / spread, 2));
      if (preset.irregular) {
        const fWave =
          0.036 * Math.sin(2 * Math.PI * 5.8 * absoluteTime) +
          0.022 * Math.sin(2 * Math.PI * 8.4 * absoluteTime + 1.1);
        const qDip = g(0.285, 0.012, -0.12);
        const rPeak = g(0.315, 0.013, 0.96);
        const sDip = g(0.345, 0.014, -0.24);
        const tWave = g(0.57, 0.058, 0.25);
        return fWave + qDip + rPeak + sDip + tWave;
      }
      const pWave = g(0.16, 0.032, 0.14);
      const qDip = g(0.285, 0.011, -0.14);
      const rPeak = g(0.315, 0.012, 1.0);
      const sDip = g(0.345, 0.013, -0.26);
      const tWave = g(0.56, 0.055, 0.3);
      const uWave = g(0.71, 0.028, 0.035);
      return pWave + qDip + rPeak + sDip + tWave + uWave;
    }

    // Smooth physiological envelopes driving 3D chamber & conduction CSS custom properties
    function syncCardiacBiomechanics(phase, preset, absoluteTime) {
      if (!heartStage) return;
      const gauss = (center, spread) => Math.exp(-Math.pow((phase - center) / spread, 2));

      let atrialEnergy;
      if (preset.irregular) {
        // Fine chaotic atrial shimmer in AFib
        atrialEnergy = 0.22 + 0.16 * Math.abs(Math.sin(2 * Math.PI * 6.5 * absoluteTime));
      } else {
        atrialEnergy = gauss(0.18, 0.055);
      }
      const systoleEnergy = gauss(0.335, 0.068);
      const aorticEnergy = gauss(0.43, 0.085);

      heartStage.style.setProperty('--atrial-energy', atrialEnergy.toFixed(3));
      heartStage.style.setProperty('--systole-energy', systoleEnergy.toFixed(3));
      heartStage.style.setProperty('--aortic-energy', aorticEnergy.toFixed(3));
    }

    function detectWaveMarker(prevPhase, phase, preset) {
      if (prevPhase < 0.16 && phase >= 0.16) {
        return preset.irregular ? 'f-waves' : 'P';
      }
      if (prevPhase < 0.315 && phase >= 0.315) {
        return 'QRS';
      }
      if (prevPhase < 0.56 && phase >= 0.56) {
        return 'T';
      }
      return null;
    }

    function updateCardiacPhaseBadge(phase, preset) {
      if (!cardiacPhaseEl) return;
      if (phase >= 0.1 && phase < 0.25) {
        cardiacPhaseEl.textContent = preset.irregular ? 'Atrial Fibrillation' : 'Atrial Contraction';
      } else if (phase >= 0.27 && phase < 0.46) {
        cardiacPhaseEl.textContent = 'Ventricular Systole';
      } else {
        cardiacPhaseEl.textContent = 'Diastolic Filling';
      }
    }

    function triggerAtrialKick() {
      if (!heartStage || currentPreset.irregular) return;
      heartStage.classList.add('is-atrial');
      if (atrialTimer) clearTimeout(atrialTimer);
      atrialTimer = setTimeout(() => {
        heartStage.classList.remove('is-atrial');
      }, 125);
    }

    function triggerSystolePulse(cycleDuration) {
      if (!heartStage) return;
      heartStage.classList.remove('is-atrial');
      heartStage.classList.add('is-systole');
      playHeartSound('S1');
      if (pulseDot) pulseDot.classList.add('is-beat');
      if (rrReadout) {
        rrReadout.textContent = `${Math.round(cycleDuration * 1000)} ms R-R`;
      }
      if (bpmReadout) {
        if (currentPreset.irregular) {
          const instantBpm = Math.round(60 / cycleDuration);
          bpmReadout.textContent = String(instantBpm);
        }
        bpmReadout.classList.add('is-beat');
      }
      if (systoleBar) systoleBar.classList.add('is-beat');
      if (systoleTimer) clearTimeout(systoleTimer);
      systoleTimer = setTimeout(() => {
        heartStage.classList.remove('is-systole');
        if (pulseDot) pulseDot.classList.remove('is-beat');
        if (bpmReadout) bpmReadout.classList.remove('is-beat');
        if (systoleBar) systoleBar.classList.remove('is-beat');
      }, 175);
    }

    function prefillStaticTrace() {
      const pixelsPerSec = 115;
      let localBeatElapsed = 0;
      let localBeatIndex = 0;
      let localCycle = nextCycleDuration(currentPreset, localBeatIndex);
      let prevPhase = 0;
      for (let x = 0; x < width; x++) {
        const dt = 1 / pixelsPerSec;
        const t = x / pixelsPerSec;
        localBeatElapsed += dt;
        if (localBeatElapsed >= localCycle) {
          localBeatElapsed -= localCycle;
          localBeatIndex += 1;
          localCycle = nextCycleDuration(currentPreset, localBeatIndex);
          prevPhase = 0;
        }
        const phase = localBeatElapsed / localCycle;
        tracePoints[x] = sampleEcgVoltage(phase, currentPreset, t);
        traceMarkers[x] = detectWaveMarker(prevPhase, phase, currentPreset);
        prevPhase = phase;
      }
      cursorX = Math.floor(width * 0.74);
    }

    function drawGrid() {
      if (ecgTheme === 'paper') {
        ctx.fillStyle = '#FFFDFB';
        ctx.fillRect(0, 0, width, height);

        ctx.strokeStyle = 'rgba(216, 118, 128, 0.17)';
        ctx.lineWidth = 0.75;
        ctx.beginPath();
        for (let x = 0; x < width; x += 10) {
          ctx.moveTo(x + 0.5, 0);
          ctx.lineTo(x + 0.5, height);
        }
        for (let y = 0; y < height; y += 10) {
          ctx.moveTo(0, y + 0.5);
          ctx.lineTo(width, y + 0.5);
        }
        ctx.stroke();

        ctx.strokeStyle = 'rgba(204, 96, 108, 0.36)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (let x = 0; x < width; x += 50) {
          ctx.moveTo(x + 0.5, 0);
          ctx.lineTo(x + 0.5, height);
        }
        for (let y = 0; y < height; y += 50) {
          ctx.moveTo(0, y + 0.5);
          ctx.lineTo(width, y + 0.5);
        }
        ctx.stroke();
        return;
      }

      // Modern dark clinical oscilloscope background
      const bgGrad = ctx.createLinearGradient(0, 0, 0, height);
      bgGrad.addColorStop(0, '#040F1A');
      bgGrad.addColorStop(1, '#030B14');
      ctx.fillStyle = bgGrad;
      ctx.fillRect(0, 0, width, height);

      // Minor 1mm telemetry grid
      ctx.strokeStyle = 'rgba(45, 212, 191, 0.08)';
      ctx.lineWidth = 0.75;
      ctx.beginPath();
      for (let x = 0; x < width; x += 12) {
        ctx.moveTo(x + 0.5, 0);
        ctx.lineTo(x + 0.5, height);
      }
      for (let y = 0; y < height; y += 12) {
        ctx.moveTo(0, y + 0.5);
        ctx.lineTo(width, y + 0.5);
      }
      ctx.stroke();

      // Major 5mm telemetry grid
      ctx.strokeStyle = 'rgba(45, 212, 191, 0.18)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let x = 0; x < width; x += 60) {
        ctx.moveTo(x + 0.5, 0);
        ctx.lineTo(x + 0.5, height);
      }
      for (let y = 0; y < height; y += 60) {
        ctx.moveTo(0, y + 0.5);
        ctx.lineTo(width, y + 0.5);
      }
      ctx.stroke();
    }

    function renderFrame() {
      drawGrid();
      const baseline = height * 0.68;
      const amplitude = height * 0.45;
      const gapWidth = 18;
      const isMonitor = ecgTheme !== 'paper';

      const strokeTrace = (strokeStyle, lineWidth, shadowBlur, shadowColor) => {
        ctx.save();
        ctx.strokeStyle = strokeStyle;
        ctx.lineWidth = lineWidth;
        ctx.lineJoin = 'round';
        ctx.lineCap = 'round';
        if (shadowBlur > 0) {
          ctx.shadowBlur = shadowBlur;
          ctx.shadowColor = shadowColor;
        }
        ctx.beginPath();
        let penDown = false;
        for (let x = 0; x < width; x++) {
          const distAhead = (x - cursorX + width) % width;
          const val = tracePoints[x];
          if (val === null || (!isPaused && distAhead > 0 && distAhead < gapWidth)) {
            penDown = false;
            continue;
          }
          const y = baseline - val * amplitude;
          if (!penDown) {
            ctx.moveTo(x, y);
            penDown = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
        ctx.restore();
      };

      if (isMonitor) {
        const traceColor = currentPreset.irregular ? '#FB7185' : '#2DD4BF';
        const coreColor = currentPreset.irregular ? '#FFE4E6' : '#A7F3D0';
        const glowColor = currentPreset.irregular ? 'rgba(244, 63, 94, 0.72)' : 'rgba(45, 212, 191, 0.75)';
        strokeTrace(traceColor, 2.8, 10, glowColor);
        strokeTrace(coreColor, 1.35, 0, 'transparent');
      } else {
        strokeTrace('#13293D', 1.9, 0, 'transparent');
      }

      // Optional educational wave annotations (P / QRS / T / f-waves)
      if (showAnnotations) {
        ctx.save();
        ctx.font = '700 10.5px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
        ctx.textAlign = 'center';
        for (let x = 16; x < width - 16; x++) {
          const marker = traceMarkers[x];
          if (!marker) continue;
          const distAhead = (x - cursorX + width) % width;
          if (!isPaused && distAhead > 0 && distAhead < gapWidth + 6) continue;
          const val = tracePoints[x] || 0;
          const y = Math.max(15, baseline - val * amplitude - 8);
          if (isMonitor) {
            if (marker === 'QRS') {
              ctx.fillStyle = '#FDA4AF';
            } else if (marker === 'f-waves') {
              ctx.fillStyle = '#FDE047';
            } else {
              ctx.fillStyle = '#5EEAD4';
            }
          } else {
            if (marker === 'QRS') {
              ctx.fillStyle = '#A12438';
            } else if (marker === 'f-waves') {
              ctx.fillStyle = '#9A5B06';
            } else {
              ctx.fillStyle = '#0F6B6E';
            }
          }
          ctx.fillText(marker, x, y);
        }
        ctx.restore();
      }

      // Vivid leading oscilloscope stylus tip with radial bloom
      const headVal = tracePoints[cursorX];
      if (headVal !== null) {
        const hy = baseline - headVal * amplitude;
        ctx.save();
        if (isMonitor) {
          const haloColor = currentPreset.irregular ? 'rgba(244, 63, 94, 0.34)' : 'rgba(45, 212, 191, 0.35)';
          const dotColor = currentPreset.irregular ? '#FDA4AF' : '#ECFEFF';
          ctx.fillStyle = haloColor;
          ctx.beginPath();
          ctx.arc(cursorX, hy, 8.5, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = dotColor;
          ctx.beginPath();
          ctx.arc(cursorX, hy, 3.4, 0, Math.PI * 2);
          ctx.fill();
        } else {
          ctx.fillStyle = 'rgba(180, 35, 60, 0.22)';
          ctx.beginPath();
          ctx.arc(cursorX, hy, 6.5, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = '#C8233C';
          ctx.beginPath();
          ctx.arc(cursorX, hy, 3.1, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }
    }

    function stepAnimation(timestamp) {
      if (lastTimestamp === null) lastTimestamp = timestamp;
      const dt = Math.min((timestamp - lastTimestamp) / 1000, 0.05);
      lastTimestamp = timestamp;

      if (!isPaused && width > 0) {
        const pixelsPerSec = 115;
        const steps = Math.max(1, Math.round(dt * pixelsPerSec));
        let lastPhase = beatElapsedSec / currentCycleSec;

        for (let s = 0; s < steps; s++) {
          const stepDt = dt / steps;
          const prevPhase = beatElapsedSec / currentCycleSec;
          beatElapsedSec += stepDt;
          totalTimeSec += stepDt;

          if (beatElapsedSec >= currentCycleSec) {
            beatElapsedSec -= currentCycleSec;
            beatCounter += 1;
            currentCycleSec = nextCycleDuration(currentPreset, beatCounter);
            beatAtrialFired = false;
            beatSystoleFired = false;
            beatDubFired = false;
          }

          const phase = beatElapsedSec / currentCycleSec;
          lastPhase = phase;
          if (phase >= 0.14 && !beatAtrialFired) {
            beatAtrialFired = true;
            triggerAtrialKick();
          }
          if (phase >= 0.3 && !beatSystoleFired) {
            beatSystoleFired = true;
            triggerSystolePulse(currentCycleSec);
          }
          if (phase >= 0.5 && !beatDubFired) {
            beatDubFired = true;
            playHeartSound('S2');
          }

          cursorX = (cursorX + 1) % width;
          tracePoints[cursorX] = sampleEcgVoltage(phase, currentPreset, totalTimeSec);
          traceMarkers[cursorX] = detectWaveMarker(prevPhase, phase, currentPreset);
          updateCardiacPhaseBadge(phase, currentPreset);
        }
        syncCardiacBiomechanics(lastPhase, currentPreset, totalTimeSec);
        renderFrame();
      }
      requestAnimationFrame(stepAnimation);
    }

    function applyPreset(key) {
      const preset = RHYTHM_PRESETS[key] || RHYTHM_PRESETS.normal;
      currentPresetKey = key in RHYTHM_PRESETS ? key : 'normal';
      currentPreset = preset;
      beatElapsedSec = 0;
      beatCounter = 0;
      currentCycleSec = nextCycleDuration(preset, 0);
      beatAtrialFired = false;
      beatSystoleFired = false;
      beatDubFired = false;

      if (bpmReadout) bpmReadout.textContent = String(preset.bpm);
      if (rrReadout) rrReadout.textContent = `${Math.round(currentCycleSec * 1000)} ms R-R`;
      if (rhythmLabel) rhythmLabel.textContent = preset.label;
      if (rhythmRegularity) rhythmRegularity.textContent = preset.regularity;
      if (prReadout) prReadout.textContent = preset.pr;
      if (qrsReadout) qrsReadout.textContent = preset.qrs;
      if (qtcReadout) qtcReadout.textContent = preset.qtc;
      if (signalTag) signalTag.textContent = preset.signalTag;
      if (rhythmCaption) rhythmCaption.innerHTML = preset.caption;

      document.querySelectorAll('.blood-stream-arterial').forEach((el) => {
        el.style.animationDuration = preset.flowDuration;
      });
      document.querySelectorAll('[data-rhythm-preset]').forEach((btn) => {
        btn.classList.toggle('is-active', btn.getAttribute('data-rhythm-preset') === currentPresetKey);
      });

      prefillStaticTrace();
      syncCardiacBiomechanics(0.32, currentPreset, totalTimeSec);
      renderFrame();
      triggerSystolePulse(currentCycleSec);
    }

    // Subtle 3D interactive pointer parallax tilt on the heart stage
    if (heartStage && !prefersReducedMotion) {
      heartStage.addEventListener('pointermove', (evt) => {
        const rect = heartStage.getBoundingClientRect();
        const nx = ((evt.clientX - rect.left) / rect.width - 0.5) * 2;
        const ny = ((evt.clientY - rect.top) / rect.height - 0.5) * 2;
        heartStage.style.setProperty('--tilt-y', `${(nx * 11).toFixed(2)}deg`);
        heartStage.style.setProperty('--tilt-x', `${(-ny * 9).toFixed(2)}deg`);
      });
      heartStage.addEventListener('pointerleave', () => {
        heartStage.style.setProperty('--tilt-y', '0deg');
        heartStage.style.setProperty('--tilt-x', '0deg');
      });
    }

    const PRESET_ORDER = ['normal', 'resting', 'tachycardia', 'arrhythmia'];
    if (heartStage) {
      const cycleHeartPreset = () => {
        const nextIdx = (PRESET_ORDER.indexOf(currentPresetKey) + 1) % PRESET_ORDER.length;
        applyPreset(PRESET_ORDER[nextIdx]);
      };
      heartStage.addEventListener('click', cycleHeartPreset);
      heartStage.addEventListener('keydown', (evt) => {
        if (evt.key === 'Enter' || evt.key === ' ') {
          evt.preventDefault();
          cycleHeartPreset();
        }
      });
    }

    document.querySelectorAll('[data-rhythm-preset]').forEach((btn) => {
      btn.addEventListener('click', () => {
        applyPreset(btn.getAttribute('data-rhythm-preset'));
      });
    });

    // Conduction pathway overlay toggle (SA / AV / His / Purkinje)
    const conductionBtn = document.querySelector('[data-heart-conduction]');
    if (conductionBtn && heartStage) {
      conductionBtn.addEventListener('click', () => {
        const enabled = !heartStage.classList.contains('is-conduction-on');
        heartStage.classList.toggle('is-conduction-on', enabled);
        conductionBtn.classList.toggle('is-active', enabled);
        conductionBtn.setAttribute('aria-pressed', String(enabled));
      });
    }

    // Synthesized Lub-Dub heart audio toggle
    const audioBtn = document.querySelector('[data-heart-audio]');
    if (audioBtn) {
      audioBtn.addEventListener('click', () => {
        audioEnabled = !audioEnabled;
        audioBtn.classList.toggle('is-active', audioEnabled);
        audioBtn.setAttribute('aria-pressed', String(audioEnabled));
        audioBtn.textContent = audioEnabled ? 'Sound On' : 'Sound Off';
        if (audioEnabled) {
          playHeartSound('S1');
        }
      });
    }

    // Oscilloscope Monitor vs. Clinical ECG Paper toggle
    const themeToggleBtn = document.querySelector('[data-ecg-theme-toggle]');
    if (themeToggleBtn && consoleEl) {
      themeToggleBtn.addEventListener('click', () => {
        ecgTheme = ecgTheme === 'monitor' ? 'paper' : 'monitor';
        consoleEl.setAttribute('data-ecg-theme', ecgTheme);
        const isPaper = ecgTheme === 'paper';
        themeToggleBtn.classList.toggle('is-active', isPaper);
        themeToggleBtn.setAttribute('aria-pressed', String(isPaper));
        themeToggleBtn.textContent = isPaper ? 'Monitor View' : 'ECG Paper';
        renderFrame();
      });
    }

    const annotateBtn = document.querySelector('[data-ecg-annotate]');
    if (annotateBtn) {
      annotateBtn.addEventListener('click', () => {
        showAnnotations = !showAnnotations;
        annotateBtn.classList.toggle('is-active', showAnnotations);
        annotateBtn.setAttribute('aria-pressed', String(showAnnotations));
        renderFrame();
      });
    }

    const pauseBtn = document.querySelector('[data-ecg-toggle]');
    if (pauseBtn) {
      const syncPauseUi = () => {
        pauseBtn.textContent = isPaused ? 'Play' : 'Pause';
        pauseBtn.setAttribute('aria-pressed', String(isPaused));
        if (heartStage) heartStage.classList.toggle('is-paused', isPaused);
      };
      syncPauseUi();
      pauseBtn.addEventListener('click', () => {
        isPaused = !isPaused;
        syncPauseUi();
      });
    }

    resizeCanvas();
    applyPreset('normal');
    window.addEventListener('resize', resizeCanvas);
    requestAnimationFrame(stepAnimation);
  }

  // =========================================================================
  // Interactive Diabetes 24-Hour Glycemic & Cardiometabolic Sandbox (Homepage)
  // =========================================================================
  const glucoseConsole = document.querySelector('.glucose-modern-console');
  const glucosePath = document.getElementById('glucose-curve-path');
  const glucoseArea = document.getElementById('glucose-curve-area');
  const glucoseAreaStop = document.querySelector('[data-glucose-area-stop]');
  const glucoseAreaStopEnd = document.querySelector('[data-glucose-area-stop-end]');
  const glucoseProbeLine = document.getElementById('glucose-probe-line');
  const glucoseProbeHalo = document.getElementById('glucose-probe-halo');
  const glucoseProbeDot = document.getElementById('glucose-probe-dot');
  const glucoseTooltipGroup = document.getElementById('glucose-tooltip-group');
  const glucoseTooltipText = document.getElementById('glucose-tooltip-text');
  const glucoseProbeReadout = document.querySelector('[data-glucose-probe-readout]');
  const glucoseZoneChip = document.querySelector('[data-glucose-zone-chip]');
  const glucoseLiveDot = document.querySelector('[data-glucose-live-dot]');
  const glucoseChartWrap = document.querySelector('[data-glucose-chart-wrap]');
  const glucoseMetricCards = document.querySelectorAll('.glucose-metric-card');
  const glucoseThemeToggle = document.querySelector('[data-glucose-theme-toggle]');
  const glucoseSweepToggle = document.querySelector('[data-glucose-sweep-toggle]');

  const glucoseTir = document.querySelector('[data-glucose-tir]');
  const glucoseAvg = document.querySelector('[data-glucose-avg]');
  const glucoseHba1c = document.querySelector('[data-glucose-hba1c]');
  const glucoseCv = document.querySelector('[data-glucose-cv]');
  const glucoseNote = document.querySelector('[data-glucose-note]');

  const tirBelowOut = document.querySelector('[data-tir-below]');
  const tirInOut = document.querySelector('[data-tir-in]');
  const tirAboveOut = document.querySelector('[data-tir-above]');
  const tirBarBelow = document.querySelector('[data-tir-bar-below]');
  const tirBarIn = document.querySelector('[data-tir-bar-in]');
  const tirBarAbove = document.querySelector('[data-tir-bar-above]');

  const yHigh = document.querySelector('[data-yaxis-high]');
  const yUpper = document.querySelector('[data-yaxis-upper]');
  const yLower = document.querySelector('[data-yaxis-lower]');
  const yLow = document.querySelector('[data-yaxis-low]');
  const targetBandLabel = document.querySelector('[data-target-band-label]');

  const cmFasting = document.querySelector('[data-cm-fasting]');
  const cmHba1c = document.querySelector('[data-cm-hba1c]');
  const cmHr = document.querySelector('[data-cm-hr]');
  const cmFastingOut = document.querySelector('[data-cm-fasting-out]');
  const cmHba1cOut = document.querySelector('[data-cm-hba1c-out]');
  const cmHrOut = document.querySelector('[data-cm-hr-out]');
  const cmBandBadge = document.querySelector('[data-cm-band-badge]');
  const cmInsight = document.querySelector('[data-cm-insight]');
  const cmMeterFill = document.querySelector('[data-cm-meter-fill]');

  const GLUCOSE_PROFILES = {
    balanced: {
      path: 'M 48 132 C 92 128, 120 112, 160 96 C 198 82, 228 114, 272 120 C 316 124, 346 92, 392 88 C 436 84, 466 118, 510 122 C 540 125, 560 128, 580 126',
      strokeDark: '#2DD4BF',
      strokeLight: '#0D9488',
      tir: '88%',
      tirBelow: 2,
      tirIn: 88,
      tirAbove: 10,
      avgMmol: 6.4,
      hba1c: '~5.8%',
      cv: '21%',
      fasting: 5.4,
      sliderHba1c: 5.6,
      sliderHr: 72,
      note: 'Illustrative stable glycemic trajectory staying largely within the 3.9 to 10.0 mmol/L (70 to 180 mg/dL) target band.',
    },
    postmeal: {
      path: 'M 48 124 C 90 120, 118 62, 160 52 C 202 42, 232 108, 274 112 C 316 116, 348 56, 394 48 C 438 40, 470 106, 512 114 C 542 118, 562 120, 580 120',
      strokeDark: '#F59E0B',
      strokeLight: '#D97706',
      tir: '69%',
      tirBelow: 1,
      tirIn: 69,
      tirAbove: 30,
      avgMmol: 8.1,
      hba1c: '~6.8%',
      cv: '31%',
      fasting: 6.5,
      sliderHba1c: 6.8,
      sliderHr: 80,
      note: 'Illustrative impaired post-prandial clearance: fasting levels start near borderline while post-meal excursions climb above 10.0 mmol/L.',
    },
    variable: {
      path: 'M 48 126 C 86 124, 114 54, 158 42 C 200 32, 234 108, 272 146 C 312 174, 348 50, 394 38 C 438 26, 470 96, 512 70 C 542 54, 562 96, 580 108',
      strokeDark: '#FB7185',
      strokeLight: '#E11D48',
      tir: '54%',
      tirBelow: 6,
      tirIn: 54,
      tirAbove: 40,
      avgMmol: 9.6,
      hba1c: '~7.7%',
      cv: '42%',
      fasting: 8.4,
      sliderHba1c: 7.8,
      sliderHr: 92,
      note: 'Illustrative high-variability glycemic pattern with sharp post-meal spikes and afternoon dips, the longitudinal signal studied in MetabolicAI.',
    },
    hypo: {
      path: 'M 48 148 C 82 172, 112 176, 154 146 C 194 116, 228 96, 272 108 C 316 118, 350 96, 392 98 C 434 100, 466 134, 510 158 C 542 172, 562 164, 580 156',
      strokeDark: '#818CF8',
      strokeLight: '#4F46E5',
      tir: '74%',
      tirBelow: 18,
      tirIn: 74,
      tirAbove: 8,
      avgMmol: 5.7,
      hba1c: '~5.4%',
      cv: '37%',
      fasting: 4.3,
      sliderHba1c: 5.5,
      sliderHr: 78,
      note: 'Illustrative nocturnal hypoglycemia risk pattern dipping below 3.9 mmol/L (70 mg/dL) overnight, showing why mean HbA1c alone misses low-glucose episodes.',
    },
  };

  if (glucosePath) {
    let activeUnit = 'mmol';
    let activeMode = 'balanced';
    let glucoseTheme = (glucoseConsole && glucoseConsole.getAttribute('data-glucose-theme')) || 'dark';
    let customAvgMmol = null;
    let customStrokePair = null;
    let probeRatio = 0.34;
    let pointerScrubbing = false;
    let sweepPaused = false;
    let lastProbeFrame = null;
    let flashTimer = null;

    function resolveStrokeColor(darkColor, lightColor) {
      return glucoseTheme === 'light' ? lightColor : darkColor;
    }

    function formatGlucose(mmolValue) {
      if (activeUnit === 'mgdl') {
        return `${Math.round(mmolValue * 18.018)} mg/dL`;
      }
      return `${mmolValue.toFixed(1)} mmol/L`;
    }

    function mmolToSvgY(mmol) {
      // Maps 14.0 mmol/L -> y=36 and 2.5 mmol/L -> y=184
      const clamped = Math.max(2.4, Math.min(14.6, mmol));
      return Math.round(184 - ((clamped - 2.5) / (14.0 - 2.5)) * (184 - 36));
    }

    function svgYToMmol(svgY) {
      const mmol = 2.5 + ((184 - svgY) / (184 - 36)) * (14.0 - 2.5);
      return Math.max(2.2, Math.min(15.2, mmol));
    }

    function formatHourFromX(svgX) {
      const frac = Math.max(0, Math.min(1, (svgX - 48) / (580 - 48)));
      const totalMins = Math.round(frac * 24 * 60);
      const hours = Math.min(23, Math.floor(totalMins / 60));
      const mins = Math.floor((totalMins % 60) / 5) * 5;
      return `${String(hours).padStart(2, '0')}:${String(mins).padStart(2, '0')}`;
    }

    function syncSliderTrack(slider) {
      if (!slider) return;
      const min = parseFloat(slider.min || '0');
      const max = parseFloat(slider.max || '100');
      const val = parseFloat(slider.value || '0');
      const pct = max > min ? ((val - min) / (max - min)) * 100 : 0;
      slider.style.setProperty('--slider-pct', `${Math.max(0, Math.min(100, pct)).toFixed(1)}%`);
    }

    function syncTirDistribution(below, inRange, above) {
      let b = Math.max(0, Math.round(below));
      let i = Math.max(0, Math.round(inRange));
      let a = Math.max(0, Math.round(above));
      const sum = b + i + a;
      if (sum !== 100 && sum > 0) {
        a = Math.max(0, 100 - b - i);
      }
      if (tirBelowOut) tirBelowOut.textContent = `${b}%`;
      if (tirInOut) tirInOut.textContent = `${i}%`;
      if (tirAboveOut) tirAboveOut.textContent = `${a}%`;
      if (tirBarBelow) tirBarBelow.style.width = `${b}%`;
      if (tirBarIn) tirBarIn.style.width = `${i}%`;
      if (tirBarAbove) tirBarAbove.style.width = `${a}%`;
    }

    function flashMetricCards() {
      if (!glucoseMetricCards.length) return;
      glucoseMetricCards.forEach((card) => card.classList.add('is-flash'));
      if (flashTimer) clearTimeout(flashTimer);
      flashTimer = setTimeout(() => {
        glucoseMetricCards.forEach((card) => card.classList.remove('is-flash'));
      }, 240);
    }

    function syncCurveTheme(pathStr, strokeColor) {
      if (pathStr) {
        glucosePath.setAttribute('d', pathStr);
        if (glucoseArea) {
          glucoseArea.setAttribute('d', `${pathStr} L 580 184 L 48 184 Z`);
        }
      }
      glucosePath.setAttribute('stroke', strokeColor);
      if (glucoseAreaStop) glucoseAreaStop.setAttribute('stop-color', strokeColor);
      if (glucoseAreaStopEnd) glucoseAreaStopEnd.setAttribute('stop-color', strokeColor);
      if (glucoseProbeLine) glucoseProbeLine.setAttribute('stroke', strokeColor);
      if (glucoseProbeHalo) glucoseProbeHalo.setAttribute('fill', strokeColor);
      if (glucoseProbeDot) {
        glucoseProbeDot.setAttribute('fill', strokeColor);
        glucoseProbeDot.setAttribute('stroke', glucoseTheme === 'light' ? '#ffffff' : '#071421');
      }
      if (glucoseLiveDot) glucoseLiveDot.style.background = strokeColor;
    }

    function positionProbeAtRatio(ratio) {
      if (!glucosePath.getTotalLength) return;
      const clamped = Math.max(0.005, Math.min(0.995, ratio));
      const totalLen = glucosePath.getTotalLength();
      if (!totalLen) return;
      const pt = glucosePath.getPointAtLength(totalLen * clamped);
      const timeStr = formatHourFromX(pt.x);
      const mmolVal = svgYToMmol(pt.y);
      const formattedReading = `${timeStr} · ${formatGlucose(mmolVal)}`;

      if (glucoseProbeLine) {
        glucoseProbeLine.setAttribute('x1', pt.x.toFixed(1));
        glucoseProbeLine.setAttribute('x2', pt.x.toFixed(1));
      }
      if (glucoseProbeHalo) {
        glucoseProbeHalo.setAttribute('cx', pt.x.toFixed(1));
        glucoseProbeHalo.setAttribute('cy', pt.y.toFixed(1));
      }
      if (glucoseProbeDot) {
        glucoseProbeDot.setAttribute('cx', pt.x.toFixed(1));
        glucoseProbeDot.setAttribute('cy', pt.y.toFixed(1));
      }
      if (glucoseTooltipGroup) {
        const tipX = Math.max(116, Math.min(514, pt.x));
        const tipY = pt.y < 66 ? pt.y + 38 : pt.y - 10;
        glucoseTooltipGroup.setAttribute('transform', `translate(${tipX.toFixed(1)}, ${tipY.toFixed(1)})`);
      }
      if (glucoseTooltipText) {
        glucoseTooltipText.textContent = formattedReading;
      }
      if (glucoseProbeReadout) {
        glucoseProbeReadout.textContent = formattedReading;
      }
      if (glucoseZoneChip) {
        glucoseZoneChip.classList.remove('is-high', 'is-low');
        if (mmolVal > 10.0) {
          glucoseZoneChip.textContent = 'ELEVATED';
          glucoseZoneChip.classList.add('is-high');
        } else if (mmolVal < 3.9) {
          glucoseZoneChip.textContent = 'LOW';
          glucoseZoneChip.classList.add('is-low');
        } else {
          glucoseZoneChip.textContent = 'IN RANGE';
        }
      }
    }

    function ratioForSvgX(targetX) {
      if (!glucosePath.getTotalLength) return 0.5;
      const totalLen = glucosePath.getTotalLength();
      let low = 0;
      let high = totalLen;
      for (let i = 0; i < 12; i++) {
        const mid = (low + high) / 2;
        const pt = glucosePath.getPointAtLength(mid);
        if (pt.x < targetX) {
          low = mid;
        } else {
          high = mid;
        }
      }
      return (low + high) / (2 * totalLen);
    }

    function stepGlucoseProbe(timestamp) {
      if (lastProbeFrame === null) lastProbeFrame = timestamp;
      const dt = Math.min((timestamp - lastProbeFrame) / 1000, 0.05);
      lastProbeFrame = timestamp;
      if (!prefersReducedMotion && !pointerScrubbing && !sweepPaused) {
        probeRatio = (probeRatio + dt * 0.068) % 1;
        positionProbeAtRatio(probeRatio);
      }
      requestAnimationFrame(stepGlucoseProbe);
    }

    if (glucoseChartWrap) {
      const svgEl = glucoseChartWrap.querySelector('svg');
      const handlePointerMove = (clientX) => {
        if (!svgEl) return;
        const rect = svgEl.getBoundingClientRect();
        if (!rect.width) return;
        const svgX = Math.max(48, Math.min(580, ((clientX - rect.left) / rect.width) * 600));
        pointerScrubbing = true;
        probeRatio = ratioForSvgX(svgX);
        positionProbeAtRatio(probeRatio);
      };
      glucoseChartWrap.addEventListener('pointermove', (evt) => handlePointerMove(evt.clientX));
      glucoseChartWrap.addEventListener('pointerdown', (evt) => handlePointerMove(evt.clientX));
      glucoseChartWrap.addEventListener('pointerleave', () => {
        pointerScrubbing = false;
      });
    }

    function syncUnitLabels() {
      if (activeUnit === 'mgdl') {
        if (yHigh) yHigh.textContent = '252';
        if (yUpper) yUpper.textContent = '180';
        if (yLower) yLower.textContent = '70';
        if (yLow) yLow.textContent = '45';
        if (targetBandLabel) targetBandLabel.textContent = 'Target Band (70 to 180 mg/dL)';
      } else {
        if (yHigh) yHigh.textContent = '14.0';
        if (yUpper) yUpper.textContent = '10.0';
        if (yLower) yLower.textContent = '3.9';
        if (yLow) yLow.textContent = '2.5';
        if (targetBandLabel) targetBandLabel.textContent = 'Target Band (3.9 to 10.0 mmol/L)';
      }

      if (customAvgMmol !== null && glucoseAvg) {
        glucoseAvg.textContent = formatGlucose(customAvgMmol);
      } else {
        const profile = GLUCOSE_PROFILES[activeMode];
        if (profile && glucoseAvg) {
          glucoseAvg.textContent = formatGlucose(profile.avgMmol);
        }
      }

      if (cmFasting && cmFastingOut) {
        cmFastingOut.textContent = formatGlucose(parseFloat(cmFasting.value));
      }

      positionProbeAtRatio(probeRatio);
    }

    function updateSandboxReadout(updateCurve) {
      if (!cmFasting || !cmHba1c || !cmHr) return;
      const fasting = parseFloat(cmFasting.value);
      const hba1c = parseFloat(cmHba1c.value);
      const hr = parseInt(cmHr.value, 10);

      syncSliderTrack(cmFasting);
      syncSliderTrack(cmHba1c);
      syncSliderTrack(cmHr);

      if (cmFastingOut) cmFastingOut.textContent = formatGlucose(fasting);
      if (cmHba1cOut) cmHba1cOut.textContent = `${hba1c.toFixed(1)}%`;
      if (cmHrOut) cmHrOut.textContent = `${hr} BPM`;

      let bandText = 'Normoglycemic Reference';
      let bandClass = 'badge badge-info';
      let strokePair = { dark: '#2DD4BF', light: '#0D9488' };

      if (fasting >= 7.0 || hba1c >= 6.5) {
        bandText = 'Elevated Hyperglycemic Range';
        bandClass = 'badge badge-danger';
        strokePair = { dark: '#FB7185', light: '#E11D48' };
      } else if (fasting >= 5.6 || hba1c >= 5.7) {
        bandText = 'Impaired / Borderline Range';
        bandClass = 'badge badge-warning';
        strokePair = { dark: '#F59E0B', light: '#D97706' };
      }

      if (cmBandBadge) {
        cmBandBadge.textContent = bandText;
        cmBandBadge.className = bandClass;
      }

      // Dynamic visual coupling bar combining glycemic load and resting HR
      if (cmMeterFill) {
        const fastingNorm = Math.max(0, Math.min(1, (fasting - 4.0) / 8.0));
        const hba1cNorm = Math.max(0, Math.min(1, (hba1c - 4.8) / 5.7));
        const hrNorm = Math.max(0, Math.min(1, (hr - 52) / 64));
        const composite = Math.round(16 + (fastingNorm * 0.42 + hba1cNorm * 0.4 + hrNorm * 0.18) * 82);
        cmMeterFill.style.width = `${Math.max(16, Math.min(98, composite))}%`;
      }

      if (cmInsight) {
        if ((fasting >= 7.0 || hba1c >= 6.5) && hr >= 88) {
          cmInsight.innerHTML =
            '<strong>Research context:</strong> Combined elevated glycemia and higher resting heart rate represent a high-priority cardiometabolic pattern studied jointly across <strong>MetabolicAI</strong> and <strong>CardioAI</strong> for autonomic &amp; microvascular research.';
        } else if (fasting >= 5.6 || hba1c >= 5.7) {
          cmInsight.innerHTML =
            '<strong>Research context:</strong> Borderline fasting glucose or HbA1c elevations often precede clinical diagnosis by years, motivating longitudinal trend analysis rather than single-point snapshots.';
        } else if (hr >= 95) {
          cmInsight.innerHTML =
            '<strong>Research context:</strong> Glycemic markers remain in reference range while elevated resting heart rate highlights why pairing ECG autonomic signals with metabolic records adds research depth.';
        } else {
          cmInsight.innerHTML =
            '<strong>Research context:</strong> Reference fasting glucose and resting heart rate align with balanced cardiometabolic coupling. Adjust sliders to explore how hyperglycemia and autonomic load interact in longitudinal modeling.';
        }
      }

      if (updateCurve) {
        // Synthesize illustrative 24h curve directly from slider values
        const excursion = Math.max(1.4, (hba1c - 4.5) * 1.15);
        const y0 = mmolToSvgY(fasting);
        const yBf = mmolToSvgY(fasting + excursion * 1.05);
        const yMid = mmolToSvgY(fasting + excursion * 0.35);
        const yDin = mmolToSvgY(fasting + excursion * 1.18);
        const yLate = mmolToSvgY(fasting + excursion * 0.45);
        const customPath = `M 48 ${y0} C 96 ${y0 - 4}, 124 ${yBf + 6}, 162 ${yBf} C 204 ${yBf - 4}, 234 ${yMid}, 274 ${yMid + 4} C 316 ${yMid + 6}, 352 ${yDin + 4}, 394 ${yDin} C 438 ${yDin - 4}, 472 ${yLate}, 514 ${yLate + 2} C 544 ${yLate + 4}, 562 ${y0 + 2}, 580 ${y0}`;

        customStrokePair = strokePair;
        syncCurveTheme(customPath, resolveStrokeColor(strokePair.dark, strokePair.light));

        const estMean = Math.min(13.8, Math.max(4.1, fasting + excursion * 0.48));
        customAvgMmol = estMean;
        const estTir = Math.max(24, Math.min(96, Math.round(100 - Math.max(0, estMean - 6.0) * 11.5)));
        const estBelow = fasting < 4.5 ? Math.min(18, Math.round((4.5 - fasting) * 26) + 3) : Math.max(0, Math.round(2 - Math.max(0, fasting - 5.5)));
        const estAbove = Math.max(0, 100 - estTir - estBelow);
        const estCv = Math.min(48, Math.max(16, Math.round(17 + excursion * 4.5)));

        if (glucoseTir) glucoseTir.textContent = `${estTir}%`;
        if (glucoseAvg) glucoseAvg.textContent = formatGlucose(estMean);
        if (glucoseHba1c) glucoseHba1c.textContent = `~${hba1c.toFixed(1)}%`;
        if (glucoseCv) glucoseCv.textContent = `${estCv}%`;
        syncTirDistribution(estBelow, estTir, estAbove);
        if (glucoseNote) {
          glucoseNote.textContent =
            'Custom synthetic trajectory generated from the educational sliders below (illustrative concept only, not clinical telemetry).';
        }
        document.querySelectorAll('[data-glucose-mode]').forEach((b) => b.classList.remove('is-active'));
        positionProbeAtRatio(probeRatio);
      }
    }

    function applyGlucoseScenario(mode, shouldFlash) {
      const profile = GLUCOSE_PROFILES[mode];
      if (!profile) return;
      activeMode = mode;
      customAvgMmol = null;
      customStrokePair = null;
      syncCurveTheme(profile.path, resolveStrokeColor(profile.strokeDark, profile.strokeLight));
      if (glucoseTir) glucoseTir.textContent = profile.tir;
      if (glucoseAvg) glucoseAvg.textContent = formatGlucose(profile.avgMmol);
      if (glucoseHba1c) glucoseHba1c.textContent = profile.hba1c;
      if (glucoseCv) glucoseCv.textContent = profile.cv;
      if (glucoseNote) glucoseNote.textContent = profile.note;
      syncTirDistribution(profile.tirBelow, profile.tirIn, profile.tirAbove);

      if (cmFasting) cmFasting.value = String(profile.fasting);
      if (cmHba1c) cmHba1c.value = String(profile.sliderHba1c);
      if (cmHr) cmHr.value = String(profile.sliderHr);
      updateSandboxReadout(false);
      positionProbeAtRatio(probeRatio);
      if (shouldFlash) flashMetricCards();

      document.querySelectorAll('[data-glucose-mode]').forEach((b) => {
        b.classList.toggle('is-active', b.getAttribute('data-glucose-mode') === mode);
      });
    }

    document.querySelectorAll('[data-glucose-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        applyGlucoseScenario(btn.getAttribute('data-glucose-mode'), true);
      });
    });

    document.querySelectorAll('[data-glucose-unit]').forEach((btn) => {
      btn.addEventListener('click', () => {
        activeUnit = btn.getAttribute('data-glucose-unit') === 'mgdl' ? 'mgdl' : 'mmol';
        document.querySelectorAll('[data-glucose-unit]').forEach((b) => {
          b.classList.toggle('is-active', b.getAttribute('data-glucose-unit') === activeUnit);
        });
        syncUnitLabels();
        flashMetricCards();
      });
    });

    if (glucoseThemeToggle && glucoseConsole) {
      glucoseThemeToggle.addEventListener('click', () => {
        glucoseTheme = glucoseTheme === 'dark' ? 'light' : 'dark';
        glucoseConsole.setAttribute('data-glucose-theme', glucoseTheme);
        glucoseThemeToggle.textContent = glucoseTheme === 'light' ? 'Dark Monitor' : 'Light Sheet';
        glucoseThemeToggle.setAttribute('aria-pressed', glucoseTheme === 'light' ? 'true' : 'false');
        glucoseThemeToggle.classList.toggle('is-active', glucoseTheme === 'light');
        if (customStrokePair) {
          syncCurveTheme(null, resolveStrokeColor(customStrokePair.dark, customStrokePair.light));
        } else {
          const profile = GLUCOSE_PROFILES[activeMode];
          if (profile) {
            syncCurveTheme(null, resolveStrokeColor(profile.strokeDark, profile.strokeLight));
          }
        }
      });
    }

    if (glucoseSweepToggle) {
      glucoseSweepToggle.addEventListener('click', () => {
        sweepPaused = !sweepPaused;
        glucoseSweepToggle.textContent = sweepPaused ? 'Resume Sweep' : 'Pause Sweep';
        glucoseSweepToggle.setAttribute('aria-pressed', sweepPaused ? 'true' : 'false');
        glucoseSweepToggle.classList.toggle('is-active', sweepPaused);
      });
    }

    [cmFasting, cmHba1c, cmHr].forEach((slider) => {
      if (slider) {
        slider.addEventListener('input', () => updateSandboxReadout(true));
      }
    });

    applyGlucoseScenario('balanced', false);
    syncUnitLabels();
    positionProbeAtRatio(probeRatio);
    requestAnimationFrame(stepGlucoseProbe);
  }

  // Huinno-inspired Research Pillar Tab Switcher (#home-rt)
  const pillarTabs = document.querySelectorAll('[data-pillar-tab]');
  if (pillarTabs.length) {
    const pillarTitle = document.querySelector('[data-pillar-title]');
    const pillarDesc = document.querySelector('[data-pillar-desc]');
    const pillarTags = document.querySelector('[data-pillar-tags]');
    const pillarPanel = document.querySelector('[data-pillar-panel]');

    const PILLAR_CONTENT = {
      hospitals: {
        title: 'Hospitals & Clinics',
        desc: 'Structured ECG and imaging research, longitudinal diabetes tracking, and clinician-assistive prototypes co-designed with practicing physicians under formal IRB and ethics governance.',
        tags: ['Patient-level splits', 'Sensitivity, ROC-AUC & calibration', 'External physician review'],
      },
      universities: {
        title: 'Universities & Researchers',
        desc: 'Joint algorithm studies, open methodology benchmarks, student fellowship tracks, and reproducible pre-registered protocols spanning cardiac electrophysiology, cardiometabolic risk, and medical imaging.',
        tags: ['Reproducible benchmarks', 'Subgroup bias audits', 'Co-authored publications'],
      },
      labs: {
        title: 'Labs & Public Health',
        desc: 'Privacy-preserving biomarker integration, de-identified diagnostic quality frameworks, and regional cardiometabolic and genomic cohort readiness built for Kenyan and African health systems.',
        tags: ['Kenya DPA-aligned governance', 'De-identified cohorts', 'Longitudinal readiness'],
      },
    };

    const activatePillar = (key) => {
      const data = PILLAR_CONTENT[key];
      if (!data) return;
      pillarTabs.forEach((btn) => {
        const isSelected = btn.getAttribute('data-pillar-tab') === key;
        btn.classList.toggle('is-active', isSelected);
        btn.setAttribute('aria-selected', isSelected ? 'true' : 'false');
      });
      if (pillarTitle) pillarTitle.textContent = data.title;
      if (pillarDesc) pillarDesc.textContent = data.desc;
      if (pillarTags) {
        pillarTags.replaceChildren(
          ...data.tags.map((label) => {
            const li = document.createElement('li');
            li.textContent = label;
            return li;
          }),
        );
      }
      if (pillarPanel && !prefersReducedMotion) {
        pillarPanel.classList.remove('is-switching');
        void pillarPanel.offsetWidth;
        pillarPanel.classList.add('is-switching');
      }
    };

    pillarTabs.forEach((btn) => {
      btn.addEventListener('click', () => {
        activatePillar(btn.getAttribute('data-pillar-tab'));
      });
    });
  }

  // Huinno-inspired Tabbed Collaboration Strip (#home-inq)
  const inqTabs = document.querySelectorAll('[data-inq-tab]');
  if (inqTabs.length) {
    const inqTitle = document.querySelector('[data-inq-title]');
    const inqCopy = document.querySelector('[data-inq-copy]');
    const inqPrimary = document.querySelector('[data-inq-primary]');
    const inqPanel = document.querySelector('.huinno-inq-panel');

    const INQ_TRACKS = {
      partnerships: {
        title: 'Hospital & Institutional Partnerships',
        copy: 'We welcome early-stage clinical problem-discovery, governed dataset collaborations, and advisory conversations across cardiology, diabetes care, medical imaging, and genomics.',
        ctaLabel: 'Start a Partnership Inquiry',
        ctaHref: '/partnerships/',
      },
      research: {
        title: 'Clinical Research & Validation Protocols',
        copy: 'Explore our eight-gate clinical maturity pathway, ethics and IRB prerequisites, de-identification controls, and published methodology notes.',
        ctaLabel: 'Review Research Governance',
        ctaHref: '/research/',
      },
      products: {
        title: 'Concept Modules & Technical Specifications',
        copy: 'Inspect the architectural scope, intended research boundaries, and current development stages of Multition CardioAI, MetabolicAI, VisionAI, and GenoAI.',
        ctaLabel: 'Explore Technology Specs',
        ctaHref: '/health/products/',
      },
      careers: {
        title: 'Engineering, Science & Clinical Advisors',
        copy: 'Join an early-stage research-driven team in Nairobi building disciplined biomedical software and clinician-assistive AI from first principles.',
        ctaLabel: 'View Open Roles',
        ctaHref: '/careers/',
      },
    };

    const activateInquiryTrack = (key) => {
      const track = INQ_TRACKS[key];
      if (!track) return;
      inqTabs.forEach((btn) => {
        const isSelected = btn.getAttribute('data-inq-tab') === key;
        btn.classList.toggle('is-active', isSelected);
        btn.setAttribute('aria-selected', isSelected ? 'true' : 'false');
      });
      if (inqTitle) inqTitle.textContent = track.title;
      if (inqCopy) inqCopy.textContent = track.copy;
      if (inqPrimary) {
        inqPrimary.textContent = track.ctaLabel;
        inqPrimary.setAttribute('href', track.ctaHref);
      }
      if (inqPanel && !prefersReducedMotion) {
        inqPanel.classList.remove('is-switching');
        void inqPanel.offsetWidth;
        inqPanel.classList.add('is-switching');
      }
    };

    inqTabs.forEach((btn) => {
      btn.addEventListener('click', () => {
        activateInquiryTrack(btn.getAttribute('data-inq-tab'));
      });
    });
  }

});
