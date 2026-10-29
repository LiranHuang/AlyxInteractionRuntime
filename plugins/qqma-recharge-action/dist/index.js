import { readFile } from "node:fs/promises";
import { extname } from "node:path";
import { defineToolPlugin } from "openclaw/plugin-sdk/tool-plugin";
import { runArsenalCatalogTool, runRechargeTool, runRecordingProductTool } from "./recharge-client.js";
import { PLUGIN_ID, TOOL_NAME, ARSENAL_CATALOG_TOOL_NAME, configSchema, ACTION_PARAMETERS, ARSENAL_CATALOG_ACTION_PARAMETERS } from "./tool-contract.js";
export * from "./tool-contract.js";
function jsonObject(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
}
function bridgeTextPayload(result) {
    const bridge = jsonObject(result._openclaw_tool_result_bridge);
    const textPayload = jsonObject(bridge?.text_payload);
    if (textPayload) {
        // Screenshot guidance is not the action outcome. Preserve model-owned
        // evidence and rejection facts without leaking raw capture/OCR internals.
        const payload = { ...textPayload };
        for (const field of [
            "ok", "status", "action", "terminal", "recorded", "source_category",
            "reason", "message", "required_action", "disposition", "unresolved_backend_usd_ledger", "family_traversal_complete", "executed", "skipped_click", "recovery_hint",
        ]) {
            if (Object.prototype.hasOwnProperty.call(result, field))
                payload[field] = result[field];
        }
        return payload;
    }
    return result;
}
function bridgeImages(result) {
    const bridge = jsonObject(result._openclaw_tool_result_bridge);
    const images = Array.isArray(bridge?.images) ? bridge.images : [];
    const out = [];
    for (const image of images) {
        const item = jsonObject(image);
        const path = String(item?.path ?? "").trim();
        if (item && path)
            out.push(item);
    }
    return out;
}
function imageMimeType(path) {
    const suffix = extname(path).toLowerCase();
    if (suffix === ".jpg" || suffix === ".jpeg")
        return "image/jpeg";
    if (suffix === ".webp")
        return "image/webp";
    if (suffix === ".gif")
        return "image/gif";
    return "image/png";
}
function payloadTextResult(payload) {
    return {
        content: [{ type: "text", text: JSON.stringify(payload, null, 2) }],
        details: payload,
    };
}
async function buildRechargeToolResult(result) {
    const images = bridgeImages(result);
    if (!images.length)
        return payloadTextResult(bridgeTextPayload(result));
    const content = [];
    for (const [index, image] of images.entries()) {
        const imagePath = String(image.path ?? "").trim();
        if (index === 0) {
            content.push({ type: "text", text: JSON.stringify(bridgeTextPayload(result), null, 2) });
        }
        // Preserve the backend's image identity through the native-content adapter.
        // Guidance names these roles; unlabelled adjacent images erase that binding.
        if (typeof image.role === "string" && image.role) {
            content.push({ type: "text", text: JSON.stringify({ image_index: index + 1, role: image.role }) });
        }
        const imageBytes = await readFile(imagePath);
        content.push({
            type: "image",
            data: imageBytes.toString("base64"),
            mimeType: imageMimeType(imagePath),
        });
    }
    return { content, details: bridgeTextPayload(result) };
}
export default defineToolPlugin({
    id: PLUGIN_ID,
    name: "QQMA Recharge Action",
    description: "Real internal recharge action tool for QQMA main-control sessions.",
    configSchema,
    tools: (tool) => [
        tool({
            name: TOOL_NAME,
            label: "QQMA Recharge Action",
            description: "Execute exactly one bounded QQAgent recharge action and return the fresh screenshot/result JSON for the next in-session decision.",
            parameters: ACTION_PARAMETERS,
            optional: true,
            factory: ({ config }) => {
                return {
                    name: TOOL_NAME,
                    label: "QQMA Recharge Action",
                    catalogMode: "direct-only",
                    description: "Execute exactly one bounded QQAgent recharge action and return the fresh screenshot/result JSON for the next in-session decision.",
                    parameters: ACTION_PARAMETERS,
                    execute: async (_toolCallId, params, signal) => {
                        signal?.throwIfAborted();
                        const { action, ...payload } = params;
                        const result = await runRechargeTool(action, payload, config, {
                            signal, toolCallId: _toolCallId,
                        });
                        const toolResult = await buildRechargeToolResult(result);
                        return {
                            ...toolResult,
                            terminate: Boolean(result.terminal),
                        };
                    },
                };
            },
        }),
        tool({
            name: ARSENAL_CATALOG_TOOL_NAME,
            label: "Arsenal Catalog Action",
            description: "Execute one bounded WOTB arsenal catalog scan action and return a fresh screenshot for catalog enumeration.",
            parameters: ARSENAL_CATALOG_ACTION_PARAMETERS,
            optional: true,
            factory: ({ config }) => {
                return {
                    name: ARSENAL_CATALOG_TOOL_NAME,
                    label: "Arsenal Catalog Action",
                    catalogMode: "direct-only",
                    description: "Execute one bounded WOTB arsenal catalog scan action and return a fresh screenshot for catalog enumeration.",
                    parameters: ARSENAL_CATALOG_ACTION_PARAMETERS,
                    execute: async (_toolCallId, params, signal) => {
                        signal?.throwIfAborted();
                        const { action, ...payload } = params;
                        if (action === "recording_product") {
                            const result = await runRecordingProductTool(payload, config, { signal, toolCallId: _toolCallId });
                            const toolResult = await buildRechargeToolResult(result);
                            return {
                                ...toolResult,
                                terminate: Boolean(result.terminal),
                            };
                        }
                        const result = await runArsenalCatalogTool(action, payload, config, { signal, toolCallId: _toolCallId });
                        const toolResult = await buildRechargeToolResult(result);
                        return {
                            ...toolResult,
                            terminate: Boolean(result.terminal),
                        };
                    },
                };
            },
        }),
    ],
});
//# sourceMappingURL=index.js.map