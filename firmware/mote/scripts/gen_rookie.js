#!/usr/bin/env node
// Bakes Rookie (the house agent's avatar) for the mote's screen: runs Rookie's own rookie.js
// (plugins/agents/shell/rookie.js in the Rookie repo, github.com/Bake-Ware/rookie), draws every
// frame of every state with its pixel style, and writes them as palette cells with the themes'
// colours in RGB565.
//
//     node firmware/mote/scripts/gen_rookie.js <Rookie checkout, or its rookie.js>
//                                                       # writes firmware/mote/src/rookie_frames.h
//
// A frame is 32 x 25 cells, one byte a cell: 0 nothing, 1 his shadow, then an index into a
// theme's colours. Frames that come out the same are stored once. Run it again whenever
// rookie.js changes; the output is checked in, so a build needs no node.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.resolve(__dirname, '..', '..', '..');
const given = process.argv[2];
if (!given) {
    console.error('usage: node gen_rookie.js <Rookie checkout, or its rookie.js>  (github.com/Bake-Ware/rookie)');
    process.exit(2);
}
const source = fs.statSync(given).isDirectory()
    ? path.join(given, 'plugins', 'agents', 'shell', 'rookie.js') : given;
const target = path.join(__dirname, '..', 'src', 'rookie_frames.h');

// rookie.js wants a browser: a window, a document that makes canvases, and a timer. The canvas
// here only notes what the pixel style fills.
let cells = null;
const context = {
    fillStyle: '',
    setTransform() {}, clearRect() {}, save() {}, restore() {}, drawImage() {},
    fillRect(x, y, w, h) {
        if (!cells) return;
        if (w !== 1 || h !== 1) throw new Error('the pixel style drew something other than a cell');
        cells.push([x, y, this.fillStyle]);
    },
};
const canvas = () => ({ width: 0, height: 0, style: {}, getContext: () => context, remove() {} });
const sandbox = {
    window: { devicePixelRatio: 1 },
    document: { createElement: canvas, body: { appendChild() {} } },
    setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(source, 'utf8'), sandbox, { filename: source });
const Rookie = sandbox.window.Rookie;

const COLS = 32, ROWS = 25;
const LETTERS = ['o', 's', 'S', 'd', 'h', 'g', 'y', 'r', 'b', 't', 'T', 'w', 'n', 'N', 'c'];
const SHADOW = 'rgba(0,0,0,.38)';

// The themes' colours, read from an instance of each. "stone" is mounted last, so the colours
// the style fills with afterwards are stone's, and a fill says which letter it was.
const themes = Rookie.THEMES.filter(t => t !== 'stone').concat(['stone']);
const palettes = {};
for (const t of themes) palettes[t] = Rookie.mount({ appendChild() {} }, { skin: 'pixel', theme: t }).pal;
const letterOf = {};
for (const l of LETTERS) {
    if (letterOf[palettes.stone[l]]) throw new Error('two letters share a colour in stone: ' + l);
    letterOf[palettes.stone[l]] = l;
}

// The rows: every state's own cycle (as Rookie.bake has them; enter and exit are the browser's
// transporter effect, left out), his three fidgets, and idle with his eyes shut and looking
// left, right and up, which the site does as it goes.
const rows = [];
for (const [name, frames] of Object.entries(Rookie.FRAMES)) {
    if (name === 'enter' || name === 'exit') continue;
    const fidget = name.startsWith('idle-');
    rows.push({ name, frames, state: fidget ? 'idle' : name, act: fidget ? name.slice(5) : null });
}
rows.push({ name: 'idle-blink', frames: 8, state: 'idle', blink: true });
rows.push({ name: 'idle-left', frames: 8, state: 'idle', look: { x: -1, y: 0 } });
rows.push({ name: 'idle-right', frames: 8, state: 'idle', look: { x: 1, y: 0 } });
rows.push({ name: 'idle-up', frames: 8, state: 'idle', look: { x: 0, y: -1 } });

const pixel = Rookie.skinInfo('pixel');
const frames = [], seen = new Map();
for (const row of rows) {
    const inst = { state: row.state, look: row.look || { x: 0, y: 0 }, blinkUntil: 0, act: null, yoyoLow: false };
    row.index = [];
    for (let f = 0; f < row.frames; f++) {
        inst.act = row.act ? { name: row.act, t0: 0 } : null;
        inst.blinkUntil = row.blink ? f + 1 : 0;
        cells = [];
        pixel.draw(context, row.state, f, inst);
        const frame = Buffer.alloc(COLS * ROWS);
        for (const [x, y, fill] of cells) {
            if (x < 0 || y < 0 || x >= COLS || y >= ROWS) continue;       // off the sprite, as a canvas clips
            let v;
            if (fill === SHADOW) v = 1;
            else if (letterOf[fill]) v = 2 + LETTERS.indexOf(letterOf[fill]);
            else throw new Error(`${row.name} frame ${f}: a colour no letter has: ${fill}`);
            frame[y * COLS + x] = v;
        }
        cells = null;
        const key = frame.toString('latin1');
        if (!seen.has(key)) { seen.set(key, frames.length); frames.push(frame); }
        row.index.push(seen.get(key));
    }
}

const rgb565 = hex => {
    const v = parseInt(hex.slice(1), 16);
    return ((v >> 8) & 0xF800) | ((v >> 5) & 0x07E0) | ((v >> 3) & 0x001F);
};
const h4 = v => '0x' + v.toString(16).toUpperCase().padStart(4, '0');
const ident = name => name.replace(/-/g, '_').toUpperCase();

const order = Rookie.THEMES;                                 // as the site lists them
let out = '';
out += '// Rookie for the mote\'s screen. Written by scripts/gen_rookie.js from the hub site\'s\n';
out += '// rookie.js (pixel style): do not edit; run the script again.\n';
out += '#pragma once\n#include <cstdint>\n\nnamespace rookie_data {\n\n';
out += `constexpr int COLS = ${COLS}, ROWS = ${ROWS};\n`;
out += `constexpr int TICK_MS = 150;                 // the site's pace: one frame every 150 ms\n`;
out += `constexpr int FIRST_COLOR = 2;               // a cell: 0 nothing, 1 his shadow, then FIRST_COLOR + a colour\n`;
out += `constexpr int COLORS = ${LETTERS.length};                  // ${LETTERS.join(' ')}\n\n`;
out += 'struct Theme {\n    const char* name;\n    uint16_t color[COLORS];                  // RGB565\n};\n';
out += 'constexpr Theme THEMES[] = {\n';
for (const t of order) out += `    {"${t}", {${LETTERS.map(l => h4(rgb565(palettes[t][l]))).join(', ')}}},\n`;
out += '};\n\n';
out += `// ${frames.length} frames, each COLS x ROWS cells, rows top to bottom.\n`;
out += `const uint8_t FRAMES[${frames.length}][COLS * ROWS] = {\n`;
for (const frame of frames) {
    out += '    {';
    for (let y = 0; y < ROWS; y++)
        out += '\n        ' + Array.from(frame.subarray(y * COLS, (y + 1) * COLS)).join(',') + ',';
    out += '\n    },\n';
}
out += '};\n\n';
out += '// A row is one state\'s cycle: the frames it shows, in order.\n';
for (const row of rows)
    out += `const uint16_t ROW_${ident(row.name)}[] = {${row.index.join(', ')}};\n`;
out += '\nstruct Row {\n    const char* name;\n    const uint16_t* frames;\n    uint16_t count;\n};\n';
out += 'constexpr Row ROWS_BY_NAME[] = {\n';
for (const row of rows) out += `    {"${row.name}", ROW_${ident(row.name)}, ${row.frames}},\n`;
out += '};\n\n}  // namespace rookie_data\n';
fs.writeFileSync(target, out);
console.log(`${path.relative(root, target)}: ${rows.length} rows, ${frames.length} frames ` +
            `(${frames.length * COLS * ROWS} bytes), ${order.length} themes`);
