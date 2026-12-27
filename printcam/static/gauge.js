// The progress bar drawn over a camera picture, usually along the printer's upright.
// Its place is {x1, y1, x2, y2, w}: bottom end, top end and width, as fractions of the picture.
// The owner sets it on the admin page (Camera check).
const NS = 'http://www.w3.org/2000/svg';
const W = 1600, H = 900;
let count = 0;

function node(name, attrs, parent) {
  const e = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  parent?.appendChild(e);
  return e;
}

export function makeGauge() {
  // The same 16:9 fit as the video, so it stays put in full screen too.
  // Hidden from screen readers: the status below the cameras says the same number.
  const svg = node('svg', {class: 'gauge', viewBox: `0 0 ${W} ${H}`, 'aria-hidden': 'true'});
  const id = `gauge-${++count}`;
  const grad = node('linearGradient', {id, gradientUnits: 'userSpaceOnUse'}, node('defs', {}, svg));
  node('stop', {offset: '0', 'stop-color': '#8b5cf6'}, grad);
  node('stop', {offset: '1', 'stop-color': '#d946ef'}, grad);
  const edge = node('line', {class: 'gauge-edge'}, svg);
  const track = node('line', {class: 'gauge-track'}, svg);
  const fill = node('line', {class: 'gauge-fill', pathLength: 100, stroke: `url(#${id})`}, svg);
  const text = node('text', {class: 'gauge-text', 'text-anchor': 'middle'}, svg);
  return {
    el: svg,
    /** place: where it goes, or nothing to hide it. progress: 0 to 1. */
    set(place, progress) {
      svg.classList.toggle('hidden', !place);
      if (!place) return;
      const ends = {x1: place.x1 * W, y1: place.y1 * H, x2: place.x2 * W, y2: place.y2 * H};
      for (const line of [edge, track, fill, grad]) for (const [k, v] of Object.entries(ends)) line.setAttribute(k, v);
      const w = place.w * W, pct = Math.round(Math.min(1, Math.max(0, progress)) * 100);
      edge.setAttribute('stroke-width', w + 8);
      track.setAttribute('stroke-width', w);
      fill.setAttribute('stroke-width', w);
      fill.style.strokeDasharray = `${pct} 200`;
      text.textContent = `${pct}%`;
      text.setAttribute('x', Math.min(W - 70, Math.max(70, ends.x2)));
      text.setAttribute('y', Math.max(56, Math.min(ends.y1, ends.y2) - 16));
    },
  };
}
