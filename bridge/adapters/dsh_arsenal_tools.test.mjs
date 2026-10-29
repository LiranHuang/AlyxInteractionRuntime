import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as contract from '../../plugins/qqma-recharge-action/dist/tool-contract.js';
import { installArsenalTools } from './dsh_arsenal_tools.mjs';

test('scoped tools require canonical validation and authorization before execution', async () => {
  const tools = new Map();
  const agent = { id: 'business-session', ctx: { tools: { register(tool) {
    tools.set(tool.name, tool); return () => tools.delete(tool.name);
  } } } };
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
  const agent = { id: 'business-session', ctx: { tools: { register() {
    if (++calls === 2) throw new Error('registration failed');
    return () => { disposed = true; };
  } } } };
  assert.throws(() => installArsenalTools({ agent, contract, authorize() {}, execute() {}, renderResult() {} }), /registration failed/);
  assert.equal(disposed, true);
});
