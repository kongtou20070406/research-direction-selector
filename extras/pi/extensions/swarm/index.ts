/**
 * RDS User-Triggered Swarm Extension for pi
 *
 * Exposes 12 explicit `swarm_*` tools and the `/swarm` slash command backed by
 * `rds swarm _rpc <cmd>` (UTF-8 JSON over stdin; zero untrusted text on shell argv).
 * Performs zero I/O or background spawning when loaded.
 */

import { spawn } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const str = Type.String();
const optStr = Type.Optional(Type.String());
const optBool = Type.Optional(Type.Boolean());
const optInt = (min: number, max?: number) =>
	Type.Optional(Type.Integer(max !== undefined ? { minimum: min, maximum: max } : { minimum: min }));
const optStrs = Type.Optional(Type.Array(Type.String()));
const optMode = Type.Optional(Type.Union([Type.Literal("inherit"), Type.Literal("share"), Type.Literal("branch")]));
const optHarness = Type.Optional(
	Type.String({ description: "Harness id: auto|pi|agy|codex|claude|gemini|<custom>" }),
);
const optTier = Type.Optional(
	Type.Union([Type.Literal("bulk-free"), Type.Literal("workhorse"), Type.Literal("flagship"), Type.Literal("redteam")]),
);
const optRefs = Type.Optional(Type.Array(Type.Union([Type.String(), Type.Record(Type.String(), Type.Unknown())])));

interface ToolDef {
	name: string;
	cmd: string;
	description: string;
	parameters: ReturnType<typeof Type.Object>;
}

const TOOL_DEFS: ToolDef[] = [
	{
		name: "swarm_init",
		cmd: "init",
		description: "Initialize a user-triggered RDS Swarm (SQLite WAL + pi workers).",
		parameters: Type.Object(
			{
				title: str,
				project_root: optStr,
				model: optStr,
				harness: optHarness,
				tier: optTier,
				effort: optStr,
				fast: optBool,
				ir_contract: optStr,
				workspace_mode: optMode,
				base_ref: optStr,
				max_parallel: optInt(1, 32),
				max_workers: optInt(1, 256),
				max_depth: optInt(1, 16),
				token_budget: optInt(0),
				timeout_sec: optInt(1, 7200),
				verify_cmd: optStr,
				request_id: optStr,
			},
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_add",
		cmd: "add",
		description: "Add one or more wave-1 (or --from) workers to a swarm.",
		parameters: Type.Object(
			{
				swarm_id: str,
				name: str,
				n: optInt(1, 32),
				brief: optStr,
				tasks: optStrs,
				from: optStrs,
				write: optBool,
				harness: optHarness,
				model: optStr,
				tier: optTier,
				auto_escalate: optBool,
				effort: optStr,
				fast: optBool,
				write_scope: optStrs,
				protect: optStrs,
				ir_contract: optStr,
				workspace_mode: optMode,
				verify_cmd: optStr,
				context_refs: optRefs,
				token_budget: optInt(0),
				max_depth: optInt(1, 16),
				suspend: optBool,
				auto_rework: optInt(0, 10),
				timeout_sec: optInt(1, 7200),
				request_id: optStr,
				project_root: optStr,
			},
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_expand",
		cmd: "expand",
		description: "Expand next-wave workers from verified done parents with active tombstones injected.",
		parameters: Type.Object(
			{
				swarm_id: str,
				name: str,
				from: Type.Array(Type.String(), { minItems: 1 }),
				n: optInt(1, 32),
				brief: optStr,
				tasks: optStrs,
				write: optBool,
				allow_unverified: optBool,
				harness: optHarness,
				model: optStr,
				tier: optTier,
				auto_escalate: optBool,
				effort: optStr,
				fast: optBool,
				write_scope: optStrs,
				protect: optStrs,
				ir_contract: optStr,
				workspace_mode: optMode,
				verify_cmd: optStr,
				context_refs: optRefs,
				token_budget: optInt(0),
				max_depth: optInt(1, 16),
				suspend: optBool,
				auto_rework: optInt(0, 10),
				timeout_sec: optInt(1, 7200),
				request_id: optStr,
				project_root: optStr,
			},
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_status",
		cmd: "status",
		description: "Reap dead supervisors and return compact swarm status, counts, and tombstones.",
		parameters: Type.Object(
			{ swarm_id: str, wave: optInt(1), request_id: optStr, project_root: optStr },
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_board",
		cmd: "board",
		description: "Read cursor-paginated swarm board posts.",
		parameters: Type.Object(
			{ swarm_id: str, after: optInt(0), limit: optInt(1, 100), request_id: optStr, project_root: optStr },
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_post",
		cmd: "post",
		description: "Post to the swarm board; @mentioning a done worker wakes it once.",
		parameters: Type.Object(
			{ swarm_id: str, body: str, author: optStr, artifacts: optStrs, request_id: optStr, project_root: optStr },
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_prune",
		cmd: "prune",
		description: "Prune a branch and record an active tombstone (reason + evidence) for future waves.",
		parameters: Type.Object(
			{
				swarm_id: str,
				worker: str,
				reason: Type.String({ minLength: 1 }),
				evidence: Type.String({ minLength: 1 }),
				do_not_retry: optBool,
				cleanup: optBool,
				request_id: optStr,
				project_root: optStr,
			},
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_kill",
		cmd: "kill",
		description: "Terminate an active worker (child process tree first, then supervisor).",
		parameters: Type.Object(
			{ swarm_id: str, worker: str, reason: optStr, request_id: optStr, project_root: optStr },
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_verify",
		cmd: "verify",
		description: "Run or re-run the trusted local verifier command on a worker.",
		parameters: Type.Object(
			{ swarm_id: str, worker: str, cmd: optStr, request_id: optStr, project_root: optStr },
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_summary",
		cmd: "summary",
		description: "Return compact synthesis of wave winners, pruned tombstones, and metrics.",
		parameters: Type.Object({ swarm_id: str, request_id: optStr, project_root: optStr }, { additionalProperties: false }),
	},
	{
		name: "swarm_model",
		cmd: "model",
		description: "Read or update the swarm default model.",
		parameters: Type.Object({ swarm_id: str, model: optStr, request_id: optStr, project_root: optStr }, { additionalProperties: false }),
	},
	{
		name: "swarm_call",
		cmd: "call",
		description: "RLM recursive child coroutine spawn (depth < max_depth) inheriting budget and lossless context_refs.",
		parameters: Type.Object(
			{
				swarm_id: str,
				parent_worker: str,
				name: str,
				brief: str,
				harness: optHarness,
				model: optStr,
				tier: optTier,
				auto_escalate: optBool,
				effort: optStr,
				fast: optBool,
				write_scope: optStrs,
				protect: optStrs,
				ir_contract: optStr,
				workspace_mode: optMode,
				write: optBool,
				suspend: optBool,
				context_refs: optRefs,
				token_budget: optInt(0),
				max_depth: optInt(1, 16),
				verify_cmd: optStr,
				auto_rework: optInt(0, 10),
				timeout_sec: optInt(1, 7200),
				request_id: optStr,
				project_root: optStr,
			},
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_resume",
		cmd: "resume",
		description: "Wake a suspended or done coroutine in-place via native harness session ID.",
		parameters: Type.Object(
			{
				swarm_id: str,
				worker: str,
				message: str,
				context_refs: optRefs,
				suspend: optBool,
				write: optBool,
				verify_cmd: optStr,
				auto_rework: optInt(0, 10),
				timeout_sec: optInt(1, 7200),
				request_id: optStr,
				project_root: optStr,
			},
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_a2a",
		cmd: "a2a",
		description: "Point-to-point agent delivery with lossless context_refs (no global board spam).",
		parameters: Type.Object(
			{
				swarm_id: str,
				from_worker: optStr,
				to_worker: str,
				message: str,
				context_refs: optRefs,
				wake: optBool,
				request_id: optStr,
				project_root: optStr,
			},
			{ additionalProperties: false },
		),
	},
	{
		name: "swarm_harnesses",
		cmd: "harnesses",
		description: "Probe local harness CLIs (pi, agy, codex, claude, gemini, custom), versions, auth, and latencies.",
		parameters: Type.Object({ include_version: optBool, timeout: optInt(1, 30) }, { additionalProperties: false }),
	},
	{
		name: "swarm_finalize",
		cmd: "finalize",
		description: "Finalize a swarm and optionally archive and remove worktrees.",
		parameters: Type.Object({ swarm_id: str, cleanup: optBool, request_id: optStr, project_root: optStr }, { additionalProperties: false }),
	},
];

function tokenizeArgs(raw: string): string[] {
	const tokens: string[] = [];
	let cur = "";
	let quote: "'" | '"' | null = null;
	for (let i = 0; i < raw.length; i++) {
		const ch = raw[i];
		if (quote) {
			if (ch === "\\" && quote === '"' && i + 1 < raw.length) {
				cur += raw[++i];
			} else if (ch === quote) {
				quote = null;
			} else {
				cur += ch;
			}
		} else if (ch === "'" || ch === '"') {
			quote = ch;
		} else if (/\s/.test(ch)) {
			if (cur) {
				tokens.push(cur);
				cur = "";
			}
		} else {
			cur += ch;
		}
	}
	if (cur) tokens.push(cur);
	return tokens;
}

function spawnRdsRpc(cmd: string, payload: Record<string, unknown>, signal?: AbortSignal): Promise<string> {
	return new Promise((resolve, reject) => {
		if (!/^[a-z_]+$/.test(cmd)) {
			reject(new Error(`invalid swarm rpc verb: ${cmd}`));
			return;
		}
		const isWin = process.platform === "win32";
		const exe = isWin ? process.env.ComSpec || "cmd.exe" : "rds";
		const argv = isWin ? ["/d", "/s", "/c", "rds", "swarm", "_rpc", cmd] : ["swarm", "_rpc", cmd];
		const child = spawn(exe, argv, { shell: false, windowsHide: true, stdio: ["pipe", "pipe", "pipe"] });
		let stdout = "";
		let stderr = "";
		child.stdout.on("data", (chunk) => {
			stdout += chunk.toString("utf8");
			if (stdout.length > 1_000_000) child.kill();
		});
		child.stderr.on("data", (chunk) => {
			stderr = (stderr + chunk.toString("utf8")).slice(-4000);
		});
		const onAbort = () => child.kill();
		signal?.addEventListener("abort", onAbort, { once: true });
		child.on("error", reject);
		child.on("close", (code) => {
			signal?.removeEventListener("abort", onAbort);
			const trimmed = stdout.trim();
			if (trimmed) {
				resolve(trimmed);
			} else if (code !== 0) {
				reject(new Error(stderr.trim() || `rds swarm exited ${code}`));
			} else {
				resolve("{}");
			}
		});
		child.stdin.write(JSON.stringify(payload), "utf8");
		child.stdin.end();
	});
}

function spawnRdsCli(args: string[], signal?: AbortSignal): Promise<string> {
	return new Promise((resolve, reject) => {
		const isWin = process.platform === "win32";
		const exe = isWin ? process.env.ComSpec || "cmd.exe" : "rds";
		const argv = isWin ? ["/d", "/s", "/c", "rds", "swarm", ...args] : ["swarm", ...args];
		const child = spawn(exe, argv, { shell: false, windowsHide: true, stdio: ["ignore", "pipe", "pipe"] });
		let stdout = "";
		let stderr = "";
		child.stdout.on("data", (chunk) => {
			stdout += chunk.toString("utf8");
			if (stdout.length > 1_000_000) child.kill();
		});
		child.stderr.on("data", (chunk) => {
			stderr = (stderr + chunk.toString("utf8")).slice(-4000);
		});
		const onAbort = () => child.kill();
		signal?.addEventListener("abort", onAbort, { once: true });
		child.on("error", reject);
		child.on("close", (code) => {
			signal?.removeEventListener("abort", onAbort);
			const out = stdout.trim() || stderr.trim();
			if (code !== 0 && !out) reject(new Error(`rds swarm exited ${code}`));
			else resolve(out);
		});
	});
}

function hasLocalContextGraph(cwd: string): boolean {
	for (const sub of ["context_graph", "graph"]) {
		try {
			if (fs.existsSync(path.join(cwd, ".rds", sub, "nodes.jsonl"))) return true;
		} catch {
			// ignore unreadable paths
		}
	}
	return false;
}

function spawnRdsPipe(args: string[], stdinText: string | null, timeoutMs: number): Promise<string> {
	return new Promise((resolve) => {
		const isWin = process.platform === "win32";
		const exe = isWin ? process.env.ComSpec || "cmd.exe" : "rds";
		const argv = isWin ? ["/d", "/s", "/c", "rds", ...args] : args;
		const child = spawn(exe, argv, {
			shell: false,
			windowsHide: true,
			stdio: [stdinText !== null ? "pipe" : "ignore", "pipe", "ignore"],
		});
		let stdout = "";
		const timer = setTimeout(() => {
			try {
				child.kill();
			} catch {
				// ignore kill race
			}
			resolve("");
		}, timeoutMs);
		child.stdout?.on("data", (chunk) => {
			stdout += chunk.toString("utf8");
			if (stdout.length > 64_000) child.kill();
		});
		child.on("error", () => {
			clearTimeout(timer);
			resolve("");
		});
		child.on("close", (code) => {
			clearTimeout(timer);
			resolve(code === 0 ? stdout.trim() : "");
		});
		if (stdinText !== null && child.stdin) {
			child.stdin.write(stdinText, "utf8");
			child.stdin.end();
		}
	});
}

function extractCtxBlocks(text: string): string[] {
	const out: string[] = [];
	const re = /^[ \t]*(`{3,}|~{3,})[ \t]*ctx[ \t]*\r?\n([\s\S]*?)^[ \t]*\1[ \t]*$/gim;
	let m: RegExpExecArray | null;
	while ((m = re.exec(text)) !== null) {
		const body = (m[2] || "").trim();
		if (body) out.push(body);
	}
	return out;
}

export default function registerSwarm(pi: ExtensionAPI): void {
	for (const def of TOOL_DEFS) {
		pi.registerTool({
			name: def.name,
			label: def.name,
			description: `${def.description} Explicit user-triggered orchestration only.`,
			parameters: def.parameters,
			async execute(_toolCallId, params, signal) {
				const raw = await spawnRdsRpc(def.cmd, (params || {}) as Record<string, unknown>, signal);
				let details: unknown;
				try {
					details = JSON.parse(raw);
				} catch {
					details = { ok: false, error_code: "INVALID_JSON", error: "invalid rds swarm response" };
				}
				return { content: [{ type: "text", text: JSON.stringify(details) }], details };
			},
		});
	}

	pi.registerCommand("swarm", {
		description: "Explicit user-triggered RDS Swarm control: init|add|expand|status|board|post|prune|kill|verify|summary|finalize",
		handler: async (args, ctx) => {
			const tokens = tokenizeArgs(args || "");
			const finalArgs = tokens.length > 0 ? tokens : ["--help"];
			const result = await spawnRdsCli(finalArgs, undefined);
			ctx.ui.notify(result || "ok", "info");
		},
	});

	// Zero-load-I/O context graph wake + ```ctx auto-capture hooks (guarded for mock ExtensionAPI).
	const piAny = pi as unknown as { on?: (event: string, fn: (...a: unknown[]) => unknown) => void };
	if (typeof piAny.on === "function") {
		let woke = false;
		piAny.on("before_agent_start", async (event: unknown, ctx: unknown) => {
			if (woke) return;
			woke = true;
			const cwd = String((ctx as { cwd?: string } | undefined)?.cwd || process.cwd());
			if (!hasLocalContextGraph(cwd)) return;
			const wakeTxt = await spawnRdsPipe(["memory", "wake", "--client", "pi", "--format", "text", "--root", cwd], null, 3000);
			if (!wakeTxt) return;
			const curPrompt = String((event as { systemPrompt?: string } | undefined)?.systemPrompt || "");
			return { systemPrompt: curPrompt ? `${curPrompt}\n\n${wakeTxt}` : wakeTxt };
		});
		piAny.on("agent_end", async (event: unknown, ctx: unknown) => {
			const cwd = String((ctx as { cwd?: string } | undefined)?.cwd || process.cwd());
			if (!hasLocalContextGraph(cwd)) return;
			const msgs = ((event as { messages?: Array<{ role?: string; content?: unknown }> } | undefined)?.messages || []) as Array<{
				role?: string;
				content?: unknown;
			}>;
			let lastText = "";
			for (let i = msgs.length - 1; i >= 0; i--) {
				if (msgs[i]?.role !== "assistant") continue;
				const content = msgs[i].content;
				if (typeof content === "string") {
					lastText = content;
					break;
				}
				if (Array.isArray(content)) {
					lastText = content
						.filter((p): p is { type?: string; text?: string } => Boolean(p && typeof p === "object"))
						.map((p) => (p.type === "text" && typeof p.text === "string" ? p.text : ""))
						.join("\n");
					if (lastText.trim()) break;
				}
			}
			const blocks = extractCtxBlocks(lastText);
			if (blocks.length > 0) {
				await spawnRdsPipe(["memory", "graph", "apply", "-"], `${blocks.join("\n")}\n`, 4000);
			}
		});
	}
}
