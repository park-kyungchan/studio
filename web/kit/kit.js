// The kit: every colour, size, type and movement of the app has its name here and nowhere else.
// The page reads them as CSS variables (--ink, --s-row ...), the 3D painter reads them directly.

// Paints of cut sheet metal. Every paint carries white letters at 4.5 : 1 or more; test/kit.test.mjs counts it.
export const PAINTS = {
  vermilion: { hex: '#b12813', word: '주홍' },
  cobalt: { hex: '#1f46a8', word: '파랑' },
  pine: { hex: '#17664a', word: '초록' },
  plum: { hex: '#77307a', word: '자주' },
  umber: { hex: '#7c4a1e', word: '밤색' },
};
export const DEFAULT_PAINT = { 1: 'vermilion', 2: 'cobalt' };          // van number -> paint; she may change it

export const COLOR = {
  ink: '#14171d',          // letters, wires, the header
  soot: '#2a2e36',         // the metal of children who take no van
  paper: '#fffdf7',        // sheets, letters on paint
  wall: '#dfe7e8',         // behind everything
  mist: '#eaf0f0',         // a quiet button
  rule: '#8b949c',         // thin lines on paper
  warn: '#ffc928',         // ONLY for what waits for her: never as decoration
  calm: '#0d6b4c',         // came, known, settled
};
// The light on the wall through the afternoon: [minute, wall, sunlight]. Between two entries it is mixed.
export const DAYLIGHT = [
  [720, '#dbe7ec', '#ffffff'],
  [900, '#ece8d9', '#fff6e2'],
  [1020, '#f2dcb6', '#ffe6bb'],
  [1110, '#e9bf9d', '#ffd0a0'],
];

export const SIZE = {
  target: 44,              // the least a finger gets
  row: 44, rowMost: 96,    // one arm of the mobile: densest and airiest
  head: 48, headWide: 60,  // the line on top
  dock: 64,                // the line at the bottom of the phone
  beam: 52,                // the vans that bring children, on the phone
  shelf: 44, shelfWide: 66, // a row of vans parked on the road below the wall of names
  rowNames: 126,           // the airiest row of the wall of names on a PC
  initial: 19,             // room for the letter with which a group of names begins
  caption: 17,
  plate: 58,               // the van on its arm
  side: 330,               // the column at the right of a PC
  wide: 1000,              // from this width on the PC form is used
  thick: 6,                // of the sheet metal
};
// Five cuts of sheet metal: corner radii as parts of the height, top left, top right, bottom right, bottom left. Both painters use them.
export const CUTS = [[.95, .14, .95, .14], [.16, .92, .2, .92], [.5, .62, .3, .66], [.2, .28, .86, .86], [.86, .8, .22, .3]];

export const TYPE = {
  text: '"Studio Text","Noto Sans KR","Malgun Gothic","Apple SD Gothic Neo",sans-serif',
  sign: '"Studio Sign","Studio Text","Malgun Gothic",sans-serif',
  name: 16, nameMost: 25, nameWide: 32,  // a child's name on the mobile
  tag: 12, small: 13, body: 15, loud: 18, clock: 28,
};
// Movement: how fast things follow (1/s), how an arm swings, how long a leaf flies when the wall hangs itself anew and how long after the one before (ms), how long a word stays, how long without a touch is a quiet moment.
export const MOVE = { follow: 13, spring: 62, damp: 5.2, twist: 24, twistDamp: 2.4, fall: 1700, drive: 1100, flight: 420, flock: 9, gust: .11, sayMs: 20000, holdMs: 60000, calmMs: 20000, seenMs: 120, missedMs: 3500 };

export function dress(root, paint = DEFAULT_PAINT) {
  for (const [k, v] of Object.entries(COLOR)) root.style.setProperty('--' + k, v);
  for (const [k, v] of Object.entries(SIZE)) root.style.setProperty('--s-' + k, v + 'px');
  for (const [k, v] of Object.entries(TYPE)) root.style.setProperty('--t-' + k, typeof v === 'number' ? v + 'px' : v);
  for (const van of [1, 2]) root.style.setProperty('--van' + van, PAINTS[paint[van]].hex);
}

export const contrast = (a, b) => {
  const lum = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(v => v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4).reduce((s, v, i) => s + v * [.2126, .7152, .0722][i], 0);
  const [x, y] = [lum(a), lum(b)]; return (Math.max(x, y) + .05) / (Math.min(x, y) + .05);
};
