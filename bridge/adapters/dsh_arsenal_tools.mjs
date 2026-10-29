import { open, realpath } from 'node:fs/promises';
import path from 'node:path';

export function createArsenalImageLoader({ roots, wslDistribution, maxBytes = 20 * 1024 * 1024 }) {
  if (!Array.isArray(roots) || !roots.length || roots.some(root => typeof root !== 'string' || !path.isAbsolute(root)) ||
      !Number.isSafeInteger(maxBytes) || maxBytes <= 0 ||
      (wslDistribution !== undefined && (typeof wslDistribution !== 'string' || !/^[A-Za-z0-9_.-]+$/.test(wslDistribution)))) {
    throw new TypeError('invalid Arsenal image roots');
  }
  const nativePath = value => {
    if (typeof value !== 'string' || !value || value.includes('\0')) throw new TypeError('invalid Arsenal image path');
    if (process.platform === 'win32') {
      const drive = /^\/mnt\/([a-zA-Z])\/(.+)$/.exec(value);
      if (drive) return `${drive[1].toUpperCase()}:\\${drive[2].replaceAll('/', '\\')}`;
      if (value.startsWith('/home/') && wslDistribution) return `\\\\wsl.localhost\\${wslDistribution}${value.replaceAll('/', '\\')}`;
    }
    return value;
  };
  return async (source, { signal } = {}) => {
    signal?.throwIfAborted();
    const requested = nativePath(source);
    if (!path.isAbsolute(requested)) throw new TypeError('Arsenal image path must be absolute');
    const target = await realpath(requested);
    const realRoots = await Promise.all(roots.map(root => realpath(root)));
    if (!realRoots.some(root => {
      const relative = path.relative(root, target);
      return relative && relative !== '..' && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
    })) throw new Error('Arsenal image outside configured roots');
    const mediaType = { '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif' }[path.extname(target).toLowerCase()];
    if (!mediaType) throw new TypeError('unsupported Arsenal image type');
    const file = await open(target, 'r');
    try {
      const info = await file.stat();
      if (!info.isFile() || info.size <= 0 || info.size > maxBytes) throw new Error('invalid Arsenal image size');
      const data = await file.readFile({ signal });
      if (data.byteLength !== info.size) throw new Error('Arsenal image changed during read');
      return { data, mediaType, name: path.basename(target) };
    } finally {
      await file.close();
    }
  };
}

// Reuse the existing AIR client so routing, error handling and no-replay policy
// remain owned by the same implementation as the OpenClaw adapter.
export function createArsenalExecutor({ client, config, fetchImpl }) {
  if (!client || typeof client.runRechargeTool !== 'function' ||
      typeof client.runArsenalCatalogTool !== 'function' || typeof client.runRecordingProductTool !== 'function') {
    throw new TypeError('canonical Arsenal client is unavailable');
  }
  return async ({ name, args, context }) => {
    const { action, ...payload } = args;
    const options = { signal: context.signal, toolCallId: context.callId, ...(fetchImpl ? { fetchImpl } : {}) };
    if (name === 'qqma_recharge_action') return client.runRechargeTool(action, payload, config, options);
    if (name === 'arsenal_catalog_action' && action === 'recording_product') return client.runRecordingProductTool(payload, config, options);
    if (name === 'arsenal_catalog_action') return client.runArsenalCatalogTool(action, payload, config, options);
    throw new Error('unknown Arsenal tool');
  };
}

// The shared projection owns which backend facts and image roles reach models.
// Loading remains an explicit capability so callers can enforce path boundaries.
export function createArsenalRenderer({ projection, loadImage, attachments }) {
  if (typeof projection?.bridgeTextPayload !== 'function' || typeof projection?.bridgeImages !== 'function' ||
      typeof loadImage !== 'function' || typeof attachments?.saveImage !== 'function') {
    throw new TypeError('incomplete Arsenal result renderer');
  }
  return async ({ result, context }) => {
    if (!result || typeof result !== 'object' || Array.isArray(result)) throw new TypeError('invalid Arsenal result');
    const content = [{ type: 'text', text: JSON.stringify(projection.bridgeTextPayload(result), null, 2) }];
    const images = projection.bridgeImages(result);
    for (const [index, image] of images.entries()) {
      context.signal?.throwIfAborted();
      const loaded = await loadImage(image.path, { signal: context.signal });
      if (!loaded || !(loaded.data instanceof Uint8Array) || !loaded.data.byteLength ||
          !['image/png', 'image/jpeg', 'image/webp', 'image/gif'].includes(loaded.mediaType)) {
        throw new TypeError('invalid Arsenal image');
      }
      const attachment = await attachments.saveImage(loaded);
      if (typeof image.role === 'string' && image.role) content.push({ type: 'text', text: JSON.stringify({ image_index: index + 1, role: image.role }) });
      content.push({ type: 'image', attachment });
    }
    return content;
  };
}

// Register only inside one already-authorized business agent's scope.
// The caller supplies AIR's canonical contract, authorization and transport.
export function installArsenalTools({ agent, contract, authorize, execute, renderResult, names }) {
  const tools = agent?.ctx?.get?.('tools');
  if (!agent || typeof agent.id !== 'string' || !agent.id || typeof tools?.register !== 'function' ||
      !contract || typeof contract.validateArsenalActionArguments !== 'function' ||
      typeof authorize !== 'function' || typeof execute !== 'function' || typeof renderResult !== 'function') {
    throw new TypeError('incomplete DSH Arsenal tool binding');
  }
  const definitions = [
    [contract.TOOL_NAME, contract.DSH_RECHARGE_PARAMETERS, 'Perform one authorized recharge workflow action.'],
    [contract.ARSENAL_CATALOG_TOOL_NAME, contract.DSH_ARSENAL_CATALOG_PARAMETERS, 'Perform one authorized Arsenal catalog workflow action.'],
  ].filter(([name]) => names === undefined || (Array.isArray(names) && names.includes(name)));
  if (!definitions.length || (names !== undefined && (!Array.isArray(names) || names.some(name => !definitions.some(([known]) => known === name))))) throw new TypeError('invalid Arsenal tool selection');
  const disposers = [];
  try {
    for (const [name, parameters, description] of definitions) {
      if (typeof name !== 'string' || !parameters || typeof parameters !== 'object') throw new TypeError('invalid Arsenal tool contract');
      const dispose = tools.register({
        name, description, parameters,
        output: { schema: {}, render: (_args, value) => value.content },
        async execute(args, context) {
          if (context?.agent !== agent || context.agent.id !== agent.id) throw new Error('Arsenal tool session mismatch');
          context.signal?.throwIfAborted();
          if (!contract.validateArsenalActionArguments(name, args)) throw new Error('invalid Arsenal action arguments');
          if (await authorize({ agent, name, args, context }) !== true) throw new Error('Arsenal action not authorized');
          context.signal?.throwIfAborted();
          const result = await execute({ agent, name, args, context });
          const content = await renderResult({ agent, name, result, context });
          if (!Array.isArray(content) || !content.length) throw new Error('invalid Arsenal tool result');
          context.signal?.throwIfAborted();
          if (result?.terminal === true) {
            if (typeof context.concludeTurn !== 'function') throw new Error('DSH terminal turn control unavailable');
            context.concludeTurn();
          }
          return { content };
        },
      });
      if (typeof dispose !== 'function') throw new Error('DSH tool disposer unavailable');
      disposers.push(dispose);
    }
  } catch (error) {
    for (const dispose of disposers.reverse()) dispose();
    throw error;
  }
  return () => { for (const dispose of disposers.reverse()) dispose(); };
}
