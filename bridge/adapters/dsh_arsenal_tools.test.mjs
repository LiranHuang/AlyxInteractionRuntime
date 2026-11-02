import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import * as contract from '../../plugins/qqma-recharge-action/dist/tool-contract.js';
import * as client from '../../plugins/qqma-recharge-action/dist/recharge-client.js';
import * as projection from '../../plugins/qqma-recharge-action/dist/result-projection.js';
import { createArsenalExecutor, createArsenalImageLoader, createArsenalRenderer, installArsenalTools } from './dsh_arsenal_tools.mjs';

test('image loader admits only existing images below configured real roots', async () => {
  const root = fileURLToPath(new URL('../../alyx_interaction_runtime/static/join/', import.meta.url));
  const image = path.join(root, 'main_group_111840729_qr.jpg');
  const load = createArsenalImageLoader({ roots: [root] });
  const result = await load(image);
  assert.equal(result.mediaType, 'image/jpeg');
  assert.ok(result.data.byteLength > 0);
  if (process.platform === 'win32') {
    const wslPath = `/mnt/${image[0].toLowerCase()}/${image.slice(3).replaceAll('\\', '/')}`;
    assert.deepEqual((await load(wslPath)).data, result.data);
  }
  await assert.rejects(load(fileURLToPath(new URL('../../sticker_contact.jpg', import.meta.url))), /outside configured roots/);
  await assert.rejects(load('relative.jpg'), /absolute/);
  await assert.rejects(createArsenalImageLoader({ roots: [root], maxBytes: 1 })(image), /size/);
  const aborted = new AbortController(); aborted.abort();
  await assert.rejects(load(image, { signal: aborted.signal }), { name: 'AbortError' });
});

test('scoped tools require canonical validation and authorization before execution', async () => {
  const tools = new Map();
  const registry = { register(tool) {
    tools.set(tool.name, tool); return () => tools.delete(tool.name);
  } };
  const agent = { id: 'business-session', ctx: { get: name => name === 'tools' ? registry : undefined } };
  let calls = 0, allowed = false;
  const dispose = installArsenalTools({ agent, contract, authorize: async () => allowed,
    execute: async () => { calls++; return { ok: true }; },
    renderResult: async () => [{ type: 'text', text: 'ok' }] });
  const tool = tools.get('arsenal_catalog_action');
  const args = { action: 'coordinate_click', page_type: 'shop_page', grid_cell: 'R03C02', reason: 'visible' };
  const context = { agent, signal: new AbortController().signal };
  await assert.rejects(tool.execute(args, { ...context, agent: { id: agent.id } }), /session mismatch/);
  await assert.rejects(tool.execute({ ...args, grid_cell: 'bad' }, context), /invalid Arsenal/);
  await assert.rejects(tool.execute(args, context), /not authorized/);
  assert.equal(calls, 0);
  allowed = true;
  const result = await tool.execute(args, context);
  assert.equal(calls, 1);
  assert.deepEqual(tool.output.render(args, result), [{ type: 'text', text: 'ok' }]);
  dispose();
  assert.equal(tools.size, 0);
});

test('partial registration is rolled back', () => {
  let disposed = false, calls = 0;
  const registry = { register() {
    if (++calls === 2) throw new Error('registration failed');
    return () => { disposed = true; };
  } };
  const agent = { id: 'business-session', ctx: { get: name => name === 'tools' ? registry : undefined } };
  assert.throws(() => installArsenalTools({ agent, contract, authorize() {}, execute() {}, renderResult() {} }), /registration failed/);
  assert.equal(disposed, true);
});

test('only a successfully rendered terminal result concludes the DSH turn', async () => {
  const tools = new Map();
  const registry = { register(tool) { tools.set(tool.name, tool); return () => tools.delete(tool.name); } };
  const agent = { id: 'business-session', ctx: { get: name => name === 'tools' ? registry : undefined } };
  let terminal = false, rendered = true, conclusions = 0;
  const dispose = installArsenalTools({ agent, contract, authorize: () => true,
    execute: async () => ({ terminal }), renderResult: async () => rendered ? [{ type: 'text', text: 'ok' }] : [] });
  const tool = tools.get('arsenal_catalog_action');
  const args = { action: 'waiting', page_type: 'shop_page', reason: 'visible' };
  const context = { agent, signal: new AbortController().signal, concludeTurn() { conclusions++; } };
  await tool.execute(args, context);
  assert.equal(conclusions, 0);
  terminal = true; rendered = false;
  await assert.rejects(tool.execute(args, context), /invalid Arsenal tool result/);
  assert.equal(conclusions, 0);
  rendered = true;
  await tool.execute(args, context);
  assert.equal(conclusions, 1);
  dispose();
});

test('only the configured business tool is visible in its session', () => {
  const names = [];
  const registry = { register(tool) { names.push(tool.name); return () => {}; } };
  const agent = { id: 'catalog', ctx: { get: name => name === 'tools' ? registry : undefined } };
  installArsenalTools({ agent, contract, names: ['arsenal_catalog_action'], authorize() {}, execute() {}, renderResult() {} });
  assert.deepEqual(names, ['arsenal_catalog_action']);
  assert.throws(() => installArsenalTools({ agent, contract, names: ['unknown'], authorize() {}, execute() {}, renderResult() {} }), /invalid Arsenal tool selection/);
});

test('authorized DSH calls reuse the existing AIR client and action routes', async () => {
  const tools = new Map(), requests = [];
  const registry = { register(tool) {
    tools.set(tool.name, tool); return () => tools.delete(tool.name);
  } };
  const agent = { id: 'business-session', ctx: { get: name => name === 'tools' ? registry : undefined } };
  const fetchImpl = async (url, options) => {
    requests.push({ url, body: JSON.parse(options.body) });
    return { ok: true, async json() { return { result: { ok: true, status: 'waiting' } }; } };
  };
  const config = { alyxActionUrl: 'http://127.0.0.1/recharge', arsenalCatalogActionUrl: 'http://127.0.0.1/catalog', recordingProductUrl: 'http://127.0.0.1/record' };
  const execute = createArsenalExecutor({ client, config, fetchImpl });
  const dispose = installArsenalTools({ agent, contract, authorize: async () => true, execute,
    renderResult: async ({ result }) => [{ type: 'text', text: JSON.stringify(result) }] });
  const context = { agent, callId: 'test-call', signal: new AbortController().signal };
  const args = { action: 'waiting', page_type: 'shop_page', reason: 'visible loading' };
  await tools.get('arsenal_catalog_action').execute(args, context);
  await tools.get('qqma_recharge_action').execute(args, context);
  const record = { action: 'recording_product', product_title: 'test', price_text: '$9.99', is_family_product: false, remaining_delist_time: '', reason: 'visible price' };
  await tools.get('arsenal_catalog_action').execute(record, context);
  const { action: _action, ...recordPayload } = record;
  assert.deepEqual(requests, [
    { url: config.arsenalCatalogActionUrl, body: args },
    { url: config.alyxActionUrl, body: args },
    { url: config.recordingProductUrl, body: recordPayload },
  ]);
  dispose();
});

test('DSH output preserves shared result projection and binds image roles to durable attachments', async () => {
  const loaded = [], saved = [];
  const render = createArsenalRenderer({ projection,
    loadImage: async path => { loaded.push(path); return { data: new Uint8Array([1, 2]), mediaType: 'image/png', name: 'frame.png' }; },
    attachments: { async saveImage(image) { saved.push(image); return { id: 'frame-1', mediaType: 'image/png' }; } } });
  const result = { ok: false, status: 'rejected', secret_capture: 'hidden', _openclaw_tool_result_bridge: {
    text_payload: { message: 'try again' }, images: [{ path: 'trusted-frame', role: 'grid_cell_selection' }],
  } };
  const content = await render({ result, context: { signal: new AbortController().signal } });
  assert.deepEqual(JSON.parse(content[0].text), { message: 'try again', ok: false, status: 'rejected' });
  assert.deepEqual(JSON.parse(content[1].text), { image_index: 1, role: 'grid_cell_selection' });
  assert.deepEqual(content[2], { type: 'image', attachment: { id: 'frame-1', mediaType: 'image/png' } });
  assert.deepEqual(loaded, ['trusted-frame']);
  assert.equal(saved.length, 1);
});
