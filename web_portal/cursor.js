/*
 * Copyright © 2027 Caldrexa AI. All rights reserved.
 * Minimal Monochrome Custom Cursor with Auto-Contrast, Magnetic Hover & Contextual States
 * Performance-optimized: zero per-frame layout reflows, GPU-only transforms, cached hit-testing.
 */
(function () {
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  const isCoarse = window.matchMedia && (window.matchMedia('(pointer: coarse)').matches || window.matchMedia('(hover: none)').matches);
  if (isCoarse) return;

  const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const lowPower = (navigator.hardwareConcurrency && navigator.hardwareConcurrency <= 2) ||
                   (navigator.deviceMemory && navigator.deviceMemory <= 2);
  if (reduceMotion || lowPower) return;

  let initialized = false;
  function bootCursor(firstEvent) {
    if (initialized) return;
    initialized = true;

  const style = document.createElement('style');
  style.textContent = `
    html.caldrexa-cursor-active,
    html.caldrexa-cursor-active body,
    html.caldrexa-cursor-active a,
    html.caldrexa-cursor-active button,
    html.caldrexa-cursor-active [role="button"] {
      cursor: none !important;
    }
    html.caldrexa-cursor-active input,
    html.caldrexa-cursor-active textarea,
    html.caldrexa-cursor-active select,
    html.caldrexa-cursor-active [contenteditable="true"],
    html.caldrexa-cursor-active iframe {
      cursor: auto !important;
    }
    html.caldrexa-cursor-active input[type="text"],
    html.caldrexa-cursor-active input[type="email"],
    html.caldrexa-cursor-active input[type="search"],
    html.caldrexa-cursor-active input[type="password"],
    html.caldrexa-cursor-active textarea {
      cursor: text !important;
    }
    #clx-cursor-dot,
    #clx-cursor-ring {
      position: fixed;
      top: 0;
      left: 0;
      pointer-events: none;
      z-index: 99999;
      mix-blend-mode: difference;
      opacity: 0;
      will-change: transform, opacity;
      transition: opacity 0.16s ease;
    }
    #clx-cursor-dot {
      width: 6px;
      height: 6px;
      margin: -3px 0 0 -3px;
      border-radius: 9999px;
      background: #ffffff;
    }
    #clx-cursor-ring {
      width: 28px;
      height: 28px;
      margin: -14px 0 0 -14px;
      display: flex;
      align-items: center;
      justify-content: center;
    }
    #clx-cursor-ring-shape {
      position: absolute;
      inset: 0;
      border-radius: 9999px;
      border: 1.25px solid #ffffff;
      transform: scale(1);
      transition: transform 0.2s cubic-bezier(0.16, 1, 0.3, 1);
      will-change: transform;
    }
    #clx-cursor-label {
      position: relative;
      font-family: 'JetBrains Mono', ui-monospace, monospace;
      font-size: 7.5px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: #ffffff;
      opacity: 0;
      transition: opacity 0.14s ease;
      user-select: none;
    }
    #clx-cursor-ring.is-hover #clx-cursor-ring-shape {
      transform: scale(1.428);
    }
    #clx-cursor-ring.is-context #clx-cursor-ring-shape {
      transform: scale(1.928);
    }
    #clx-cursor-ring.is-context #clx-cursor-label {
      opacity: 1;
    }
    #clx-cursor-ring.is-down #clx-cursor-ring-shape {
      transform: scale(0.785);
    }
  `;
  document.head.appendChild(style);

  const dot = document.createElement('div');
  dot.id = 'clx-cursor-dot';
  dot.setAttribute('aria-hidden', 'true');

  const ring = document.createElement('div');
  ring.id = 'clx-cursor-ring';
  ring.setAttribute('aria-hidden', 'true');

  const shape = document.createElement('span');
  shape.id = 'clx-cursor-ring-shape';
  ring.appendChild(shape);

  const label = document.createElement('span');
  label.id = 'clx-cursor-label';
  ring.appendChild(label);

  document.body.appendChild(dot);
  document.body.appendChild(ring);
  document.documentElement.classList.add('caldrexa-cursor-active');

  let mx = -100, my = -100;
  let rx = -100, ry = -100;
  let visible = false;
  let rafId = null;
  let lastTarget = null;
  let activeMagEl = null;
  let activeMagRect = null;

  function render() {
    rx += (mx - rx) * 0.24;
    ry += (my - ry) * 0.24;

    dot.style.transform = `translate3d(${mx}px, ${my}px, 0)`;
    ring.style.transform = `translate3d(${rx.toFixed(1)}px, ${ry.toFixed(1)}px, 0)`;

    if (Math.abs(mx - rx) > 0.2 || Math.abs(my - ry) > 0.2) {
      rafId = requestAnimationFrame(render);
    } else {
      rx = mx;
      ry = my;
      ring.style.transform = `translate3d(${rx}px, ${ry}px, 0)`;
      rafId = null;
    }
  }

  function setVisible(show) {
    if (visible === show) return;
    visible = show;
    const op = show ? '1' : '0';
    dot.style.opacity = op;
    ring.style.opacity = op;
  }

  function updateState(target) {
    if (target === lastTarget) return;
    lastTarget = target;
    if (!target || !(target instanceof Element)) return;

    if (target.closest('input, textarea, select, [contenteditable="true"], iframe')) {
      setVisible(false);
      return;
    }
    setVisible(true);

    const dragEl = target.closest('[draggable="true"], [data-cursor="drag"]');
    const mapEl = !dragEl && target.closest('[data-cursor="map"], #mediaStage');
    const interactiveEl = !dragEl && !mapEl && target.closest('a, button, [role="button"], .media-tab, .stage-btn');
    const imgEl = !dragEl && !mapEl && !interactiveEl && target.closest('.sat-tile, #verified-output img, #data-sources img');

    ring.classList.remove('is-hover', 'is-context');

    if (dragEl) {
      ring.classList.add('is-context');
      if (label.textContent !== 'DRAG') label.textContent = 'DRAG';
    } else if (mapEl) {
      ring.classList.add('is-context');
      if (label.textContent !== 'EXPLORE') label.textContent = 'EXPLORE';
    } else if (interactiveEl) {
      ring.classList.add('is-hover');
      if (label.textContent) label.textContent = '';
    } else if (imgEl) {
      ring.classList.add('is-context');
      if (label.textContent !== 'VIEW') label.textContent = 'VIEW';
    } else if (label.textContent) {
      label.textContent = '';
    }

    const mag = target.closest('a.rounded-lg, button, #navAuthBtn');
    if (mag !== activeMagEl) {
      resetMagnetic();
      if (mag) {
        activeMagEl = mag;
        activeMagRect = mag.getBoundingClientRect();
      }
    }
  }

  function resetMagnetic() {
    if (activeMagEl) {
      activeMagEl.style.transform = '';
      activeMagEl = null;
      activeMagRect = null;
    }
  }

  document.addEventListener('mousemove', (e) => {
    mx = e.clientX;
    my = e.clientY;
    updateState(e.target);

    if (activeMagEl && activeMagRect) {
      const r = activeMagRect;
      const dx = Math.max(-4, Math.min(4, (mx - (r.left + r.width * 0.5)) * 0.12));
      const dy = Math.max(-4, Math.min(4, (my - (r.top + r.height * 0.5)) * 0.18));
      activeMagEl.style.transform = `translate3d(${dx.toFixed(2)}px, ${dy.toFixed(2)}px, 0)`;
    }

    if (!rafId) rafId = requestAnimationFrame(render);
  }, { passive: true });

  document.addEventListener('mousedown', () => ring.classList.add('is-down'), { passive: true });
  document.addEventListener('mouseup', () => ring.classList.remove('is-down'), { passive: true });
  document.addEventListener('mouseleave', () => { lastTarget = null; setVisible(false); resetMagnetic(); }, { passive: true });
  window.addEventListener('blur', () => { lastTarget = null; setVisible(false); resetMagnetic(); }, { passive: true });
  window.addEventListener('scroll', () => { if (activeMagEl) activeMagRect = activeMagEl.getBoundingClientRect(); }, { passive: true });

  if (firstEvent) {
    mx = firstEvent.clientX;
    my = firstEvent.clientY;
    rx = mx;
    ry = my;
    updateState(firstEvent.target);
    dot.style.transform = `translate3d(${mx}px, ${my}px, 0)`;
    ring.style.transform = `translate3d(${rx}px, ${ry}px, 0)`;
  }
  } // end bootCursor

  window.addEventListener('mousemove', bootCursor, { once: true, passive: true });
})();
