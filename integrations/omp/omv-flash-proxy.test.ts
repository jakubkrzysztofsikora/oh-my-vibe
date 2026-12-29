import { afterEach, expect, test } from "bun:test";
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import omvFlashProxy from "./omv-flash-proxy";

type Handler = (event: unknown, ctx: MockContext) => unknown;
type MockContext = {
	cwd: string;
	sessionManager: { getSessionId(): string };
};

type ExtensionHarness = {
	baseUrl: string;
	providers: Map<string, Record<string, unknown>>;
	emit(event: string, ctx: MockContext): Promise<void>;
	logPath: string;
	pidFile: string;
	cleanup(): Promise<void>;
};

const temporaryDirs: string[] = [];

afterEach(() => {
	for (const dir of temporaryDirs.splice(0)) {
		rmSync(dir, { recursive: true, force: true });
	}
});

const FAKE_PROXY = `#!/usr/bin/env bun
import { appendFileSync, unlinkSync, writeFileSync } from "node:fs";

const logPath = process.env.FAKE_LOG;
const pidFile = process.env.FAKE_PID_FILE;
writeFileSync(pidFile, String(process.pid));
const log = (entry) => appendFileSync(logPath, JSON.stringify(entry) + "\\n");

const server = Bun.serve({
	hostname: "127.0.0.1",
	port: 0,
	async fetch(request) {
		const url = new URL(request.url);
		const body = await request.text();
		log({ method: request.method, path: url.pathname, body });
		return Response.json({ ok: true });
	},
});
console.log(\`OMV_FLASH_PROXY_BASE=http://127.0.0.1:\${server.port}\`);
console.log(\`OMV_FLASH_PROXY_URL=http://127.0.0.1:\${server.port}/v1\`);

let stopping = false;
function stop() {
	if (stopping) return;
	stopping = true;
	server.stop(true);
	try {
		unlinkSync(pidFile);
	} catch {}
	process.exit(0);
}
process.stdin.resume();
process.stdin.on("end", stop);
process.stdin.on("close", stop);
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
setTimeout(stop, 5000);
`;

function waitUntil(predicate: () => boolean, timeoutMs = 1500): Promise<boolean> {
	const deadline = Date.now() + timeoutMs;
	return new Promise((resolve) => {
		const tick = () => {
			if (predicate()) return resolve(true);
			if (Date.now() >= deadline) return resolve(false);
			setTimeout(tick, 25);
		};
		tick();
	});
}

function pidAlive(pid: number): boolean {
	try {
		process.kill(pid, 0);
		return true;
	} catch {
		return false;
	}
}

async function startExtension(): Promise<ExtensionHarness> {
	const dir = mkdtempSync(join(tmpdir(), "omv-flash-extension-test-"));
	temporaryDirs.push(dir);
	const script = join(dir, "fake-proxy.mjs");
	const logPath = join(dir, "requests.jsonl");
	const pidFile = join(dir, "pid");
	writeFileSync(script, FAKE_PROXY);
	chmodSync(script, 0o755);
	writeFileSync(logPath, "");
	const previousBinary = process.env.OMV_FLASH_PROXY_BIN;
	const previousLog = process.env.FAKE_LOG;
	const previousPid = process.env.FAKE_PID_FILE;
	process.env.OMV_FLASH_PROXY_BIN = script;
	process.env.FAKE_LOG = logPath;
	process.env.FAKE_PID_FILE = pidFile;

	const providers = new Map<string, Record<string, unknown>>();
	const handlers = new Map<string, Handler[]>();
	const warnings: string[] = [];
	const pi = {
		registerProvider(name: string, config: Record<string, unknown>) {
			providers.set(name, config);
		},
		on(event: string, handler: Handler) {
			handlers.set(event, [...(handlers.get(event) ?? []), handler]);
		},
		logger: {
			warn(message: string) {
				warnings.push(message);
			},
		},
	};
	await omvFlashProxy(pi as never);
	const config = providers.get("omv");
	if (!config) throw new Error(`omv provider was not registered: ${warnings.join("; ")}`);
	const baseUrl = String(config.baseUrl).replace(/\/v1$/, "");
	const emit = async (event: string, ctx: MockContext) => {
		for (const handler of handlers.get(event) ?? []) await handler({}, ctx);
	};
	const cleanup = async () => {
		if (existsSync(pidFile)) {
			const pid = Number(readFileSync(pidFile, "utf8"));
			if (Number.isFinite(pid) && pidAlive(pid)) {
				try {
					process.kill(pid, "SIGKILL");
				} catch {}
			}
		}
		if (previousBinary === undefined) delete process.env.OMV_FLASH_PROXY_BIN;
		else process.env.OMV_FLASH_PROXY_BIN = previousBinary;
		if (previousLog === undefined) delete process.env.FAKE_LOG;
		else process.env.FAKE_LOG = previousLog;
		if (previousPid === undefined) delete process.env.FAKE_PID_FILE;
		else process.env.FAKE_PID_FILE = previousPid;
	};
	return { baseUrl, providers, emit, logPath, pidFile, cleanup };
}

function requests(logPath: string): Array<{ method: string; path: string; body: string }> {
	return readFileSync(logPath, "utf8")
		.split("\n")
		.filter(Boolean)
		.map((line) => JSON.parse(line));
}

function context(sessionId: string, cwd = "/tmp"): MockContext {
	return {
		cwd,
		sessionManager: { getSessionId: () => sessionId },
	};
}

test("session_switch closes the previous session and registers the new one", async () => {
	const harness = await startExtension();
	try {
		await harness.emit("session_start", context("session-one"));
		expect(await waitUntil(() => requests(harness.logPath).some((entry) => entry.path === "/_omv/register"))).toBe(true);
		await harness.emit("session_switch", context("session-two"));
		expect(
			await waitUntil(() =>
				requests(harness.logPath).some(
					(entry) => entry.path === "/_omv/register" && entry.body.includes("session-two"),
				),
			),
		).toBe(true);
		const seen = requests(harness.logPath);
		expect(seen.some((entry) => entry.path === "/_omv/close" && entry.body.includes("session-one"))).toBe(true);
	} finally {
		await harness.cleanup();
	}
});

test("session_shutdown closes the listener even when the OMP process stays alive", async () => {
	const harness = await startExtension();
	try {
		await harness.emit("session_start", context("session-shutdown"));
		expect(await waitUntil(() => requests(harness.logPath).some((entry) => entry.path === "/_omv/register"))).toBe(true);
		const pid = Number(readFileSync(harness.pidFile, "utf8"));
		expect(pidAlive(pid)).toBe(true);

		await harness.emit("session_shutdown", context("session-shutdown"));
		expect(await waitUntil(() => !pidAlive(pid), 1200)).toBe(true);
		let listenerClosed = false;
		try {
			await fetch(`${harness.baseUrl}/health`, { signal: AbortSignal.timeout(200) });
		} catch {
			listenerClosed = true;
		}
		expect(listenerClosed).toBe(true);
	} finally {
		await harness.cleanup();
	}
});
