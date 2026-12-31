(() => {
  const dashboard = document.querySelector("main.dashboard-shell");
  const toggle = document.querySelector("[data-toggle-magnifier]");
  const lens = document.querySelector("[data-dashboard-magnifier]");
  const zoom = 2;
  const anchorSelector = ".glass-card, .conditions-row, .map-row, [data-station-history]";
  let enabled = false;
  let point;
  let frame;
  let mirror;
  let mirrorAnchors;
  let canvasPairs = [];
  let dirty = true;
  let stylesReady = false;

  const shadow = lens.attachShadow({mode: "open"});
  const stylesheet = document.querySelector('link[href^="/static/styles.css"]').cloneNode();
  const observer = new MutationObserver(() => {
    dirty = true;
    schedule();
  });
  const resizeObserver = new ResizeObserver(schedule);

  function schedule() {
    if (enabled && frame === undefined) frame = requestAnimationFrame(draw);
  }

  function rebuildMirror() {
    // Isolate duplicate IDs and keep the visual copy outside dashboard event handlers.
    const copy = dashboard.cloneNode(true);
    copy.classList.add("magnifier-dashboard-copy");
    copy.style.transform = `scale(${zoom})`;
    const originals = dashboard.querySelectorAll(anchorSelector);
    mirrorAnchors = new Map(Array.from(copy.querySelectorAll(anchorSelector), (anchor, index) => (
      [originals[index], anchor]
    )));
    copy.querySelectorAll("script").forEach((script) => script.remove());
    copy.querySelectorAll("iframe").forEach((iframe) => {
      const placeholder = document.createElement("div");
      placeholder.className = "magnifier-map-placeholder";
      placeholder.textContent = iframe.title;
      iframe.replaceWith(placeholder);
    });
    const canvases = dashboard.querySelectorAll("canvas");
    canvasPairs = Array.from(copy.querySelectorAll("canvas"), (canvas, index) => (
      {source: canvases[index], canvas, context: canvas.getContext("2d")}
    ));
    mirror?.remove();
    mirror = copy;
    shadow.append(mirror);
    dirty = false;
  }

  function draw() {
    frame = undefined;
    const bounds = dashboard.getBoundingClientRect();
    if (!stylesReady || !point || document.querySelector("dialog[open]")
      || point.x < bounds.left || point.x >= bounds.right
      || point.y < bounds.top || point.y >= bounds.bottom) {
      lens.hidden = true;
      return;
    }

    if (dirty) rebuildMirror();
    lens.hidden = false;
    const width = lens.clientWidth;
    const height = lens.clientHeight;
    const outerWidth = lens.offsetWidth;
    const outerHeight = lens.offsetHeight;
    const left = Math.max(4, Math.min(point.x - outerWidth / 2, document.documentElement.clientWidth - outerWidth - 4));
    const centered = point.y - outerHeight / 2;
    const above = point.y - outerHeight - 18;
    const top = point.touch ? (above >= 4 ? above : point.y + 22) : centered;

    mirror.style.width = `${bounds.width}px`;
    const sourceAnchor = document.elementFromPoint(point.x, point.y)?.closest(anchorSelector);
    const mirrorAnchor = mirrorAnchors.get(sourceAnchor);
    const mirrorBounds = mirror.getBoundingClientRect();
    const sourceBox = mirrorAnchor ? sourceAnchor.getBoundingClientRect() : bounds;
    const mirrorBox = mirrorAnchor ? mirrorAnchor.getBoundingClientRect() : mirrorBounds;
    // Use the paired tile's location so reflow above it cannot shift the sampled region.
    const sampleX = mirrorBox.left + (point.x - sourceBox.left) * zoom;
    const sampleY = mirrorBox.top + (point.y - sourceBox.top) * zoom;

    const alerts = dashboard.querySelector("[data-alert-list]");
    if (alerts) mirror.querySelector("[data-alert-list]").scrollTop = alerts.scrollTop;

    // Cloning a canvas copies its element and dimensions. Copy rendered pixels in view.
    const halfWidth = width / 2;
    const halfHeight = height / 2;
    for (const {source, canvas, context} of canvasPairs) {
      const box = canvas.getBoundingClientRect();
      if (!box.width || !box.height || !source.width || !source.height
        || box.right < sampleX - halfWidth || box.left > sampleX + halfWidth
        || box.bottom < sampleY - halfHeight || box.top > sampleY + halfHeight) continue;
      if (canvas.width !== source.width) canvas.width = source.width;
      if (canvas.height !== source.height) canvas.height = source.height;
      context.clearRect(0, 0, canvas.width, canvas.height);
      context.drawImage(source, 0, 0);
    }
    mirror.style.transform = `translate(${halfWidth - (sampleX - mirrorBounds.left)}px, ${halfHeight - (sampleY - mirrorBounds.top)}px) scale(${zoom})`;
    lens.style.transform = `translate(${left}px, ${Math.max(4, Math.min(top, innerHeight - outerHeight - 4))}px)`;
  }

  function setEnabled(value) {
    enabled = value;
    toggle.setAttribute("aria-pressed", String(enabled));
    if (enabled) {
      if (!stylesheet.parentNode) {
        stylesheet.addEventListener("load", () => {
          stylesReady = true;
          schedule();
        }, {once: true});
        shadow.append(stylesheet);
      }
      observer.observe(dashboard, {subtree: true, childList: true, characterData: true, attributes: true});
      resizeObserver.observe(dashboard);
      schedule();
    } else {
      observer.disconnect();
      resizeObserver.disconnect();
      if (frame !== undefined) cancelAnimationFrame(frame);
      frame = undefined;
      point = undefined;
      lens.hidden = true;
      mirror?.remove();
      mirror = undefined;
      mirrorAnchors = undefined;
      canvasPairs = [];
      dirty = true;
    }
  }

  toggle.addEventListener("click", (event) => {
    if (!enabled && event.detail === 0) {
      const bounds = dashboard.getBoundingClientRect();
      point = {x: bounds.left + bounds.width / 2, y: (Math.max(bounds.top, 0) + innerHeight) / 2};
    }
    setEnabled(!enabled);
  });
  toggle.addEventListener("keydown", (event) => {
    const moves = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
    if (!enabled || !point || !Object.hasOwn(moves, event.key)) return;
    event.preventDefault();
    const [dx, dy] = moves[event.key];
    const bounds = dashboard.getBoundingClientRect();
    point = {
      x: Math.max(bounds.left, Math.min(bounds.right - 1, point.x + dx * 32)),
      y: Math.max(bounds.top, Math.min(innerHeight - 1, bounds.bottom - 1, point.y + dy * 32)),
    };
    schedule();
  });
  document.addEventListener("keydown", (event) => {
    if (enabled && event.key === "Escape" && !document.querySelector("dialog[open]")) setEnabled(false);
  });
  window.addEventListener("pointermove", (event) => {
    if (!enabled || event.pointerType === "touch") return;
    point = {x: event.clientX, y: event.clientY};
    schedule();
  });

  function trackTouch(event) {
    if (!enabled) return;
    const finger = event.touches[0];
    point = event.touches.length === 1 ? {x: finger.clientX, y: finger.clientY, touch: true} : undefined;
    schedule();
  }
  // Let the browser handle scrolling and momentum with no gesture interception.
  window.addEventListener("touchstart", trackTouch, {passive: true});
  window.addEventListener("touchmove", trackTouch, {passive: true});
  window.addEventListener("scroll", schedule, {capture: true, passive: true});
  window.addEventListener("resize", schedule);
})();
