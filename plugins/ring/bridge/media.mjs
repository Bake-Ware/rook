// ffmpeg's part: recordings without their sound, and speech ready to be sent.
import { spawn } from 'node:child_process';

function run(program, args) {
  return new Promise((resolve, reject) => {
    const child = spawn(program, args, { stdio: ['ignore', 'pipe', 'pipe'] });
    let out = '', said = '';
    child.stdout.on('data', (data) => { out += data; });
    child.stderr.on('data', (data) => { said += data; });
    child.on('error', reject);
    child.on('close', (code) => code === 0 ? resolve({ out, said })
      : reject(new Error(`${program} ended with ${code}: ${said.trim().split('\n').at(-1)}`)));
  });
}

export async function seconds(path) {
  const { out } = await run('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path]);
  return Math.round(Number(out) * 10) / 10;
}

/** The picture of a recording and not its sound: nothing that is said at a camera goes any further. */
export const withoutSound = (from, to) =>
  run('ffmpeg', ['-y', '-v', 'error', '-i', from, '-map', '0:v:0', '-an', '-c', 'copy', '-movflags', '+faststart', '-f', 'mp4', to]);

/** A little silence before (the camera's speaker opens) and after (what is on its way gets there). */
export const LEAD = 0.7, TAIL = 1.5;
export const speechReady = (from, to) =>
  run('ffmpeg', ['-y', '-v', 'error', '-i', from, '-af', `adelay=${LEAD * 1000}:all=1,apad=pad_dur=${TAIL}`, '-f', 'wav', to]);

/** The same for a question: it ends with a short beep, and then the line stays open while somebody answers. */
export const BEEP = 0.4, LONGEST = 20;
export const questionReady = (from, to, patience) => run('ffmpeg', ['-y', '-v', 'error', '-i', from, '-f', 'lavfi', '-i', 'sine=frequency=880:duration=0.2',
  '-filter_complex', `[0]aresample=24000,aformat=channel_layouts=mono,adelay=${LEAD * 1000}[words];`
  + `[1]aresample=24000,aformat=channel_layouts=mono,adelay=${(BEEP - 0.2) * 1000}[beep];[words][beep]concat=n=2:v=0:a=1,apad=pad_dur=${patience + LONGEST + 5}`,
  '-f', 'wav', to]);

const RATE = 16000, FRAME = RATE / 10 * 2;             // a tenth of a second of 16-bit samples

/** Listens for one answer in 16 kHz mono PCM. Nothing is kept before open(). `answer` becomes the sound of it as a WAV,
 *  or null: nobody began within `patience` seconds. An answer ends with a second and a half of quiet, or after
 *  LONGEST. Shorter than WORD is a click, a bump or the beep's own echo. */
const WORD = 3;
export function listener(patience) {
  let rest = Buffer.alloc(0), isOpen = false, done, timer;
  const frames = [], levels = [];
  let first = -1, last = -1, loud = 0;
  const answer = new Promise((resolve) => { done = resolve; });
  const finish = () => {
    clearTimeout(timer);
    isOpen = false;
    done(loud >= WORD ? wav(Buffer.concat(frames.slice(Math.max(0, first - 3), last + 5))) : null);
    frames.length = 0;
  };
  return {
    answer,
    open() {
      isOpen = true;
      timer = setTimeout(finish, (patience + LONGEST + 2) * 1000);         // should no sound come at all
    },
    hear(data) {
      if (!isOpen) return;
      rest = Buffer.concat([rest, data]);
      while (isOpen && rest.length >= FRAME) {
        const frame = rest.subarray(0, FRAME);
        rest = rest.subarray(FRAME);
        let sum = 0;
        for (let i = 0; i < FRAME; i += 2) sum += frame.readInt16LE(i) ** 2;
        const level = Math.sqrt(sum / (FRAME / 2)), n = frames.push(frame) - 1;
        levels.push(level);
        const room = levels.slice(-50).sort((a, b) => a - b)[Math.floor(Math.min(levels.length, 50) / 5)];   // how loud the room itself is
        if (level > Math.max(400, Math.min(room * 3, 3000))) {
          if (first < 0) first = n;
          last = n;
          loud += 1;
        } else if (loud < WORD && first >= 0 && n - last > 5) {
          first = -1;
          loud = 0;
        }
        if (first < 0 ? n >= patience * 10 : n - last >= 15 || n - first >= LONGEST * 10) finish();
      }
    },
  };
}

function wav(pcm) {
  const head = Buffer.alloc(44);
  head.write('RIFF', 0);
  head.writeUInt32LE(36 + pcm.length, 4);
  head.write('WAVEfmt ', 8);
  head.writeUInt32LE(16, 16);
  head.writeUInt16LE(1, 20);
  head.writeUInt16LE(1, 22);
  head.writeUInt32LE(RATE, 24);
  head.writeUInt32LE(RATE * 2, 28);
  head.writeUInt16LE(2, 32);
  head.writeUInt16LE(16, 34);
  head.write('data', 36);
  head.writeUInt32LE(pcm.length, 40);
  return Buffer.concat([head, pcm]);
}
