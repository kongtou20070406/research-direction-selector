/**
 * RDS Bounded Subagent Extension for pi
 *
 * Spawns isolated `pi` subprocesses with hard per-task wall-clock timeouts,
 * strict tool/MCP/context isolation, Windows-safe `stdio: ["ignore", "pipe", "pipe"]`,
 * bounded concurrency, and compact gist output caps.
 *
 * Modes:
 *   - Single:   { agent, task, cwd?, timeoutSec? }
 *   - Parallel: { tasks: [{ agent, task, cwd?, timeoutSec? }, ...] }
 *   - Chain:    { chain: [{ agent, task: "... {previous} ...", cwd?, timeoutSec? }, ...] }
 */

import { spawn } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import type { AgentToolResult, ThinkingLevel } from "@earendil-works/pi-agent-core";
import type { Message } from "@earendil-works/pi-ai";
import { StringEnum } from "@earendil-works/pi-ai";
import {
	CONFIG_DIR_NAME,
	type ExtensionAPI,
	getAgentDir,
	withFileMutationQueue,
} from "@earendil-works/pi-coding-agent";
import { Text } from "@earendil-works/pi-tui";
import { Type } from "typebox";
import { type AgentConfig, type AgentScope, discoverAgents } from "./agents.ts";

const MAX_PARALLEL_TASKS = 8;
const MAX_CONCURRENCY = 4;
const DEFAULT_TIMEOUT_SEC = 180;
const MAX_TIMEOUT_SEC = 600;
const PER_TASK_OUTPUT_CAP = 24 * 1024;

interface UsageStats {
	input: number;
	output: number;
	cacheRead: number;
	cacheWrite: number;
	cost: number;
	contextTokens: number;
	turns: number;
}

interface SingleResult {
	agent: string;
	agentSource: "user" | "project" | "unknown";
	task: string;
	exitCode: number;
	messages: Message[];
	stderr: string;
	usage: UsageStats;
	model?: string;
	stopReason?: string;
	errorMessage?: string;
	timedOut?: boolean;
	step?: number;
}

interface SubagentDetails {
	mode: "single" | "parallel" | "chain";
	agentScope: AgentScope;
	projectAgentsDir: string | null;
	results: SingleResult[];
}

interface DispatchDefaults {
	model?: string;
	thinkingLevel?: ThinkingLevel;
}

type OnUpdateCallback = (partial: AgentToolResult<SubagentDetails>) => void;

function emptyUsage(): UsageStats {
	return { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cost: 0, contextTokens: 0, turns: 0 };
}

function getFinalOutput(messages: Message[]): string {
	for (let i = messages.length - 1; i >= 0; i--) {
		const msg = messages[i];
		if (msg.role === "assistant") {
			for (const part of msg.content) {
				if (part.type === "text" && part.text.trim()) return part.text;
			}
		}
	}
	return "";
}

function isFailedResult(result: SingleResult): boolean {
	return (
		Boolean(result.timedOut) ||
		result.exitCode !== 0 ||
		result.stopReason === "error" ||
		result.stopReason === "aborted"
	);
}

function getResultOutput(result: SingleResult): string {
	if (isFailedResult(result)) {
		return result.errorMessage || result.stderr || getFinalOutput(result.messages) || "(no output)";
	}
	return getFinalOutput(result.messages) || "(no output)";
}

function truncateGist(output: string): string {
	const byteLength = Buffer.byteLength(output, "utf8");
	if (byteLength <= PER_TASK_OUTPUT_CAP) return output;
	let truncated = output.slice(0, PER_TASK_OUTPUT_CAP);
	while (Buffer.byteLength(truncated, "utf8") > PER_TASK_OUTPUT_CAP) {
		truncated = truncated.slice(0, -1);
	}
	return `${truncated}\n\n[Gist capped at ${PER_TASK_OUTPUT_CAP} bytes; ${byteLength - Buffer.byteLength(truncated, "utf8")} bytes omitted.]`;
}

async function mapWithConcurrencyLimit<TIn, TOut>(
	items: TIn[],
	concurrency: number,
	fn: (item: TIn, index: number) => Promise<TOut>,
): Promise<TOut[]> {
	if (items.length === 0) return [];
	const limit = Math.max(1, Math.min(concurrency, items.length));
	const results: TOut[] = new Array(items.length);
	let nextIndex = 0;
	const workers = new Array(limit).fill(null).map(async () => {
		while (true) {
			const current = nextIndex++;
			if (current >= items.length) return;
			results[current] = await fn(items[current], current);
		}
	});
	await Promise.all(workers);
	return results;
}

async function writePromptToTempFile(agentName: string, prompt: string): Promise<{ dir: string; filePath: string }> {
	const tmpDir = await fs.promises.mkdtemp(path.join(os.tmpdir(), "rds-pi-subagent-"));
	const safeName = agentName.replace(/[^\w.-]+/g, "_");
	const filePath = path.join(tmpDir, `prompt-${safeName}.md`);
	await withFileMutationQueue(filePath, async () => {
		await fs.promises.writeFile(filePath, prompt, { encoding: "utf-8", mode: 0o600 });
	});
	return { dir: tmpDir, filePath };
}

function getPiInvocation(args: string[]): { command: string; args: string[] } {
	const currentScript = process.argv[1];
	const isBunVirtual = currentScript?.startsWith("/$bunfs/root/");
	if (currentScript && !isBunVirtual && fs.existsSync(currentScript)) {
		return { command: process.execPath, args: [currentScript, ...args] };
	}
	const execName = path.basename(process.execPath).toLowerCase();
	if (!/^(node|bun)(\.exe)?$/.test(execName)) {
		return { command: process.execPath, args };
	}
	return { command: "pi", args };
}

async function runSingleAgent(
	defaultCwd: string,
	dispatchDefaults: DispatchDefaults,
	agents: AgentConfig[],
	agentName: string,
	task: string,
	cwd: string | undefined,
	timeoutSecOverride: number | undefined,
	step: number | undefined,
	signal: AbortSignal | undefined,
	onUpdate: OnUpdateCallback | undefined,
	makeDetails: (results: SingleResult[]) => SubagentDetails,
): Promise<SingleResult> {
	const agent = agents.find((a) => a.name === agentName);
	if (!agent) {
		const available = agents.map((a) => `"${a.name}"`).join(", ") || "none";
		return {
			agent: agentName,
			agentSource: "unknown",
			task,
			exitCode: 1,
			messages: [],
			stderr: `Unknown agent: "${agentName}". Available agents: ${available}.`,
			usage: emptyUsage(),
			step,
		};
	}

	const timeoutSec = Math.max(
		10,
		Math.min(MAX_TIMEOUT_SEC, timeoutSecOverride ?? agent.timeoutSec ?? DEFAULT_TIMEOUT_SEC),
	);
	const args: string[] = ["--mode", "json", "-p", "--no-session", "--offline", "--no-themes"];
	const inheritsDispatchConfig = !agent.model;
	const model = agent.model ?? dispatchDefaults.model;
	if (model) args.push("--model", model);
	const thinking = agent.thinking ?? (inheritsDispatchConfig ? dispatchDefaults.thinkingLevel : undefined);
	if (thinking) {
		args.push("--thinking", thinking);
	}
	if (agent.noMcp !== false) args.push("--no-mcp");
	if (agent.noSkills) args.push("--no-skills");
	if (agent.noContextFiles) args.push("--no-context-files");
	if (agent.tools && agent.tools.length > 0) {
		if (agent.tools.length === 1 && agent.tools[0].toLowerCase() === "none") {
			args.push("--no-tools");
		} else {
			args.push("--tools", agent.tools.join(","));
		}
	}

	let tmpPromptDir: string | null = null;
	let tmpPromptPath: string | null = null;
	const currentResult: SingleResult = {
		agent: agentName,
		agentSource: agent.source,
		task,
		exitCode: 0,
		messages: [],
		stderr: "",
		usage: emptyUsage(),
		model,
		step,
	};

	const emitUpdate = () => {
		if (onUpdate) {
			onUpdate({
				content: [{ type: "text", text: getFinalOutput(currentResult.messages) || "(running...)" }],
				details: makeDetails([currentResult]),
			});
		}
	};

	try {
		if (agent.systemPrompt.trim()) {
			const tmp = await writePromptToTempFile(agent.name, agent.systemPrompt);
			tmpPromptDir = tmp.dir;
			tmpPromptPath = tmp.filePath;
			args.push("--append-system-prompt", tmpPromptPath);
		}
		const taskPayload = `Task: ${task}`;
		const useStdin = taskPayload.length > 8000;
		if (!useStdin) args.push(taskPayload);
		let wasAborted = false;

		const exitCode = await new Promise<number>((resolve) => {
			const invocation = getPiInvocation(args);
			const proc = spawn(invocation.command, invocation.args, {
				cwd: cwd ?? defaultCwd,
				shell: false,
				windowsHide: true,
				stdio: [useStdin ? "pipe" : "ignore", "pipe", "pipe"],
			});
			if (useStdin && proc.stdin) {
				proc.stdin.end(taskPayload, "utf-8");
			}
			let buffer = "";
			let settled = false;

			const killProc = (reason: "abort" | "timeout") => {
				if (settled) return;
				if (reason === "abort") wasAborted = true;
				else {
					currentResult.timedOut = true;
					currentResult.stopReason = "timeout";
					currentResult.errorMessage = `Subagent "${agentName}" timed out after ${timeoutSec}s`;
				}
				try {
					proc.kill("SIGTERM");
				} catch {
					/* ignore */
				}
				setTimeout(() => {
					if (!proc.killed) {
						try {
							proc.kill("SIGKILL");
						} catch {
							/* ignore */
						}
					}
				}, 3000);
			};

			const timer = setTimeout(() => killProc("timeout"), timeoutSec * 1000);

			const processLine = (line: string) => {
				if (!line.trim()) return;
				let event: any;
				try {
					event = JSON.parse(line);
				} catch {
					return;
				}
				if (event.type === "message_end" && event.message) {
					const msg = event.message as Message;
					currentResult.messages.push(msg);
					if (msg.role === "assistant") {
						currentResult.usage.turns++;
						const usage = msg.usage;
						if (usage) {
							currentResult.usage.input += usage.input || 0;
							currentResult.usage.output += usage.output || 0;
							currentResult.usage.cacheRead += usage.cacheRead || 0;
							currentResult.usage.cacheWrite += usage.cacheWrite || 0;
							currentResult.usage.cost += usage.cost?.total || 0;
							currentResult.usage.contextTokens = usage.totalTokens || 0;
						}
						if (!currentResult.model && msg.model) currentResult.model = msg.model;
						if (msg.stopReason) currentResult.stopReason = msg.stopReason;
						if (msg.errorMessage) currentResult.errorMessage = msg.errorMessage;
					}
					emitUpdate();
				}
			};

			proc.stdout.on("data", (data) => {
				buffer += data.toString();
				const lines = buffer.split("\n");
				buffer = lines.pop() || "";
				for (const line of lines) processLine(line);
			});
			proc.stderr.on("data", (data) => {
				currentResult.stderr += data.toString();
			});
			proc.on("close", (code) => {
				settled = true;
				clearTimeout(timer);
				if (buffer.trim()) processLine(buffer);
				resolve(currentResult.timedOut ? 124 : (code ?? 0));
			});
			proc.on("error", (err) => {
				settled = true;
				clearTimeout(timer);
				currentResult.errorMessage = err.message;
				resolve(1);
			});

			if (signal) {
				if (signal.aborted) killProc("abort");
				else signal.addEventListener("abort", () => killProc("abort"), { once: true });
			}
		});

		currentResult.exitCode = exitCode;
		if (wasAborted) throw new Error("Subagent was aborted");
		return currentResult;
	} finally {
		if (tmpPromptPath) {
			try {
				fs.unlinkSync(tmpPromptPath);
			} catch {
				/* ignore */
			}
		}
		if (tmpPromptDir) {
			try {
				fs.rmdirSync(tmpPromptDir);
			} catch {
				/* ignore */
			}
		}
	}
}

const TaskItem = Type.Object({
	agent: Type.String({ description: "Agent role name from ~/.pi/agent/agents/*.md" }),
	task: Type.String({ description: "Bounded task prompt for the isolated subagent" }),
	cwd: Type.Optional(Type.String({ description: "Working directory override" })),
	timeoutSec: Type.Optional(Type.Number({ description: "Hard wall-clock timeout in seconds (10-600)" })),
});

const ChainItem = Type.Object({
	agent: Type.String({ description: "Agent role name" }),
	task: Type.String({ description: "Task prompt supporting {previous} placeholder" }),
	cwd: Type.Optional(Type.String({ description: "Working directory override" })),
	timeoutSec: Type.Optional(Type.Number({ description: "Hard wall-clock timeout in seconds (10-600)" })),
});

const AgentScopeSchema = StringEnum(["user", "project", "both"] as const, {
	description: 'Agent directory scope. Default: "user".',
	default: "user",
});

const SubagentParams = Type.Object({
	agent: Type.Optional(Type.String({ description: "Agent role name (single mode)" })),
	task: Type.Optional(Type.String({ description: "Task prompt (single mode)" })),
	timeoutSec: Type.Optional(Type.Number({ description: "Hard wall-clock timeout in seconds (single mode)" })),
	tasks: Type.Optional(Type.Array(TaskItem, { description: "Parallel isolated tasks (max 8, concurrency 4)" })),
	chain: Type.Optional(Type.Array(ChainItem, { description: "Sequential pipeline with {previous}" })),
	agentScope: Type.Optional(AgentScopeSchema),
	cwd: Type.Optional(Type.String({ description: "Working directory override (single mode)" })),
});

export default function (pi: ExtensionAPI) {
	pi.registerTool({
		name: "subagent",
		label: "Subagent",
		description: [
			"Delegate bounded tasks to isolated pi subagents with hard timeouts and strict tool isolation.",
			"Modes: single (agent + task), parallel (tasks array, max 8), or chain (sequential with {previous}).",
			`Default user role cards live in ${path.join(getAgentDir(), "agents")}; project cards in ${CONFIG_DIR_NAME}/agents.`,
		].join(" "),
		parameters: SubagentParams,

		async execute(_toolCallId, params, signal, onUpdate, ctx) {
			const agentScope: AgentScope = params.agentScope ?? "user";
			const dispatchDefaults: DispatchDefaults = {
				model: ctx.model ? `${ctx.model.provider}/${ctx.model.id}` : undefined,
				thinkingLevel: ctx.thinkingLevel,
			};
			const discovery = discoverAgents(ctx.cwd, agentScope);
			const agents = discovery.agents;

			const hasChain = (params.chain?.length ?? 0) > 0;
			const hasTasks = (params.tasks?.length ?? 0) > 0;
			const hasSingle = Boolean(params.agent && params.task);
			const makeDetails =
				(mode: "single" | "parallel" | "chain") =>
				(results: SingleResult[]): SubagentDetails => ({
					mode,
					agentScope,
					projectAgentsDir: discovery.projectAgentsDir,
					results,
				});

			if (Number(hasChain) + Number(hasTasks) + Number(hasSingle) !== 1) {
				const available = agents.map((a) => `${a.name} (${a.source})`).join(", ") || "none";
				return {
					content: [{ type: "text", text: `Provide exactly one mode (single, tasks, or chain). Available: ${available}` }],
					details: makeDetails("single")([]),
				};
			}

			if (params.chain && params.chain.length > 0) {
				const results: SingleResult[] = [];
				let previousOutput = "";
				for (let i = 0; i < params.chain.length; i++) {
					const step = params.chain[i];
					const taskWithContext = step.task.replace(/\{previous\}/g, previousOutput);
					const res = await runSingleAgent(
						ctx.cwd, dispatchDefaults, agents, step.agent, taskWithContext,
						step.cwd, step.timeoutSec, i + 1, signal, onUpdate, makeDetails("chain"),
					);
					results.push(res);
					if (isFailedResult(res)) {
						return {
							content: [{ type: "text", text: `Chain stopped at step ${i + 1} (${step.agent}): ${getResultOutput(res)}` }],
							details: makeDetails("chain")(results),
							isError: true,
						};
					}
					previousOutput = getFinalOutput(res.messages);
				}
				return {
					content: [{ type: "text", text: truncateGist(getFinalOutput(results[results.length - 1].messages) || "(no output)") }],
					details: makeDetails("chain")(results),
				};
			}

			if (params.tasks && params.tasks.length > 0) {
				if (params.tasks.length > MAX_PARALLEL_TASKS) {
					return {
						content: [{ type: "text", text: `Too many parallel tasks (${params.tasks.length}). Max is ${MAX_PARALLEL_TASKS}.` }],
						details: makeDetails("parallel")([]),
						isError: true,
					};
				}
				const results = await mapWithConcurrencyLimit(params.tasks, MAX_CONCURRENCY, async (t) =>
					runSingleAgent(
						ctx.cwd, dispatchDefaults, agents, t.agent, t.task,
						t.cwd, t.timeoutSec, undefined, signal, undefined, makeDetails("parallel"),
					),
				);
				const okCount = results.filter((r) => !isFailedResult(r)).length;
				const summaries = results.map((r) => {
					const status = isFailedResult(r) ? `failed (${r.stopReason || r.exitCode})` : "completed";
					return `### [${r.agent}] ${status}\n\n${truncateGist(getResultOutput(r))}`;
				});
				return {
					content: [{ type: "text", text: `Parallel: ${okCount}/${results.length} succeeded\n\n${summaries.join("\n\n---\n\n")}` }],
					details: makeDetails("parallel")(results),
				};
			}

			const res = await runSingleAgent(
				ctx.cwd, dispatchDefaults, agents, params.agent!, params.task!,
				params.cwd, params.timeoutSec, undefined, signal, onUpdate, makeDetails("single"),
			);
			if (isFailedResult(res)) {
				return {
					content: [{ type: "text", text: `Agent ${res.stopReason || "failed"}: ${getResultOutput(res)}` }],
					details: makeDetails("single")([res]),
					isError: true,
				};
			}
			return {
				content: [{ type: "text", text: truncateGist(getFinalOutput(res.messages) || "(no output)") }],
				details: makeDetails("single")([res]),
			};
		},

		renderCall(args, theme) {
			if (args.tasks?.length) {
				return new Text(theme.fg("toolTitle", theme.bold("subagent ")) + theme.fg("accent", `parallel (${args.tasks.length})`), 0, 0);
			}
			if (args.chain?.length) {
				return new Text(theme.fg("toolTitle", theme.bold("subagent ")) + theme.fg("accent", `chain (${args.chain.length})`), 0, 0);
			}
			return new Text(theme.fg("toolTitle", theme.bold("subagent ")) + theme.fg("accent", args.agent || "?"), 0, 0);
		},
	});
}
