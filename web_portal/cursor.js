/*
 * Copyright © 2027 Caldrexa AI. All rights reserved.
 * Minimal Monochrome Custom Cursor with Auto-Contrast, Magnetic Hover & Contextual States
 */
(function () {
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  const isCoarse = window.matchMedia && (window.matchMedia('(pointer: coarse)').matches || window.matchMedia('(hover: none)').matches);
  if (isCoarse) return;

  const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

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
      transition: opacity 0.18s ease;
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
      border-radius: 9999px;
      border: 1.25px solid #ffffff;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: opacity 0.18s ease, width 0.2s cubic-bezier(0.16, 1, 0.3, 1), height 0.2s cubic-bezier(0.16, 1, 0.3, 1), margin 0.2s cubic-bezier(0.16, 1, 0.3, 1), border-width 0.2s ease;
    }
    #clx-cursor-label {
      font-family: 'JetBrains Mono', ui-monospace, monospace;
      font-size: 7.5px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: #ffffff;
      opacity: 0;
      transition: opacity 0.15s ease;
      user-select: none;
    }
    #clx-cursor-ring.is-hover {
      width: 40px;
      height: 40px;
      margin: -20px 0 0 -20px;
    }
    #clx-cursor-ring.is-context {
      width: 54px;
      height: 54px;
      margin: -27px 0 0 -27px;
    }
    #clx-cursor-ring.is-context #clx-cursor-label {
      opacity: 1;
    }
    #clx-cursor-ring.is-down {
      width: 22px;
      height: 22px;
      margin: -11px 0 0 -11px;
    }
  `;
  document.head.appendChild(style);

  const dot = document.createElement('div');
  dot.id = 'clx-cursor-dot';
  dot.setAttribute('aria-hidden', 'true');

  const ring = document.createElement('div');
  ring.id = 'clx-cursor-ring';
  ring.setAttribute('aria-hidden', 'true');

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
  let activeMagEl = null;

  function render() {
    const ease = reduceMotion ? 1 : 0.2;
    rx += (mx - rx) * ease;
    ry += (my - ry) * ease;

    dot.style.transform = `translate3d(${mx}px, ${my}px, 0)`;
    ring.style.transform = `translate3d(${rx.toFixed(2)}px, ${ry.toFixed(2)}px, 0)`;

    if (Math.abs(mx - rx) > 0.15 || Math.abs(my - ry) > 0.15) {
      rafId = requestAnimationFrame(render);
    } else {
      rx = mx;
      ry = my;
      ring.style.transform = `translate3d(${rx}px, ${ry}px, 0)`;
      rafId = null;
    }
  }

  function setVisible(show) {
    visible = show;
    const op = show ? '1' : '0';
    dot.style.opacity = op;
    ring.style.opacity = op;
  }

  function updateState(target) {
    if (!target || !(target instanceof Element)) return;

    // Preserve native cursor for text inputs, selects, and iframes
    if (target.closest('input, textarea, select, [contenteditable="true"], iframe')) {
      setVisible(false);
      return;
    }
    if (!visible) setVisible(true);

    const dragEl = target.closest('[draggable="true"], [data-cursor="drag"]');
    const mapEl = target.closest('[data-cursor="map"], #mediaStage');
    const interactiveEl = target.closest('a, button, [role="button"], .media-tab, .stage-btn');
    const imgEl = target.closest('.sat-tile, #verified-output img, #data-sources img');

    ring.classList.remove('is-hover', 'is-context');
    label.textContent = '';

    if (dragEl) {
      ring.classList.add('is-context');
      label.textContent = 'DRAG';
    } else if (mapEl) {
      ring.classList.add('is-context');
      label.textContent = 'EXPLORE';
    } else if (interactiveEl) {
      ring.classList.add('is-hover');
    } else if (imgEl) {
      ring.classList.add('is-context');
      label.textContent = 'VIEW';
    }
  }

  function resetMagnetic() {
    if (activeMagEl) {
      activeMagEl.style.transform = '';
      activeMagEl = null;
    }
  }

  document.addEventListener('mousemove', (e) => {
    mx = e.clientX;
    my = e.clientY;
    updateState(e.target);

    // Subtle magnetic pull on buttons & nav links
    const mag = e.target instanceof Element ? e.target.closest('a.rounded-lg, button, #navAuthBtn') : null;
    if (mag !== activeMagEl) resetMagnetic();
    if (mag && !reduceMotion) {
      const r = mag.getBoundingClientRect();
      const dx = Math.max(-4, Math.min(4, (e.clientX - (r.left + r.width / 2)) * 0.12));
      const dy = Math.max(-4, Math.min(4, (e.clientY - (r.top + r.height / 2)) * 0.18));
      mag.style.transform = `translate3d(${dx.toFixed(2)}px, ${dy.toFixed(2)}px, 0)`;
      activeMagEl = mag;
    }

    if (!rafId) rafId = requestAnimationFrame(render);
  }, { passive: true });

  document.addEventListener('mousedown', () => ring.classList.add('is-down'), { passive: true });
  document.addEventListener('mouseup', () => ring.classList.remove('is-down'), { passive: true });
  document.addEventListener('mouseleave', () => { setVisible(false); resetMagnetic(); }, { passive: true });
  window.addEventListener('blur', () => { setVisible(false); resetMagnetic(); }, { passive: true });
})();
