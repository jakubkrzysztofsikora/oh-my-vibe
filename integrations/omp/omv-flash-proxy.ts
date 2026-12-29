import { spawn, type ChildProcess } from "node:child_process";
import { homedir } from "node:os";
import { join } from "node:path";

type ExtensionApi = {
	registerProvider(name: string, config: Record<string, unknown>): void;
	on(event: string, handler: (event: unknown, ctx: ExtensionContext) => unknown): void;
	logger?: { warn?(message: string): void };
};

type ExtensionContext = {
	cwd?: string;
	sessionManager?: { getSessionId?(): string };
};

function resolveBinary(): string {
	const configured = process.env.OMV_FLASH_PROXY_BIN?.trim();
	if (configured) return configured;
	return join(homedir(), ".local", "bin", "omv-flash-proxy");
}

function waitForExit(child: ChildProcess, timeoutMs: number): Promise<boolean> {
	if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve(true);
	return new Promise((resolve) => {
		const onExit = () => {
			clearTimeout(timer);
			resolve(true);
		};
		const timer = setTimeout(() => {
			child.off("exit", onExit);
			resolve(false);
		}, timeoutMs);
		child.once("exit", onExit);
	});
}

async function postJson(url: string, body: unknown, timeoutMs: number): Promise<void> {
	const controller = new AbortController();
	const timer = setTimeout(() => controller.abort(), timeoutMs);
	try {
		const response = await fetch(url, {
			method: "POST",
			headers: { "content-type": "application/json" },
			body: JSON.stringify(body),
			signal: controller.signal,
		});
		await response.arrayBuffer().catch(() => {});
	} catch {
	} finally {
		clearTimeout(timer);
	}
}

function waitForUrl(child: ChildProcess): Promise<string> {
	const { promise, resolve, reject } = Promise.withResolvers<string>();
	let buffer = "";
	const timer = setTimeout(() => {
		cleanup();
		reject(new Error("omv-flash-proxy did not report a listen URL within 15s"));
	}, 15_000);
	const cleanup = () => {
		clearTimeout(timer);
		child.stdout?.off("data", onData);
		child.off("error", onError);
		child.off("exit", onExit);
	};
	const onData = (chunk: Buffer | string) => {
		buffer += chunk.toString();
		const lines = buffer.split("\n");
		buffer = lines.pop() ?? "";
		for (const line of lines) {
			const trimmed = line.trim();
			if (trimmed.startsWith("OMV_FLASH_PROXY_URL=")) {
				cleanup();
				resolve(trimmed.slice("OMV_FLASH_PROXY_URL=".length).trim());
				return;
			}
		}
	};
	const onError = (error: Error) => {
		cleanup();
		reject(error);
	};
	const onExit = (code: number | null, signal: string | null) => {
		cleanup();
		reject(new Error(`omv-flash-proxy exited before ready (code=${code}, signal=${signal})`));
	};
	child.stdout?.on("data", onData);
	child.on("error", onError);
	child.on("exit", onExit);
	return promise;
}

export default async function omvFlashProxy(pi: ExtensionApi) {
	const binary = resolveBinary();
	const child = spawn(binary, ["serve", "--watch-stdin"], {
		cwd: process.cwd(),
		env: process.env,
		stdio: ["pipe", "pipe", "pipe"],
	});
	child.stderr?.on("data", () => {});

	let proxyBase: string;
	try {
		const url = await waitForUrl(child);
		proxyBase = url.replace(/\/v1\/?$/, "");
	} catch (error) {
		try {
			child.kill();
		} catch {}
		pi.logger?.warn?.(`omv-flash-proxy unavailable: ${String(error)}`);
		return;
	}

	pi.registerProvider("omv", {
		baseUrl: `${proxyBase}/v1`,
		apiKey: "omv-local",
		api: "openai-completions",
		models: [
			{
				id: "mistral-5-flash",
				name: "OMV Mistral 5 Flash",
				api: "openai-completions",
				reasoning: false,
				input: ["text"],
				cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
				contextWindow: 1048576,
				maxTokens: 32768,
			},
		],
	});

	let activeSessionId = "";
	let stopping = false;

	const closeSession = async (sessionId: string) => {
		if (!sessionId) return;
		await postJson(`${proxyBase}/_omv/close`, { session_id: sessionId }, 500);
	};

	const registerCurrentSession = async (_event: unknown, ctx: ExtensionContext) => {
		if (stopping) return;
		const sessionId = ctx?.sessionManager?.getSessionId?.() ?? "";
		if (!sessionId) return;
		const previous = activeSessionId;
		if (previous && previous !== sessionId) await closeSession(previous);
		activeSessionId = sessionId;
		await postJson(
			`${proxyBase}/_omv/register`,
			{ session_id: sessionId, cwd: ctx?.cwd ?? process.cwd() },
			750,
		);
	};

	const stopProxy = async () => {
		if (stopping) return;
		stopping = true;
		try {
			child.stdin?.end();
		} catch {}
		if (!(await waitForExit(child, 700))) {
			try {
				child.kill("SIGTERM");
			} catch {}
			if (!(await waitForExit(child, 250))) {
				try {
					child.kill("SIGKILL");
				} catch {}
			}
		}
	};

	for (const event of ["session_start", "session_switch", "session_branch", "session_tree"]) {
		pi.on(event, registerCurrentSession);
	}

	pi.on("session_shutdown", async (_event, ctx) => {
		if (stopping) return;
		const currentSessionId = ctx?.sessionManager?.getSessionId?.() ?? "";
		const ids = new Set<string>();
		if (activeSessionId) ids.add(activeSessionId);
		if (currentSessionId) ids.add(currentSessionId);
		activeSessionId = "";
		await Promise.all([...ids].map(closeSession));
		await stopProxy();
	});

	process.once("exit", () => {
		try {
			child.stdin?.end();
			child.kill();
		} catch {}
	});
}
