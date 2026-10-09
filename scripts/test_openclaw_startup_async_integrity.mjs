#!/usr/bin/env node
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const candidateDir = path.join(root, "artifacts", "openclaw_latency_20261003", "candidate");
const candidatePath = path.join(candidateDir, "server-startup-session-migration-CyosVREJ.mjs");

function predecessor() {
	return {
		sessionId: "session-id",
		status: "running",
		startedAt: 0,
		updatedAt: 0,
		lifecycleRevision: 1,
		lifecycleRunId: "run-id"
	};
}

async function loadCandidate(deps) {
	const source = await fs.readFile(candidatePath, "utf8");
	assert.match(source, /withOpenClawAgentDatabaseAsync\(database, async \(connection\)/);
	assert.doesNotMatch(source, /openOpenClawAgentDatabase\(/);
	const stripped = source.replace(/^import .*;\r?\n/gm, "");
	const names = [
		"isIncognitoSessionKey", "isSubagentSessionKey", "resolveAgentIdFromSessionKey", "hasGatewayLifecycleCoordinator",
		"resolveOpenClawStateSqlitePath", "readGatewayOwnerLease", "readActiveGatewayLockIdentity", "withOpenClawAgentDatabaseAsync",
		"withOpenClawAgentDatabaseReadOnly", "readSessionEntryRow", "readSessionEntriesByStatus", "hasSessionEntriesByStatus",
		"isSessionWorkAdmissionActive", "replaceSessionEntrySync", "buildAgentRunTerminalOutcome", "recordGatewaySessionRunFailure",
		"hasSubagentSessionRecoveryOwner"
	];
	const testPath = path.join(candidateDir, `.startup-async-test-${process.pid}-${Date.now()}.mjs`);
	await fs.writeFile(testPath, `const { ${names.join(", ")} } = globalThis.__startupAsyncIntegrityDeps;\n${stripped}\nexport { reconcileStartupOrphans as __testReconcileStartupOrphans };\n`);
	globalThis.__startupAsyncIntegrityDeps = deps;
	try {
		return await import(`${pathToFileURL(testPath).href}?test=${Date.now()}`);
	} finally {
		delete globalThis.__startupAsyncIntegrityDeps;
		await fs.unlink(testPath);
	}
}

function createScenario({ withAsync, ownerLive = () => true, assertCurrent = () => {} } = {}) {
	const writes = [];
	const logs = [];
	const entry = predecessor();
	const connection = { path: "/synthetic-agent.sqlite" };
	const deps = {
		isIncognitoSessionKey: () => false,
		isSubagentSessionKey: () => true,
		resolveAgentIdFromSessionKey: () => "agent",
		hasGatewayLifecycleCoordinator: () => true,
		resolveOpenClawStateSqlitePath: () => "/synthetic-state.sqlite",
		readGatewayOwnerLease: () => ownerLive() ? { state: "live", pid: process.pid, owner: "owner" } : undefined,
		readActiveGatewayLockIdentity: async () => ({ pid: process.pid, ownerId: "owner" }),
		withOpenClawAgentDatabaseReadOnly: () => ({ found: true, value: true }),
		readSessionEntriesByStatus: () => [{ entry, sessionKey: "agent:subagent" }],
		hasSessionEntriesByStatus: () => true,
		readSessionEntryRow: () => ({ entry }),
		isSessionWorkAdmissionActive: () => false,
		replaceSessionEntrySync: (_target, next) => writes.push(next),
		buildAgentRunTerminalOutcome: ({ error, endedAt }) => ({ error, endedAt }),
		recordGatewaySessionRunFailure: async (params) => {
			params.assertCommitAllowed();
			params.settleSession();
		},
		hasSubagentSessionRecoveryOwner: () => false,
		withOpenClawAgentDatabaseAsync: withAsync ?? (async (_database, operation, assertOwner) => {
			assertOwner();
			return await operation(connection);
		})
	};
	return {
		deps,
		writes,
		logs,
		async run() {
			const module = await loadCandidate(deps);
			return await module.__testReconcileStartupOrphans({ agentId: "agent", env: {} }, {
				info: (message) => logs.push(["info", message]),
				warn: (message) => logs.push(["warn", message])
			}, assertCurrent);
		}
	};
}

let admit;
const admission = new Promise((resolve) => { admit = resolve; });
let heartbeat = 0;
const asyncScenario = createScenario({
	withAsync: async (_database, operation, assertOwner) => {
		assertOwner();
		await admission;
		assertOwner();
		return await operation({ path: "/synthetic-agent.sqlite" });
	}
});
const interval = setInterval(() => { heartbeat += 1; }, 1);
try {
	const pending = asyncScenario.run();
	await new Promise((resolve) => setTimeout(resolve, 15));
	assert.ok(heartbeat > 0, "gateway event loop must continue while integrity admission awaits");
	assert.equal(asyncScenario.writes.length, 0, "orphan writes must wait for async admission");
	admit();
	await pending;
	assert.equal(asyncScenario.writes.length, 1);
} finally {
	clearInterval(interval);
}

const failedAdmission = createScenario({
	withAsync: async () => { throw new Error("integrity worker failed"); }
});
await assert.rejects(failedAdmission.run(), /integrity worker failed/);
assert.equal(failedAdmission.writes.length, 0, "failed admission must not fall back to synchronous open or write");

let ownerLive = true;
let ownerAdmit;
const ownerAdmission = new Promise((resolve) => { ownerAdmit = resolve; });
const ownerChanged = createScenario({
	ownerLive: () => ownerLive,
	withAsync: async (_database, operation, assertOwner) => {
		await ownerAdmission;
		assertOwner();
		return await operation({ path: "/synthetic-agent.sqlite" });
	}
});
const ownerPending = ownerChanged.run();
await new Promise((resolve) => setTimeout(resolve, 0));
ownerLive = false;
ownerAdmit();
await assert.rejects(ownerPending, /ownership changed/);
assert.equal(ownerChanged.writes.length, 0);

let cancelled = false;
let cancelAdmit;
const cancelAdmission = new Promise((resolve) => { cancelAdmit = resolve; });
const cancelledScenario = createScenario({
	assertCurrent: () => {
		if (cancelled) throw new Error("startup cancelled");
	},
	withAsync: async (_database, operation, assertOwner) => {
		await cancelAdmission;
		assertOwner();
		return await operation({ path: "/synthetic-agent.sqlite" });
	}
});
const cancelledPending = cancelledScenario.run();
await new Promise((resolve) => setTimeout(resolve, 0));
cancelled = true;
cancelAdmit();
await assert.rejects(cancelledPending, /startup cancelled/);
assert.equal(cancelledScenario.writes.length, 0);

console.log("PASS test_openclaw_startup_async_integrity");
