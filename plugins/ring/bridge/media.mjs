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
