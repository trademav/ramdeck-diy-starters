import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import { fileURLToPath } from 'node:url';
import { RingApi } from 'ring-client-api';
import { RingRestClient } from 'ring-client-api/rest-client';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const TOKEN_PATH = process.env.RING_BRIDGE_TOKEN_PATH
  ? path.resolve(process.env.RING_BRIDGE_TOKEN_PATH)
  : path.join(__dirname, 'token.json');
const HOST = process.env.RING_BRIDGE_HOST || '127.0.0.1';
const PORT = Number(process.env.RING_BRIDGE_PORT || 8769);

function ask(rl, promptText, masked = false) {
  return new Promise((resolve) => {
    if (!masked || !process.stdin.isTTY) {
      rl.question(promptText, (answer) => resolve(answer.trim()));
      return;
    }
    process.stdout.write(promptText);
    const stdin = process.stdin;
    const prevRaw = stdin.isRaw;
    stdin.setRawMode(true);
    stdin.resume();
    let input = '';
    const onData = (buf) => {
      const str = buf.toString('utf8');
      for (const ch of str) {
        if (ch === '\r' || ch === '\n') {
          stdin.setRawMode(prevRaw);
          stdin.removeListener('data', onData);
          process.stdout.write('\n');
          resolve(input);
          return;
        }
        if (ch === '\u0003') {
          stdin.setRawMode(prevRaw);
          stdin.removeListener('data', onData);
          process.stdout.write('\nCancelled.\n');
          process.exit(130);
        }
        if (ch === '\u007f' || ch === '\b') {
          if (input.length > 0) {
            input = input.slice(0, -1);
            process.stdout.write('\b \b');
          }
        } else {
          input += ch;
          process.stdout.write('*');
        }
      }
    };
    stdin.on('data', onData);
  });
}

async function main() {
  const rl = readline.createInterface({ input: process.stdin, output: process.stdout });
  try {
    console.log('\n=== RAMDeck Ring Local Snapshot Bridge Sign-In ===');
    console.log('Your password and 2FA code are sent directly to Ring and never saved.');
    console.log(`Only Ring's refresh token will be saved to ${TOKEN_PATH}\n`);

    const email = await ask(rl, 'Ring Email: ');
    const password = await ask(rl, 'Ring Password: ', true);
    if (!email || !password) {
      throw new Error('Email and password are required.');
    }

    const client = new RingRestClient({ email, password });
    let auth;
    try {
      auth = await client.getCurrentAuth();
    } catch (err) {
      if (client.using2fa) {
        const code = await ask(rl, `\n2FA Code${client.promptFor2fa ? ` (${client.promptFor2fa})` : ''}: `);
        if (!code) throw new Error('2FA code is required.');
        auth = await client.getAuth(code);
      } else {
        throw err;
      }
    }

    const refreshToken = String(auth?.refresh_token || '').trim();
    if (!refreshToken) {
      throw new Error('Ring did not return a refresh token.');
    }

    fs.mkdirSync(path.dirname(TOKEN_PATH), { recursive: true });
    const tmp = `${TOKEN_PATH}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify({ refreshToken, updatedAt: new Date().toISOString() }, null, 2), 'utf8');
    fs.renameSync(tmp, TOKEN_PATH);
    console.log('\nSaved token.json! Verifying Ring camera discovery...');

    const api = new RingApi({ refreshToken });
    const cams = await api.getCameras();
    console.log(`\nDiscovered ${cams.length} Ring camera(s):`);
    for (const c of cams) {
      console.log(`  - ${c.name} (${c.model || 'unknown'}) -> http://${HOST}:${PORT}/snapshot/${c.id}.jpg`);
    }
    try { api.disconnect(); } catch {}
    console.log('\nDone! Start the bridge with "npm start" (if already running, it connects automatically within 5 seconds).\n');
  } finally {
    rl.close();
  }
}

main().catch((err) => {
  console.error('\nSign-in failed:', err?.message || err);
  process.exit(1);
});
