import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { createInterface } from "node:readline";

type Reply = { id: number; result?: unknown; error?: string; category?: Fault; code?: string };

/** Where a failure came from. An error without one is a refusal Somni meant to give; `code` names one the extension treats in its own way. */
export type Fault = "api_error" | "tool_error" | "somni_bug" | "unknown";
export class BackendError extends Error {
	constructor(message: string, readonly category?: Fault, readonly code?: string) {
		super(message);
	}
}
export const codeOf = (error: unknown) => (error instanceof BackendError ? error.code : undefined);
export const faultOf = (error: unknown) => (error instanceof BackendError ? error.category : undefined);

/** The settings the store itself reads. The backend gets these and nothing else from Pi's environment. */
const STORE_ENV = ["TZ", "SOMNI_LINK_STYLE", "SOMNI_NOW", "SOMNI_FORGET_AFTER_DAYS", "SOMNI_MEMORY_DECAY", "SOMNI_DREAM_RECORDS", "SOMNI_RUN_LABEL",
	"SOMNI_EMBEDDINGS_URL", "SOMNI_EMBEDDINGS_MODEL", "SOMNI_EMBEDDINGS_QUERY_PREFIX", "SOMNI_EMBEDDINGS_CACHE",
	"SOMNI_TRACE_SHOWN", "SOMNI_PRIVACY_KEEP", "SOMNI_PRIVACY_NEVER", "SOMNI_PRIVACY_SECRETS", "SOMNI_PRIVACY_FILTER",
	"SOMNI_KEEN_MIND", "SOMNI_KEEN_MIND_KEEP_DAYS"];
type Pending = { resolve: (value: unknown) => void; reject: (error: Error) => void };

export class Backend {
	readonly ready: Promise<{ writable: boolean }>;
	private readonly child: ChildProcessWithoutNullStreams;
	private readonly exited: Promise<void>;
	private readonly pending = new Map<number, Pending>();
	private serial = 0;
	private stderr = "";
	private crashed = false;
	private closing = false;
	private failure?: Error;

	constructor(python: string, args: string[], onExit: (error: Error) => void) {
		const settings = Object.fromEntries(STORE_ENV.flatMap((name) => process.env[name] === undefined ? [] : [[name, process.env[name]]]));
		this.child = spawn(python, args, { env: { PATH: process.env.PATH ?? "/usr/bin:/bin", LC_ALL: "C.UTF-8", ...settings } });
		this.ready = this.expect<{ writable: boolean }>(0, 30_000);
		// A backend that dies breaks this pipe first. Its exit says why, so wait for that instead of reporting the pipe.
		this.child.stdin.on("error", () => this.child.kill());
		this.child.stderr.setEncoding("utf8").on("data", (chunk: string) => {
			this.crashed ||= (this.stderr + chunk).includes("Traceback (most recent call last)");
			this.stderr = (this.stderr + chunk).slice(-500);
		});
		const output = createInterface({ input: this.child.stdout, crlfDelay: Infinity });
		output.on("line", (line) => {
			try {
				const reply = JSON.parse(line) as Reply;
				const pending = this.pending.get(reply.id);
				if (!pending) throw new Error("Unexpected Somni backend reply");
				if (reply.error !== undefined) pending.reject(new BackendError(reply.error, reply.category, reply.code));
				else pending.resolve(reply.result);
			} catch (error) {
				this.fail(new BackendError((error as Error).message, "somni_bug"));
				this.child.kill();
			}
		});
		this.child.once("error", (error) => this.fail(new BackendError(error.message, "tool_error"))); // no such Python, say
		this.exited = new Promise((done) => {
			this.child.once("close", (code, signal) => {
				// An unhandled exception in the backend is Somni's own; a signal or a plain exit could be anyone's.
				const error = this.failure ?? new BackendError(this.stderr.trim() || `Somni backend exited (${code ?? signal})`,
					this.crashed ? "somni_bug" : "unknown");
				this.fail(error);
				if (!this.closing) onExit(error);
				done();
			});
		});
	}

	private expect<T>(id: number, timeoutMs: number): Promise<T> {
		return new Promise((resolve, reject) => {
			const timeout = setTimeout(() => {
				this.fail(new BackendError("Somni backend timed out", "tool_error"));
				this.child.kill();
			}, timeoutMs);
			const finish = () => {
				clearTimeout(timeout);
				this.pending.delete(id);
			};
			this.pending.set(id, {
				resolve: (value) => { finish(); resolve(value as T); },
				reject: (error) => { finish(); reject(error); },
			});
		});
	}

	private fail(error: Error) {
		this.failure ??= error;
		for (const pending of this.pending.values()) pending.reject(error);
	}

	request<T>(method: string, args: object = {}): Promise<T> {
		if (this.failure || this.closing) return Promise.reject(this.failure ?? new Error("Somni backend is closing"));
		const id = ++this.serial;
		const message = JSON.stringify({ id, method, args }) + "\n";
		const promise = this.expect<T>(id, 120_000);
		this.child.stdin.write(message);
		return promise;
	}

	async close() {
		this.closing = true;
		this.child.stdin.end();
		const timeout = setTimeout(() => this.child.kill(), 5000);
		try {
			await this.exited;
		} finally {
			clearTimeout(timeout);
		}
	}
}
