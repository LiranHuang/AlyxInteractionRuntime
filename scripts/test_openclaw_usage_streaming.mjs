#!/usr/bin/env node
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { pathToFileURL } from "node:url";

const openclawDist = process.env.ALYX_OPENCLAW_DIST
	|| path.resolve(path.dirname(process.execPath), "../lib/node_modules/openclaw/dist");

async function importUniqueOpenClawModule(prefix, requiredExports) {
	const candidates = fs.readdirSync(openclawDist)
		.filter((name) => name.startsWith(prefix) && name.endsWith(".mjs"))
		.sort();
	const matching = [];
	for (const name of candidates) {
		const modulePath = path.join(openclawDist, name);
		const module = await import(pathToFileURL(modulePath).href);
		const resolved = Object.values(module).reduce((exportsByName, value) => {
			if (typeof value === "function" && requiredExports.includes(value.name)) {
				exportsByName[value.name] = value;
			}
			return exportsByName;
		}, {});
		if (requiredExports.every((exportName) => typeof resolved[exportName] === "function")) {
			matching.push({ exports: resolved, modulePath });
		}
	}
	assert.equal(
		matching.length,
		1,
		`expected exactly one ${prefix} module with exports ${requiredExports.join(", ")} in ${openclawDist}, found ${matching.map(({ modulePath }) => modulePath).join(", ")}`
	);
	return matching[0].exports;
}

const { selectVisibleTranscriptEvents } = await importUniqueOpenClawModule(
	"transcript-visible-events-",
	["selectVisibleTranscriptEvents"]
);
const { parseUsageCostTranscriptRecord, computeUsageTokenTotals } = await importUniqueOpenClawModule(
	"session-cost-usage-collection-",
	["parseUsageCostTranscriptRecord", "computeUsageTokenTotals"]
);

const pageRows = 1;

function makeUsageEvent(seq, usage, options = {}) {
	return {
		type: options.type ?? "message",
		id: options.id ?? `entry-${seq}`,
		...Object.hasOwn(options, "parentId") ? { parentId: options.parentId } : { parentId: seq === 1 ? null : `entry-${seq - 1}` },
		...options.targetId === undefined ? {} : { targetId: options.targetId },
		message: {
			role: "assistant",
			timestamp: 1767225600000,
			provider: "test",
			model: "streaming",
			usage
		},
		...options.padding ? { padding: options.padding } : {}
	};
}

function legacyTotals(events) {
	const result = { countedRecords: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0, totalCost: 0 };
	for (const event of selectVisibleTranscriptEvents(events)) {
		const parsed = parseUsageCostTranscriptRecord(event);
		if (!parsed?.usage || !parsed.timestamp) continue;
		const totals = computeUsageTokenTotals(parsed.usage);
		result.countedRecords += 1;
		result.input += totals.input;
		result.output += totals.output;
		result.cacheRead += totals.cacheRead;
		result.cacheWrite += totals.cacheWrite;
		result.total += totals.totalTokens;
		result.totalCost += parsed.costTotal ?? 0;
	}
	return result;
}

function rollupTotals(entry) {
	const result = { countedRecords: entry.countedRecords, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0, totalCost: 0 };
	for (const bucket of Object.values(entry.rollup.buckets)) {
		result.input += bucket.totals.input;
		result.output += bucket.totals.output;
		result.cacheRead += bucket.totals.cacheRead;
		result.cacheWrite += bucket.totals.cacheWrite;
		result.total += bucket.totals.totalTokens;
		result.totalCost += bucket.totals.totalCost;
	}
	result.input += entry.rollup.untimestamped.totals.input;
	result.output += entry.rollup.untimestamped.totals.output;
	result.cacheRead += entry.rollup.untimestamped.totals.cacheRead;
	result.cacheWrite += entry.rollup.untimestamped.totals.cacheWrite;
	result.total += entry.rollup.untimestamped.totals.totalTokens;
	result.totalCost += entry.rollup.untimestamped.totals.totalCost;
	return result;
}

async function importInstalledScanner() {
	const workerCandidates = fs.readdirSync(openclawDist)
		.filter((name) => name.startsWith("session-cost-usage-worker-") && name.endsWith(".mjs"))
		.sort();
	assert.equal(workerCandidates.length, 1, `expected one installed usage worker in ${openclawDist}`);
	const workerPath = path.join(openclawDist, workerCandidates[0]);
	const source = await fs.promises.readFile(workerPath, "utf8");
	assert.match(source, /function scanSqliteUsageRollup\(params\)/);
	assert.doesNotMatch(source, /const rows = await params\.readRows\(scope, afterSeq, maxSeq\)/);
	const distUrl = pathToFileURL(`${openclawDist}${path.sep}`).href;
	const linkedSource = source.replace(/(from\s+|import\s+)"(\.\/[^\"]+\.mjs)"/g, (_match, prefix, specifier) => (
		`${prefix}"${new URL(specifier, distUrl).href}"`
	));
	const testModule = path.join(os.tmpdir(), `.usage-streaming-test-${process.pid}-${Date.now()}.mjs`);
	await fs.promises.writeFile(testModule, `${linkedSource}\nexport { scanSqliteUsageRollup as __testScanSqliteUsageRollup };\n`);
	try {
		return await import(`${pathToFileURL(testModule).href}?test=${Date.now()}`);
	} finally {
		await fs.promises.unlink(testModule);
	}
}

function createFixture(events) {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), "openclaw-usage-streaming-"));
	const databasePath = path.join(dir, "fixture.sqlite");
	const database = new DatabaseSync(databasePath);
	database.exec("CREATE TABLE transcript_events (session_id TEXT NOT NULL, seq INTEGER NOT NULL, event_json TEXT NOT NULL, PRIMARY KEY (session_id, seq))");
	const insert = database.prepare("INSERT INTO transcript_events (session_id, seq, event_json) VALUES (?, ?, ?)");
	for (const [index, event] of events.entries()) insert.run("session", index + 1, JSON.stringify(event));
	const size = fs.statSync(databasePath).size;
	let largestPage = 0;
	let largestRows = 0;
	return {
		file: {
			kind: "sqlite",
			filePath: "sqlite:agent:session:/tmp/openclaw-usage-streaming-store.json",
			maxSeq: events.length,
			eventCount: events.length,
			size,
			mtimeMs: 0
		},
		access: {
			readSqliteStats: async () => [{ sizeBytes: size, eventCount: events.length, maxSeq: events.length, lastMutationAtMs: 0 }]
		},
		async readRows(_scope, afterSeq, throughSeq, limit = pageRows) {
			assert.ok(limit <= pageRows, "SQLite reader must keep each materialized page bounded");
			const rows = database.prepare("SELECT seq, event_json FROM transcript_events WHERE session_id = ? AND seq > ? AND seq <= ? ORDER BY seq LIMIT ?").all("session", afterSeq, throughSeq, limit).map((row) => ({ seq: row.seq, event: JSON.parse(row.event_json) }));
			largestRows = Math.max(largestRows, rows.length);
			largestPage = Math.max(largestPage, rows.reduce((total, row) => total + Buffer.byteLength(JSON.stringify(row.event)), 0));
			return rows;
		},
		metrics: () => ({ largestPage, largestRows }),
		cleanup() {
			database.close();
			fs.rmSync(dir, { recursive: true, force: true });
		}
	};
}

async function scan(scanner, fixture, options = {}) {
	return await scanner({
		file: { ...fixture.file, ...options.file },
		access: fixture.access,
		resolveCosts: async (pairs) => pairs.map(() => undefined),
		readRows: fixture.readRows,
		previous: options.previous
	});
}

const installedWorker = await importInstalledScanner();
const scanSqliteUsageRollup = installedWorker.__testScanSqliteUsageRollup;

const branchEvents = [
	makeUsageEvent(1, { input: 3, output: 2, cacheRead: 1, cacheWrite: 1, total: 7, cost: { total: 0.03 } }, { id: "root", parentId: null }),
	makeUsageEvent(2, { input: 5, output: 4, cacheRead: 2, total: 11, cost: { total: 0.05 } }, { id: "kept", parentId: "root" }),
	makeUsageEvent(3, { input: 100, output: 100, total: 200 }, { id: "hidden", parentId: "root" }),
	{ type: "leaf", id: "leaf", parentId: "root", targetId: "kept" }
];
const branchFixture = createFixture(branchEvents);
try {
	assert.deepEqual(rollupTotals(await scan(scanSqliteUsageRollup, branchFixture)), legacyTotals(branchEvents), "active branch accounting must match the legacy visible-path selector");
} finally {
	branchFixture.cleanup();
}

const appendEvents = [
	makeUsageEvent(1, { input: 1, output: 1, total: 2 }, { id: "root", parentId: null }),
	makeUsageEvent(2, { input: 2, output: 2, total: 4 }, { id: "first", parentId: "root" }),
	makeUsageEvent(3, { input: 3, output: 3, total: 6 }, { id: "second", parentId: "first" }),
	makeUsageEvent(4, { input: 4, output: 4, total: 8 }, { id: "third", parentId: "second" })
];
const appendFixture = createFixture(appendEvents);
try {
	const initial = await scan(scanSqliteUsageRollup, appendFixture, { file: { maxSeq: 2, eventCount: 2 } });
	const appended = await scan(scanSqliteUsageRollup, appendFixture, { previous: initial });
	assert.deepEqual(rollupTotals(appended), legacyTotals(appendEvents), "append-only cache reuse must preserve complete totals");
	assert.equal(appended.checkpoint.maxSeq, 4);
} finally {
	appendFixture.cleanup();
}

const malformedAndLeafChanged = [
	makeUsageEvent(1, { input: 1, output: 1, total: 2 }, { id: "root", parentId: null }),
	null,
	makeUsageEvent(3, { input: 7, output: 7, total: 14 }, { id: "left", parentId: "root" }),
	makeUsageEvent(4, { input: 9, output: 9, total: 18 }, { id: "right", parentId: "root" }),
	{ type: "leaf", id: "choose-left", parentId: "root", targetId: "left" },
	{ type: "leaf", id: "choose-right", parentId: "left", targetId: "right" }
];
const malformedFixture = createFixture(malformedAndLeafChanged);
try {
	assert.deepEqual(rollupTotals(await scan(scanSqliteUsageRollup, malformedFixture)), legacyTotals(malformedAndLeafChanged), "malformed records and later leaf changes must use the same active branch as legacy selection");
} finally {
	malformedFixture.cleanup();
}

const payload = "x".repeat(1024 * 1024);
const largeEvents = Array.from({ length: 520 }, (_, index) => makeUsageEvent(index + 1, { input: 3, output: 2, total: 5 }, { padding: payload }));
const largeFixture = createFixture(largeEvents);
try {
	assert.ok(largeFixture.file.size > 512 * 1024 * 1024, "fixture must exceed the worker old-generation cap in aggregate");
	assert.deepEqual(rollupTotals(await scan(scanSqliteUsageRollup, largeFixture)), legacyTotals(largeEvents), "paged scan must preserve exact usage totals");
	const metrics = largeFixture.metrics();
	assert.ok(metrics.largestRows <= pageRows);
	assert.ok(metrics.largestPage < 64 * 1024 * 1024, "each materialized page must remain below the worker cap");
} finally {
	largeFixture.cleanup();
}

console.log("PASS test_openclaw_usage_streaming");
