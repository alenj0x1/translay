"use strict";
// Translay: ASCII scenes for the app's background (Settings › Appearance › Background).
// Each scene is a density function: for each cell (u from 0 to ASPECT, v from 0 to 1, at time t)
// it returns [intensity 0–1, type] and the cell is drawn with the character for that intensity (RAMP). The type
// picks the color: 0 theme ink, 1 the main one (accent color), 2 warm, 3 its complement.
// The colors come from the theme (web/js/brand.js › tonePalette): pastel in light, intense pastel in dark.
// Adding a scene = adding a function to SCENES and its name in vt/prefs.py (home_bg).

const RAMP = " .·:-=+*#%@";
const ASPECT = 3.2;  // the scenes are designed for u from 0 to 3.2 (a canvas 3.2 times wider than tall)
const fract = (x) => x - Math.floor(x);
// values of a frame: computed once per frame (not in each of the thousands of cells)
const FRAME = { t: NaN, data: {} };
function perFrame(t, key, make) {
  if (FRAME.t !== t) { FRAME.t = t; FRAME.data = {}; }
  return FRAME.data[key] || (FRAME.data[key] = make());
}
const hash2 = (a, b) => fract(Math.sin(a * 127.1 + b * 311.7) * 43758.5);

// a fish: round head, eye, gills, scales, dorsal and pectoral fins, forked tail that moves
function fishAt(px, py, cx, cy, s, dir, t) {
  if (Math.abs(px - cx) > s * 1.7 || Math.abs(py - cy) > s * 0.75) return null;  // far away: nothing to compute
  const dx = (px - cx) * dir / s;
  let dy = (py - cy) / s;
  dy -= Math.sin(t * 6 + dx * 2) * 0.06 * Math.max(0, -dx);
  const taper = dx > 0 ? Math.sqrt(Math.max(0, 1 - dx * dx)) : Math.max(0, 1 + dx * 0.62);
  const h = 0.38 * taper * (dx > 0 ? 1 : Math.sqrt(Math.max(0, 1 - dx * dx * 0.3)));
  if (dx > -1 && dx < 1 && Math.abs(dy) < h) {
    const eye = (dx - 0.62) ** 2 + (dy + 0.1) ** 2;
    if (eye < 0.006) return 0;
    if (eye < 0.02) return 0.95;
    if (Math.abs(dx - 0.38) < 0.035 && Math.abs(dy) < h * 0.8) return 0.35;
    const scale = 0.75 + 0.25 * Math.sin(dx * 30 + Math.sin(dy * 30)) * Math.sin(dy * 28);
    return Math.min(1, (0.55 + (1 - Math.abs(dy) / h) * 0.4) * scale + (dy < 0 ? 0.08 : -0.05));
  }
  const tl = -1 - dx;
  if (tl > 0 && tl < 0.55 && Math.abs(dy) < tl * 0.95 + 0.06 && !(Math.abs(dy) < tl * 0.55 && tl > 0.22)) return 0.6 + Math.sin(dy * 40) * 0.15;
  if (dx > -0.35 && dx < 0.35 && dy < -h && dy > -h - 0.22 * (1 - Math.abs(dx) / 0.35) && dx < 0.2 - (-h - dy) * 0.8) return 0.45;
  if (dx > 0.05 && dx < 0.35 && dy > 0.05 && dy < 0.05 + (0.35 - dx) * 0.6 && dy > (dx - 0.05) * 0.4) return 0.5;
  return null;
}


// distance from a point to a segment (legs, threads)
function segDist(px, py, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay;
  const k = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy || 1)));
  return Math.hypot(px - ax - dx * k, py - ay - dy * k);
}

// a spider: abdomen, cephalothorax and eight two-segment legs (knee up); `step` moves them when it walks
function spiderAt(px, py, cx, cy, s, step, cell) {
  if (Math.abs(px - cx) > s * 2.6 || Math.abs(py - cy) > s * 2.4) return null;  // far away: nothing to compute
  const ab = ((px - cx) / (s * 0.62)) ** 2 + ((py - cy - s * 0.55) / (s * 0.78)) ** 2;
  if (ab < 1) return 0.9 + (1 - ab) * 0.1 - (Math.abs(px - cx) < s * 0.1 && py > cy + s * 0.2 ? 0.4 : 0);  // with a stripe
  if (((px - cx) / (s * 0.42)) ** 2 + ((py - cy + s * 0.15) / (s * 0.38)) ** 2 < 1) return 0.95;
  if (Math.abs(px - cx) > s * 2.6 || Math.abs(py - cy) > s * 2.4) return null;
  const w = cell * 0.75;
  for (const side of [-1, 1]) {
    for (let i = 0; i < 4; i++) {
      const sway = Math.sin(step + i * 1.7 + (side > 0 ? 0 : Math.PI)) * s * 0.18;
      const hx = cx + side * s * 0.3, hy = cy - s * 0.25 + i * s * 0.17;
      const kx = hx + side * s * (1.0 + (i === 0 || i === 3 ? 0.15 : 0)), ky = hy - s * (0.75 - i * 0.28) + sway;
      const fx = kx + side * s * (0.55 + i * 0.1), fy = ky + s * (1.25 + i * 0.12) + sway * 0.5;
      if (segDist(px, py, hx, hy, kx, ky) < w || segDist(px, py, kx, ky, fx, fy) < w * 0.85) return 0.7;
    }
  }
  return null;
}

// a cobweb: radii and a spiral of straight segments from radius to radius, with dew drops that shine
function webAt(px, py, cx, cy, R, N, t, seed, cell) {
  const dx = px - cx, dy = py - cy, r = Math.hypot(dx, dy);
  if (r > R) return null;
  const a = Math.atan2(dy, dx) + seed, sector = (2 * Math.PI) / N;
  const local = ((a % sector) + sector) % sector - sector / 2;  // angle within the sector, centered
  if (Math.abs(Math.sin(local)) * r < cell * 0.4 && r > 0.012) return [0.34 + 0.12 * (1 - r / R), 0];  // radius
  const along = r * Math.cos(local) / Math.cos(sector / 2);  // the spiral: a polygon between radii
  const gap = R / 6.5;
  const ring = (along - 0.03) / gap;
  const nearest = Math.round(ring);
  if (nearest >= 1 && Math.abs(ring - nearest) * gap < cell * 0.38) {
    const node = Math.abs(local) > sector * 0.38;  // near a radius: where they meet, a drop
    const glint = node && hash2(Math.round(a / sector + seed * 10), nearest) > 0.88;
    if (glint) return [0.85 + 0.15 * Math.sin(t * 2 + nearest + a * 5), Math.sin(t * 1.3 + nearest * 3 + a * 7) > 0.6 ? 2 : 0];
    return [0.3, 0];
  }
  return null;
}

// the icons of the Translay scene: shapes in their own coordinates (from -1 to 1), they return the intensity or 0
const sdBox = (x, y, bx, by, r) => {  // distance to a rounded box of half width bx and half height by
  const qx = Math.abs(x) - bx + r, qy = Math.abs(y) - by + r;
  return Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) + Math.min(Math.max(qx, qy), 0) - r;
};
const ICON_SHAPES = {
  note(x, y, th) {  // an eighth note: tilted head, stem and flag
    const hx = (x + 0.3) * 0.8 + (y - 0.55) * 0.45, hy = (y - 0.55) * 0.8 - (x + 0.3) * 0.45;
    if (hx * hx / 0.13 + hy * hy / 0.05 < 1) return 0.85;
    if (Math.abs(x - 0.05) < th * 1.1 && y > -0.85 && y < 0.5) return 0.8;
    if (x > 0.05 && x < 0.6 && Math.abs(y - (-0.85 + (x - 0.05) * 0.9 + (x - 0.05) ** 2 * 0.6)) < th * 1.6) return 0.75;
    return 0;
  },
  video(x, y, th) {  // the screen of a video with its play triangle
    if (Math.abs(sdBox(x, y, 1, 0.7, 0.18)) < th) return 0.75;
    const tx = x + 0.15;
    if (tx > -0.25 && tx < 0.45 && Math.abs(y) < (0.45 - tx) * 0.62) return 0.85;
    return 0;
  },
  cap(x, y, th) {  // a graduation cap: the board, the base and the tassel
    if (Math.abs(x) + Math.abs(y + 0.25) * 2.4 < 1 && Math.abs(x) + Math.abs(y + 0.25) * 2.4 > 1 - th * 2.6) return 0.8;
    if (Math.abs(x) < 0.55 && y > 0.05 && y < 0.5 && (Math.abs(Math.abs(x) - 0.55) < th || Math.abs(y - 0.5) < th)) return 0.7;
    if (Math.abs(x - 0.8) < th && y > -0.2 && y < 0.45) return 0.65;
    if ((x - 0.8) ** 2 + (y - 0.55) ** 2 < 0.02) return 0.8;
    return 0;
  },
  agent(x, y, th) {  // the agent's head: face, eyes and antenna
    if (Math.abs(sdBox(x, y + 0.1, 0.85, 0.65, 0.3)) < th) return 0.75;
    if ((x + 0.35) ** 2 + (y + 0.05) ** 2 < 0.025 || (x - 0.35) ** 2 + (y + 0.05) ** 2 < 0.025) return 0.9;
    if (Math.abs(y - 0.3) < th * 0.9 && Math.abs(x) < 0.3) return 0.6;
    if (Math.abs(x) < th && y < -0.75 && y > -1.05) return 0.7;
    if (x * x + (y + 1.1) ** 2 < 0.02) return 0.8;
    return 0;
  },
  mic(x, y, th) {  // a microphone: capsule, mount and stand
    if (sdBox(x, y + 0.3, 0.32, 0.55, 0.32) < 0) return 0.8;
    const r = Math.hypot(x, y + 0.2);
    if (y > -0.2 && Math.abs(r - 0.6) < th) return 0.7;
    if (Math.abs(x) < th && y > 0.4 && y < 0.85) return 0.7;
    if (Math.abs(y - 0.88) < th && Math.abs(x) < 0.35) return 0.7;
    return 0;
  },
  subtitles(x, y, th) {  // a box with two subtitle lines
    if (Math.abs(sdBox(x, y, 1, 0.68, 0.16)) < th) return 0.75;
    if (Math.abs(y - 0.15) < th * 1.2 && x > -0.65 && x < 0.65 && Math.sin(x * 9) > -0.6) return 0.8;
    if (Math.abs(y - 0.4) < th * 1.2 && x > -0.4 && x < 0.4) return 0.8;
    return 0;
  },
  languages(x, y, th) {  // a globe: outline, meridian and parallels
    const r = Math.hypot(x, y);
    if (Math.abs(r - 0.9) < th) return 0.75;
    if (r < 0.9 && (Math.abs(Math.hypot(x / 0.42, y) - 0.9) < th * 1.6 || Math.abs(y) < th * 0.9 || Math.abs(Math.abs(y) - 0.45) < th * 0.9)) return 0.6;
    return 0;
  },
  chat(x, y, th) {  // a speech bubble with three dots
    if (Math.abs(sdBox(x, y + 0.1, 0.95, 0.6, 0.35)) < th) return 0.75;
    if (y > 0.45 && y < 0.95 && Math.abs(x + 0.45 - (y - 0.45) * 0.3) < th * 1.3) return 0.7;
    for (const dx of [-0.42, 0, 0.42]) if ((x - dx) ** 2 + (y + 0.1) ** 2 < 0.025) return 0.85;
    return 0;
  },
};
// type, u, v, size (in screen heights), main one; spread for any width (the scene is cropped to the center)
// type, position across (from -1, the visible left edge, to 1, the right one), height (0 top, 1 bottom), size (in screen
// heights) and whether it uses the theme color; spread by hand around the isotype, without a grid
const TRANSLAY_ICONS = [
  ["note", -0.62, 0.2, 0.085, 0], ["video", 0.6, 0.17, 0.09, 1], ["cap", -0.52, 0.82, 0.09, 0], ["agent", 0.58, 0.83, 0.09, 0],
  ["mic", -0.88, 0.5, 0.08, 1], ["subtitles", 0.9, 0.5, 0.085, 0], ["languages", -0.18, 0.1, 0.075, 0], ["chat", 0.2, 0.9, 0.08, 1],
  ["note", 0.9, 0.88, 0.07, 0], ["video", -0.92, 0.85, 0.075, 0], ["languages", 0.92, 0.12, 0.075, 1], ["cap", -0.92, 0.14, 0.075, 1],
];

// a fluffy little dog (poodle-like) in profile facing right, with its T-shirt, in its own coordinates (height ~1):
// it is all curly fur (irregular edges and curl texture), a big head with floppy ears, a short snout, short
// legs that move when it walks (step), a pompom tail (wag) and a head that tilts a little (tilt)
function fluff(x, y, cx, cy, rx, ry, seed) {  // a tuft of fur: an ellipse with a wavy edge like curls
  const dx = (x - cx) / rx, dy = (y - cy) / ry, a = Math.atan2(dy, dx);
  return Math.hypot(dx, dy) < 1 + 0.13 * Math.sin(a * 9 + seed) + 0.06 * Math.sin(a * 17 + seed * 2);
}
const curls = (x, y) => 0.62 + 0.3 * Math.sin(x * 23 + Math.sin(y * 19) * 2) * Math.sin(y * 21 + Math.sin(x * 17));  // curl texture
function dogAt(x, y, step, wag, tilt) {
  // the head (with ears, eye, nose and snout) tilts around the neck
  const px = 0.45, py = -0.3, c = Math.cos(tilt), s = Math.sin(tilt);
  const hx = px + (x - px) * c + (y - py) * s, hy = py - (x - px) * s + (y - py) * c;
  if ((hx - 0.93) ** 2 + (hy + 0.66) ** 2 < 0.0045) return [0, 0];                     // the eye, dark and round
  if ((hx - 1.27) ** 2 + (hy + 0.47) ** 2 < 0.007) return [1, 0];                      // the nose
  if (fluff(hx, hy, 1.12, -0.44, 0.17, 0.13, 3)) return [0.55 + 0.2 * curls(hx, hy), 0];  // the snout, with shorter fur
  if (fluff(hx, hy, 0.55, -0.2, 0.2, 0.42, 1)) return [0.9 * curls(hx * 1.3, hy), 0];       // the floppy, curly ear
  if (fluff(hx, hy, 0.78, -0.62, 0.44, 0.42, 5)) return [curls(hx, hy), 0];                 // the head, big and fluffy
  // the T-shirt: covers the chest and the back, with its sleeve
  const inShirt = fluff(x, y, 0.08, 0.02, 0.58, 0.42, 7);
  if (inShirt && x > -0.38) return [0.62 + 0.18 * Math.sin(y * 14 + x * 3), 2];
  if (fluff(x, y, 0.45, 0.28, 0.17, 0.2, 2) && y > 0.15) return [0.66, 2];               // the sleeve
  // the fluffy body (the rear part, without T-shirt) and the pompom tail
  if (fluff(x, y, -0.1, 0.05, 0.72, 0.46, 9)) return [curls(x, y), 0];
  if (fluff(x, y, -0.86, -0.32 + wag * 0.08, 0.2, 0.2, 4)) return [curls(x * 1.2, y), 0];
  // the legs: short and fluffy, they alternate when walking
  for (const [lx, ph] of [[-0.52, 0], [-0.28, Math.PI], [0.22, Math.PI], [0.46, 0]]) {
    const sw = Math.sin(step + ph) * 0.14;
    const fx = lx + sw, top = 0.3, bot = 0.92;
    const k = Math.max(0, Math.min(1, (y - top) / (bot - top)));
    const cxl = lx + (fx - lx) * k;
    if (y > top && y < bot + 0.04 && Math.abs(x - cxl) < 0.11 + 0.025 * Math.sin(y * 30 + lx * 9)) return [curls(x, y) * 0.95, 0];
  }
  return null;
}

// a kitten sitting facing front, white with tabby patches (on the head and a cheek) and a little spot on the nose,
// in its own coordinates (from -1, the tips of the ears, to 1, the floor): it blinks slowly (blink from 0 to 1), moves
// its tail (sway) and, when the toy squeaks, moves its ears (twitch)
const inTri = (x, y, ax, ay, bx, by, cx, cy) => {
  const d1 = (x - bx) * (ay - by) - (ax - bx) * (y - by), d2 = (x - cx) * (by - cy) - (bx - cx) * (y - cy), d3 = (x - ax) * (cy - ay) - (cx - ax) * (y - ay);
  return !((d1 < 0 || d2 < 0 || d3 < 0) && (d1 > 0 || d2 > 0 || d3 > 0));
};
function catAt(x, y, blink, sway, twitch, th, eyeX = 0.19) {
  const tabby = (a, b) => [0.6 + 0.32 * (Math.sin(a * 26 + Math.sin(b * 9) * 1.5) > 0.15 ? 1 : 0), 2];  // tabby: stripes
  // the face patches (as in the photo): a stripe above the right eye and the little spot over the small nose; the
  // rest, white
  const patch = (a, b) =>
    // the little cap: the tabby fur on top of the head, which comes down a bit more on the right side to above the eye
    (b < -0.53 + Math.max(0, a) * 0.22 && a > -0.3)
    // the little spot: a triangle that starts narrow at the small nose and opens upward between the eyes, on the
    // right side (it almost touches that eye), to a bit higher than the eyes
    || (b > -0.42 && b < -0.16 && a > -0.02 - (-0.16 - b) * 0.12 && a < 0.04 + (-0.16 - b) * 0.42);
  // the eyes: almond-shaped, with a dark edge, the iris in the theme color, a slit pupil and a glint on top
  for (const ex of [-eyeX, eyeX]) {
    const ry = 0.075 * (1 - blink) + 0.006;
    const q = ((x - ex) / 0.105) ** 2 + ((y + 0.32) / ry) ** 2;
    if (q < 1) {
      if (blink > 0.6) return [0.85, 0];                                          // closed: one line
      if (Math.abs(x - ex) < th * 0.5) return [0.04, 0];                          // the pupil: one exact column
      if (q > 0.72) return [0.98, 0];                                             // the edge of the eye
      if ((x - ex - 0.045) ** 2 + (y + 0.355) ** 2 < 0.0009) return [1, 0];      // the glint
      return [0.85, 1];                                                           // the iris
    }
  }
  // the little nose: pink, with its line down the middle, separated from the spot by an empty edge
  if (inTri(x, y, -0.08, -0.155, 0.08, -0.155, 0, -0.065)) return Math.abs(x) < th * 0.4 && y > -0.11 ? [0.4, 3] : [1, 3];
  if (inTri(x, y, -0.105, -0.17, 0.105, -0.17, 0, -0.045)) return [0, 0];
  // the muzzle: two white pads with the little dots the whiskers come out of, the "w" mouth and the chin
  for (const side of [-1, 1]) {
    const pdx = x - side * 0.1, pdy = y + 0.02;
    if ((pdx / 0.12) ** 2 + (pdy / 0.08) ** 2 < 1) {
      for (const [dx, dy] of [[0.0, -0.02], [0.05, 0.0], [0.02, 0.03]]) if ((pdx - side * dx) ** 2 + (pdy - dy) ** 2 < 0.0004) return [0.45, 0];
      return [0.86, 0];
    }
  }
  if (y > -0.05 && y < 0.01 && Math.abs(Math.abs(x) - 0.03 - Math.abs(y + 0.02) * 0.6) < th * 0.6 && Math.abs(x) < 0.07) return [0.4, 0];
  // whiskers: they come out of the cheeks, far from the nose and the muzzle, thin and faint
  for (const side of [-1, 1]) for (const [dy, ey] of [[-0.06, -0.12], [-0.01, 0.0]]) {
    if (segDist(x, y, side * 0.24, dy, side * 0.7, ey) < th * 0.3) return [0.18, 0];
  }
  // the ears: with a rounded tip, the pink inside with little hairs; they move a bit when they listen
  for (const side of [-1, 1]) {
    const tw = side * twitch * 0.06;
    if (inTri(x * side, y, 0.14, -0.58, 0.42, -0.42, 0.33 + tw, -0.82) && Math.hypot(x * side - 0.33 - tw, y + 0.8) > 0.02) {
      if (inTri(x * side, y, 0.2, -0.56, 0.37, -0.46, 0.31 + tw, -0.72)) return Math.sin(x * 60) > 0.6 ? [0.75, 0] : [0.5, 1];
      return side > 0 ? tabby(x, y) : [0.78, 0];
    }
  }
  // the head: round and a bit wider at the cheeks, with soft fur; the tabby patch where it goes
  if ((x / 0.5) ** 2 + ((y + 0.3) / 0.4) ** 2 < 1) {
    if (patch(x, y)) return tabby(x, y);
    return [0.72 + 0.06 * Math.sin(x * 34 + y * 22) * Math.sin(y * 18), 0];
  }
  // the sitting body (smaller than the head, like a kitten), the white chest, the little paws and the moving tail
  const wB = 0.26 + 0.16 * Math.max(0, Math.min(1, (y - 0.05) / 0.85));
  if (y > 0.05 && y < 0.95 && Math.abs(x) < wB) return x > 0.16 && y < 0.5 ? tabby(x, y) : [0.72 + 0.04 * Math.sin(y * 25 + x * 14), 0];
  for (const fx of [-0.12, 0.12]) if (((x - fx) / 0.1) ** 2 + ((y - 0.93) / 0.075) ** 2 < 1) return [0.82, 0];
  for (let i = 0; i < 14; i++) {  // the tail: comes out from behind and curves upward, moving
    const k = i / 13, tx = 0.36 + k * 0.36 + Math.sin(k * 3 + sway) * 0.08 * k, ty = 0.85 - k * 0.7 + Math.sin(k * 2 + sway) * 0.05;
    if (Math.hypot(x - tx, y - ty) < 0.07 - k * 0.02) return k > 0.6 ? tabby(x, y) : [0.72, 0];
  }
  return null;
}

const SEA_ROCKS = [[0.35, 0.78, 0.09, 0.1], [2.4, 0.8, 0.12, 0.08], [2.6, 0.75, 0.06, 0.12]];
const SEA_FISH = [[0.06, 0.38, 0.11, 1, 1], [0.05, 0.55, 0.07, -1, 0], [0.04, 0.3, 0.06, 1, 0], [0.035, 0.48, 0.055, 1, 0], [0.03, 0.62, 0.05, -1, 0]];
const KELP = Array.from({ length: 9 }, (_, s) => [0.15 + s * 0.36 + hash2(s, 1) * 0.1, 0.35 + hash2(s, 2) * 0.35]);
const WEBS = [[0.75, 0.45, 0.38, 14, 0.2], [2.7, 0.3, 0.3, 12, 1.1], [1.85, 0.82, 0.2, 10, 2.3]];
const HANGING = [[1.35, 0.42, 0.06, 0, 1], [2.15, 0.3, 0.045, 2.1, 0], [3.05, 0.62, 0.05, 4.2, 0]];
const JELLIES = [[0.6, 0.42, 0.16, 0], [1.75, 0.3, 0.22, 1.7], [2.75, 0.5, 0.13, 3.1]];

const SCENES = {
  // translay: the isotype (the logo's voice wave) big and speaking in the center and, scattered around all the
  // space, what Translay touches: a musical note, a video, a class, the agent, a microphone, subtitles,
  // languages, a conversation. They float slowly, each at its own pace. The default scene.
  translay(u, v, t, cell, A = ASPECT) {
    const cx = 1.6, cy = 0.5;
    let w = 0.03 + 0.025 * Math.sin(u * 2.3 + v * 4 + t * 0.25), k = 0;
    // the isotype: the five bars of the logo, big, in the theme color
    const BW = 0.085, GAP = 0.058, H = [0.44, 0.84, 0.6, 1, 0.44];
    if (Math.abs(u - cx) < 0.4 && Math.abs(v - cy) < 0.3) {
      const x0 = cx - (H.length * BW + (H.length - 1) * GAP) / 2 + BW / 2;
      for (let i = 0; i < H.length; i++) {
        const talk = 0.72 + 0.28 * Math.sin(t * 2.4 + i * 1.7) * Math.sin(t * 0.8 + i * 0.6);
        const h = 0.5 * H[i] * talk, bx = x0 + i * (BW + GAP);
        const dy = Math.max(0, Math.abs(v - cy) - h / 2);   // each bar is a capsule: a vertical segment with radius BW/2
        const d = Math.hypot(u - bx, dy);
        if (d < BW / 2) return [0.78 + 0.22 * (1 - d / (BW / 2)), 1];
      }
      return [w, 0];
    }
    // what surrounds it: each icon in its place (spread by hand, without a grid), floating
    const icons = perFrame(t, "iconos", () => TRANSLAY_ICONS.map(([, fx, py], n) => {
      const half = Math.min(A, ASPECT) / 2 - 0.12;  // visible half width, with margin
      return [cx + fx * half + Math.cos(t * 0.23 + n * 1.9) * 0.025, py + Math.sin(t * 0.31 + n * 2.7) * 0.03];
    }));
    for (let n = 0; n < TRANSLAY_ICONS.length; n++) {
      const [kind, , , size, hot] = TRANSLAY_ICONS[n];
      const lx = (u - icons[n][0]) / size, ly = (v - icons[n][1]) / size;
      if (Math.abs(lx) > 1.25 || Math.abs(ly) > 1.25) continue;
      const f = ICON_SHAPES[kind](lx, ly, (cell / size) * 0.75);
      if (f) return [f, hot ? 1 : 3];
    }
    return [w, k];
  },

  // seabed: light at the surface, fish, a school, seaweed, rocks, sand and bubbles
  seabed(u, v, t) {
    let w = 0, k = 0;
    if (v < 0.2) {
      const ca = Math.sin(u * 9 + t * 0.8 + Math.sin(v * 20 + t)) * Math.sin(u * 4 - t * 0.6 + v * 12);
      w = Math.max(0, ca) * 0.35 * (1 - v * 4) + (v < 0.04 ? 0.25 + 0.15 * Math.sin(u * 12 + t * 2) : 0);
    }
    w = Math.max(w, 0.04 + 0.04 * Math.sin(u * 3 + v * 5 + t * 0.3));
    const sand = 0.86 + Math.sin(u * 2.1) * 0.03 + Math.sin(u * 7) * 0.01;
    if (v > sand) return [0.3 + 0.2 * Math.sin(u * 40 + Math.sin(v * 30) * 2) * Math.sin(v * 60), 0];
    for (const r of SEA_ROCKS) {
      if (((u - r[0]) / r[2]) ** 2 + ((v - r[1]) / r[3]) ** 2 < 1 && v < sand + 0.02) w = Math.max(w, 0.5 + 0.25 * Math.sin(u * 50) * Math.sin(v * 40));
    }
    for (let s = 0; s < 9; s++) {
      const [bx, len] = KELP[s];
      if (Math.abs(u - bx) > 0.09) continue;  // far from this seaweed
      if (v > sand - len && v < sand) {
        const p = (sand - v) / len, off = Math.sin(v * 14 - t * 1.2 + s) * 0.04 * p;
        if (Math.abs(u - bx - off) < 0.012 + 0.008 * Math.sin(v * 40 + s)) { w = Math.max(w, 0.55 - p * 0.2); k = 2; }
        if (s % 3 === 0 && Math.abs(u - bx - off - 0.025 * Math.sin(v * 30 + s)) < 0.03 && Math.sin(v * 35 + s) > 0.7) w = Math.max(w, 0.5);
      }
    }
    const bubbles = perFrame(t, "burbujas", () => Array.from({ length: 6 }, (_, b) =>
      [0.5 + b * 0.5 + Math.sin(t * 1.5 + b) * 0.02, 1 - fract(t * 0.08 + hash2(b, 3))]));
    for (let b = 0; b < 6; b++) {
      const [bx, by] = bubbles[b];
      if (Math.abs(u - bx) > 0.02 || Math.abs(v - by) > 0.02) continue;
      const dd = Math.hypot(u - bx, v - by);
      if (dd < 0.018 && dd > 0.008) w = Math.max(w, 0.7);
    }
    const fish = perFrame(t, "peces", () => SEA_FISH.map((p, i) => {
      const run = (t * p[0] + hash2(i, 5) * 3.4) % 3.9;
      return [p[3] > 0 ? run - 0.35 : 3.55 - run, p[1] + Math.sin(t * 0.7 + i) * 0.02, p[2] * 2, p[3], p[4]];
    }).concat(Array.from({ length: 7 }, (_, s) => [((t * 0.05 + 0.6) % 3.9) - 0.3 + (s % 3) * 0.07,
      0.2 + Math.floor(s / 3) * 0.05 + Math.sin(t + s) * 0.01, 0.035, 1, -1])));
    for (let i = 0; i < fish.length; i++) {
      const [fx, fy, fs, dir, hot] = fish[i];
      const f = fishAt(u, v, fx, fy, fs, dir, hot < 0 ? t + i : t);
      if (f !== null) { if (hot < 0) { w = Math.max(w, f * 0.8); k = 0; } else { w = f; k = hot && f > 0.3 ? 1 : 0; } }
    }
    return [w, k];
  },

  // sunset: a striped sun sinking, halo, clouds, seagulls, waves in perspective and the reflection
  sunset(u, v, t) {
    const hz = 0.56, sx = 1.6, sy = hz + 0.02, R = 0.3;
    let w = 0, k = 0;
    if (v < hz) {
      const d = Math.hypot(u - sx, v - sy);
      w = 0.05 + (v / hz) * 0.18;
      if (d < R) {
        const band = (v - (sy - R)) / R;
        const gap = v > sy - R * 0.55 && fract((v - sy) * 28 + t * 0.15) < (band - 0.45) * 0.55;
        if (!gap) { w = 0.95 - d * 0.6; k = 1; } else w = 0.12;
      } else if (d < R + 0.12) { w = Math.max(w, 0.35 * (1 - (d - R) / 0.12)); k = 2; }
      const cl = Math.sin(u * 2 + t * 0.05) * 0.5 + Math.sin(u * 5.3 - t * 0.07) * 0.3;
      for (let q = 0; q < 3; q++) {
        const cyv = 0.18 + q * 0.11 + Math.sin(u * 1.3 + q) * 0.02;
        const thick = 0.015 + 0.02 * Math.max(0, Math.sin(u * 1.7 + q * 2 + t * 0.03));
        if (Math.abs(v - cyv) < thick && cl + q * 0.2 > -0.1) { w = Math.max(w, 0.4 + 0.25 * Math.sin(u * 30)); k = Math.abs(u - sx) < 0.8 ? 2 : 0; }
      }
      for (let b = 0; b < 3; b++) {
        const bx = ((t * 0.06 + b * 0.9) % 4) - 0.4, by = 0.12 + b * 0.07 + Math.sin(t + b) * 0.01;
        const dx = u - bx, dy = v - by;
        if (Math.abs(dx) < 0.04 && Math.abs(dy + Math.abs(dx) * 0.6 * (1 + 0.4 * Math.sin(t * 6 + b))) < 0.008) { w = 0.8; k = 0; }
      }
      return [w, k];
    }
    const p = (v - hz) / (1 - hz);
    const lines = Math.sin((1 / (p + 0.08)) * 6 - t * 1.2) * 0.5 + 0.5;
    w = 0.08 + lines * 0.25 * (1 - p * 0.4);
    if (Math.abs(u - sx) < 0.12 + p * 0.55) {
      const g = fract(Math.sin(Math.floor((u - sx) / 0.03) * 12.9 + Math.floor(1 / (p + 0.05) * 3)) * 400 + t * 1.5);
      if (g > 0.45 && lines > 0.3) { w = 0.6 + g * 0.4; k = 1; }
    }
    if (v < hz + 0.012) w = Math.max(w, 0.45);
    return [w, k];
  },

  // spiders: cobwebs with dew, spiders hanging from their thread going up and down, one walking on the cobweb
  "spiders"(u, v, t, cell) {
    let w = 0.03 + 0.03 * Math.sin(u * 2 + v * 3 + t * 0.2), k = 0;
    if (v < 0.035 + Math.sin(u * 3) * 0.01) return [0.45 + 0.15 * Math.sin(u * 40), 0];  // the top branch
    for (let q = 0; q < WEBS.length; q++) {
      const [cx, cy, R, N, seed] = WEBS[q];
      if (Math.abs(u - cx) > R || Math.abs(v - cy) > R) continue;  // far from this cobweb
      const r = webAt(u, v, cx, cy, R, N, t, seed, cell);
      if (r && r[0] > w) { w = r[0]; k = r[1]; }
    }
    // the hanging ones: the thread from the branch and the spider going up and down
    const hang = perFrame(t, "hanging", () => HANGING.map(([x, base, , ph]) => [x + Math.sin(t * 0.7 + ph) * 0.01, base + Math.sin(t * 0.5 + ph) * 0.12]));
    for (let q = 0; q < HANGING.length; q++) {
      const [, , s, ph, hot] = HANGING[q], [sx, y] = hang[q];
      if (Math.abs(u - sx) > s * 2.7) continue;  // far from this spider and its thread
      if (v < y - s * 0.4 && Math.abs(u - sx) < cell * 0.45) w = Math.max(w, 0.35);
      const f = spiderAt(u, v, sx, y, s, t * 3 + ph, cell);
      if (f !== null) { w = f; k = hot && f > 0.5 ? 1 : 0; }
    }
    // the walking one: goes around the big cobweb
    const ang = t * 0.12, cx = 0.75 + Math.cos(ang) * 0.24, cy = 0.45 + Math.sin(ang) * 0.24;
    const f = spiderAt(u, v, cx, cy, 0.045, t * 9, cell);
    if (f !== null) { w = f; k = 0; }
    return [w, k];
  },

  // spiders and dog: the spider scene and, below, a little dog that walks; halfway a toy squeaks, it
  // stops, tilts its head to listen and keeps walking. A sitting kitten watches, blinks and moves its ears. In a loop.
  "spiders and dog"(u, v, t, cell, A = ASPECT) {
    const left = Math.max(0, (ASPECT - A) / 2), right = left + Math.min(A, ASPECT);  // what is visible across
    const mid = (left + right) / 2, ground = 0.93, size = 0.17;
    const T = 18, p = fract(t / T);
    // the path: enters from the left, stops halfway (0.4–0.62) and leaves on the right
    const walkIn = Math.min(1, p / 0.4), walkOut = Math.max(0, (p - 0.62) / 0.38);
    const x = p < 0.62 ? left - 0.4 + (mid - 0.25 - left + 0.4) * walkIn : mid - 0.25 + (right + 0.4 - mid + 0.25) * walkOut;
    const walking = p < 0.4 || p > 0.62;
    const ease = (a, b) => { const k = Math.max(0, Math.min(1, (p - a) / (b - a))); return k * k * (3 - 2 * k); };
    const tilt = -0.42 * (ease(0.43, 0.47) - ease(0.56, 0.6));  // the head: tilts, listens and comes back
    const step = walking ? t * 7 : 0;
    const wag = Math.sin(t * (walking ? 6 : 11));
    // the toy: a ball on the floor, further ahead; when it squeaks, its waves
    const toyX = mid + 0.28;
    if ((u - toyX) ** 2 + (v - ground + 0.035) ** 2 < 0.035 ** 2) return [0.9, 1];
    if (p > 0.4 && p < 0.52) {
      const r = Math.hypot(u - toyX, v - ground + 0.035), q = (p - 0.4) / 0.12;
      for (const R of [0.06, 0.09, 0.12]) if (Math.abs(r - R - q * 0.03) < cell * 0.7 && v < ground - 0.02 && u > toyX - 0.05) return [0.65 * (1 - q), 1];
    }
    // the little dog
    const lx = (u - x) / size, ly = (v - (ground - size * 0.96)) / size;
    if (lx > -1.2 && lx < 1.45 && ly > -1.15 && ly < 1.0) {
      const d = dogAt(lx, ly, step, wag, tilt);
      if (d) return d;
    }
    // the kitten: sitting on the other side of the toy, blinks slowly, moves its tail and its ears when it squeaks
    // the kitten is aligned to the character grid and its eyes to a whole number of columns from the center: that way
    // both eyes fall the same on the cells and the pupil looks identical in both
    const gcols = Math.ceil(A / cell), gstep = A / gcols, u0g = Math.max(0, (ASPECT - A) / 2);
    const csize = 0.2, catX = u0g + Math.round((mid + 0.62 - u0g) / gstep) * gstep;
    const eyeX = Math.max(1, Math.round(0.19 * csize / gstep)) * gstep / csize;
    const cx2 = (u - catX) / csize, cy2 = (v - (ground - csize)) / csize;
    if (cx2 > -0.85 && cx2 < 0.95 && cy2 > -1.05 && cy2 < 1.0) {
      const blink = Math.max(0, 1 - Math.abs(fract(t / 5.5) - 0.5) * 18);   // a slow blink every 5.5 s
      const twitch = p > 0.4 && p < 0.5 ? Math.sin((p - 0.4) * 120) : 0;
      const c = catAt(cx2, cy2, blink, t * 1.3, twitch, gstep / csize, eyeX);
      if (c) return c;
    }
    if (Math.abs(v - ground) < 0.006 && Math.sin(u * 60) > 0) return [0.3, 0];  // the floor
    return SCENES["spiders"](u, v, t, cell);
  },

  // jellyfish: a pulsing bell with ribs, wavy arms, tentacles, light rays and particles
  jellyfish(u, v, t, cell) {
    let w = 0.03 + v * 0.04, k = 0;
    const ray = Math.max(0, Math.sin((u + v * 0.6) * 5 + t * 0.15)) * Math.max(0, Math.sin((u + v * 0.6) * 1.3 - t * 0.05));
    w += ray * 0.18 * (1 - v);
    if (hash2(Math.floor(u * 60), Math.floor((v + t * 0.01) * 30)) > 0.985) w = Math.max(w, 0.4);
    for (let i = 0; i < JELLIES.length; i++) {
      const J = JELLIES[i];
      if (Math.abs(u - J[0]) > J[2] * 1.5 || v < J[1] - J[2] || v > J[1] + J[2] * 4.6) continue;  // far from this jellyfish
      const pulse = Math.sin(t * 1.6 + J[3]);
      const s = J[2], cx = J[0] + Math.sin(t * 0.3 + i) * 0.04, cy = J[1] - pulse * 0.015 + Math.sin(t * 0.4 + i) * 0.03;
      const rw = s * (1 - pulse * 0.08), rh = s * 0.62 * (1 + pulse * 0.06);
      const dx = u - cx, dy = v - cy;
      const rim = 0.012 * Math.sin(dx / rw * 18) + 0.02;
      const e = (dx * dx) / (rw * rw) + (dy * dy) / (rh * rh);
      if (dy < rim && e < 1) {
        const merid = Math.abs(Math.sin(Math.atan2(dy, dx) * 7)) < 0.25 ? 0.25 : 0;
        return [Math.max(w, 0.5 + merid + (e > 0.8 ? 0.3 : 0) - (dy > -rh * 0.3 && e < 0.5 ? 0.15 : 0)), 1];
      }
      const yy = dy - rim;
      for (let a = -1; a <= 1; a++) {
        const L = s * 2.1;
        if (yy > 0 && yy < L) {
          const q = yy / L, off = a * rw * 0.18 + Math.sin(yy * 22 - t * 2.2 + a) * 0.03 * q;
          if (Math.abs(dx - off) < s * 0.08 * (1 - q * 0.7)) { w = Math.max(w, 0.7 - q * 0.35 + 0.15 * Math.sin(yy * 60)); k = 3; }
        }
      }
      for (let n = 0; n < 9; n++) {
        const L = s * (2.6 + hash2(n, i) * 1.4), bx = -rw * 0.9 + n * rw * 1.8 / 8;
        if (yy > 0 && yy < L) {
          const q = yy / L, off = bx * (1 - q * 0.2) + Math.sin(yy * 16 - t * 2.6 + n * 1.3) * 0.045 * q;
          if (Math.abs(dx - off) < cell * 0.55 + 0.002) { w = Math.max(w, 0.55 - q * 0.45); k = w > 0.3 ? 3 : k; }
        }
      }
    }
    return [w, k];
  },
};

// ── The journey: from the logo to the Moon, from the Moon to the Earth, through the clouds to the sunset and, under the sea,
// from the reef to the shipwreck at the bottom. Each stop is a scene on its own (one more background in Settings) and
// "journey" chains them: each one rises from below, like water coming closer, with its line in the accent color. The
// documentation's home page makes the same trip with the scroll (journeyAt).
const JOURNEY = [["translay", 0], ["moon", 0.06], ["earth", 0.13], ["clouds", 0.21], ["sunset", 0.28], ["seabed", 0.36],
  ["reef", 0.46], ["whale", 0.55], ["jellyfish", 0.64], ["abyss", 0.73], ["shipwreck", 0.84]];
const JOURNEY_STAGE_S = 40, JOURNEY_WIPE_S = 5;  // in "journey", seconds at each stop and how long the next one takes to rise
const sclamp = (x) => Math.max(0, Math.min(1, x));
// how far along inside the stop (0 on arriving, 1 on leaving); null when the scene is shown alone
let sceneLocal = null;

// draws stop i of the journey, with the next one rising from below when q > 0
function journeyDraw(i, local, q, u, v, t, cell, A) {
  const draw = (n, l) => { sceneLocal = l; const r = SCENES[JOURNEY[n][0]](u, v, t, cell, A); sceneLocal = null; return r; };
  if (q <= 0) return draw(i, local);
  const line = 1.04 - q * 1.12 + 0.025 * Math.sin(u * 5 + t * 0.9) + 0.012 * Math.sin(u * 13 - t * 1.3);
  if (Math.abs(v - line) < cell * 0.9) return [0.85, 1];
  return v > line ? draw((i + 1) % JOURNEY.length, 0) : draw(i, local);
}
// the journey according to how far you have scrolled down (0 to 1): the documentation's home page moves it with the scroll
function journeyAt(depth, u, v, t, cell, A) {
  let i = 0;
  while (i < JOURNEY.length - 1 && depth >= JOURNEY[i + 1][1]) i++;
  const next = JOURNEY[i + 1];
  if (!next) return journeyDraw(i, sclamp((depth - JOURNEY[i][1]) / (1 - JOURNEY[i][1])), 0, u, v, t, cell, A);
  const local = sclamp((depth - JOURNEY[i][1]) / (next[1] - JOURNEY[i][1]));
  return journeyDraw(i, local, sclamp((depth - (next[1] - 0.05)) / 0.05), u, v, t, cell, A);
}

// the starry sky: few, still stars that twinkle; `fade` turns them off on approaching the Earth
function starsAt(u, v, t, fade = 1) {
  const h = hash2(Math.floor(u * 70), Math.floor(v * 40));
  return h > 0.982 ? [(0.2 + 0.4 * (0.5 + 0.5 * Math.sin(t * 1.7 + h * 90))) * fade, h > 0.997 ? 1 : 0] : [0, 0];
}
// the Moon: a disc with its lit side, craters with a light rim and a thin halo in the accent color
function moonAt(u, v, cx, cy, R) {
  const dx = u - cx, dy = v - cy, d = Math.hypot(dx, dy);
  if (d > R * 1.06) return null;
  if (d > R) return [0.55 * (1 - (d - R) / (R * 0.06)), 1];
  let w = 0.2 + sclamp(0.55 + ((dx * 0.7 - dy * 0.5) / R) * 0.55) * 0.65;
  for (const [ox, oy, cr] of [[-0.3, -0.2, 0.18], [0.25, 0.3, 0.14], [0.4, -0.35, 0.09], [-0.1, 0.45, 0.1], [-0.45, 0.25, 0.07]]) {
    const cd = Math.hypot(dx - ox * R, dy - oy * R) / (cr * R);
    if (cd < 1) w = cd > 0.78 ? Math.min(1, w + 0.2) : w * 0.62;
  }
  return [sclamp(w + 0.04 * Math.sin(u * 90) * Math.sin(v * 80)), 0];
}
// a rotated ellipse: < 1 inside
function rotEll(x, y, cx, cy, rx, ry, a) {
  const dx = x - cx, dy = y - cy, c = Math.cos(a), s = Math.sin(a);
  const X = (dx * c + dy * s) / rx, Y = (-dx * s + dy * c) / ry;
  return X * X + Y * Y;
}
// the continents, as simple longitude and latitude outlines; turned once into a map with 2° per cell
const CONTINENTS = [
  [-168,66,-160,71,-140,70,-125,72,-95,72,-80,74,-62,66,-56,52,-66,45,-76,35,-81,31,-80,25,-84,30,-90,29,-97,26,-97,20,-90,21,-87,15,-83,9,-78,8,-86,12,-92,15,-105,20,-110,24,-115,30,-118,34,-124,40,-124,48,-132,55,-140,59,-152,58,-165,54,-160,60,-166,62],
  [-55,60,-44,60,-20,70,-18,80,-35,83,-60,82,-72,78,-58,75,-52,68],
  [-80,9,-72,12,-62,10,-50,0,-35,-6,-39,-14,-41,-22,-48,-26,-53,-34,-58,-38,-65,-42,-68,-52,-74,-52,-73,-42,-71,-30,-70,-18,-76,-14,-81,-5,-80,1],
  [-10,36,-9,43,-1,44,-4,48,2,51,8,54,10,58,5,62,15,69,28,71,40,67,60,69,70,73,80,73,100,77,115,74,140,72,160,70,180,68,180,65,170,60,160,55,156,51,142,53,140,46,130,42,127,35,122,30,120,22,108,20,106,10,100,13,103,1,98,8,97,17,92,22,88,22,80,15,77,8,72,20,67,24,57,26,56,24,59,22,52,16,43,13,35,28,35,33,36,36,27,37,26,40,23,36,20,40,13,45,18,40,15,38,8,44,3,43,-5,36],
  [-17,21,-17,14,-12,8,-5,5,8,4,9,-1,12,-6,13,-12,12,-18,15,-27,18,-34,26,-34,33,-28,35,-22,40,-15,40,-10,43,0,51,11,43,12,37,20,33,31,20,31,10,37,-6,36,-10,30],
  [44,-25,47,-25,50,-15,49,-12,44,-17],
  [114,-22,122,-18,130,-12,137,-12,142,-11,146,-19,153,-27,150,-37,141,-38,135,-34,129,-32,115,-35,113,-26],
  [109,1,117,7,119,-2,114,-4,110,-2], [95,5,106,-6,101,-3], [131,-1,141,-3,150,-10,141,-9,134,-4],
  [130,31,135,34,141,36,142,41,140,40,132,34], [-5,50,1,51,-2,56,-3,58,-6,57,-5,54], [-24,64,-14,64,-14,66,-22,66],
];
let landMap = null;
function isLand(lon, lat) {
  if (!landMap) {
    landMap = new Uint8Array(180 * 90);
    for (let r = 0; r < 90; r++) for (let c = 0; c < 180; c++) {
      const x = -179 + c * 2, y = 89 - r * 2;
      let inside = y < -70;  // Antarctica
      for (const P of CONTINENTS) {
        let hit = false;
        for (let i = 0, j = P.length - 2; i < P.length; j = i, i += 2) {
          if ((P[i + 1] > y) !== (P[j + 1] > y) && x < ((P[j] - P[i]) * (y - P[i + 1])) / (P[j + 1] - P[i + 1]) + P[i]) hit = !hit;
        }
        if (hit) { inside = true; break; }
      }
      landMap[r * 180 + c] = inside ? 1 : 0;
    }
  }
  const c = Math.floor((((lon + 180) % 360) + 360) % 360 / 2), r = Math.min(89, Math.max(0, Math.floor((90 - lat) / 2)));
  return landMap[r * 180 + c] === 1;
}
// background water with light rays from the surface (fainter the deeper)
function waterAt(u, v, t, light) {
  const ray = Math.max(0, Math.sin((u + v * 0.5) * 4 + t * 0.12)) * Math.max(0, Math.sin((u + v * 0.5) * 1.1 - t * 0.04));
  return 0.03 + 0.03 * Math.sin(u * 3 + v * 5 + t * 0.3) + ray * light * (1 - v);
}
// a sea turtle seen from above: shell with plates, head, paddling flippers and tail
function turtleAt(u, v, cx, cy, s, t) {
  const x = (u - cx) / s, y = (v - cy) / s;
  if (Math.abs(x) > 1.6 || Math.abs(y) > 1.3) return null;
  const flap = Math.sin(t * 1.6);
  const e = x * x + (y * y) / 0.5;
  if (e < 1) {
    if (e > 0.82) return [0.8, 3];
    const seam = Math.abs(Math.sin(x * 4.5 + Math.sin(y * 5))) < 0.16 || Math.abs(Math.sin(y * 6.5)) < 0.13;
    return seam ? [0.3, 0] : [0.5 + 0.25 * (1 - e), 3];
  }
  if (Math.hypot(x - 1.03, y + 0.07) < 0.06) return [0.08, 0];  // the eye
  if (Math.hypot(x - 1.15, y) < 0.27) return [0.62, 0];
  if (rotEll(x, y, 0.4, 0.62, 0.6, 0.16, 0.6 + flap * 0.35) < 1) return [0.55, 0];
  if (rotEll(x, y, 0.4, -0.62, 0.6, 0.16, -0.6 - flap * 0.35) < 1) return [0.5, 0];
  if (rotEll(x, y, -0.85, 0.42, 0.3, 0.12, -0.5 - flap * 0.15) < 1) return [0.45, 0];
  if (rotEll(x, y, -0.85, -0.42, 0.3, 0.12, 0.5 + flap * 0.15) < 1) return [0.45, 0];
  if (rotEll(x, y, -1.08, 0, 0.18, 0.06, 0) < 1) return [0.4, 0];
  return null;
}
// school of small fish crossing (those of web/js › fishAt), in different colors
function smallFishAt(u, v, t, key, n, top, gap) {
  const fish = perFrame(t, key, () => Array.from({ length: n }, (_, i) => {
    const dir = i % 2 ? -1 : 1, run = (t * (0.05 + (i % 3) * 0.012) + hash2(i, 4) * 3.5) % 3.9;
    return [dir > 0 ? run - 0.35 : 3.55 - run, top + i * gap + Math.sin(t * 0.7 + i) * 0.02, 0.035 + 0.012 * (i % 3), dir];
  }));
  for (let i = 0; i < fish.length; i++) {
    const [fx, fy, fs, dir] = fish[i];
    const f = fishAt(u, v, fx, fy, fs, dir, t + i);
    if (f !== null) return [f, i % 3 === 0 ? 2 : i % 3 === 1 ? 3 : 0];
  }
  return null;
}

Object.assign(SCENES, {
  // the Translay icons orbiting around the Moon: tilted ellipses, each at its own pace; behind the Moon
  // they are not seen and in front they look a bit bigger
  moon(u, v, t, cell, A = ASPECT) {
    const cx = 1.6, cy = 0.5, R = Math.min(0.34, A * 0.3), k = R / 0.34;  // on a narrow screen, everything to scale
    const icons = perFrame(t, "orbitas", () => TRANSLAY_ICONS.map(([, , , size], n) => {
      const rx = (0.52 + (n % 4) * 0.17) * k, ry = rx * (0.22 + (n % 3) * 0.06), tilt = ((n % 5) - 2) * 0.12;
      const a = t * (0.16 + (n % 4) * 0.03) + n * 0.53;
      const ox = Math.cos(a) * rx, oy = Math.sin(a) * ry;
      return [cx + ox * Math.cos(tilt) - oy * Math.sin(tilt), cy + ox * Math.sin(tilt) + oy * Math.cos(tilt),
        size * 0.8 * Math.max(0.7, k) * (0.82 + 0.3 * Math.sin(a)), Math.sin(a) < 0];
    }));
    const m = moonAt(u, v, cx, cy, R);
    for (let n = 0; n < icons.length; n++) {
      const [x, y, size, behind] = icons[n];
      if (behind && m) continue;  // behind the Moon
      const lx = (u - x) / size, ly = (v - y) / size;
      if (Math.abs(lx) > 1.25 || Math.abs(ly) > 1.25) continue;
      const f = ICON_SHAPES[TRANSLAY_ICONS[n][0]](lx, ly, (cell / size) * 0.75);
      if (f) return [f * (behind ? 0.55 : 1), TRANSLAY_ICONS[n][4] ? 1 : 3];
    }
    return m || starsAt(u, v, t);
  },

  // the rotating Earth, with its continents, clouds, poles and the atmosphere in the accent color; in the journey it grows
  // until it fills the background (you descend toward it), alone it slowly comes closer and moves away; the Moon stays
  earth(u, v, t, cell, A = ASPECT) {
    const p = sceneLocal ?? 0.22 + 0.18 * Math.sin(t * 0.03);
    const R = Math.min(0.36, A * 0.32) + p * p * 1.5, cx = 1.6, cy = 0.6 + p * p * 1.75;
    const dx = (u - cx) / R, dy = (v - cy) / R, d2 = dx * dx + dy * dy;
    if (d2 < 1) {
      const z = Math.sqrt(1 - d2), tilt = 0.38;
      const y = -dy * Math.cos(tilt) + z * Math.sin(tilt), zz = z * Math.cos(tilt) + dy * Math.sin(tilt);
      const lat = Math.asin(y) * 57.3, lon = Math.atan2(dx, zz) * 57.3 + t * 6 - 40;
      const light = sclamp(0.35 + 0.75 * (-dx * 0.5 - dy * 0.3 + z * 0.8));  // the sun from the front, top left
      const cloud = Math.sin(lon * 0.09 + t * 0.1 + Math.sin(lat * 0.11) * 2.2) * Math.sin(lat * 0.16 + lon * 0.03) > 0.72;
      if (cloud) return [sclamp(0.2 + 0.45 * light), 0];
      if (Math.abs(lat) > 72) return [sclamp(0.25 + 0.6 * light), 0];  // the polar ice
      return isLand(lon, lat) ? [sclamp(0.3 + 0.7 * light), 2] : [sclamp(0.03 + 0.09 * light), 3];
    }
    const d = Math.sqrt(d2);
    if (d < 1 + 0.025 / R) return [0.75 * (1 - ((d - 1) * R) / 0.025), 1];  // the atmosphere
    const m = moonAt(u, v, 1.6 + Math.min(A / 2 - 0.2, 1.1), 0.25 - p * 0.3, Math.min(0.14, A * 0.12) * (1 - p * 0.6));
    return m || starsAt(u, v, t, 1 - p * 0.8);
  },

  // among the clouds: cumulus (round lumps on a flat base, lighter on top) in three layers sliding at
  // different speeds and rising, as when descending; the front ones, bigger and faster; a flock passes by
  clouds(u, v, t, cell, A = ASPECT) {
    const k = Math.min(1, A / 1.6), climb = sceneLocal ?? fract(t * 0.004) * 3;
    for (let L = 0; L < 3; L++) {  // front to back: the first one it touches covers the rest
      const s = (0.4 + (2 - L) * 0.22) * k, rise = climb * (0.5 + (2 - L) * 0.45);
      for (let n = 0; n < 5; n++) {
        const span = ASPECT + 1.2;
        const cx = ((hash2(n, L * 7) * span + t * (0.012 + (2 - L) * 0.01)) % span) - 0.6;
        const y0 = 0.25 + hash2(L, n * 3) * 0.9 + L * 0.12 + (L === 2 ? 0 : 0.3) - rise;
        const cy = (((y0 + 0.3) % 1.9) + 1.9) % 1.9 - 0.1;  // those leaving at the top come back from the bottom
        const x = (u - cx) / s, y = (v - cy) / s;
        if (y > 0.02 || Math.abs(x) > 0.75) continue;  // the flat base
        let w = 0;
        for (let b = 0; b < 5; b++) {
          const bx = -0.48 + b * 0.24, r = 0.16 + 0.1 * Math.sin(b * 2.1 + n) + (b === 2 ? 0.08 : 0);
          const d = Math.hypot(x - bx, y + r * 0.45) / r;
          if (d < 1) w = Math.max(w, 0.35 + 0.5 * sclamp(-(y + r * 0.45) / r + 0.3) + 0.15 * (1 - d));
        }
        if (w) return [sclamp(w * 0.85 * (1 - L * 0.22)), 0];
      }
    }
    for (let b = 0; b < 5; b++) {  // the flock: birds in a V flapping
      const bx = ((t * 0.03 + b * 0.07) % (ASPECT + 0.8)) - 0.4, by = 0.22 + Math.abs(b - 2) * 0.03;
      const x = (u - bx) / 0.025, y = (v - by) / 0.025, wing = Math.sin(t * 5 + b) * 0.35;
      if (Math.abs(x) < 1 && Math.abs(y - (Math.abs(x) * (0.5 + wing) - 0.3)) < 0.22) return [0.6, 1];
    }
    return [0.03 + 0.02 * Math.sin(u * 4 + t * 0.2), 0];
  },

  // coral reef: brain corals, branching ones and sea fans on the sand, colorful fish and a turtle
  reef(u, v, t, cell, A = ASPECT) {
    let w = waterAt(u, v, t, 0.14), k = 0;
    const sand = 0.9 + 0.02 * Math.sin(u * 2.3) + 0.01 * Math.sin(u * 9);
    if (v > sand) return [0.28 + 0.18 * Math.sin(u * 40 + Math.sin(v * 30) * 2) * Math.sin(v * 60), 0];
    const ts = 0.1 * Math.min(1, 0.4 + A / 1.6);
    const vis = Math.min(A, ASPECT), left = (ASPECT - vis) / 2;  // the turtle crosses only what is visible
    const turtle = turtleAt(u, v, left - ts * 1.6 + ((t * 0.045 + 0.5) % (vis + ts * 3.2)), 0.34 + 0.03 * Math.sin(t * 0.5), ts, t);
    if (turtle) return turtle;
    const fish = smallFishAt(u, v, t, "reef-fish", 7, 0.46, 0.055);
    if (fish) return fish;
    for (let c = 0; c < 14; c++) {
      const bx = 0.12 + c * 0.23 + hash2(c, 9) * 0.06;
      if (Math.abs(u - bx) > 0.24) continue;  // far from this coral
      const base = 0.9 + 0.02 * Math.sin(bx * 2.3) + 0.01 * Math.sin(bx * 9) + 0.01;
      const kind = c % 3;
      if (kind === 0) {  // brain: a dome with grooves
        const dx = (u - bx) / 0.13, dy = (v - base) / 0.1;
        if (dy < 0 && dx * dx + dy * dy < 1) {
          const m = Math.sin(dx * 9 + Math.sin(dy * 8) * 1.6) * Math.sin(dy * 11);
          return [0.45 + (Math.abs(m) < 0.3 ? 0.35 : 0), 2];
        }
      } else if (kind === 1) {  // branching, with light tips, swaying
        for (let b = 0; b < 5; b++) {
          const ang = -Math.PI / 2 + (b - 2) * 0.32 + Math.sin(t * 0.6 + c + b) * 0.04, len = 0.22 + 0.07 * hash2(b, c);
          const ex = bx + Math.cos(ang) * len, ey = base + Math.sin(ang) * len;
          if (Math.hypot(u - ex, v - ey) < 0.018) return [0.85, 1];
          if (segDist(u, v, bx, base, ex, ey) < 0.013) return [0.6, 1];
          const mx = bx + Math.cos(ang) * len * 0.55, my = base + Math.sin(ang) * len * 0.55, a2 = ang + (b % 2 ? 0.5 : -0.5);
          if (segDist(u, v, mx, my, mx + Math.cos(a2) * len * 0.35, my + Math.sin(a2) * len * 0.35) < 0.01) return [0.55, 1];
        }
      } else {  // sea fan: a waving semicircular net
        const dx = u - bx, dy = v - base, r = Math.hypot(dx, dy), R = 0.2;
        if (dy < 0 && r < R) {
          const a = Math.atan2(dy, dx) + Math.sin(t * 0.7 + c) * 0.05 * (r / R);
          if (Math.abs(Math.sin(a * 16)) < 0.25 || Math.abs(Math.sin(r * 60)) < 0.2) return [0.5 + 0.2 * (1 - r / R), 3];
          w = Math.max(w, 0.1);
        }
      }
    }
    const bub = perFrame(t, "reef-bubbles", () => Array.from({ length: 5 }, (_, b) =>
      [0.4 + b * 0.62 + Math.sin(t * 1.5 + b) * 0.02, 1 - fract(t * 0.07 + hash2(b, 6))]));
    for (const [bx, by] of bub) {
      const dd = Math.hypot(u - bx, v - by);
      if (dd < 0.016 && dd > 0.007) { w = Math.max(w, 0.65); k = 0; }
    }
    return [w, k];
  },

  // open sea: a huge whale crossing slowly (grooves on the belly, paddling flipper, undulating tail),
  // among plankton and light rays
  whale(u, v, t, cell, A = ASPECT) {
    let w = waterAt(u, v, t, 0.12) + v * 0.02;
    if (hash2(Math.floor(u * 80), Math.floor((v - t * 0.004) * 45)) > 0.988) return [0.35, 3];  // plankton
    // crosses only what is visible (on a narrow screen it doesn't take long to come back)
    const vis = Math.min(A, ASPECT), left = (ASPECT - vis) / 2;
    const L = Math.min(1, 0.35 + A * 0.4), span = vis + L * 1.25 + 0.3;
    const wx = left + vis + 0.1 - ((t * 0.035 + 0.6) % span), wy = 0.5 + 0.03 * Math.sin(t * 0.2);
    const p = (u - wx) / L;
    if (p > -0.02 && p < 1.2) {
      const y = (v - wy) / L - 0.03 * Math.sin(p * 3.5 - t * 0.9) * p * p;
      const h = p < 0.3 ? 0.13 * Math.sqrt(Math.max(0, 1 - ((0.3 - p) / 0.3) ** 2)) : 0.13 * Math.max(0, 1 - (p - 0.3) / 0.7) ** 1.3 + 0.008;
      if (p < 1 && Math.abs(y) < h) {
        if (Math.hypot(p - 0.16, y + 0.015) < 0.012) return [0.06, 0];  // the eye
        if (p < 0.22 && Math.abs(y - 0.035) < 0.006) return [0.18, 0];  // the mouth
        if (y > h * 0.25 && p < 0.55) return [Math.abs(Math.sin((y / h) * 14)) < 0.3 ? 0.75 : 0.45, 3];  // the belly grooves
        return [0.42 + 0.22 * (1 - Math.abs(y) / h) + 0.06 * Math.sin(p * 40) * Math.sin(y * 50), 0];
      }
      if (rotEll(p, y, 0.33, 0.17, 0.13, 0.025, 0.5 + 0.15 * Math.sin(t * 0.6)) < 1) return [0.55, 0];  // the flipper
      const q = p - 0.97;
      if (q > 0 && q < 0.2 && Math.abs(y) < q * 1.4 && Math.abs(y) > (q - 0.12) * 2.5) return [0.55, 0];  // the tail
    }
    return [w, 0];
  },

  // the abyss: almost no light, falling marine snow, sparks that light up and an anglerfish with its glowing lure
  abyss(u, v, t, cell, A = ASPECT) {
    let w = 0.015, k = 0;
    if (hash2(Math.floor(u * 90), Math.floor((v - t * 0.006) * 50)) > 0.985) w = 0.25;  // the marine snow
    const g = hash2(Math.floor(u * 40), Math.floor(v * 25));
    if (g > 0.996) { w = 0.3 + 0.5 * Math.max(0, Math.sin(t * 1.3 + g * 50)); k = 1; }
    const s = 0.2 * Math.min(1, 0.4 + A / 1.6), reach = Math.max(0, Math.min(0.8, A / 2 - s * 1.8));
    const ax = 1.6 + Math.sin(t * 0.07) * reach, ay = 0.55 + Math.sin(t * 0.23) * 0.04, dir = Math.cos(t * 0.07) >= 0 ? 1 : -1;
    const x = ((u - ax) * dir) / s, y = (v - ay) / s;
    if (Math.abs(x) > 2.2 || Math.abs(y) > 2) return [w, k];
    const bob = Math.sin(t * 1.1) * 0.05;
    const gd = Math.hypot(x - 1, y + 1.22 + bob);
    if (gd < 0.16) return [1, 1];  // the lure
    if (segDist(x, y, 0.25, -0.85, 0.55, -1.4) < 0.035 || segDist(x, y, 0.55, -1.4, 0.95, -1.3 - bob) < 0.035) return [0.6, 0];
    const lit = Math.max(0, 1 - Math.hypot(x - 1, y + 1.2) / 1.6);
    const e = x * x + (y * y) / 0.8;
    if (e < 1) {
      const top = 0.12 - (0.38 * (x - 0.25)) / 0.75, bot = 0.12 + (0.38 * (x - 0.25)) / 0.75;
      if (x > 0.25 && y > top && y < bot) {  // the open mouth, with teeth above and below
        if ((y - top < 0.14 || bot - y < 0.14) && Math.sin(x * 26) > 0) return [0.95, 0];
        return [0.03, 0];
      }
      if (Math.hypot(x - 0.45, y + 0.32) < 0.05) return [0.1, 0];
      if (Math.hypot(x - 0.45, y + 0.32) < 0.1) return [0.9, 1];  // the eye, which reflects the lure
      return [0.5 + 0.15 * Math.sin(x * 12) * Math.sin(y * 10) + 0.35 * lit, 0];
    }
    if (x < -0.9 && x > -1.55 && Math.abs(y) < (-0.9 - x) * 0.9) return [0.5 + 0.2 * lit, 0];  // the tail
    if (gd < 0.75) return [Math.max(w, 0.55 * (1 - gd / 0.75) ** 2), 1];  // the halo of the lure
    return [w, k];
  },

  // the bottom: a sunken ship on the sand (plank hull with portholes, broken mast with its torn sail),
  // seaweed, passing fish and bubbles coming out of the hull
  shipwreck(u, v, t, cell, A = ASPECT) {
    let w = 0.02 + v * 0.02, k = 0;
    if (hash2(Math.floor(u * 90), Math.floor((v - t * 0.006) * 50)) > 0.988) w = 0.22;
    const sand = 0.82 + 0.025 * Math.sin(u * 2) + 0.01 * Math.sin(u * 8);
    if (v > sand) return [0.3 + 0.2 * Math.sin(u * 40 + Math.sin(v * 30) * 2) * Math.sin(v * 60), 0];
    const fish = smallFishAt(u, v, t, "shipwreck-fish", 4, 0.3, 0.09);
    if (fish) return fish;
    const S = Math.min(0.42, A * 0.42), sx = 1.6, sy = 0.71;
    const x = (u - sx) / S, y = (v - sy) / S, c = Math.cos(0.1), s = Math.sin(0.1);
    const X = x * c + y * s, Y = -x * s + y * c;
    if (Math.abs(X) < 1.1 && Y > -1.1 && Y < 0.5) {
      const hull = Math.abs(X) < 1 && Y > -0.12 && Y < -0.12 + 0.38 * Math.sqrt(Math.max(0, 1 - (X > 0 ? X * X : (X * 0.6) ** 2)));
      if (hull) {
        if (rotEll(X, Y, 0.55, 0.08, 0.14, 0.07, 0.3) < 1) return [0.04, 0];  // the hole
        for (const px of [-0.6, -0.25, 0.1]) {
          const d = Math.hypot(X - px, Y - 0.02);
          if (d < 0.05) return [0.08, 0];
          if (d < 0.075) return [0.8, 1];
        }
        if (Y < -0.08) return [0.7, 0];  // the gunwale
        return [Math.abs(Math.sin(Y * 55)) < 0.2 ? 0.4 : 0.66 + 0.14 * Math.sin(X * 30) * Math.sin(Y * 20), 2];
      }
      if (X > -0.8 && X < -0.45 && Y > -0.38 && Y < -0.12) {  // the cabin
        return Math.abs(X + 0.62) < 0.05 && Math.abs(Y + 0.27) < 0.05 ? [0.08, 0] : [0.6, 2];
      }
      if (segDist(X, Y, 0.05, -0.12, 0.2, -1.0) < 0.025 || segDist(X, Y, 0.5, -0.12, 0.95, -0.4) < 0.02) return [0.75, 0];
      if (segDist(X, Y, -0.12, -0.72, 0.42, -0.8) < 0.018) return [0.7, 0];
      if (X > -0.08 && X < 0.36 && Y > -0.74 + X * -0.15 && Y < -0.45 + 0.08 * Math.sin(X * 25 + t * 0.5)) {
        return [Math.abs(Math.sin(X * 30 + t * 0.4)) < 0.3 ? 0.3 : 0.5, 3];  // the torn sail
      }
    }
    for (let s2 = 0; s2 < 9; s2++) {  // seaweed
      const [bx, len0] = KELP[s2], len = len0 * 0.6;
      if (Math.abs(u - bx) > 0.08 || Math.abs(bx - sx) < S * 1.1) continue;
      if (v > sand - len && v < sand) {
        const q = (sand - v) / len, off = Math.sin(v * 14 - t * 1.2 + s2) * 0.04 * q;
        if (Math.abs(u - bx - off) < 0.012 + 0.008 * Math.sin(v * 40 + s2)) { w = Math.max(w, 0.55 - q * 0.2); k = 2; }
      }
    }
    const bub = perFrame(t, "shipwreck-bubbles", () => Array.from({ length: 4 }, (_, b) => {
      const rise = fract(t * 0.09 + b * 0.25);
      return [sx + 0.55 * S + Math.sin(t * 1.4 + b) * 0.015, sy + 0.04 * S - rise * 0.9];
    }));
    for (const [bx, by] of bub) {
      const dd = Math.hypot(u - bx, v - by);
      if (dd < 0.014 && dd > 0.006) return [0.65, 0];
    }
    return [w, k];
  },

  // the whole journey, on its own: each stop stays a while and the next one rises from below; at the end it starts over
  journey(u, v, t, cell, A = ASPECT) {
    const T = t % (JOURNEY.length * JOURNEY_STAGE_S), i = Math.floor(T / JOURNEY_STAGE_S), at = T - i * JOURNEY_STAGE_S;
    return journeyDraw(i, at / JOURNEY_STAGE_S, sclamp((at - (JOURNEY_STAGE_S - JOURNEY_WIPE_S)) / JOURNEY_WIPE_S), u, v, t, cell, A);
  },
});

// Drawing of a scene. Fast thanks to two things: the characters aren't written with fillText every time, they are copied
// from an atlas already drawn (each character in each color and at 10 opacity levels), and only the cells that
// changed since the previous frame are touched (the water changes; the sand, the branch or a cobweb almost never).
// Used by the worker (web/js/scene-worker.js, off the interface thread) and, if the browser doesn't allow it, the page.
// What it costs, measured (node tools/scene_bench.js): computing a frame took 25 to 160 ms in full screen depending on
// the scene. So: bigger cells on big screens (no more than ~9,000), up to 8 frames per second and a usage
// cap: if a frame took X ms, the next one waits as long as needed so as not to exceed 15% of a core (on a
// slow computer it moves more slowly, it never makes it slow)
// the worker, next to this file (the app serves it in js/; the desktop startup screen, in shared/js/)
// (inline, as on the documentation's home page, there is no file: that page draws without a worker)
const SCENE_WORKER = typeof document !== "undefined" && document.currentScript?.src
  ? new URL("scene-worker.js" + new URL(document.currentScript.src).search, document.currentScript.src).href  // with its ?v=
  : "js/scene-worker.js";
const SCENE_CW = 6, SCENE_FPS = 8, SCENE_MAX_CELLS = 9000, SCENE_SHARE = 0.15;
const sceneCell = (W, H) => {
  const cw = Math.max(SCENE_CW, Math.round(Math.sqrt((W * H) / (SCENE_MAX_CELLS * 1.5))));
  return [cw, Math.round(cw * 1.5)];
};

function sceneRenderer(ctx, makeCanvas) {
  const st = { W: 0, H: 0, d: 1, cw: SCENE_CW, ch: 9, cols: 0, rows: 0, prev: null, atlas: null, colors: null, fade: 1, name: "", font: "monospace" };
  const buildAtlas = () => {
    const { d, colors } = st;
    const a = makeCanvas(st.cw * d * 11, st.ch * d * 40);
    const g = a.getContext("2d");
    g.scale(d, d);
    g.font = `${st.ch - 1}px ${st.font}`;
    g.textBaseline = "top";
    for (let k = 0; k < 4; k++) {
      for (let lv = 1; lv <= 10; lv++) {
        g.globalAlpha = lv / 10;
        g.fillStyle = colors[k];
        for (let n = 1; n <= 10; n++) g.fillText(RAMP[n], n * st.cw, (k * 10 + lv - 1) * st.ch);
      }
    }
    st.atlas = a;
  };
  return {
    resize(W, H, d) {
      const [cw, ch] = sceneCell(W, H);
      Object.assign(st, { W, H, d, cw, ch, cols: Math.ceil(W / cw), rows: Math.ceil(H / ch) });
      ctx.canvas.width = Math.round(W * d);
      ctx.canvas.height = Math.round(H * d);
      st.prev = new Int16Array(st.cols * st.rows).fill(-1);
      if (st.colors) buildAtlas();
    },
    palette(colors, fade, font) {
      Object.assign(st, { colors, fade, font: font || st.font });
      if (st.W) buildAtlas();
      if (st.prev) st.prev.fill(-1);
    },
    scene(name) { st.name = name; if (st.prev) st.prev.fill(-1); },
    frame(t) {
      const field = SCENES[st.name];
      if (!field || !st.atlas || !st.cols) return;
      const { W, H, d, cols, rows, prev, atlas, fade } = st;
      const A = W / H, u0 = Math.max(0, (ASPECT - A) / 2);  // narrower than the design: cropped to the center
      const cw = st.cw * d, ch = st.ch * d;
      for (let j = 0; j < rows; j++) {
        for (let i = 0; i < cols; i++) {
          const r = field(u0 + (i / cols) * A, j / rows, t, st.cw / H, A);
          const n = Math.min(10, Math.round(r[0] * 10));
          const k = r[1] || 0;
          let key = -1, lv = 0;
          if (n >= 1) {
            const alpha = (k ? 0.35 + r[0] * 0.65 : 0.05 + r[0] * 0.75) * fade;
            lv = Math.max(1, Math.min(10, Math.round(alpha * 10)));
            key = (k * 11 + n) * 11 + lv;
          }
          const at = j * cols + i;
          if (prev[at] === key) continue;
          prev[at] = key;
          const x = i * cw, y = j * ch;
          ctx.clearRect(x, y, cw, ch);
          if (key >= 0) ctx.drawImage(atlas, n * cw, (k * 10 + lv - 1) * ch, cw, ch, x, y, cw, ch);
        }
      }
    },
  };
}

// when it stops by itself (Settings › Appearance › Background): while a video plays and with the window in the
// background, if those options are on (they are by default); with the tab hidden, always
const sceneVideoPlaying = () => typeof vEn !== "undefined" && vEn && !vEn.paused && !vEn.ended;
const sceneShouldPause = () => {
  const p = typeof prefs !== "undefined" ? prefs : {};
  return document.hidden || (p.bg_pause_video !== false && sceneVideoPlaying()) || (p.bg_pause_blur !== false && !document.hasFocus());
};

// the colors of the scene according to the theme (web/js/brand.js): ink, main, warm and its complement
function scenePalette() {
  const tone = themeTone();
  const p = tonePalette(tone);
  return { colors: [`rgb(${p.ink.join(",")})`, p.hot, p.warm, p.cool], fade: tone.dark ? 1 : 0.85 };
}

// draws a scene on a canvas that fills `box`: in a worker if possible (navigation doesn't feel it), otherwise in the
// page; ~10 frames per second (the scenes are slow), still with the tab hidden or with "reduce motion"
function mountScene(box, name) {
  if (!SCENES[name]) return;
  const c = document.createElement("canvas");
  c.className = "scene";
  box.append(c);
  const size = () => {
    const W = c.clientWidth, H = Math.max(box.clientHeight, 380);
    c.style.height = `${H}px`;
    return { W, H, d: window.devicePixelRatio || 1 };
  };
  let pal = scenePalette(), palKey = JSON.stringify(pal);
  const mono = "JetBrains Mono";
  if (typeof Worker !== "undefined" && c.transferControlToOffscreen) {
    const off = c.transferControlToOffscreen();
    const w = new Worker(SCENE_WORKER);
    w.postMessage({ type: "init", canvas: off, name, ...size(), ...pal, still: reduceMotion.matches }, [off]);
    const ro = new ResizeObserver(() => { const s = size(); if (s.W) w.postMessage({ type: "resize", ...s }); });
    ro.observe(c);
    ro.observe(box);
    // the theme or the color changes: new colors; the tab is hidden: it stops; the canvas leaves the page: it closes
    let paused = false;
    const tick = setInterval(() => {
      if (!c.isConnected) { clearInterval(tick); ro.disconnect(); w.terminate(); return; }
      pal = scenePalette();
      const k = JSON.stringify(pal);
      if (k !== palKey) { palKey = k; w.postMessage({ type: "palette", ...pal }); }
      // still with the tab hidden and, according to Settings, while a video plays or with the window in the background
      const stop = sceneShouldPause();
      if (stop !== paused) { paused = stop; w.postMessage({ type: "pause", paused }); }
    }, 500);
    return;
  }
  // without a worker: the same on the page
  const r = sceneRenderer(c.getContext("2d"), (w, h) => Object.assign(document.createElement("canvas"), { width: w, height: h }));
  r.scene(name);
  r.palette(pal.colors, pal.fade, mono);
  const fit = () => { const s = size(); if (s.W) r.resize(s.W, s.H, s.d); };
  new ResizeObserver(fit).observe(c);
  new ResizeObserver(fit).observe(box);
  let last = -1, wait = 1 / SCENE_FPS;
  const draw = (t) => {
    if ((last >= 0 && t - last < wait) || sceneShouldPause()) return;
    last = t;
    const p = scenePalette(), k = JSON.stringify(p);
    if (k !== palKey) { palKey = k; r.palette(p.colors, p.fade); }
    const a = performance.now();
    r.frame(t);
    const took = (performance.now() - a) / 1000;
    wait = Math.max(1 / SCENE_FPS, took / SCENE_SHARE);  // the same usage cap as in the worker
  };
  requestAnimationFrame(() => { fit(); brandLoop(draw, () => c.isConnected); });
}

// the background of the whole app: a fixed layer behind everything (z-index -1: above the page background and below
// the content), the same on home, the library, Settings and the video. It is rebuilt only if the scene changes.
function syncSceneBg() {
  const mode = typeof homeBgMode === "function" ? homeBgMode() : "translay";
  let layer = document.getElementById("scene-layer");
  if (!SCENES[mode]) { layer?.remove(); return; }
  if (layer?.dataset.scene === mode) return;
  layer?.remove();
  layer = el("div", { id: "scene-layer", "aria-hidden": "true", "data-scene": mode });
  document.body.prepend(layer);
  mountScene(layer, mode);
}
