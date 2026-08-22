#!/usr/bin/env node
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';


async function resolveCallGateway() {
  const dist = path.join(process.env.APPDATA || '', 'npm', 'node_modules', 'openclaw', 'dist');
  const entries = fs.readdirSync(dist)
    .filter((name) => /^call-[A-Za-z0-9_-]+\.js$/.test(name))
    .sort();
  for (const name of entries) {
    const modulePath = path.join(dist, name);
    const source = fs.readFileSync(modulePath, 'utf8');
    if (!source.includes('callGateway')) continue;
    const mod = await import(pathToFileURL(modulePath).href);
    if (typeof mod.callGateway === 'function') return mod.callGateway;
  }
  throw new Error('Unable to locate the Windows OpenClaw callGateway export');
}


async function main() {
  const method = String(process.argv[2] || '').trim();
  const paramsEncoded = String(process.argv[3] || 'e30=');
  const expectFinal = String(process.argv[4] || '').toLowerCase() === 'true';
  const timeoutMs = Number(process.argv[5] || 15000);
  if (!method) throw new Error('missing gateway method');
  const params = JSON.parse(Buffer.from(paramsEncoded, 'base64').toString('utf8'));
  const callGateway = await resolveCallGateway();
  const result = await callGateway({
    method,
    params,
    expectFinal,
    timeoutMs,
    clientName: 'cli',
    clientDisplayName: 'qqagent-wsl-windows-transport',
    mode: 'cli',
  });
  process.stdout.write(`${JSON.stringify(result)}\n`);
}


main().catch((error) => {
  process.stderr.write(`${String(error?.stack || error)}\n`);
  process.exit(1);
});
