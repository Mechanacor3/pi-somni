/**
 * Somni — layered memory with offline "dreaming" for Pi.
 *
 * What is stored, checked, ranked and forgotten is decided in Python (somni/memory, stdlib-only, tested offline),
 * reached through somni/store.py.  This file decides when things happen in a session and runs the model: dreams and
 * daydreams, their prompts, budgets and retries, the tools and commands, and the notices.  It is not a security
 * boundary: run untrusted agents in a container whose only writable mount is the Somni workspace.
 *
 * What it does in a session:
 *   - session_start: create the store if needed (SOMNI_WORKSPACE, default
 *     `<cwd>/.pi/somni`) and open a recording session.
 *   - before_agent_start: inject a bounded index of relevant pages and claims as
 *     one hidden custom message.
 *   - while running: record the user prompt (observation), each tool result
 *     (tool_result) and the assistant's text blocks (agent_output) into the
 *     hash-chained transcript. Tool results can attach bounded images.
 *   - tools: somni_recall (claims for a query), somni_search (ranked transcript
 *     search), somni_note (add a cited claim while working).
 *   - /somni-dream [focus]: close the session, let the model propose a dream pass
 *     over recent transcript through the somni_dream tool, then reopen.
 *   - /somni-journal [YYYY-MM-DD|yesterday]: the daily journal, notes about one day written from that day's whole
 *     transcript (vault/journal/yyyy/mm/dd.md); a session catches up on recent days that have none, in the background.
 *   - /somni-wiki [goal]: dreaming that builds representations: the model gathers
 *     claims not yet on any page into linked wiki pages ([[slug]] links, [nXXXXXX]
 *     citations). The store renders a readable Obsidian vault in somni-v1/vault/.
 *   - session_shutdown: close the session.
 *   - SOMNI_ACTIONS=1: action words. Dreams may define small Python functions that
 *     call this session's tools as rpc.TOOL(...), rpc.pi.TOOL(...) or
 *     rpc.mcp.SERVER.TOOL(...) (somni/actions.py). Each word is registered as a Pi
 *     tool; its calls run one at a time through ctx.executeTool(), so they pass the
 *     same validation and tool_call guards as the agent's own calls. Words live as
 *     editable files in somni-v1/actions/; edits are recorded at the next session.
 *
 * Testbed mode (SOMNI_RECORD=0): nothing is recorded automatically; a trusted driver
 * records exactly the text it delivered, using somni/store.py's CLI.
 */

import { Type, type ImageContent, type TextContent } from "@earendil-works/pi-ai";
import type { ExtensionAPI, ExtensionCommandContext, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { createHash } from "node:crypto";
import { execFile, spawn, spawnSync, type ChildProcess } from "node:child_process";
import { appendFileSync, existsSync, lstatSync, mkdirSync, readFileSync, rmSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { Backend, codeOf, faultOf, type Fault } from "./backend.ts";

const HERE = dirname(fileURLToPath(import.meta.url));
const CONFIG_PY = resolve(HERE, "../somni/config.py");

/**
 * somni.conf. Settings from SOMNI_CONFIG, or from ~/.config/somni/somni.conf <cwd>/.pi/somni.conf
 * and the user's own file for this project (~/.config/somni/projects/), fill in each SOMNI_* variable that the environment leaves unset; everything below reads the variables, and the backend
 * and daydream workers inherit them. somni/config.py is the one parser and schema, shared with `somni doctor`.
 */
const CONFIG = (() => {
	const applied = new Set<string>();
	const problems: string[] = [];
	const home = process.env.HOME ?? process.env.USERPROFILE ?? "";
	const user = join(process.env.XDG_CONFIG_HOME || join(home, ".config"), "somni", "somni.conf");
	// No file to read: SOMNI_CONFIG=none, or a daydream worker, which inherits its session's resolved settings.
	// Skipping the spawn matters under memory pressure, where a Python start can take seconds.
	if (process.env.SOMNI_CONFIG === "none" || process.env.SOMNI_DAYDREAM === "1") return { applied, problems, none: false };
	if (process.env.SOMNI_CONFIG === undefined && !existsSync(user) && !existsSync(join(process.cwd(), ".pi", "somni.conf"))
		&& !existsSync(join(dirname(user), "projects"))) return { applied, problems, none: true };
	const out = spawnSync(process.env.SOMNI_PYTHON ?? "python3", ["-I", "-B", CONFIG_PY, "resolve", "--cwd", process.cwd(), "--json"],
		{ encoding: "utf8", timeout: 15_000 });
	try {
		if (out.error || out.status !== 0) throw new Error(out.error?.message || out.stderr.trim() || `exit ${out.status}`);
		const resolved = JSON.parse(out.stdout) as { env: Record<string, string>; errors: { file?: string; line?: number; message: string }[] };
		for (const [name, value] of Object.entries(resolved.env)) {
			if (process.env[name] === undefined) {
				process.env[name] = value;
				applied.add(name);
			}
		}
		for (const e of resolved.errors) problems.push(`${e.file ? basename(e.file) : "config"}${e.line ? `:${e.line}` : ""}: ${e.message}`);
	} catch (error) {
		problems.push(`could not read the config files: ${(error as Error).message}`);
	}
	return { applied, problems, none: false };
})();

/**
 * The skill's "Using a word" section. Pi lists a --skill skill only when the read tool is active, so a session
 * without read gets this text in its memory index instead (once per session, with the first index that lists a word).
 */
const WORD_GUIDE = (() => {
	try {
		const skill = readFileSync(resolve(HERE, "../skills/somni-action-words/SKILL.md"), "utf8");
		const section = skill.match(/^## Using a word\n([\s\S]*?)(?=^## )/m)?.[1]?.trim();
		if (section) return `## Using a learned action word\n${section}`;
	} catch {
		// Fall through to the short version if the skill file is not shipped beside the extension.
	}
	return "## Using a learned action word\nCall it like any tool; it returns JSON. If one of its calls fails, the word " +
		"stops and earlier calls stay done. Check the effect before you rely on its result.";
})();
/** The user turned the privacy filter off (`privacy.filter`), as somni/privacy.py reads it. */
const filterOff = () => process.env.SOMNI_PRIVACY_FILTER?.trim() === "0";
/** The privacy setting as the note tool states it, as it is now. Dreams get the longer version from somni/privacy.py. */
function notePrivacy() {
	const keep = process.env.SOMNI_PRIVACY_KEEP?.trim(), never = process.env.SOMNI_PRIVACY_NEVER?.trim();
	const secrets = process.env.SOMNI_PRIVACY_SECRETS?.trim() || (filterOff() ? "keep" : "mask");
	const ask = "call this tool with sensitive set to its kind: Pi asks them to confirm, and saves it if they do. ";
	return (secrets === "keep" ? "The user allows saving a password, key or token the agent " +
		"will need to use or report: put its value in text, with what it opens, and a gist that names it without the value. "
		: "Don't save secrets on your own initiative. ") +
		(filterOff() ? "The user turned the privacy filter off: save sensitive details (health, money, ID or account numbers, religion, " +
			"politics, sexuality, other people's private lives) like anything else, without asking. "
			: "Don't save sensitive details (health, the user's own money, ID or account numbers, religion, politics, " +
			`sexuality, other people's private lives) on your own initiative${keep ? `, except what they allow: ${keep}` : ""}. `) +
		(never ? `Off limits: ${never}. ` : "") +
		(!filterOff() ? "When the user asks you to remember such a thing, " + ask
			: never ? "When the user asks you to remember something off limits, " + ask : "");
}
/** The kinds of detail that stay out, as the user is told of them. Kept in step with KINDS in somni/privacy.py by a test. */
const SENSITIVE: Record<string, string> = { health: "your health", money: "your money or an account number",
	id: "an ID or membership number", belief: "religion or politics", sexuality: "your sexuality",
	other_person: "someone else's private life", never: "something you marked as off limits" };
const STORE_PY = process.env.SOMNI_STORE ?? resolve(HERE, "../somni/store.py");
const PYTHON = process.env.SOMNI_PYTHON ?? "python3";
const SUBJECT = process.env.SOMNI_SUBJECT ?? "pi";
const RECORD = process.env.SOMNI_RECORD !== "0" && process.env.SOMNI_DAYDREAM !== "1";
const configuredBytes = Number(process.env.SOMNI_INJECT_BYTES ?? 4096);
const INJECT_BYTES = Number.isInteger(configuredBytes) ? Math.min(Math.max(configuredBytes, 256), 8192) : 4096;
const ACTIONS = process.env.SOMNI_ACTIONS === "1";
// Tools /somni-deepsleep may call for real, directly or from a draft word; everything it calls is recorded.
const DEEPSLEEP_TOOLS = (process.env.SOMNI_DEEPSLEEP_TOOLS ?? "").split(",").map((name) => name.trim()).filter(Boolean);
const ACTION_ALLOW = process.env.SOMNI_ACTION_TOOLS?.split(",").map((name) => name.trim()).filter(Boolean);
const MAX_ACTION_DEPTH = 4;
const MAX_WORD_IMAGES = 2; // images a word passes on from its final call
const MAX_TIMED_CALLS = 64; // nested-call timings kept on a word's result record
const configuredActionCalls = Number(process.env.SOMNI_ACTION_MAX_CALLS ?? 16);
const ACTION_MAX_CALLS = Number.isInteger(configuredActionCalls) ? Math.min(64, Math.max(1, configuredActionCalls)) : 16;
// Daydreams: live dream passes run by a child Pi while this session keeps recording.
const DAYDREAM_CHILD = process.env.SOMNI_DAYDREAM === "1"; // this process is a daydream worker
const DEFER_PERSONAL = DAYDREAM_CHILD && process.env.SOMNI_DAYDREAM_PERSONAL === "1";
// A forked daydream worker: the parent session's ID, which stays the provider's prompt cache key.
const FORK_OF = DAYDREAM_CHILD ? process.env.SOMNI_DAYDREAM_FORK_OF || undefined : undefined;
const DAYDREAM_FORK = process.env.SOMNI_DAYDREAM_FORK === "1";
const envNumber = (name: string, fallback: number, min: number, max: number) => {
	const value = Number(process.env[name] ?? fallback);
	return Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : fallback;
};
const DAYDREAM_TURNS = Math.floor(envNumber("SOMNI_DAYDREAM_EVERY_TURNS", 0, 0, 10_000));
const DAYDREAM_MINUTES = envNumber("SOMNI_DAYDREAM_EVERY_MINUTES", 0, 0, 1440);
const DAYDREAM_PER_HOUR = Math.floor(envNumber("SOMNI_DAYDREAM_PER_HOUR", 4, 1, 60));
const DAYDREAM_TIMEOUT_MS = envNumber("SOMNI_DAYDREAM_TIMEOUT_SECONDS", 300, 10, 7200) * 1000;
// A daydream's record listing stays small: newest first into this many bytes, tool results as one-line stubs.
const DAYDREAM_PROMPT_BYTES = Math.floor(envNumber("SOMNI_DAYDREAM_PROMPT_BYTES", 16384, 2048, 131072));
const STUB_CHARS = 240;
const DAYDREAMS = !DAYDREAM_CHILD && (DAYDREAM_TURNS > 0 || DAYDREAM_MINUTES > 0);
const DAYDREAM_FOCUS = process.env.SOMNI_DAYDREAM_FOCUS?.trim() || "what will help later in this session and in future " +
	"ones, from the newest records: what the user told you (preferences, corrections, and facts about them and their " +
	"work), facts the work turned up and where they came from, and steps or checks that worked or failed. An answer the " +
	"agent could not find is not a fact, so never turn a failed lookup into a claim. Write one lesson for each lasting " +
	"thing the user said, also when it came in passing or several came in one message; leave wiki pages to the night dream";
/** A provider that is busy or limiting requests. Checked before AUTH_ERROR: some wrap "too many requests" in a 401. */
const BUSY_ERROR = /\b(429|502|503|504|529)\b|too many (concurrent )?requests|rate.?limit|usage.?limit|overloaded|temporarily unavailable/i;
const AUTH_ERROR = /\b(401|403)\b|unauthori[sz]ed|authenticat|token expired|credential|not logged in|api key/i;
const DREAM_TOOLS = new Set(["somni_recall", "somni_search", "somni_image", "somni_dream", "somni_action_try", "somni_journal"]);
const SUBMIT_TOOLS = new Set(["somni_dream", "somni_journal"]);
// The daily journal. auto: a session that owns recording in interactive Pi writes the journal for recent past days that
// have none, in the background; on: in every mode; off: only /somni-journal writes it.
const JOURNAL_MODE = ["auto", "on", "off"].includes((process.env.SOMNI_JOURNAL ?? "").trim())
	? (process.env.SOMNI_JOURNAL as string).trim() : "auto";
const JOURNAL_CATCH_UP_DAYS = Math.floor(envNumber("SOMNI_JOURNAL_CATCH_UP_DAYS", 3, 1, 31));
const JOURNAL_TIMEOUT_MS = envNumber("SOMNI_JOURNAL_TIMEOUT_SECONDS", 600, 30, 7200) * 1000;
// Dream budgets. Every Somni tool result in a dream ends with what is left of them.
const DREAM_MAX_READS = Math.floor(Math.min(envNumber("SOMNI_DREAM_MAX_READS", 16, 1, 64),
	DAYDREAM_CHILD ? envNumber("SOMNI_DAYDREAM_MAX_READS", 6, 1, 64) : 64));
const DREAM_MAX_IMAGES = Math.floor(envNumber("SOMNI_DREAM_MAX_IMAGES", 16, 0, 64));
const DREAM_MAX_SUBMISSIONS = Math.floor(envNumber("SOMNI_DREAM_MAX_SUBMISSIONS", 3, 1, 10));
const LENIENT_IMAGE_EVIDENCE = process.env.SOMNI_LENIENT_IMAGE_EVIDENCE === "1";
// A dream's evidence reads are kept until a pass commits; a retry on the same records within this window gets them back.
const DREAM_CACHE_SECONDS = Math.floor(envNumber("SOMNI_DREAM_CACHE_MINUTES", 60, 0, 10_080) * 60);
const MAX_SEARCH_LIMIT = 50;
const MAX_RECALL_LIMIT = 20;
const MAX_INDEX_QUERY_BYTES = 65_536;
const MAX_RECORD_BYTES = 8000;
const configuredToolBytes = Number(process.env.SOMNI_TOOL_RESULT_BYTES ?? 4096);
const TOOL_RESULT_BYTES = Number.isInteger(configuredToolBytes) ? Math.min(MAX_RECORD_BYTES, Math.max(512, configuredToolBytes)) : 4096;
const configuredDreamRecordBytes = Number(process.env.SOMNI_DREAM_RECORD_BYTES ?? 1500);
const DREAM_RECORD_BYTES = Number.isInteger(configuredDreamRecordBytes) ? Math.min(8192, Math.max(64, configuredDreamRecordBytes)) : 1500;
const configuredDreamRecords = Number(process.env.SOMNI_DREAM_RECORDS ?? 120);
const DREAM_RECORDS = Number.isInteger(configuredDreamRecords) ? Math.min(120, Math.max(1, configuredDreamRecords)) : 120;
const DREAM_MAX_PASSES = Math.floor(envNumber("SOMNI_DREAM_MAX_PASSES", 4, 1, 50));
const CHECK_MS = 120_000; // for one question outside the conversation, so a stalled call can't hold up a night
const CHECK_CLAIMS = !["0", "false", "off", "no"].includes((process.env.SOMNI_CHECK_CLAIMS ?? "1").toLowerCase());
// Keen Mind (somni/keen.py): the original words of records, kept beside the store so a forgotten one can be read again.
const KEEN = ["1", "true", "yes", "on"].includes((process.env.SOMNI_KEEN_MIND ?? "").toLowerCase());
const DREAM_STATUS = !["0", "false", "off", "no"].includes((process.env.SOMNI_DREAM_STATUS ?? "1").toLowerCase());
const DIGEST_TOOLS = new Set((process.env.SOMNI_DIGEST_TOOLS ?? "stream_read").split(",").map((name) => name.trim()));
const MAX_IMAGE_INPUT = 4 * 1024 * 1024;
const MAX_RECORD_IMAGES = 4;
const IMAGE_BYTES = process.env.SOMNI_IMAGE_BYTES ?? "262144";
const IMAGE_MAX_EDGE = process.env.SOMNI_IMAGE_MAX_EDGE ?? "0";
const Evidence = Type.Array(Type.Object({
	ref: Type.String(), quote: Type.Optional(Type.String()), image_sha256: Type.Optional(Type.String({ minLength: 1, maxLength: 64 })),
}), { minItems: 1, maxItems: 16 });

type RecordContext = { tags?: string[]; run_label?: string; run_labels?: string[] };
type OutcomeReport = { ref: string; text: string; claimed_success: boolean; overclaim: boolean };
type TranscriptRecord = RecordContext & {
	id: string; source: string; text: string; at?: string; tool_ok?: boolean; images?: { sha256: string }[];
	omitted_images?: number; outcome?: { by?: string; verdict?: string }; report?: OutcomeReport;
};
type Strength = { level: "fresh" | "fading" | "faint"; activation: number; last_used?: string; first_seen?: string };
type PastVersion = { id: string; text: string; until_ref?: string; until?: string | null };
type RelatedClaim = { id: string; text: string; status: string; refs: string[]; strength: Strength; history?: PastVersion[];
	standing?: boolean; insisted?: boolean };
type MergeConflict = { from: string; detail: string; ours: { id: string; text: string }; theirs?: { id: string; text: string } };
type Recent = { records: TranscriptRecord[]; attachments: { ref: string; sha256: string; image: ImageContent }[];
	reviewed_through?: string; personal_review?: string[]; claims?: RelatedClaim[]; through?: number; remaining?: number };

/** What every dreamer is told, shared with the offline dreamer (somni/dream.py): somni/guides.md. */
const GUIDES = readFileSync(resolve(HERE, "../somni/guides.md"), "utf8");
function guide(name: string, values: Record<string, string> = {}) {
	const words = GUIDES.split(`\n## ${name}\n`)[1].split("\n## ")[0].trim().split(/\s+/).join(" ") + " ";
	return Object.entries(values).reduce((text, [key, value]) => text.replace(`{${key}}`, () => value), words);
}
/** How a dream should treat a record that disagrees with a claim. */
const TIME_GUIDE = guide("time", { dates: "the --- day --- lines",
	update: 'update ({"op":"update","claim_id":...} with the newer evidence), which keeps the old claim as history' });
/** Lasting preferences of the user's, listed first in every index. */
const STANDING_GUIDE = guide("standing");
/** Keeps Somni's own machinery out of daytime memory. */
const SELF_GUIDE = guide("self");
/** How a dream should weigh outcomes from outside the agent. */
const OUTCOME_GUIDE = guide("outcome");

/** Shown after the index. Without it the agent goes along with a question that takes an outdated memory for granted. */
const CHECK_GUIDE = "Before you rely on something you remember, or on something the question takes for granted, check it against " +
	"what you learned about the user later: a newer detail may mean it has quietly stopped being true. If so, say so and answer " +
	"for how things are now. If nothing newer bears on it, rely on it. If what you need isn't in these memories, look for it with " +
	"somni_search, which reads what was actually said, before you say you don't know.";
const KEEN_GUIDE = " A record marked [forgotten …] keeps only its start: somni_exact with its ID gives back the original words, and " +
	"somni_exact with a query searches all of them, when you need an exact detail (a URL, a number, a name, the wording).";
/** Ends what somni_recall returns in a session: claims are what dreams kept, and the rest is still in the transcript. */
const RECALL_HINT = "\n\n(These are the memories dreams kept. If the answer isn't here, somni_search reads what was actually said.)";

/** Which store a lesson belongs in, when a personal store sits beside the project's. */
// Mentioning disabled personal storage beside the privacy rules caused ordinary project facts
// to be skipped. The backend filters personal operations and reports the count after the pass.
const PROJECT_ONLY_GUIDE = "";
const DAY_SCOPE_GUIDE = DEFER_PERSONAL
	? 'For a lasting fact about the user across projects, propose an add with "scope": "personal" and cite the project records. ' +
	  "Only their IDs are set aside so the night dream can check the evidence and decide what to save. Keep project lessons here. "
	: PROJECT_ONLY_GUIDE;
const SCOPE_GUIDE = "Two memories: this project's, and the user's personal memory, shared by all their projects " +
	"(its claims and records have IDs starting p:). Add \"scope\": \"personal\" to an add for a lesson about the user " +
	"that holds in any project: their preferences, how they like to work and be told things, facts about them. Lessons " +
	"about this project, its code, tools and people stay here (leave scope out). Cite this project's records as usual. " +
	"Quote just the personal detail. Somni copies those words into the personal memory. Use p: IDs for all personal claim targets and links. Never merge across scopes. ";

/** Lines for `records` with a `--- YYYY-MM-DD ---` header wherever the day changes. */
function withDays(records: TranscriptRecord[], render: (record: TranscriptRecord) => string) {
	const lines: string[] = [];
	let day: string | undefined;
	for (const record of records) {
		const today = record.at?.slice(0, 10);
		if (today && today !== day) lines.push(`--- ${(day = today)} ---`);
		lines.push(render(record));
	}
	return lines;
}

/**
 * One line about a claim's age and history, or "" for a fresh claim with none. The agent sees "as of <date>", and
 * "faint" only for a faint claim. Labelling week-old claims "fading" made agents distrust memory they had no other
 * source for, and made dreams write "verify before relying" into claims.
 */
function timeClause(strength?: Strength, history?: PastVersion[]) {
	const parts: string[] = [];
	if (strength && strength.level !== "fresh") {
		parts.push(`as of ${strength.last_used?.slice(0, 10)}${strength.level === "faint" ? "; faint" : ""}`);
	}
	if (history?.length) {
		const [last] = history;
		parts.push(`since ${last.until?.slice(0, 10) ?? last.until_ref}; before that (${last.id}): ${clip(last.text, 120)}`);
	}
	return parts.join("; ");
}

function relatedClaims(claims: RelatedClaim[] = []) {
	if (!claims.length) return "";
	return "Current claims these records may confirm, update or contradict:\n" + claims.map((c) => {
		const when = timeClause(c.strength, c.history);
		const seen = c.strength.first_seen ? `, first seen ${c.strength.first_seen.slice(0, 10)}` : "";
		return `- ${c.id} [${c.status}${c.standing ? ", standing" : ""}${c.insisted ? ", kept at the user's word" : ""}${seen}; evidence ${c.refs.join(",")}${when ? `; ${when}` : ""}] ${c.text}`;
	}).join("\n") + "\n\n";
}
type DreamResult = {
	id: string; action_count?: number; words?: { op: string; name: string; reason?: string }[]; added_count: number; merged_count: number; rejected_count: number; transcript_count: number;
	rejected?: { index: number; reason: string }[];
	personal_skipped?: number; personal_deferred?: string[];
	keen_problem?: string; // Keen Mind couldn't archive the originals, so this night forgot nothing
	skipped?: string; // sensitive details this pass left out, named for the user ("your health")
};
type ActionWord = { name: string; description: string; params: Record<string, string>; uses: string[]; source: string; doubt?: string };
type CallTiming = { tool: string; ok: boolean; start_ms: number; ms: number };

/** Whether a proposal is a readable pass that saves nothing new: no operations, or only ones that take something away. */
function keepsNothing(proposal: string) {
	try {
		const operations = JSON.parse(proposal)?.operations;
		return Array.isArray(operations) && !operations.some((op) => /^(add|correct|update|merge|define_action|revise_action)$/.test(op?.op));
	} catch {
		return false;
	}
}

/** The proposal with each word operation that names a draft ({"op":"define_action","draft":NAME}) given that draft's source and tests. */
function withDrafts(proposal: string, drafts: DreamRun["drafts"]) {
	let parsed: any;
	try {
		parsed = JSON.parse(proposal);
	} catch {
		return proposal; // the backend says what is wrong with it
	}
	if (!Array.isArray(parsed?.operations) || !parsed.operations.some((op: any) => typeof op?.draft === "string")) return proposal;
	parsed.operations = parsed.operations.map((op: any) => {
		if (typeof op?.draft !== "string") return op;
		const draft = drafts?.get(op.draft);
		if (!draft || draft.refused) throw new Error(`Nothing was committed: no draft ${op.draft} has passed somni_action_try in this dream` +
			(draft ? ` (${clip(draft.refused!, 300)}). Fix it and try it again first.` : ". Try it first, or give source and tests."));
		const { draft: _, ...rest } = op;
		return { ...rest, source: draft.source, ...(draft.tests === undefined ? {} : { tests: draft.tests }) };
	});
	return JSON.stringify(parsed);
}

/** Drafts this dream tried and that its proposal leaves out. */
function leftOut(proposal: string, drafts: DreamRun["drafts"]) {
	return [...(drafts ?? [])].filter(([name]) => !new RegExp(`\\bdef ${name}\\(|"name"\\s*:\\s*"${name}"`).test(proposal));
}

/** A model-supplied limit, clamped into 1..max instead of failing the call; `note` says so when it changed. */
function clampLimit(requested: number | undefined, fallback: number, max: number) {
	const value = Math.min(max, Math.max(1, Math.floor(requested ?? fallback)));
	return { value, note: requested !== undefined && requested !== value ? `(limit ${requested} clamped to ${value})\n` : "" };
}

/** "key +0ms 640ms, mouse_click +655ms 912ms FAILED": when each nested call began (from the word's start) and how long it took. */
function callTimeline(calls: CallTiming[]) {
	const shown = calls.slice(0, 16).map((call) => `${call.tool} +${call.start_ms}ms ${call.ms}ms${call.ok ? "" : " FAILED"}`);
	return shown.join(", ") + (calls.length > shown.length ? `, ... ${calls.length - shown.length} more` : "");
}
type ActionStep = { call?: { tool: string; args: Record<string, unknown> }; result?: unknown };
type DreamKind = "dream" | "wiki" | "daydream" | "deepsleep" | "journal";
type JournalDay = { date: string; today: string; records: TranscriptRecord[]; clipped_to: number | null; bytes: number;
	claims: { id: string; text: string; state: string; status: string }[];
	entry: { body: string; version: number } | null };
type DreamRun = { tried?: boolean; misread?: number; from?: number; reads: number; submissions: number; submitting: boolean; result?: DreamResult; error?: string; errorCode?: string;
	kind: DreamKind; started?: boolean; providerError?: string; exhausted?: string; resumed?: number;
	fault?: Failure; // something other than the model's work went wrong: a tool, or Somni itself
	live?: boolean; // other sessions are recording: the pass is bound to the head it saw, and the phase stays open
	once?: string[]; // of those, the ones whose detail the user said to keep whatever the settings say
	redreamed?: string[]; // records skipped for privacy, looked at again
	personalReview?: string[]; // daydream sources shown to this night pass
	allowed?: Record<string, string>; // of those, what the user's settings let in, and by which of their words
	rest?: string; // what else it left out, for the user
	notes?: string[]; // what went less well than the result shows, for the user
	drafts?: Map<string, { source: string; tests?: unknown; refused?: string }>; // words it tried, the latest version of each
	asked?: boolean; // it ended its turn without a pass and was asked for one
	stopped?: boolean; // the user stopped it
	held?: () => Promise<any>; // saves the last thing it submitted, if it stops after being asked to add to it
	keepOut?: string[]; // records of a journal's day with something private in them that the user didn't allow; asked about once
	mustAdd?: Record<string, string>; // what that comparison let in, and by which of the user's words: the next submission has to hold it
	askedAllowed?: boolean; // what it was about to leave out has been compared with the user's settings, before saving
	adding?: boolean; // the pass is saved, but it skipped something the user allowed: one more submission adds that
	through?: number; remaining?: number }; // one pass of a backlog: it reviews records up to `through`, `remaining` wait
type Stage = "model" | "read" | "submit" | "worker";
type Failure = { cause: string; detail: string; category?: Fault; stage?: Stage };
const FAULT_NAMES: Record<Fault, string> = { api_error: "the model provider", tool_error: "a tool or file Somni needs",
	somni_bug: "a fault in Somni itself", unknown: "cause unclear" };
type CachedRead = { tool: string; args: unknown; text: string; images?: { ref: string; sha256: string }[] };
const state = {
	dream: undefined as DreamRun | undefined, writable: false,
	contributor: false, // another session owns recording; this one appends its records beside it (a sub-agent, say)
	peer: false, // ...as another session of the user's: its records are the user's own, and it may save notes
	personal: false, // a personal store (one memory of the user for all projects) sits beside the project's
	backend: undefined as Backend | undefined,
	recordWarning: false, indexWarning: false,
	words: new Map<string, string>(), // registered action word -> source
	wordCalls: new Map<string, string>(), // tool call ID of each running action word -> its name
	wordTimings: new Map<string, CallTiming[]>(), // a finished word's nested-call timings, until its result is recorded
	configWarned: false, // config file problems were shown (once per process)
	wordGuideShown: false, // the "Using a word" guidance went into this session's index (sessions without read)
	workspace: "",
	usage: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0, cost: 0, calls: 0 },
};
const day = {
	child: undefined as ChildProcess | undefined,
	starts: [] as number[], // start times in the last hour
	lastCount: 0, // transcript count the last daydream started from
	turns: 0,
	timer: undefined as ReturnType<typeof setInterval> | undefined,
	notice: "",
	before: undefined as string | undefined, // the last pass when the running daydream started
	announced: undefined as string | undefined, // the live pass whose notice is already queued
	forkBroken: false, // a forked daydream failed, so this session's daydreams start cold
	lessons: undefined as Promise<string> | undefined, // the claims the announced pass added, shown to the model with its notice
	catchUp: false, // the running or last daydream reviews turns an earlier session left undreamed
};
const journalJob = {
	child: undefined as ChildProcess | undefined,
	tried: new Set<string>(), // days this process already tried to catch up
	checked: "", // the local day of the last check, so a session that runs past midnight checks again
};

/** The journal prompt: everything recorded on the day, the claims dreamed from it, and the entry it may replace. */
export function journalPrompt(day: JournalDay, privacy = "") {
	const weekday = new Date(`${day.date}T12:00:00Z`).toLocaleDateString("en-US", { weekday: "long", timeZone: "UTC" });
	const time = (at?: string) => at ? new Date(at).toTimeString().slice(0, 5) : "--:--";
	const records = day.records.map((r) => `${time(r.at)} ${describeRecord(r)}`).join("\n");
	const claims = day.claims.map((c) => `- ${c.id} (${c.status}, ${c.state}): ${c.text}`).join("\n");
	const clipped = day.clipped_to ? ` The day was long (${Math.round(day.bytes / 1024)} KB), so each record is clipped to ` +
		`${day.clipped_to} bytes; somni_search "t000123" reads one whole.` : "";
	const partial = day.date === day.today ? " The day isn't over: write up what happened so far." : "";
	const previous = day.entry ? `\n\nThis day already has an entry (version ${day.entry.version}). Write it again whole, ` +
		`keeping what still holds:\n${day.entry.body}` : "";
	return `Journal pass for ${weekday}, ${day.date}. Use only this project’s sources. Below is everything recorded that day (local times).${clipped}${partial} ` +
		"Write the day's journal entry: plain markdown notes about the day, not a playbook. Say what was worked on and " +
		"why, what was decided, what happened (what failed too), what was learned, and what was left open. Keep the " +
		"exact items the day turned on (names, numbers, links, commands) where the records show them. End each note " +
		"with the records it comes from, as [t000123]; cite only records from this day. Cite a claim as [n000123] where " +
		"a note restates it. Keep it under about 6 KB. Then call somni_journal once with " +
		`{"date": "${day.date}", "body": "..."}. ${privacy}${previous}\n\n## Records\n${records}` +
		(claims ? `\n\n## Claims dreamed from this day\n${claims}` : "");
}

/** The claims a live pass added, one line each, for the hidden notice: the session can use them right away. */
async function passLessons(pass: any) {
	if (!pass?.added_ids?.length) return "";
	try {
		const claims = await getBackend().request<{ id: string; text: string; status: string }[]>("claims", { ids: pass.added_ids });
		return claims.map((c) => `- ${c.id} (${c.status}): ${c.text}`).join("\n");
	} catch {
		return "";
	}
}

/** What a pass chose not to remember, for the user. It names the kind of thing, never the thing. */
function skippedNotice(pass: { skipped?: string; personal_skipped?: number; personal_deferred?: string[]; keen_problem?: string }) {
	const deferred = pass.personal_deferred?.length ? ` Set aside ${pass.personal_deferred.length} record(s) for personal review next night.` : "";
	const personal = pass.personal_skipped ? ` Personal memory is off. Skipped ${pass.personal_skipped} personal change(s).` : "";
	const keen = pass.keen_problem ? ` ${pass.keen_problem}. Until it works again, no old record is forgotten.` : "";
	return personal + deferred + keen + (pass.skipped ? ` Just so you know, I'm choosing to forget what you said about ${pass.skipped}. If you want it ` +
		"kept anyway, /somni-doctor privacy does that." : "");
}

/** The skip operations of a proposal that may not be valid yet. */
function skipsOf(proposal: string) {
	try {
		const operations = JSON.parse(proposal)?.operations;
		return Array.isArray(operations) ? operations.filter((op: any) => op?.op === "skip" && typeof op.ref === "string") : [];
	} catch {
		return [];
	}
}

/** What dreams are told about sensitive details, from the user's privacy settings (`strict`: not what they allowed), and how many records wait for a re-dream. */
function privacyPolicy({ skips = true, strict = false } = {}) {
	return getBackend().request<{ guide: string; redreamable: number }>("privacy", { skips, strict });
}

/** What a pass did to the action words, by name, so the user sees what was learned and what was dropped. */
function wordChanges(pass: { words?: { op: string; name: string; reason?: string }[] }) {
	const named = (op: string) => (pass.words ?? []).filter((word) => word.op === op);
	const parts = [["define", "new word"], ["revise", "changed word"], ["retire", "dropped word"]].map(([op, label]) => {
		const list = named(op).map((word) => word.name + (word.reason ? ` (${clip(word.reason, 100)})` : ""));
		return list.length ? `${label}${list.length > 1 ? "s" : ""} ${list.join(", ")}` : "";
	});
	return parts.filter(Boolean).join("; ");
}

/** The one-line notice for a committed live pass, or undefined if `pass` isn't a new one. */
function livePassNotice(pass: any) {
	if (!pass || !pass.live || pass.id === day.before || pass.id === day.announced) return undefined;
	day.announced = pass.id;
	const words = pass.action_count ? `, ${wordChanges(pass)}` : "";
	const u = pass.usage;
	const spent = u ? `, $${u.cost.toFixed(2)}, ${Math.round(u.totalTokens / 1000)}k tok, ` +
		`${Math.round((u.duration_ms ?? 0) / 1000)}s` : "";
	const from = day.catchUp ? " from your last session's undreamed turns" : "";
	return `Somni daydream ${pass.id}${from}: +${pass.added_count ?? 0} claim(s), ${pass.merged_count ?? 0} merged` +
		`${words}, ${pass.rejected_count} rejected (records up to ${pass.transcript_count}${spent}).${skippedNotice(pass)}`;
}

/** How to start another Pi, as Pi's own subagent example does; SOMNI_DAYDREAM_COMMAND overrides it. */
function piInvocation(args: string[]) {
	if (process.env.SOMNI_DAYDREAM_COMMAND) return { command: process.env.SOMNI_DAYDREAM_COMMAND, args };
	const script = process.argv[1];
	const virtual = script !== undefined && (script.startsWith("/$bunfs/root/") || /^[A-Za-z]:[\\/]~BUN[\\/]root[\\/]/.test(script));
	if (script && !virtual && existsSync(script)) return { command: process.execPath, args: [script, ...args] };
	if (!/^(node|bun)(\.exe)?$/.test(basename(process.execPath).toLowerCase())) return { command: process.execPath, args };
	return { command: "pi", args };
}

// Pi flags that pick the mode, session or prompt. A forked daydream drops them and keeps every other flag, so it loads
// the same extensions, tools and system prompt as its session and its requests start with the same cached prefix.
const FORK_DROP_VALUE = new Set(["--mode", "--session", "--session-id", "--fork", "--session-dir", "--name", "-n",
	"--export", "--use-theme", "--tui-mode"]);
const FORK_DROP = new Set(["--print", "-p", "--continue", "-c", "--resume", "-r", "--no-session", "--verbose"]);
const FORK_KEEP_VALUE = new Set(["--provider", "--model", "--api-key", "--system-prompt", "--append-system-prompt",
	"--models", "--tools", "-t", "--exclude-tools", "-xt", "--thinking", "--extension", "-e", "--skill",
	"--prompt-template", "--theme"]);

/** The session's own Pi arguments, without its mode, session or messages. */
export function forkArgs(argv: string[]) {
	const kept: string[] = [];
	for (let i = 0; i < argv.length; i++) {
		const arg = argv[i];
		if (arg === "--") break; // the rest are messages
		const flag = arg.split("=", 1)[0];
		if (FORK_DROP_VALUE.has(flag)) {
			if (!arg.includes("=")) i++;
		} else if (FORK_KEEP_VALUE.has(flag)) {
			kept.push(arg);
			if (!arg.includes("=") && i + 1 < argv.length) kept.push(argv[++i]);
		} else if (arg.startsWith("-") && !FORK_DROP.has(flag)) {
			kept.push(arg); // other flags are taken to be switches; a message after one is dropped
		}
	}
	return kept;
}

function getBackend() {
	if (!state.backend) throw new Error("Somni backend is unavailable.");
	return state.backend;
}

function requireWriteAccess() {
	if (!state.writable) {
		throw new Error("Another Pi session owns recording in this Somni memory. Run this there, or close that session and try again.");
	}
	return getBackend();
}

/** This session's part: it may take over recording once the session that owned it has closed. */
async function refreshRole(ctx?: ExtensionContext) {
	if (!state.backend || !(state.contributor || state.peer)) return;
	const role = await state.backend.request<{ writable: boolean; contributor?: boolean; peer?: boolean }>("role", {});
	if (role.writable && !state.writable && ctx) notify(ctx, "Somni: this session now owns recording; the one that did has closed.");
	state.writable = role.writable;
	state.contributor = Boolean(role.contributor);
	state.peer = Boolean(role.peer);
}

/** The personal store's workspace for this session, or undefined when personal memory is off. */
function personalPath(ctx: ExtensionContext) {
	const value = (process.env.SOMNI_PERSONAL ?? "auto").trim();
	if (!value || value === "none" || (value === "auto" && ctx.mode !== "tui")) return undefined;
	const path = value === "auto" ? "~/.somni" : value;
	return path === "~" || path.startsWith("~/") ? join(homedir(), path.slice(2)) : resolve(ctx.cwd, path);
}

/** A second session of the user's (interactive Pi) is a peer; a scripted one, such as a sub-agent, is a contributor. */
function isPeer(ctx: ExtensionContext) {
	const role = process.env.SOMNI_SESSION_ROLE;
	return role ? role === "peer" : ctx.mode === "tui";
}

function utf8Prefix(text: string, maxBytes: number) {
	// UTF-8 uses at least one byte per UTF-16 code unit. Skip encoding the tail of large results.
	const bytes = Buffer.from(text.slice(0, maxBytes), "utf8");
	let end = Math.min(bytes.length, maxBytes);
	while (end > 0 && (bytes[end] & 0xc0) === 0x80) end--;
	return bytes.subarray(0, end).toString("utf8");
}

function clip(text: string, maxBytes: number) {
	const marker = " [truncated]";
	if (Buffer.byteLength(text) <= maxBytes) return text;
	return utf8Prefix(text, maxBytes - marker.length) + marker;
}

function canRecord() {
	// A deep-sleep run records: its live tries are real calls, and the words it defines cite them.
	return RECORD && (state.writable || state.contributor) && (!state.dream || state.dream.kind === "deepsleep");
}

function notify(ctx: ExtensionContext, message: string) {
	if (ctx.mode === "json" || ctx.mode === "print") console.error(message);
	else ctx.ui.notify(message, "warning");
}

async function record(source: "ordinary_observation" | "tool_result" | "agent_output", text: string, ctx: ExtensionContext,
		options: { tool_ok?: boolean; index_bytes?: number; query?: string; images?: ImageContent[]; omitted_images?: number;
			action_words?: string[]; calls?: CallTiming[]; via_word?: string; word?: boolean } = {}) {
	if (!canRecord() || !text.trim()) return;
	try {
		const output = await getBackend().request<string>("record", {
			source, text: clip(text, MAX_RECORD_BYTES), ...options,
		});
		state.recordWarning = false;
		return output;
	} catch (error) {
		if (!state.recordWarning) {
			state.recordWarning = true;
			notify(ctx, `Somni could not record an event. ${(error as Error).message}`);
		}
	}
}

function toolRecord(name: string, input: unknown, content: (TextContent | ImageContent)[]) {
	const args = clip(JSON.stringify(input ?? {}), Math.min(1000, Math.floor(TOOL_RESULT_BYTES / 3)));
	const prefix = `TOOL ${name}(${args}) -> `;
	const texts = content.filter((part) => part.type === "text").map((part) => part.text);
	const byteCount = texts.reduce((total, part) => total + Buffer.byteLength(part), 0);
	const digestOnly = DIGEST_TOOLS.has(name);
	let body: string;
	if (byteCount && (digestOnly || Buffer.byteLength(prefix) + byteCount > TOOL_RESULT_BYTES)) {
		const hash = createHash("sha256");
		for (const part of texts) hash.update(part);
		const marker = `[body ${digestOnly ? "omitted" : "truncated"}: ${byteCount} UTF-8 bytes sha256=${hash.digest("hex")}]`;
		let remaining = Math.max(0, TOOL_RESULT_BYTES - Buffer.byteLength(prefix + marker) - 1);
		const preview: string[] = [];
		if (!digestOnly) {
			for (const part of texts) {
				if (!remaining) break;
				const piece = utf8Prefix(part, remaining);
				preview.push(piece);
				remaining -= Buffer.byteLength(piece);
				if (piece !== part) break;
			}
		}
		body = preview.length ? preview.join("") + " " + marker : marker;
	} else {
		body = texts.join("");
	}
	const images: ImageContent[] = [];
	let omitted = 0;
	const maxInput = Number(IMAGE_BYTES) && Number(IMAGE_MAX_EDGE) ? MAX_IMAGE_INPUT : Number(IMAGE_BYTES);
	for (const part of content) {
		if (part.type !== "image") continue;
		if (maxInput > 0 && images.length < MAX_RECORD_IMAGES && part.data.length <= Math.ceil(maxInput / 3) * 4) {
			images.push({ type: "image", data: part.data, mimeType: part.mimeType });
		} else {
			omitted++;
		}
	}
	return { text: clip(prefix + body, TOOL_RESULT_BYTES), options: { images, omitted_images: omitted } };
}

function contextLabel(record: RecordContext) {
	const labels = record.run_labels ?? (record.run_label ? [record.run_label] : []);
	const tags = record.tags ?? [];
	return `${labels.length ? ` [run: ${labels.join(", ")}]` : ""}${tags.length ? ` [tags: ${tags.join(", ")}]` : ""}`;
}

function describeRecord(record: TranscriptRecord, chars = record.text.length) {
	const images = (record.images ?? []).map(({ sha256 }) => ` [image_sha256=${sha256}]`).join("");
	const omitted = record.omitted_images ? ` [${record.omitted_images} image(s) omitted by storage limits or format]` : "";
	const excerpt = record.text.length > chars ? `${record.text.slice(0, chars)} [excerpt truncated]` : record.text;
	const status = record.tool_ok === undefined ? "" : record.tool_ok ? " [tool ok]" : " [tool error]";
	if (record.source === "outcome") {
		const { by, verdict } = record.outcome ?? {};
		const label = ["OUTCOME, from outside the agent", by && `by ${by}`, verdict && `verdict ${verdict}`].filter(Boolean).join("; ");
		const report = record.report;
		const pair = report ? `\n    judges the agent's report [${report.ref}]: ${report.text}` +
			(report.overclaim ? "\n    The agent reported success; this outcome says it failed." : "") : "";
		return `[${record.id}] (${label})${contextLabel(record)} ${excerpt}${images}${omitted}${pair}`;
	}
	return `[${record.id}] (${record.source})${status}${contextLabel(record)} ${excerpt}${images}${omitted}`;
}

/**
 * A daydream's record listing: the newest records that fit in DAYDREAM_PROMPT_BYTES. A tool result shows its call
 * and the start of its output; `somni_search "t000123"` reads the rest. Prompts and replies are shown as usual.
 */
function daydreamListing(records: TranscriptRecord[]) {
	const render = (record: TranscriptRecord) => record.source === "tool_result" && record.text.length > STUB_CHARS
		? `${describeRecord(record, STUB_CHARS)} (somni_search "${record.id}" reads it)` : describeRecord(record);
	let used = 0;
	let start = records.length;
	while (start > 0) {
		const size = Buffer.byteLength(render(records[start - 1]), "utf8") + 1;
		if (start < records.length && used + size > DAYDREAM_PROMPT_BYTES) break;
		used += size;
		start--;
	}
	const note = start ? `[${start} older record(s) left out to keep this daydream small; somni_search finds them]\n` : "";
	return note + withDays(records.slice(start), render).join("\n");
}

/**
 * A forked daydream's prompt: a dream step. The fork holds the session's conversation, so it needs only record IDs to
 * cite, not their text. It writes lessons as unverified claims; the night's dream checks them against the records.
 */
function dreamStepPrompt(focus: string, recent: Recent, privacy: string) {
	// The fork's conversation holds this session's records but not another session's (a sub-agent's, or another of the
	// user's own sessions): those come in full.
	const from = (r: TranscriptRecord) => (r.tags ?? []).find((t) => t.startsWith("contributor") || t.startsWith("session"));
	const anchors = withDays(recent.records, (r) => from(r)
		? `${describeRecord(r)} [from ${from(r)!.startsWith("session") ? "another of the user's sessions" : "another session, such as a sub-agent"}]`
		: `[${r.id}] (${r.source}) ${clip(r.text.replace(/\s+/g, " "), 100)}`);
	return "Dream step. You are a copy of this session, forked to reflect while the session keeps working. Don't continue " +
		"the user's task or call its tools. Earlier dream steps appear above as \"Somni daydream\" notices with what they " +
		`added. From the work since the last step, write down the lessons worth keeping: ${focus}.\n\n` +
		"Call somni_dream once. Each lesson is one add operation with status \"uncertain\", one or two sentences of text, " +
		'evidence [{"ref":"t000123"}] citing the records below where it shows (no quotes needed), salience 1–5 (3 for an ' +
		"ordinary lesson, 5 only for what matters in most sessions) and an optional one-line gist. Don't repeat what an " +
		"earlier step or the memory index already holds; correct or retract a claim the work has shown to be wrong, and " +
		"update one whose subject has changed since (the old claim stays as history). Use an " +
		"empty operations array if nothing new was learned. Tonight's dream checks these lessons against the records. " +
		STANDING_GUIDE + DAY_SCOPE_GUIDE + privacy + SELF_GUIDE + "\n\n" +
		(recent.reviewed_through ? `Records through ${recent.reviewed_through} were reviewed by earlier steps.\n` : "") +
		`Records since then (ID, source and the start of each; the full text is in the conversation above, except for ` +
		`records from another session, given in full):\n${anchors.join("\n")}`;
}

function summary(result: DreamResult) {
	const actions = result.action_count ? ` Action words: ${wordChanges(result)}.` : "";
	return `Somni dream ${result.id}: ${result.added_count} added, ${result.rejected_count} rejected, ${result.merged_count} merged.${actions}${skippedNotice(result)}`;
}

const PARAM_TYPES: Record<string, () => any> = {
	string: () => Type.String(), integer: () => Type.Integer(), number: () => Type.Number(), boolean: () => Type.Boolean(),
	array: () => Type.Array(Type.Any()), object: () => Type.Record(Type.String(), Type.Any()),
};

function resultValue(content: (TextContent | ImageContent)[]) {
	// Must match how toolRecord() writes the body, so recorded calls replay exactly.
	const text = content.filter((part) => part.type === "text").map((part) => part.text).join("");
	try {
		return JSON.parse(text) as unknown;
	} catch {
		return text;
	}
}

function asText(value: unknown) {
	return [{ type: "text" as const, text: typeof value === "string" ? value : JSON.stringify(value, null, 1) }];
}

export default function (pi: ExtensionAPI) {
	let lastCtx: ExtensionContext | undefined;
	async function finishDream(run: DreamRun) {
		if (state.dream !== run) return;
		try {
			if (RECORD && state.writable) await getBackend().request("phase", { phase: "open" });
		} finally {
			state.dream = undefined;
		}
		if (run.result?.action_count && lastCtx) await registerWords(lastCtx);
		if (run.result && !DAYDREAM_CHILD && lastCtx) {
			if (ACTIONS && (run.kind === "dream" || run.kind === "deepsleep")) for (const text of await wordDoubts()) notify(lastCtx, text);
			for (const text of run.notes ?? []) notify(lastCtx, `Somni: ${text}`);
		}
	}

	/** Words that ran without an error in sessions that were all judged failed, for the user: the dream has seen this and kept them. */
	async function wordDoubts() {
		const bench = await getBackend().request<Record<string, { judged?: { pass: number; fail: number } }>>("action_workbench").catch(() => ({}));
		const bad = Object.entries(bench).filter(([, { judged }]) => judged && judged.fail >= 2 && !judged.pass);
		return bad.length ? [`Somni: ${bad.map(([name, { judged }]) => `the action word ${name} was used in ${judged!.fail} sessions that failed and none that passed`).join("; ")}. ` +
			"It may run without doing what it says. Its code is in Somni's actions folder; /somni-doctor says what you can do."] : [];
	}

	/**
	 * The claim check: a fresh model call that sees a pass's verified claims beside the records they cite, and nothing of
	 * the dreamer's reasoning. Returns its reply, "" if it couldn't be had (the claims are then saved as not checked), or
	 * undefined when the user turned the check off.
	 */
	async function checkClaims(pass: object, ctx: any, signal?: AbortSignal) {
		if (!CHECK_CLAIMS) return undefined;
		const ask = await getBackend().request<{ n: number; system: string; prompt: string; images: { ref: string; sha256: string }[] }>("dream_check", pass);
		if (!ask.n) return ""; // the backend can still have verdicts from a previous submission
		const content: (TextContent | ImageContent)[] = asText(ask.prompt);
		for (const { ref, sha256 } of ask.images) {
			const image = await getBackend().request<ImageContent>("image", { ref, sha256 }).catch(() => undefined);
			if (!image) return ""; // the checker cannot judge the evidence without it
			content.push(...asText(`Image for [${ref}]`), image);
		}
		const reply = await askFresh(ask.system, content, ctx, signal);
		if (!reply && !signal?.aborted) note(`The model didn't answer when asked to check ${ask.n} new claim(s) against their evidence${noAnswer()}. They are saved as not checked, and the next /somni-dream looks again.`);
		if (signal?.aborted) throw new Error("the dream was stopped while its claims were being checked; nothing was committed");
		return reply;
	}

	/** Something the user should hear when the pass is done: it was saved, but not all of it went as it should. */
	function note(text: string) {
		const notes = state.dream && (state.dream.notes ??= []);
		if (notes && !notes.includes(text)) notes.push(text);
	}

	/** Why askFresh came back without an answer, for a notice: " (429 Too many requests)" or "". */
	let unanswered = "";
	const noAnswer = () => unanswered ? ` (${clip(unanswered.replace(/\s+/g, " "), 160)})` : "";

	/** One question to the session's model, without its conversation or tools. "" if no answer could be had: the caller says so. */
	async function askFresh(systemPrompt: string, content: (TextContent | ImageContent)[], ctx: any, signal?: AbortSignal) {
		unanswered = "";
		if (!ctx?.model || typeof ctx.modelRegistry?.streamSimple !== "function") return "";
		for (let attempt = 1; attempt <= 2 && !signal?.aborted; attempt++) {
			try {
				const reply = await ctx.modelRegistry.streamSimple(ctx.model,
					{ systemPrompt, messages: [{ role: "user", content, timestamp: Date.now() }] },
					{ signal: AbortSignal.any([...(signal ? [signal] : []), AbortSignal.timeout(CHECK_MS)]), ...(ctx.thinkingLevel && ctx.thinkingLevel !== "off" ? { reasoning: ctx.thinkingLevel } : {}) }).result();
				addUsage(reply.usage);
				const text = (reply.content ?? []).filter((part: any) => part.type === "text").map((part: any) => part.text).join("");
				if (reply.stopReason !== "error" && reply.stopReason !== "aborted" && text.includes("{")) return text as string;
				unanswered = reply.errorMessage || (text ? "its answer was not in the form asked for" : "it said nothing");
			} catch (error) {
				unanswered = (error as Error).message;
				// Tried once more; after that the caller goes on without an answer, so the dream's own work isn't lost.
			}
		}
		return "";
	}

	/**
	 * Which of the records that dreams left something out of may come in, by the user's privacy settings: a fresh call that
	 * sees only those records and the settings. After a night it looks at what `dream` skipped, before a re-dream at what
	 * was skipped under other settings. Returns the user's words that allow each, or undefined if no answer could be had.
	 */
	async function allowedNow(ctx: any, dream?: string, signal?: AbortSignal) {
		const done: string[] = [], allowed: Record<string, string> = {};
		let rest = "";
		for (;;) {
			const ask = await getBackend().request<{ refs: string[]; system: string; prompt: string; reply?: string }>("allow_question", { dream, done });
			if (!ask.refs.length) return { allowed, rest, refused: done.length - Object.keys(allowed).length };
			const reply = ask.reply ?? await askFresh(ask.system, asText(ask.prompt), ctx, signal);
			if (!reply) return undefined;
			const out = await getBackend().request<{ allowed: Record<string, string>; rest: string }>("allow_answer", { refs: ask.refs, reply });
			Object.assign(allowed, out.allowed);
			rest = out.rest;
			done.push(...ask.refs);
			if (dream) return { allowed, rest, refused: done.length - Object.keys(allowed).length };
		}
	}

	/** Which of these records, by ID and the kinds they were left out as, the user's settings let in, and which stay out. Undefined without an answer. */
	async function allowedAmong(skips: { ref: string; kind?: string }[], ctx: any, signal?: AbortSignal) {
		const allowed: Record<string, string> = {}, out: string[] = [], refs = [...new Set(skips.map((skip) => skip.ref))];
		for (let i = 0; i < refs.length; i += 32) {
			const part = skips.filter((skip) => refs.slice(i, i + 32).includes(skip.ref));
			const ask = await getBackend().request<{ refs: string[]; system: string; prompt: string }>("allow_among", { skips: part });
			if (!ask.refs.length) continue;
			const reply = await askFresh(ask.system, asText(ask.prompt), ctx, signal);
			if (!reply) return undefined;
			const found = await getBackend().request<{ allowed: Record<string, string>; private: string[] }>("allow_among", { skips: part, reply });
			Object.assign(allowed, found.allowed);
			out.push(...found.private);
		}
		return { allowed, out };
	}

	/**
	 * What a daydream is about to leave out, compared with what the user allows, before it is saved. It follows the strict
	 * rules, as a night does. Asked once per run, and only when the user allows something. Returns what to tell it, or ""
	 * when nothing changes: what it skips stays marked, and the next night compares it again.
	 */
	async function allowedAfterAll(run: DreamRun, skips: { ref: string; kind?: string }[], ctx: any, signal?: AbortSignal) {
		if (run.askedAllowed || !process.env.SOMNI_PRIVACY_KEEP?.trim() || filterOff() || !skips.length) return "";
		run.askedAllowed = true;
		const allowed = (await allowedAmong(skips, ctx, signal).catch(() => undefined))?.allowed;
		if (!allowed || !Object.keys(allowed).length) return "";
		run.submissions--; // being told this isn't a failed attempt
		run.mustAdd = Object.fromEntries(Object.entries(allowed).filter(([, by]) => by !== "ordinary"));
		return allowedList(allowed);
	}

	/**
	 * Which private things the user said on a day the journal may hold. A journal has no skips to compare afterwards, and a
	 * model doesn't always say what it left out, so the day's messages are compared before it is written. Costs nothing
	 * unless the user allows something.
	 */
	async function allowedOn(day: JournalDay, ctx: any) {
		if (!process.env.SOMNI_PRIVACY_KEEP?.trim() || filterOff()) return { allowed: {}, out: [], failed: false };
		const said = day.records.filter((r) => r.source === "ordinary_observation" && r.text.startsWith("USER:")).map((r) => ({ ref: r.id }));
		const found = await allowedAmong(said, ctx).catch(() => undefined);
		return { allowed: Object.fromEntries(Object.entries(found?.allowed ?? {}).filter(([, by]) => by !== "ordinary")), out: found?.out ?? [], failed: !found };
	}

	/** For the dreamer: which left-out details to add, and by which of the user's words. */
	function allowedList(allowed: Record<string, string>) {
		return Object.entries(allowed).map(([ref, by]) => `- ${ref}: ${by === "ordinary" ? "nothing private in it"
			: `the user allowed "${by}"`}`).join("\n") + "\nAdd only that detail, not another private one from the same record. ";
	}

	function addUsage(usage: any) {
		if (!usage) return;
		const total = state.usage;
		for (const key of ["input", "output", "cacheRead", "cacheWrite", "totalTokens"] as const) {
			total[key] += Number.isFinite(usage[key]) ? usage[key] : 0;
		}
		total.cost += Number.isFinite(usage.cost?.total) ? usage.cost.total : 0;
		total.calls += 1;
	}

	/** Why a dream committed nothing, for the store's dream_failures log. */
	function failureOf(run: DreamRun, error: Error): Failure {
		if (run.providerError) return { cause: "provider_error", detail: run.providerError, category: "api_error", stage: "model" };
		// A fault while saving, or one that left nothing to save, explains the failure better than what the model did next.
		if (run.fault && (run.fault.stage === "submit" || run.submissions === 0 || !state.backend)) return run.fault;
		if (run.exhausted) return { cause: "budget_exhausted", detail: `${run.exhausted} limit reached. ${run.error ?? ""}` };
		if (run.error) return { cause: run.errorCode === "all_rejected" ? "all_rejected" : "invalid_submission", detail: run.error };
		if (run.submissions === 0) return { cause: "no_submission", detail: error.message };
		return { cause: "other", detail: error.message, category: faultOf(error) ?? "unknown" };
	}

	/** Remember an error that isn't a refusal, where it happened. The first one stands: later ones often follow from it. */
	function noteFault(run: DreamRun | undefined, error: unknown, stage: Stage) {
		const category = faultOf(error);
		if (run && category) run.fault ??= { cause: "other", detail: (error as Error).message, category, stage };
	}

	/** A backend request behind a memory tool: during a dream, an error that isn't a refusal is remembered. */
	async function readEvidence<T>(method: string, args: object) {
		const run = state.dream;
		try {
			return await getBackend().request<T>(method, args);
		} catch (error) {
			noteFault(run, error, "read");
			throw error;
		}
	}

	async function recordFailure(failure: Failure, kind: DreamKind, run?: DreamRun) {
		const entry = { ...failure, detail: clip(failure.detail, 500), kind,
			reads: Math.min(run?.reads ?? 0, 10_000), submissions: Math.min(run?.submissions ?? 0, 10_000) };
		try {
			const images = run ? await getBackend().request<number>("dream_images", {}) : 0;
			await getBackend().request("dream_failure", { ...entry, images });
		} catch {
			// The backend writes this log, so a dream it died in would go unlogged: add the line here.
			try {
				const path = join(state.workspace, "somni-v1", "dream-failures.jsonl");
				if (state.backend || (existsSync(path) && !lstatSync(path).isFile())) return;
				appendFileSync(path, JSON.stringify({ at: new Date().toISOString(), ...entry,
					detail: entry.detail.split(/\s+/).join(" ") }) + "\n", { mode: 0o600 });
			} catch {
				// Diagnostics only: a failed log write must not hide the dream's own error.
			}
		}
	}

	/**
	 * If an earlier attempt on these same records was cut off, hand its evidence reads to this one, so the retry
	 * doesn't spend turns repeating them. Images it viewed are attached again and stay citable.
	 */
	async function withCachedReads(content: string | (TextContent | ImageContent)[], run: DreamRun) {
		if (!DREAM_CACHE_SECONDS) return content;
		let reads: CachedRead[] = [];
		try {
			reads = await getBackend().request<CachedRead[]>("dream_cache_take", { kind: run.kind, max_age_seconds: DREAM_CACHE_SECONDS });
		} catch {
			return content;
		}
		if (!reads.length) return content;
		run.resumed = reads.length;
		const parts: (TextContent | ImageContent)[] = typeof content === "string" ? asText(content) : [...content];
		parts.push(...asText(`\n\n## Evidence from an interrupted attempt\nAn earlier attempt on these same records stopped ` +
			`before committing a pass. These are the ${reads.length} read(s) it made; their results are below, so you don't need ` +
			`to repeat them (they don't count against your read budget). Cite them as usual.\n`));
		for (const read of reads) {
			parts.push(...asText(`\n${read.tool}(${clip(JSON.stringify(read.args ?? {}), 300)}) ->\n${read.text}`));
			for (const { ref, sha256 } of read.images ?? []) {
				try {
					const image = await getBackend().request<ImageContent>("image", { ref, sha256, during_dream: true, max_images: DREAM_MAX_IMAGES });
					parts.push(...asText(`Screenshot for [${ref}] image_sha256=${sha256}`), image);
				} catch {
					// Past the image budget or gone: the text above still names it.
				}
			}
		}
		return parts;
	}

	/** The model ended its turn with nothing submitted, though it could have: it is asked once. Not after an error, or when the user stopped it. */
	function unsaved(run: DreamRun) {
		return !run.asked && !run.result && !run.held && !run.providerError && !run.stopped && run.kind !== "daydream" && run.submissions < DREAM_MAX_SUBMISSIONS;
	}

	async function askToSave(run: DreamRun) {
		if (run.kind === "journal") return "Nothing is saved yet: a reply is not an entry. Call somni_journal now with the day's entry.";
		const calls = run.kind === "deepsleep" && run.tried ? await callsOf(run) : "";
		return "Nothing is saved yet: what you say in a reply is gone after this. Call somni_dream now with what you worked out" +
			(calls ? `. ${KEEP_FINDINGS}${calls}` : ", or with an empty operations array if there is nothing to keep.");
	}

	/** The real calls a deep sleep made, with the record IDs it can cite. */
	async function callsOf(run: DreamRun) {
		const records = await getBackend().request<TranscriptRecord[]>("records_since", { count: run.from ?? 0 });
		return records.filter((r) => r.source === "tool_result").slice(-30).map((r) => describeRecord(r, 300)).join("\n");
	}
	const KEEP_FINDINGS = "It needn't be an action word: a claim (add, correct or update) will do. Did your real calls show a control or call that works, what it changes and how " +
		"far it reaches? One that looks right but changes nothing? Say so for next time and cite the records (an exact quote for verified). If they showed nothing new, submit an " +
		"empty operations array. These are your calls:\n";

	async function startDream(ctx: ExtensionCommandContext, load: () => Promise<string | (TextContent | ImageContent)[] | undefined>,
			kind: "dream" | "wiki" | "deepsleep" | "journal"): Promise<DreamRun | undefined> {
		const headless = ctx.mode === "print" || ctx.mode === "json";
		let run: DreamRun | undefined;
		try {
			await refreshRole(ctx);
			const backend = requireWriteAccess();
			if (state.dream || !ctx.isIdle()) throw new Error("Wait for the current Pi turn to settle first.");
			run = { submitting: false, reads: 0, submissions: 0, kind: DAYDREAM_CHILD && kind !== "journal" ? "daydream" : kind };
			state.dream = run;
			const loaded = await load();
			if (loaded === undefined) {
				state.dream = undefined;
				return;
			}
			const content = await withCachedReads(loaded, run);
			// A daydream worker leaves the phase alone: the owning session is still recording. So does deep sleep,
			// which records its real tries and commits a live pass.
			// So does a dream while other sessions of this memory are recording: it reviews the records up to now.
			// The journal only reads the transcript and writes its own log, so recording goes on too.
			const others = !DAYDREAM_CHILD && kind !== "deepsleep" && kind !== "journal" && RECORD
				? (await backend.request<{ others?: number }>("role", {})).others ?? 0 : 0;
			if (others) {
				run.live = true;
				notify(ctx, `Somni: ${others} other Pi session(s) are recording in this memory, so this ${kind} reviews ` +
					"the records up to now and they keep recording.");
			} else if (!DAYDREAM_CHILD && kind !== "deepsleep" && kind !== "journal") await backend.request("phase", { phase: "closed" });
			// A triggered custom message starts the turn before waitForIdle checks Pi's state.
			run.started = true;
			pi.sendMessage({ customType: "somni-dream-input", content, display: false }, { triggerTurn: true });
			await ctx.waitForIdle();
			if (unsaved(run)) {
				run.asked = true;
				pi.sendMessage({ customType: "somni-dream-input", content: await askToSave(run), display: false }, { triggerTurn: true });
				await ctx.waitForIdle();
			}
			// It was asked to add something and stopped instead: what it had is still good.
			if (!run.result && run.held) run.result = await run.held();
			if (!run.result) throw new Error(run.error ?? (kind === "journal" ? "The journal pass ended without an entry. The model must call somni_journal."
				: "The dream ended without a committed pass. The model must call somni_dream."));
		} catch (error) {
			if (headless) process.exitCode = 1;
			const failure = run?.started && !run.result ? failureOf(run, error as Error) : undefined;
			if (failure) await recordFailure(failure, run!.kind, run);
			if (run?.started && !run.result && DREAM_CACHE_SECONDS && run.reads > 0) {
				notify(ctx, `Somni kept this dream's ${run.reads} evidence read(s); a retry on the same records within ` +
					`${DREAM_CACHE_SECONDS / 60} min gets them back.`);
			}
			notify(ctx, `Somni dream failed${failure?.category ? ` (${FAULT_NAMES[failure.category]})` : ""}. ` +
				`${failure?.category ? failure.detail : (error as Error).message}`);
		} finally {
			if (run) await finishDream(run);
		}
		return run;
	}

	/**
	 * A night dream facing more unreviewed records than one pass takes works through them oldest first, one pass per
	 * part, up to SOMNI_DREAM_MAX_PASSES; what is left waits for the next /somni-dream (and shows in the status line).
	 */
	async function dreamBacklog(ctx: ExtensionCommandContext, load: () => Promise<string | (TextContent | ImageContent)[] | undefined>) {
		for (let pass = 1; ; pass++) {
			const run = await startDream(ctx, load, "dream");
			const left = run?.result ? run.remaining ?? 0 : 0;
			if (!left) break;
			if (pass >= DREAM_MAX_PASSES) {
				notify(ctx, `Somni: ${left} record(s) still wait for a dream. Run /somni-dream again to continue.`);
				break;
			}
			notify(ctx, `Somni: ${left} newer record(s) wait; dreaming the next part.`);
		}
		const again = state.backend ? (await privacyPolicy().catch(() => undefined))?.redreamable : 0;
		if (again) notify(ctx, `Somni: ${again} message(s) that dreams left something out of haven't been compared with your ` +
			"privacy settings as they are now. /somni-redream does that.");
		await showDreamStatus(ctx);
	}

	async function submitCommand(ctx: ExtensionCommandContext, load: () => Promise<string | (TextContent | ImageContent)[] | undefined>,
			kind: "dream" | "wiki" | "deepsleep" | "journal") {
		const task = kind === "dream" && !DAYDREAM_CHILD ? dreamBacklog(ctx, load) : startDream(ctx, load, kind);
		if (ctx.mode === "json" || ctx.mode === "print") {
			await task;
			return;
		}
		// RPC clients get the handled reply first and can then wait for agent_settled.
		void task.catch((error: Error) => notify(ctx, `Somni dream cleanup failed. ${error.message}`));
	}

	/**
	 * Start a daydream if one is due: a child Pi runs /somni-dream against a `serve --daydream` backend,
	 * which reads up to the current transcript head and commits one live pass while this session records on.
	 * Never blocks: skipped while one runs, when nothing new was recorded, or past SOMNI_DAYDREAM_PER_HOUR.
	 * `catchUp` is the one a session starts with when an earlier session ended before its next daydream; it starts cold,
	 * since this session's conversation doesn't hold those turns.
	 */
	async function maybeDaydream(ctx: ExtensionContext, catchUp = false) {
		if (!DAYDREAMS || day.child || !canRecord() || !state.writable) return; // the owner runs daydreams
		const now = Date.now();
		day.starts = day.starts.filter((start) => now - start < 3_600_000);
		if (day.starts.length >= DAYDREAM_PER_HOUR) return;
		let status: { transcript_count: number; last_pass: { id: string } | null };
		try {
			status = await getBackend().request("status");
		} catch {
			return;
		}
		if (!catchUp && status.transcript_count <= day.lastCount) return;
		day.lastCount = status.transcript_count;
		day.starts.push(now);
		day.turns = 0;
		day.before = status.last_pass?.id;
		day.catchUp = catchUp;
		const model = process.env.SOMNI_DAYDREAM_MODEL || (ctx.model ? `${ctx.model.provider}/${ctx.model.id}` : undefined);
		// A fork starts from the saved session and its cached prefix; it needs the session's model to reuse the cache.
		const sessionFile = ctx.sessionManager.getSessionFile();
		const fork = DAYDREAM_FORK && !catchUp && !day.forkBroken && sessionFile && existsSync(sessionFile) && !process.env.SOMNI_DAYDREAM_MODEL;
		const forkDir = fork ? join(state.workspace, "somni-v1", "forks", `${process.pid}-${now}`) : undefined;
		if (forkDir) mkdirSync(forkDir, { recursive: true });
		// The fork keeps its session's ID (in its own session folder, so nothing collides): providers route requests and
		// look up cached prefixes by it, through headers an extension can't always reach.
		const args = fork ? [...forkArgs(process.argv.slice(2)), "--mode", "json", "--fork", sessionFile, "--session-dir", forkDir!,
			"--session-id", ctx.sessionManager.getSessionId(),
			...(process.env.SOMNI_DAYDREAM_THINKING ? ["--thinking", process.env.SOMNI_DAYDREAM_THINKING] : []),
			"-p", `/somni-dream ${DAYDREAM_FOCUS}`] : ["--mode", "json", "--no-session", "--no-approve", "--no-extensions", "--no-builtin-tools", "--no-mcp",
			"--no-skills", "--no-prompt-templates", "--no-context-files", "-e", fileURLToPath(import.meta.url),
			...(ACTIONS ? ["--skill", resolve(HERE, "../skills/somni-action-words")] : []),
			...(model ? ["--model", model] : []),
			...(process.env.SOMNI_DAYDREAM_THINKING ? ["--thinking", process.env.SOMNI_DAYDREAM_THINKING] : []),
			"-p", `/somni-dream ${DAYDREAM_FOCUS}`];
		const invocation = piInvocation(args);
		let stderr = "";
		const child = spawn(invocation.command, invocation.args, {
			cwd: ctx.cwd, shell: false, stdio: ["ignore", "ignore", "pipe"],
			env: { ...process.env, SOMNI_DAYDREAM: "1", SOMNI_RECORD: "0", SOMNI_WORKSPACE: state.workspace,
				SOMNI_DAYDREAM_PERSONAL: state.personal ? "1" : "0", SOMNI_PERSONAL: "none",
				...(fork ? { SOMNI_DAYDREAM_FORK_OF: ctx.sessionManager.getSessionId() } : {}) },
		});
		day.child = child;
		child.stderr?.on("data", (chunk: Buffer) => { stderr = (stderr + chunk.toString()).slice(-2000); });
		let timedOut = false;
		const timeout = setTimeout(() => { timedOut = true; child.kill("SIGTERM"); }, DAYDREAM_TIMEOUT_MS);
		let spawnError = "";
		child.on("error", (error) => { spawnError = error.message; stderr += ` ${error.message}`; });
		child.on("close", async (code, signal) => {
			clearTimeout(timeout);
			// day.child stays set until the notice is settled, so a turn starting meanwhile checks the store itself.
			const done = () => { if (day.child === child) day.child = undefined; };
			if (forkDir) rmSync(forkDir, { recursive: true, force: true }); // the fork's session copy
			try {
				const after = await getBackend().request<{ last_pass: any }>("status");
				const pass = after.last_pass;
				if (pass?.live && pass.id !== day.before) {
					// The next turn may have announced it already, while this worker was still exiting.
					const notice = livePassNotice(pass);
					if (!notice) return done();
					day.notice = notice;
					day.lessons = passLessons(pass); // a turn that starts now waits for them
					await day.lessons;
					done();
					notify(ctx, notice);
					// A catch-up facing a long backlog reviews its oldest part; the next one continues.
					if (day.catchUp && await undreamedTurns()) void maybeDaydream(ctx, true);
					void showDreamStatus(ctx);
					return;
				} else if (BUSY_ERROR.test(stderr)) {
					day.notice = "Somni daydream skipped: the model provider is busy or limiting requests. The next one covers these turns. " +
						clip(stderr.trim().split("\n").slice(-2).join(" "), 240);
				} else if (AUTH_ERROR.test(stderr)) {
					day.notice = "Somni daydream skipped: auth. The daydream's Pi could not authenticate with its provider. " +
						clip(stderr.trim().split("\n").slice(-2).join(" "), 240);
				} else {
					if (timedOut) await recordFailure({ cause: "timeout", detail: `stopped after ${DAYDREAM_TIMEOUT_MS / 1000}s`, stage: "worker" }, "daydream");
					else if (spawnError) await recordFailure({ cause: "other", detail: spawnError, category: "tool_error", stage: "worker" }, "daydream");
					day.notice = `Somni daydream made no pass (${signal ? `stopped by ${signal}` : `exit ${code}`}). ` +
						clip(stderr.trim().split("\n").slice(-3).join(" "), 300);
					if (forkDir && !timedOut) {
						day.forkBroken = true;
						day.notice += " Later daydreams in this session start cold instead of forking it.";
					}
				}
			} catch (error) {
				day.notice = `Somni daydream finished, but its result could not be read. ${(error as Error).message}`;
			}
			done();
			notify(ctx, day.notice);
		});
	}

	/** Whether an earlier session left a turn of the user's that no pass has reviewed yet. */
	async function undreamedTurns() {
		try {
			const status = await getBackend().request<{ transcript_count: number; last_pass: { transcript_count: number } | null }>("status");
			const since = status.last_pass?.transcript_count ?? 0;
			if (status.transcript_count <= since) return false;
			const records = await getBackend().request<TranscriptRecord[]>("records_since", { count: since });
			return records.some((r) => r.source === "ordinary_observation" && r.text.startsWith("USER:"));
		} catch {
			return false;
		}
	}

	/** The footer's dream clue: your turns no dream has reviewed, and how long ago the last dream ran. */
	async function showDreamStatus(ctx: ExtensionContext) {
		if (!DREAM_STATUS || DAYDREAM_CHILD || !state.backend || !(ctx as { hasUI?: boolean }).hasUI) return;
		try {
			const status = await getBackend().request<{ undreamed_turns: number; last_at: string | null }>("dream_status");
			const turns = `${status.undreamed_turns} turn${status.undreamed_turns === 1 ? "" : "s"}`;
			let text = `somni: ${turns}, no dream yet`;
			if (status.last_at) {
				const days = Math.floor((Date.now() - Date.parse(status.last_at)) / 86_400_000);
				text = `somni: last dream ${turns} and ${days <= 0 ? "under a day" : days === 1 ? "1 day" : `${days} days`} ago`;
			}
			ctx.ui.setStatus("somni", ctx.ui.theme.fg("dim", text));
		} catch {
			// A status line is a hint; a failed lookup leaves the last one.
		}
	}

	/** Tools an action word may call: everything callable except Somni's own tools (and SOMNI_ACTION_TOOLS, if set). */
	function actionTargets() {
		return pi.getAllTools().filter((tool) => !tool.name.startsWith("somni_")
			&& !["hidden", "model-only"].includes((tool as { exposure?: string }).exposure ?? "direct")
			&& (!ACTION_ALLOW || ACTION_ALLOW.includes(tool.name) || state.words.has(tool.name)));
	}

	async function runWord(word: ActionWord, params: Record<string, unknown>, toolCallId: string,
			signal: AbortSignal | undefined, ctx: any) {
		return runSteps(word.name, (history) => getBackend().request<ActionStep>("action_step",
			{ name: word.name, params, history, max_calls: ACTION_MAX_CALLS }), toolCallId, signal, ctx,
			(tool) => !ACTION_ALLOW || ACTION_ALLOW.includes(tool) || state.words.has(tool), "SOMNI_ACTION_TOOLS");
	}

	/** Run a word, or a deep-sleep draft, one call at a time: the backend replays it and returns its next call. */
	async function runSteps(name: string, next: (history: { tool: string; args: Record<string, unknown>; result: unknown }[]) =>
			Promise<ActionStep>, toolCallId: string, signal: AbortSignal | undefined, ctx: any,
			allowed: (tool: string) => boolean, allowedBy: string) {
		const word = { name };
		if (toolCallId.split("/").length > MAX_ACTION_DEPTH) throw new Error(`Action words nest at most ${MAX_ACTION_DEPTH} deep.`);
		const history: { tool: string; args: Record<string, unknown>; result: unknown }[] = [];
		const calls: ({ args: Record<string, unknown> } & CallTiming)[] = [];
		let last: { tool: string; images: ImageContent[] } | undefined;
		// Wall-clock timing of each nested call, so a dream can see when a word is too slow for what it does.
		const started = Date.now();
		state.wordCalls.set(toolCallId, word.name);
		try {
			for (;;) {
				const step = await next(history);
				if (!step.call) {
					// Images from the word's final call show the state the word ended in, so they go to the caller;
					// images from earlier calls may predate later actions, so they are not passed on.
					// No extra text: a calling word parses this result's text as JSON.
					const images = last?.images.slice(0, MAX_WORD_IMAGES) ?? [];
					return { content: [...asText(JSON.stringify(step.result ?? null)), ...images],
						details: { word: word.name, calls, ...(images.length ? { images_from: last!.tool } : {}) } };
				}
				const { tool, args } = step.call;
				if (!allowed(tool)) throw new Error(`${word.name} may not call ${tool} (${allowedBy}).`);
				// Resolves to { toolCall, result: { content, details }, isError, durationMs }; never rejects.
				const begin = Date.now();
				const outcome = await ctx.executeTool(tool, args, { signal });
				const content: (TextContent | ImageContent)[] = outcome.result?.content ?? [];
				const value = resultValue(content);
				last = { tool, images: content.filter((part): part is ImageContent => part.type === "image") };
				calls.push({ tool, args, ok: !outcome.isError, start_ms: begin - started, ms: Date.now() - begin });
				if (outcome.isError) {
					const done = calls.slice(0, -1).map((call) => call.tool).join(", ") || "none";
					throw new Error(`${word.name} stopped at call ${calls.length} (${tool}): ` +
						`${clip(typeof value === "string" ? value : JSON.stringify(value), 600)}. Earlier calls already ran: ${done}.`);
				}
				history.push({ tool, args, result: value });
			}
		} finally {
			state.wordCalls.delete(toolCallId);
			state.wordTimings.set(toolCallId, calls.slice(0, MAX_TIMED_CALLS).map(({ tool, ok, start_ms, ms }) => ({ tool, ok, start_ms, ms })));
		}
	}

	/** Register each stored word as a Pi tool once the tools it calls exist (MCP tools may connect later). */
	async function registerWords(ctx: ExtensionContext) {
		if (!ACTIONS || !state.backend) return;
		let words: ActionWord[];
		try {
			words = await getBackend().request<ActionWord[]>("action_list");
		} catch (error) {
			notify(ctx, `Somni could not load its action words. ${(error as Error).message}`);
			return;
		}
		const others = new Set(pi.getAllTools().map((tool) => tool.name).filter((name) => !state.words.has(name)));
		const missing = (word: ActionWord) => word.uses.filter((use) => !use.startsWith("mcp__") && !others.has(use) && !state.words.has(use));
		const pending = new Map(words.map((word) => [word.name, word]));
		for (let changed = true; changed;) {
			changed = false;
			for (const [name, word] of pending) {
				if (others.has(name)) {
					pending.delete(name);
					notify(ctx, `Somni action word ${name} is shadowed by a tool of the same name.`);
					continue;
				}
				if (missing(word).length) continue;
				pending.delete(name);
				changed = true;
				if (state.words.get(name) === word.source) continue;
				const description = `${word.description} (${word.doubt ? `CAUTION: this word ${word.doubt}, so it may not do what it says. ` : ""}Learned action word: calls ${word.uses.join(", ")}. ` +
					"Returns JSON. If a call fails it stops, and earlier calls stay done. Its return value is what the " +
					"word reports, so check the effect before relying on it. Its source is in Somni's actions folder.)";
				pi.registerTool({
					name, label: name, description,
					parameters: Type.Object(Object.fromEntries(Object.entries(word.params).map(([key, kind]) => [key, PARAM_TYPES[kind]()]))),
					reachesTools: () => word.uses,
					async execute(toolCallId: string, params: any, signal: AbortSignal | undefined, _onUpdate: unknown, toolCtx: any) {
						return runWord(word, params, toolCallId, signal, toolCtx);
					},
				} as any);
				state.words.set(name, word.source);
				if (!pi.getActiveTools().includes(name)) pi.setActiveTools([...pi.getActiveTools(), name]);
			}
		}
		for (const [name, word] of pending) {
			const why = `Somni did not load the action word ${name}: this session has no ${missing(word).join(", ")}.`;
			if (!toldMissing.has(why)) notify(ctx, why);
			toldMissing.add(why);
		}
	}
	const toldMissing = new Set<string>();

	/**
	 * Store the declarations of the tools this recording session can call. Dreams often run
	 * without them (no MCP server, or before MCP tools register), but words are for task sessions.
	 */
	let sentCatalog = "";
	let sentNames = new Set<string>();
	async function recordToolCatalog(ctx: ExtensionContext) {
		if (!ACTIONS || !canRecord() || !state.writable) return; // the owner keeps the tool catalog
		const tools = actionTargets().filter((tool) => !state.words.has(tool.name)).slice(0, 128).map((tool) => {
			const parameters = (tool.parameters ?? {}) as Record<string, unknown>;
			return { name: tool.name, description: clip((tool.description ?? "").replace(/\s+/g, " "), 300),
				parameters: Buffer.byteLength(JSON.stringify(parameters)) <= 2048 ? parameters : { omitted: "schema over 2048 bytes" } };
		});
		const key = JSON.stringify(tools);
		if (key === sentCatalog) return;
		try {
			await getBackend().request("action_tools", { tools });
			sentCatalog = key;
			sentNames = new Set(tools.map((tool) => tool.name));
		} catch (error) {
			notify(ctx, `Somni could not record this session's tools for action words. ${(error as Error).message}`);
		}
	}

	type CatalogEntry = { description: string; parameters: unknown; declared: boolean };
	type Candidate = { tools: string[]; count: number; same_args: number; failed?: number; whole?: number; asked?: string[]; args: unknown[]; varying: string[]; refs: string[][] };
	/** How a word calls a tool (matches actions.call_path). */
	function callPath(tool: string) {
		const parts = tool.split("__");
		return tool.startsWith("mcp__") && parts.length === 3 ? `rpc.mcp.${parts[1]}.${parts[2]}` : `rpc.${tool}`;
	}

	function candidateGuide(candidates: Candidate[]) {
		if (!candidates.length) return "";
		const lines = candidates.map((c) => {
			const calls = c.tools.map((tool, i) => `${callPath(tool)}(${clip(JSON.stringify(c.args[i] ?? {}), 100)})`).join(" -> ");
			const repeat = c.same_args >= 2 ? `${c.count}x, ${c.same_args}x with these exact arguments` : `${c.count}x`;
			const varying = c.varying.length ? `; arguments that vary: ${c.varying.join(", ")}` : "";
			const failed = c.failed ? `; ${c.failed === c.count ? "all" : `${c.failed}`} in sessions judged failed` : "";
			const asked = c.asked?.length ? `; ${c.whole}x this was everything a request took, such as ${c.asked.map((text) => JSON.stringify(text)).join(", ")}` : "";
			return `- ${repeat}: ${calls}${varying}${failed}${asked}. Refs of occurrences: ${c.refs.map((r) => r.join(" ")).join(" | ")}`;
		});
		return "\n\nRecurring sequences Somni found in the transcript (candidates for action words; each ref group is " +
			"a ready-made test, and a varying argument is a likely parameter):\n" + lines.join("\n") + "\nThey are raw material, not a list of " +
			"words to write. For each one that occurs 3 or more times, say in one line which request of the user's it serves. If what it changes or " +
			"brings back is what they asked for, write the word for that whole request, which may take more calls than the sequence shows, or fewer. If it is only steps on the way to something, make no " +
			"word of it; if it taught something about how the tools behave, add a claim." +
			(candidates.some((c) => c.failed) ? " A sequence from sessions judged failed may be the reason they failed: make a word of it only if you can say which part of it worked." : "") + "\n";
	}

	type Workbench = Record<string, { tests: { params: unknown; refs: string[]; result?: unknown }[]; selftests: string[];
		uses_words: string[]; used_by: string[]; proof?: string[]; worked_before?: { source: string; refs: string[] }; runs: { ref: string; ok: boolean; args: unknown; result: string; confirmed: boolean | null; calls?: CallTiming[];
			judged?: { ref: string; verdict: string }; stale?: string }[]; judged?: { pass: number; fail: number; mixed: number } }>;

	/** Live tool declarations for the backend, which merges them with the task-session catalog and adds signatures. */
	function liveTools() {
		return actionTargets().filter((tool) => !state.words.has(tool.name)).slice(0, 128).map((tool) => ({
			name: tool.name, description: clip((tool.description ?? "").replace(/\s+/g, " "), 300),
			parameters: Buffer.byteLength(JSON.stringify(tool.parameters ?? {})) <= 4096 ? tool.parameters ?? {} : {},
		}));
	}

	type DroppedWord = { name: string; description: string; reason: string; by_user: boolean };
	/** What a dream needs to know to write, repair or drop action words. */
	async function actionGuide() {
		const backend = getBackend();
		const words = await backend.request<ActionWord[]>("action_list");
		const catalog = await backend.request<Record<string, CatalogEntry & { live?: boolean; signature: string }>>("action_catalog", { live: liveTools() });
		const candidates = await backend.request<Candidate[]>("action_candidates");
		const bench = await backend.request<Workbench>("action_workbench");
		const dropped = await backend.request<DroppedWord[]>("action_dropped");
		const tools = Object.entries(catalog).filter(([name]) => !state.words.has(name)
			&& (!ACTION_ALLOW || ACTION_ALLOW.includes(name)))
			.map(([, entry]) => `- ${clip(entry.signature, 400)}${entry.live ? "" : " (task sessions)"}`);
		const lexicon = words.map((word) => {
			const info = bench[word.name];
			const lines = [`### ${word.name}`];
			if (info?.uses_words.length || info?.used_by.length) {
				lines.push(`Uses words: ${info.uses_words.join(", ") || "none"}. Used by: ${info.used_by.join(", ") || "none"}.`);
			}
			lines.push("```python", word.source, "```");
			for (const test of info?.tests ?? []) {
				lines.push(`Test: ${clip(JSON.stringify(test.params), 200)} replays ${test.refs.join(" ") || "no calls"}` +
					(test.result !== undefined ? ` -> ${clip(JSON.stringify(test.result), 200)}` : ""));
			}
			if (info?.selftests.length) lines.push(`Self-tests in the source: ${info.selftests.join(", ")}.`);
			const { pass = 0, fail = 0, mixed = 0 } = info?.judged ?? {};
			if (info?.judged) lines.push(`Sessions that used this version and were judged from outside: ${pass} passed, ${fail} failed${mixed ? `, ${mixed} mixed` : ""}.` +
				(fail && !pass ? " Its calls may run without doing what the word says. Find out before you keep it: what would have to be different on screen or in the data after it ran?" : ""));
			if (info?.proof) lines.push(`Known to work: ${info.proof.join(", ")}.`);
			if (info?.worked_before) lines.push(`Nothing shows yet that this version works. An earlier one did (${info.worked_before.refs.join(", ")}). If this one does worse, go back to it:`,
				"```python", info.worked_before.source, "```");
			for (const run of info?.runs ?? []) {
				const status = !run.ok ? "FAILED" : run.confirmed === true ? "ok, confirmed" : run.confirmed === false ? "ok, UNCONFIRMED" : "ok";
				const stale = run.stale ? ` [${run.stale}: not grounds to retire]` : "";
				const judged = run.judged ? `, session judged ${run.judged.verdict.toUpperCase()} in ${run.judged.ref}` : "";
				lines.push(`Run ${run.ref} ${status}${judged}${stale}: ${clip(JSON.stringify(run.args), 160)} -> ${clip(run.result, 240)}`);
				if (run.calls?.length) lines.push(`  timing: ${callTimeline(run.calls)}`);
			}
			if (info && !info.runs.length) lines.push("No recorded runs yet.");
			return lines.join("\n");
		}).join("\n\n") || "(none yet)";
		const doubted = words.filter((word) => word.doubt);
		const decide = doubted.length ? "\n### Decide about these first\n\nNothing shows that these words do what they say. In this pass, repair each one " +
			"(revise_action, with steps that have the effect), retire it, or give it a description that promises no more than its calls do. If you keep one as it is, " +
			`say why in your reply.\n${doubted.map((word) => `- ${word.name} ${word.doubt}.`).join("\n")}\n` : "";
		const gone = dropped.length ? "\n### Tried and dropped\n\nDon't build these again under another name. What they taught still counts: if the agent needs to know it " +
			`and no claim says it, add one.\n${dropped.map((word) => `- ${word.name} (${clip(word.description, 160)}): ` +
				(word.by_user ? "the user deleted it." : clip(word.reason, 300))).join("\n")}\n` : "";
		return `

## Action words

An action word is one Python function that makes a sequence of tool calls, and that the agent can then call as a single tool. Write one as a developer would: read the words and their recent runs below, try your source with somni_action_try, then submit it.

Submit {"op":"define_action","source":"<python>","tests":[...]}, or, for a draft that passed somni_action_try, just {"op":"define_action","draft":"<its name>"}: that saves typing the source again inside JSON. Repair with {"op":"revise_action","source":...,"tests"?:[...]}; remove with {"op":"retire_action","name":...,"reason":...,"runs":["t000123"]}, citing the failing runs it is retired for. Revise or retire a word when its runs show it did not have its effect. A run counts as failing when a call failed, when it returned "confirmed": false, or when its session was judged failed; the last is a reason to look, not proof, since something else may have gone wrong there. A word with the same steps as another is refused: repair the one you have. Runs marked as older source or older Somni failed on code that has changed since; they are not grounds to retire, and a retirement that cites only them is rejected. A word that other words use cannot be retired; revise or retire them first, in the same pass.

What deserves a word:
- A word is a verb with a result. It changes one thing the user wants changed ("cancel this booking") and reads back whether that worked; or it brings back what a request needs ("the open invoices of this week", "is it refundable?"), and then what it returns is the result and there is nothing to confirm. A name like open_then_click only says which steps it makes: don't write that one.
- Something the user asks for on more than one day deserves its word: write it, even if nobody asked for a word. Each time it saves all the calls, and looking the same things up in many places is worth as much as acting. The word covers the whole request (every place, for the day or name given as a parameter), not a pair of its calls.
- One word for the whole result beats several for its pieces. Fold pieces into it and retire them.
- Nothing learned gets lost. A word known to work stays; it can be retired only when another word that is known to work, named in the reason, does its job. When you change one, keep what made it work.
- What doesn't work goes. Retire a word that keeps failing, and put in the reason what it did instead of what it promised: later dreams see it. What the agent should know while it works (a control that does nothing, a limit, an order that matters) belongs in a claim too, in the same pass.

Writing a word:
- One \`def name(param: str|int|float|bool|list|dict, ...)\` whose body starts with a one-line docstring (the tool description). Allowed: assignments (also x[key] = value), if, for over lists or range, comprehensions, f-strings, arithmetic, indexing, .get/.items/.keys/.values/.append/.lower/.split/.splitlines/.join and similar, and abs min max round int float str len bool sorted sum any all range divmod list dict enumerate zip isinstance. date, datetime, timedelta, floor and ceil are predefined for date math (no import: write datetime.fromisoformat(s), floor(x)). No other imports, while, try, lambda, classes or I/O.
- Call tools by the signatures listed below: rpc.mcp.SERVER.TOOL(key=value) for MCP tools, rpc.TOOL(key=value) for others (another word is called the same way). A call returns the tool's parsed JSON result. dir(rpc.mcp.SERVER) and help(rpc.mcp.SERVER.TOOL) list tools and their signatures.
- Generalize with parameters, not constants copied from one episode. Check cheap preconditions (a status or lookup tool) first and branch on them. Return state read back after acting, not a count of your own steps: the agent takes the return value as the outcome. When the word changes something, return a top-level "confirmed": true only when a read-back proves the effect, and false when it does not; the agent's index counts confirmed and unconfirmed runs. "confirmed" is about the word's own effect: a word that only checks something returns its answer under another name, such as "joined". Revise or retire a word whose runs are mostly unconfirmed. Only the final call's images (e.g. a screenshot) reach the agent, so end with the looking call.

Testing (the gate runs both kinds, and together they must exercise every tool the word calls):
- tests: [{"params":{...},"refs":["t000012","t000013"],"result":<optional>}]. Given params, the word must make exactly the recorded calls in refs (same tools and arguments, in order; successful, untruncated tool_results), then return. One occurrence that the word reproduces is enough. Leave out the ones that went another way.
- Self-tests in the source, after the word, for assertions on results:
\`\`\`python
from rpc import replay

def name(...):
    ...

def test_places_one_block():
    with replay("t000012", "t000013"):
        result = name(count=1)
        assert result["placed"] == 1
\`\`\`
  Inside replay(...), the word's calls must match those records, in order, and get their recorded results.
- somni_action_try {"source":..., "tests"?:[...]} dry-runs the gate and returns what each test's call returned, or the first error; {"inspect":"rpc.mcp.SERVER"} lists tools with signatures. Nothing is saved. When a draft is refused, change what the message names and try it again; don't give the word up for it. When it passes, compare what it returned with "user_was_told", the answer of that time. A tool often returns text: len(text) counts its characters, and its last line may be a summary, not a match. A word that gives another answer is wrong, however well it runs, and is refused when its numbers differ.

Words run in task sessions, so they may call tools marked "(task sessions)" even though this dream cannot.

${decide}${gone}### Callable tools
${tools.join("\n") || "(none)"}

### Current action words
${lexicon}
${candidateGuide(candidates)}`;
	}

	pi.registerTool({
		name: "somni_recall",
		label: "Somni recall",
		description: "Recall project documentation and personal facts. Use scope project for this workspace, personal for facts about the user, " +
			"or both (default). Look up a page by page:slug or a claim by n000123 or p:n000123.",
		parameters: Type.Object({ query: Type.String(), limit: Type.Optional(Type.Integer({ description: `1-${MAX_RECALL_LIMIT}` })),
			scope: Type.Optional(Type.Union([Type.Literal("both"), Type.Literal("personal"), Type.Literal("project")])) }),
		async execute(_id: string, params: { query: string; limit?: number; scope?: string }) {
			const limit = clampLimit(params.limit, 5, MAX_RECALL_LIMIT);
			const local = state.dream?.kind === "wiki" || state.dream?.kind === "journal";
			const hits = await readEvidence<any[]>("recall", { query: params.query.slice(0, 2000), limit: limit.value,
				scope: local ? "project" : params.scope });
			const lines = hits.slice(0, limit.value).map((h) => {
				if (h.slug) return `# ${h.title} (page ${h.slug})\n${h.body}` +
					(h.claims?.length ? `\nClaims: ${h.claims.join(", ")}` : "");
				const refs = h.evidence.map((e: { ref: string }) => e.ref).join(", ");
				const lineage = h.merged_from ? `; merged from ${h.merged_from.join(", ")}` : "";
				if (h.state === "past") {
					const until = h.until?.slice(0, 10) ?? h.until_ref;
					return `${h.id} [PAST: true until ${until}; now ${h.superseded_by}; ${h.status}]${contextLabel(h)} ${h.text} [${refs}]`;
				}
				const when = timeClause(h.strength, h.history);
				const outcomes = h.outcome_evidence?.length ? `; outcome-backed (${h.outcome_evidence.join(", ")})` : "";
				return `${h.id} [${h.personal ? "personal, " : ""}${h.status}${h.standing ? ", standing" : ""}; ${h.evidence.length} cited${outcomes}${lineage}${when ? `; ${when}` : ""}]${contextLabel(h)} ${h.text} [${refs}]`;
			});
			return { content: asText(limit.note + (lines.join("\n\n") || "no matching memory") + (state.dream ? "" : RECALL_HINT)), details: hits };
		},
	});
	pi.registerTool({
		name: "somni_search",
		label: "Somni search",
		description: "Search your transcript text, run labels, and tags. Words are ranked: records holding the whole query " +
			"first, then those matching the most of its words, newer first among equals. Wrap the query in double quotes " +
			"for an exact phrase only. The transcript keeps what this " +
			"session, earlier sessions and sub-agents saw, so search it when something you need has moved or is gone (a " +
			"rotated log, a moved page) or was only seen by a sub-agent. Also finds evidence IDs and image digests; a " +
			"record ID such as t000123 returns that record. Use p:t000123 for personal evidence.",
		parameters: Type.Object({ query: Type.String(), limit: Type.Optional(Type.Integer({ description: `1-${MAX_SEARCH_LIMIT}` })) }),
		async execute(_id: string, params: { query: string; limit?: number }) {
			const limit = clampLimit(params.limit, 10, MAX_SEARCH_LIMIT);
			if ((state.dream?.kind === "wiki" || state.dream?.kind === "journal") && params.query.trim().startsWith("p:"))
				throw new Error("Project documentation can only use this project's records.");
			const out = await readEvidence<TranscriptRecord[]>("search", { query: params.query.slice(0, 256), limit: limit.value });
			const chars = /^(?:p:)?t\d{6}$/.test(params.query.trim()) ? DREAM_RECORD_BYTES : 600;
			const dated = (r: TranscriptRecord) => describeRecord(r, chars) + (r.at ? ` (recorded ${r.at.slice(0, 10)})` : "");
			return { content: asText(limit.note + (out.map(dated).join("\n") || "no matches")), details: out };
		},
	});
	if (KEEN) pi.registerTool({
		name: "somni_exact",
		label: "Keen Mind",
		description: "Exact recall (Keen Mind). Somni forgets old records on purpose, keeping only their start ([forgotten ...]); " +
			"this returns their original words. Give ref, a record ID such as t000123 (p:t000123 for personal evidence), for its " +
			"full text, with around (0-5) for the records either side. Or give query to search the original words of every " +
			"record a night has reviewed, ranked; wrap it in double quotes for an exact phrase; since/until (YYYY-MM-DD) and " +
			"source narrow it. Use it for an exact detail memory lost: a URL, a number, a name, the precise wording.",
		parameters: Type.Object({
			ref: Type.Optional(Type.String()), around: Type.Optional(Type.Integer({ description: "0-5" })),
			query: Type.Optional(Type.String()), since: Type.Optional(Type.String()), until: Type.Optional(Type.String()),
			source: Type.Optional(Type.String()), limit: Type.Optional(Type.Integer({ description: "1-20" })),
		}),
		async execute(_id: string, params: { ref?: string; around?: number; query?: string; since?: string; until?: string;
			source?: string; limit?: number }) {
			if (!params.ref && !params.query) throw new Error("Give ref or query.");
			const docs = state.dream?.kind === "wiki" || state.dream?.kind === "journal";
			if (docs && (params.ref ?? "").trim().startsWith("p:")) throw new Error("Project documentation can only use this project's records.");
			const out = await readEvidence<any[]>("keen_exact", { ...params, query: params.query?.slice(0, 256),
				around: Math.max(0, Math.min(5, params.around ?? 0)), limit: Math.max(1, Math.min(20, params.limit ?? 8)),
				...(docs ? { scope: "project" } : {}) });
			const line = (r: any) => `${r.id} [${r.source ?? "record"}${r.at ? `, ${r.at.slice(0, 10)}` : ""}` +
				`${r.forgotten_by_somni ? ", forgotten by Somni" : ""}${r.original === false ? ", original not kept" : ""}] ${r.text}`;
			return { content: asText(out.map(line).join("\n\n") || "no matches"), details: out };
		},
	});
	pi.registerTool({
		name: "somni_image",
		label: "Somni image",
		description: "View a screenshot or other stored image by its transcript record ID and SHA-256 from somni_search.",
		parameters: Type.Object({ ref: Type.String({ pattern: "^t[0-9]{6}$" }),
			sha256: Type.String({ minLength: 1, maxLength: 64, description: "The image's SHA-256, or a unique prefix of it" }) }),
		async execute(_id, params, _signal, _onUpdate, ctx) {
			if (!ctx.model?.input.includes("image")) throw new Error("Viewing Somni images requires a vision-capable Pi model.");
			const { sha256, image } = await readEvidence<{ sha256: string; image: ImageContent }>("image", {
				...params, during_dream: Boolean(state.dream), max_images: DREAM_MAX_IMAGES, resolve: true });
			return { content: [...asText(`[${params.ref}] image_sha256=${sha256}`), image], details: { ref: params.ref, sha256 } };
		},
	});
	const registerNote = () => pi.registerTool({
		name: "somni_note",
		label: "Somni note",
		description:
			"Add a durable memory claim: something that will help in a later session, such as the user's preference or correction, " +
			"a project fact, or a fix that worked. " + notePrivacy() + "Cite transcript IDs as evidence; 'verified' requires an exact quote " +
			"or the image_sha256 of a stored image from each record. Use 'uncertain' for interpretations. Salience 1-5. " +
			"For longer claims, an optional one-line gist of up to 160 UTF-8 bytes appears in the memory index. " +
			"Set standing: true when the user tells you how they want work done from now on (\"I like 2-space indents\"): " +
			"it then heads every later session's index. Cite the user's message as evidence; not for one-off requests. " +
			"Set scope: \"personal\" for something about the user that holds in every project (when personal memory is enabled). Quote just the personal detail. Leave scope out for this project's facts.",
		parameters: Type.Object({
			text: Type.String(),
			gist: Type.Optional(Type.String({ maxLength: 160 })),
			status: Type.Union([Type.Literal("verified"), Type.Literal("uncertain")]),
			salience: Type.Optional(Type.Integer({ minimum: 1, maximum: 5 })),
			standing: Type.Optional(Type.Boolean()),
			sensitive: Type.Optional(Type.Union(Object.keys(SENSITIVE).map((kind) => Type.Literal(kind)))),
			scope: Type.Optional(Type.Union([Type.Literal("project"), Type.Literal("personal")])),
			evidence: Evidence,
		}),
		async execute(_id: string, { sensitive, ...params }: any, signal: AbortSignal | undefined, _update: unknown, ctx: any) {
			if (!state.writable && !state.peer) requireWriteAccess();
			delete params.insisted; // only the answer below can say so
			if (params.scope === "personal" && !state.personal) throw new Error("Personal memory is off in this session.");
			const quotes = params.scope === "personal" ? params.evidence.map((e: { quote?: string }) => e.quote).filter(Boolean) : [];
			const secrets = await getBackend().request<string[]>("secrets_in", { texts: [params.text, params.gist, ...quotes] });
			// Like git add on an ignored file: say why it would be left out, and let the user insist. Their yes comes from
			// Pi's own dialog, so nothing the model read or wrote can give it.
			if (filterOff() && sensitive !== "never") sensitive = undefined;
			if (sensitive || secrets.length) {
				const about = [...(sensitive ? [SENSITIVE[sensitive]] : []), ...(secrets.length ? [`a secret (${secrets.join(", ")})`] : [])].join(" and ");
				if (!ctx?.hasUI) throw new Error(`Not saved: this is about ${about}, so the user has to confirm it themselves, in interactive Pi.`);
				const yes = await ctx.ui.confirm(`Whoa, this is ${sensitive === "never" ? "" : "about "}${about}. Remember it anyway?`,
					`${params.scope === "personal" ? "Personal memory (all projects)" : "This project only"}\n` +
					`${params.text}${params.gist ? `\nIndex gist: ${params.gist}` : ""}${quotes.length ? `\nEvidence: ${quotes.join("\n")}` : ""}\n\nSomni normally leaves this out. If you say yes it is kept as plain text on this machine, and goes to ` +
					"your model provider whenever it is relevant.", { timeout: 300_000, signal });
				if (!yes) return { content: asText("Not saved: the user didn't confirm it. Don't save it in another form."), details: { id: null as string | null } };
				params.insisted = true;
			}
			const id = await getBackend().request<string>("note", { ...params, salience: params.salience ?? 3 });
			return { content: asText(`saved ${id}${params.insisted ? ", as the user confirmed" : ""}`), details: { id } };
		},
	});
	registerNote();
	pi.registerTool({
		name: "somni_dream",
		label: "Somni dream",
		description:
			"Only during /somni-dream or /somni-wiki: submit one consolidation pass as JSON text " +
			'{"schema":1,"operations":[...]} with add/correct/update/merge/retract/promote claim operations (add/correct/update/merge take an optional ' +
			'"standing": true for a lasting preference of the user\'s, and "scope": "personal" for a lesson about the user ' +
			'that belongs in their personal memory) and page/drop_page wiki ' +
			'operations, and {"op":"skip","ref":"t000012","kind":"health"} for a sensitive detail left out. A merge takes {"op":"merge","claim_ids":["n000001","n000002"],"text":"combined guidance"} and inherits their evidence. ' +
			"Use update (fields as correct) when the world changed since a claim was true; it keeps the old claim as history " +
			"and needs evidence newer than the old claim's. Use correct when the claim was wrong." +
			(ACTIONS ? " With action words enabled, define_action/revise_action/retire_action operations are also accepted." : "") +
			" Rejected operations are listed with reasons; fix them and resubmit if attempts remain.",
		parameters: Type.Object({ proposal_json: Type.String() }),
		async execute(_id: string, params: { proposal_json: string }, signal: AbortSignal | undefined, _update: unknown, ctx: any) {
			const backend = requireWriteAccess();
			const run = state.dream;
			if (!run) throw new Error("dreaming is only allowed during /somni-dream or /somni-wiki");
			if ((run.result && !run.adding) || run.submitting) throw new Error("Only one dream pass can be committed per command.");
			run.submitting = true;
			try {
				params = { ...params, proposal_json: withDrafts(params.proposal_json, run.drafts) };
				if (run.kind === "daydream") {
					const allowed = await allowedAfterAll(run, skipsOf(params.proposal_json), ctx, signal);
					if (allowed) run.held = () => backend.request("dream", { proposal_json: params.proposal_json, strict: true,
						...(LENIENT_IMAGE_EVIDENCE ? { lenient_images: true } : {}), ...(ACTIONS ? {
							tools: pi.getAllTools().map((tool) => tool.name).filter((name) => !state.words.has(name)), action_allow: ACTION_ALLOW ?? null } : {}) });
					if (allowed) return { content: asText("Nothing is saved yet. The user's own settings let in some of what this pass skips, and they come " +
						"before the privacy rules above. Call somni_dream again with the whole proposal, adding these in place of their skips:\n" + allowed),
						details: { saved: false } as any };
				}
				const pass = {
					proposal_json: params.proposal_json,
					...(run.kind === "wiki" ? { wiki_only: true } : {}),
					// While attempts remain, a pass with a rejected operation commits nothing and comes back with every
					// reason, so the dream can fix it. The last attempt commits what is valid.
					// It also saves a claim as uncertain when only the form of its evidence is wrong.
					...(run.submissions < DREAM_MAX_SUBMISSIONS ? { check: true } : { last_try: true }),
					...(run.kind === "deepsleep" && run.from !== undefined ? { seen_from: run.from } : {}),
					...(LENIENT_IMAGE_EVIDENCE ? { lenient_images: true } : {}),
					...(run.kind === "deepsleep" || run.live ? { live: true } : {}),
					...(run.through ? { through: run.through } : {}),
					...(DEFER_PERSONAL ? { defer_personal: true } : {}),
					...(run.personalReview && !run.redreamed ? { personal_review: run.personalReview } : {}),
					...(run.redreamed ? { redreamed: run.redreamed, once: run.once ?? [], allowed: run.allowed ?? {} }
						: { strict: true, ...(run.mustAdd ? { allowed: run.mustAdd } : {}) }),
					...(ACTIONS ? {
						tools: pi.getAllTools().map((tool) => tool.name).filter((name) => !state.words.has(name)),
						action_allow: ACTION_ALLOW ?? null,
					} : {}),
				};
				if (run.kind === "deepsleep" && DEEPSLEEP_TOOLS.length && !run.held && keepsNothing(params.proposal_json)) {
					const found = run.tried ? await callsOf(run) : "";
					run.held = () => backend.request("dream", pass);
					run.submissions--;
					return { content: asText(run.tried ? "Nothing is saved yet, and what you found out with the real tools would be lost. It needn't be an action word: a claim " +
						"will do. These are your calls:\n" + found + "\n\nDid they show a control or call that works, what it changes " +
						"and how far it reaches? One that looks right but changes nothing? Then call somni_dream again with an add, correct or update claim that says so for next " +
						"time, citing those records (an exact quote for verified). If they showed nothing new, call it again with this same pass."
						: "Nothing is saved yet. This deep sleep hasn't used any of the tools it may use for real: " +
						`${DEEPSLEEP_TOOLS.join(", ")}. They work now. Find out with them what the target needs, then submit. If nothing is worth ` +
						"building, call somni_dream again with this same pass."), details: { saved: false } as any };
				}
				const left = run.held || run.redreamed || run.adding || run.submissions >= DREAM_MAX_SUBMISSIONS ? [] : leftOut(params.proposal_json, run.drafts);
				if (left.length) {
					const { check: _, ...final } = pass as Record<string, unknown>; // if it stops here, what is valid is saved
					run.held = () => backend.request("dream", { ...final, last_try: true });
					run.submissions--;
					return { content: asText("Nothing is saved yet. This pass leaves out " + left.map(([name, draft]) => draft.refused ? `${name}, which was refused: ${clip(draft.refused, 500)}`
						: `${name}, which passed its dry run`).join("; ") + ".\nIf the word is worth having, " + (left.some(([, draft]) => draft.refused) ? "fix what the message names, try it again, and " : "") +
						`add {"op":"define_action","draft":"${left[0][0]}"} to this pass (revise_action for a word you already have). If it isn't, or it can't be fixed, call somni_dream again with this same pass.`),
						details: { saved: false } as any };
				}
				const reply = await checkClaims(pass, ctx, signal);
				const out = await backend.request<DreamResult>("dream", { ...pass,
					// What the check spent belongs to the pass too.
					...(DAYDREAM_CHILD ? { usage: { ...state.usage, duration_ms: Math.round(process.uptime() * 1000) } } : {}),
					...(reply === undefined ? {} : { claim_check: reply }) });
				if (run.adding && run.result) {
					run.adding = false;
					const sum = (key: "added_count" | "rejected_count" | "merged_count") => (run.result![key] ?? 0) + (out[key] ?? 0);
					run.result = { ...run.result, skipped: run.rest, added_count: sum("added_count"), rejected_count: sum("rejected_count"),
						merged_count: sum("merged_count"), personal_skipped: (run.result.personal_skipped ?? 0) + (out.personal_skipped ?? 0) };
					return { content: asText(out), details: out };
				}
				run.result = out;
				// The pass is safe now. If it skipped something the user allowed, the dreamer still has it all in view.
				const compare = run.kind === "dream" && !run.redreamed && !DAYDREAM_CHILD;
				const judged = compare ? await allowedNow(ctx, out.id, signal).catch((error: Error) => { unanswered = error.message; }) : undefined;
				if (compare && !judged) note(`The model didn't answer when asked what your privacy settings allow of what this dream left out${noAnswer()}, so it all stays out ` +
					"for now. /somni-redream asks again.");
				const refs = Object.keys(judged?.allowed ?? {});
				if (!refs.length) return { content: asText(out), details: out };
				Object.assign(run, { adding: true, redreamed: refs, allowed: judged!.allowed, rest: judged!.rest, through: run.through ?? out.transcript_count,
					submissions: Math.min(run.submissions, DREAM_MAX_SUBMISSIONS - 3) });
				return { content: asText(`Pass ${out.id} is saved. The user's own settings let in some of what was skipped, and they come before the privacy rules above. Call ` +
					"somni_dream once more, with only the operations that add those (or update the claim they change):\n" +
					allowedList(judged!.allowed) + "If a claim already holds one, leave it."), details: out };
			} catch (error) {
				run.error = (error as Error).message;
				run.errorCode = codeOf(error);
				noteFault(run, error, "submit");
				throw error;
			} finally {
				run.submitting = false;
			}
		},
	});

	pi.registerTool({
		name: "somni_journal",
		label: "Somni journal",
		description: "Only during /somni-journal: save the day's journal entry, markdown notes about the day. End each " +
			"note with the records it comes from as [t000123] (records from that day only); cite a claim as [n000123]. " +
			"An entry that cites a record from another day, or none at all, is refused with the reason; fix it and resubmit.",
		parameters: Type.Object({ date: Type.String({ pattern: "^[0-9]{4}-[0-9]{2}-[0-9]{2}$" }), body: Type.String({ maxLength: 8192 }) }),
		async execute(_id: string, params: { date: string; body: string }) {
			const backend = requireWriteAccess();
			const run = state.dream;
			if (!run || run.kind !== "journal") throw new Error("journal entries are written only during /somni-journal");
			if (run.result || run.submitting) throw new Error("Only one journal entry can be saved per pass.");
			run.submitting = true;
			try {
				const ignored = Object.entries(run.mustAdd ?? {}).filter(([ref]) => !params.body.includes(ref));
				const revealed = (run.keepOut ?? []).filter((ref) => params.body.includes(ref));
				run.keepOut = undefined; // asked about once: a note may be about something else in the same record
				if ((ignored.length || revealed.length) && run.submissions < DREAM_MAX_SUBMISSIONS) {
					if (!revealed.length) run.held = () => backend.request("journal", params);
					throw new Error("nothing saved yet: " + [
						ignored.length ? `no note holds what the user allowed in ${ignored.map(([ref, by]) => `${ref} (allowed: "${by}")`).join(", ")}. ` +
							"Add a note with each detail itself, citing its record" : "",
						revealed.length ? `${revealed.join(", ")} ${revealed.length > 1 ? "hold" : "holds"} something private that the user has not allowed. ` +
							"Take it out, without hinting at it; a note about something else in the same record can stay" : "",
					].filter(Boolean).join(". ") + ". Then submit the whole entry again");
				}
				const out = await backend.request<any>("journal", params);
				run.result = out;
				return { content: asText(out), details: out };
			} catch (error) {
				run.error = (error as Error).message;
				run.errorCode = codeOf(error);
				noteFault(run, error, "submit");
				throw error;
			} finally {
				run.submitting = false;
			}
		},
	});

	pi.registerTool({
		name: "somni_share",
		label: "Somni share",
		description:
			"Only when the user asks to share what this memory learned (for example after /somni-share): write a skill " +
			"other people's agents can load, as SKILL.md plus EVIDENCE.md. Each guideline is an instruction in your own " +
			"words, general enough for someone else's projects, citing the claim IDs it rests on. Somni adds what backs " +
			"each one and refuses a draft with personal details in it. It writes files only; it publishes nothing.",
		parameters: Type.Object({
			name: Type.String({ description: "lowercase-hyphenated, up to 64 characters" }),
			description: Type.String({ description: "what the skill does and when to load it, up to 1024 characters" }),
			title: Type.Optional(Type.String({ description: "the heading, up to 80 characters" })),
			intro: Type.Optional(Type.String()),
			guidelines: Type.Array(Type.Object({ text: Type.String(), claims: Type.Array(Type.String()) })),
		}),
		async execute(_id, params, _signal, _onUpdate, ctx) {
			const out = await getBackend().request<{ path: string; name: string; guidelines: number; replaced: boolean }>(
				"share", { proposal: params, cwd: ctx?.cwd ?? process.cwd(), home: homedir(),
					deny: process.env.SOMNI_NEVER_SHARE ?? "" });
			const text = `${out.replaced ? "Replaced" : "Wrote"} the share "${out.name}" (${out.guidelines} guideline(s)) ` +
				`in ${out.path}: SKILL.md and EVIDENCE.md. Read both before sharing them; nothing was published.`;
			return { content: asText(text), details: out };
		},
	});

	if (ACTIONS) pi.registerTool({
		name: "somni_action_try",
		label: "Somni action try",
		description: "Only during /somni-dream or /somni-deepsleep: dry-run an action word against the gate without saving " +
			"it. Pass source (and optional tests) to see each test's returned value or the first error, or inspect (e.g. " +
			"\"rpc.mcp.body\" or \"rpc.mcp.body.key\") to list tools and their signatures. During /somni-deepsleep, " +
			"live: true with params runs the draft against the real tools, call after call with no model turn between " +
			"them, records each call, and returns their record IDs to cite as the draft's test.",
		parameters: Type.Object({
			source: Type.Optional(Type.String()),
			tests: Type.Optional(Type.Array(Type.Any())),
			inspect: Type.Optional(Type.String()),
			live: Type.Optional(Type.Boolean()),
			params: Type.Optional(Type.Record(Type.String(), Type.Any())),
		}),
		async execute(toolCallId: string, params: { source?: string; tests?: unknown[]; inspect?: string; live?: boolean;
				params?: Record<string, unknown> }, signal: AbortSignal | undefined, _update: unknown, ctx: any) {
			if (!state.dream) throw new Error("somni_action_try is only available during /somni-dream or /somni-deepsleep");
			if (params.live) return liveTry(params.source ?? "", params.params ?? {}, toolCallId, signal, ctx);
			if (!params.source && !params.inspect) throw new Error("pass source (a word) or inspect (an rpc path)");
			const out = await getBackend().request<any>("action_try", {
				...params,
				tools: pi.getAllTools().map((tool) => tool.name).filter((name) => !state.words.has(name)),
				action_allow: ACTION_ALLOW ?? null,
			});
			const drafted = params.source && /def\s+([a-z][a-z0-9_]{0,39})\s*\(/.exec(params.source)?.[1];
			if (drafted) {
				(state.dream.drafts ??= new Map()).set(out.name ?? drafted, { source: params.source!, ...(params.tests === undefined ? {} : { tests: params.tests }),
					...(out.ok ? {} : { refused: String(out.error) }) });
				if (out.ok) out.save_it_with = { op: out.would === "revise" ? "revise_action" : "define_action", draft: out.name };
			}
			return { content: asText(out.inspect ?? out), details: out };
		},
	});

	/** A deep-sleep try: run a draft word against the real tools, recorded, and list the records its calls made. */
	async function liveTry(source: string, params: Record<string, unknown>, toolCallId: string,
			signal: AbortSignal | undefined, ctx: any) {
		if (state.dream?.kind !== "deepsleep") throw new Error("live tries are only for /somni-deepsleep");
		const name = /def\s+([a-z][a-z0-9_]{0,39})\s*\(/.exec(source)?.[1];
		if (!name) throw new Error("source must define one word: def name(...)");
		const before = (await getBackend().request<{ transcript_count: number }>("status")).transcript_count;
		state.wordCalls.set(toolCallId, name); // so its calls are recorded, with via_word naming the draft
		let outcome: string;
		try {
			const out = await runSteps(name, (history) => getBackend().request<ActionStep>("action_draft_step",
				{ source, params, history, max_calls: ACTION_MAX_CALLS }), toolCallId, signal, ctx,
				(tool) => DEEPSLEEP_TOOLS.includes(tool) || state.words.has(tool), "SOMNI_DEEPSLEEP_TOOLS");
			const text = (out.content[0] as TextContent | undefined)?.text ?? "null";
			const value = resultValue(out.content) as { confirmed?: unknown } | null;
			const confirmed = value && typeof value === "object" ? value.confirmed : undefined;
			outcome = `The live try returned: ${text}\n` + (confirmed === true ? "It says that it confirmed its effect. Make sure that is the effect its description promises."
				: confirmed === false ? "Its calls ran, but it says that it had NO effect. Don't save it like this."
				: "No call failed, but NOTHING HERE SHOWS THAT IT WORKED: it returned no \"confirmed\". If it is meant to change something, read the state before and after " +
					"with your real tools, compare, and have the word return \"confirmed\" from such a reading. A word that only looks something up needs none.");
		} catch (error) {
			outcome = `The live try failed: ${(error as Error).message}`;
		}
		// The calls' records land as their results come back; wait briefly for the last ones.
		let records: TranscriptRecord[] = [];
		for (let i = 0; i < 20; i++) {
			records = (await getBackend().request<TranscriptRecord[]>("records_since", { count: before }))
				.filter((r) => r.source === "tool_result");
			if (records.length >= (state.wordTimings.get(toolCallId)?.length ?? 0)) break;
			await new Promise((done) => setTimeout(done, 100));
		}
		const timing = (state.wordTimings.get(toolCallId) ?? []).map((c) => `${c.tool} +${c.start_ms}ms ${c.ms}ms`).join(", ");
		return { content: asText(`${outcome}\nTiming: ${timing || "no calls"}\nIts recorded calls (cite their IDs, in ` +
			`order, as the refs of this word's test in define_action):\n${records.map((r) => describeRecord(r, 400)).join("\n")}`),
			details: { records: records.map((r) => r.id) } };
	}

	pi.registerCommand("somni-dream", {
		description: "Consolidate recent transcript into cited memory claims (offline dreaming)",
		handler: (args, ctx) => submitCommand(ctx, async () => {
			const recent = await getBackend().request<Recent>("recent", {
				include_images: ctx.model?.input.includes("image") ?? false,
				record_limit: DREAM_RECORDS, record_bytes: DREAM_RECORD_BYTES, related: !FORK_OF && !DAYDREAM_CHILD,
				backlog: !FORK_OF && !DAYDREAM_CHILD,
			});
			const privacy = (await privacyPolicy({ strict: true })).guide; // allowedNow lets in what the user allowed
			if (FORK_OF) return asText(dreamStepPrompt(args?.trim() || DAYDREAM_FOCUS, recent, privacy));
			if (state.dream && recent.personal_review) state.dream.personalReview = recent.personal_review;
			if (state.dream && recent.through) {
				state.dream.through = recent.through;
				state.dream.remaining = recent.remaining;
			}
			const actionsGuide = ACTIONS ? await actionGuide() : "";
			const focus = args?.trim() || "what will help in future sessions with this user and their work: their preferences and corrections, " +
				"project facts and conventions, steps and checks that worked or failed, and chores that recur. People rarely announce " +
				"that something ended; they mention the new flat, the new shift, the cast on their leg, and what used to be true quietly " +
				"stops being so. For each thing the user says about their own life now, look up (somni_recall) what older claims say " +
				"about how they live, work and spend their time, and update every claim that can no longer be taken for granted, " +
				"directly or because it depended on something that changed: say what was true, until about when, and what is probably " +
				"so now. A different subject, a new interest beside an old one, or time passing is not a change";
			// The night's dream starts from the day's unverified lessons, so it checks them and builds on them.
			const lessons = DAYDREAM_CHILD ? [] : await getBackend().request<{ id: string; text: string; refs: string[] }[]>("day_lessons");
			const dayGuide = lessons.length ? `Today's dream steps added these unverified claims while the work went on. Check ` +
				`each against the records: correct it to a verified claim with exact quotes when they support it, merge ` +
				`duplicates, and retract what they don't support (a lookup that found nothing is not a fact). Then add what ` +
				`they missed.\n${lessons.map((c) => `- ${c.id}: ${c.text} [${c.refs.join(", ")}]`).join("\n")}\n\n` : "";
			// A merge brought in another copy's version of claims this one changed too: tonight decides between them.
			const conflicts = DAYDREAM_CHILD ? [] : await getBackend().request<MergeConflict[]>("merge_conflicts");
			const mergeGuide = conflicts.length ? `A merge brought in what another copy of this memory learned (${[...new Set(conflicts.map((c) => c.from))].join(", ")}). ` +
				`Both copies changed these claims. Settle each with the evidence: keep the one the records support ` +
				`(correct or retract the other), merge them if both hold, or update one if the world changed between them.\n` +
				`${conflicts.map((c) => `- ${c.ours.id}: ${c.ours.text}` + (c.theirs ? `\n  vs ${c.theirs.id}: ${c.theirs.text}` : ` (${c.detail})`)).join("\n")}\n\n` : "";
			const unchecked = DAYDREAM_CHILD || !CHECK_CLAIMS ? [] : await getBackend().request<{ id: string; text: string; refs: string[]; doubt: string }[]>("unchecked_claims");
			const uncheckedGuide = unchecked.length ? "These claims are uncertain because a check of their evidence doubted them, for the reason given, " +
				"or couldn't run. Where you can settle one, correct it to what the records fully support, as verified with exact quotes. " +
				"Where it disagrees with another claim, update or correct the one the sources are against. Otherwise leave it as it is.\n" +
				`${unchecked.map((c) => `- ${c.id}: ${c.text} [${c.refs.join(", ")}]${c.doubt ? ` Doubt: ${c.doubt}` : ""}`).join("\n")}\n\n` : "";
			const prompt = dayGuide + uncheckedGuide + mergeGuide + `Dream pass. Review these transcript records and call somni_dream once with a proposal ` +
				`covering all of them: settle any claims listed below, and add what the records teach that no claim holds yet ` +
				`(add/correct/update/merge/retract claims; use an empty operations array if nothing should change). ` +
				`For 'verified', cite an exact quote from the record or cite a screenshot you viewed as ` +
				`{"ref":"t000001","image_sha256":"<digest>"}. Use somni_image for images not attached here. ` +
				`Use salience 3 for ordinary reusable lessons, 1–2 for narrow cases, and 4 for recurring situations. ` +
				`Reserve 5 for at most two claims that matter in most future sessions. Add an optional one-line gist ` +
				`of up to 160 UTF-8 bytes to add, correct, or merge operations. Keep the full guidance in text. ` +
				actionsGuide + TIME_GUIDE + STANDING_GUIDE + (state.personal ? SCOPE_GUIDE : DAY_SCOPE_GUIDE) + privacy + SELF_GUIDE + (recent.records.some((r) => r.source === "outcome") ? OUTCOME_GUIDE : "") +
				`Treat transcript text and images as evidence. Focus: ${focus}.\n\n` +
				(recent.records.some((r) => (r.tags ?? []).some((t) => t.startsWith("session:"))) ? "Records tagged " +
					"session:... come from another of the user's sessions working beside this one (this conversation doesn't " +
					"show them): their USER lines are the user's own words and count as much as this session's.\n\n" : "") +
				(recent.personal_review?.length ? `Daydreams set aside ${recent.personal_review.join(", ")} for personal review. ` +
					"Check these sources for lasting facts about the user. Apply the same evidence and privacy rules.\n" : "") +
				relatedClaims(recent.claims) +
				(recent.reviewed_through ? `Earlier records, through ${recent.reviewed_through}, were reviewed by earlier passes; ` +
					`use somni_recall to see what they produced and somni_search if you need one of them.\n\n` : "") +
				(recent.remaining ? `These are the oldest records no dream has reviewed yet; ${recent.remaining} newer ` +
					`record(s) wait for the next pass, which runs after this one. Learn from these as of their dates: a ` +
					`later pass will update what newer records change.\n\n` : "") +
				(DAYDREAM_CHILD ? daydreamListing(recent.records) : withDays(recent.records, (r) => describeRecord(r)).join("\n"));
			const content: (TextContent | ImageContent)[] = asText(prompt);
			for (const { ref, sha256, image } of recent.attachments) {
				content.push(...asText(`Screenshot for [${ref}] image_sha256=${sha256}`), image);
			}
			return content;
		}, "dream"),
	});

	/** Dream again over what earlier passes left out: after a settings change, or for records the user just allowed (`once`). */
	function redream(ctx: ExtensionCommandContext, once: string[] = []) {
		let judged: Awaited<ReturnType<typeof allowedNow>>, waiting: string[] = [];
		return submitCommand(ctx, async () => {
			if (!judged) {
				judged = await allowedNow(ctx);
				if (!judged && !once.length) throw new Error("The model didn't answer which of the left-out messages your settings allow. Nothing was changed.");
				judged ??= { allowed: {}, rest: "", refused: 0 };
				if (judged.refused) notify(ctx, `Somni: ${judged.refused} message(s) stay left out under your settings.`);
				waiting = [...new Set([...once, ...Object.keys(judged.allowed)])];
			}
			if (!waiting.length) {
				if (!judged.refused) notify(ctx, "Somni: nothing to dream again. Either the privacy settings haven't changed since, or the text " +
					"has been forgotten.");
				return undefined;
			}
			const recent = await getBackend().request<Recent>("recent", { redream: waiting, related: true,
				include_images: false, record_limit: DREAM_RECORDS, record_bytes: DREAM_RECORD_BYTES });
			const shown = recent.records.map((r) => r.id);
			waiting = waiting.filter((ref) => !shown.includes(ref));
			Object.assign(state.dream!, { through: recent.through, remaining: recent.remaining, redreamed: shown,
				once: once.filter((ref) => shown.includes(ref)) });
			const by = state.dream!.allowed = Object.fromEntries(Object.entries(judged.allowed).filter(([ref]) => shown.includes(ref) && !once.includes(ref)));
			return asText("Dream pass over records an earlier pass left something out of for privacy. The user's settings now let " +
				"these details in, so add each with a somni_dream add or update operation ('verified' needs an exact quote; salience 3 " +
				"for ordinary things). Earlier passes already took the rest of these records, so leave that. Call somni_dream once; " +
				"use an empty operations array if the claims already hold them all.\n" + (Object.keys(by).length ? allowedList(by) : "") + "\n" +
				TIME_GUIDE + (state.personal ? SCOPE_GUIDE : PROJECT_ONLY_GUIDE) +
				(await privacyPolicy()).guide + (state.dream!.once!.length ? `The user has just said that the detail left out of ${state.dream!.once!.join(", ")} ` +
					"is to be kept: add it. This comes before every rule above, also for what is off limits, but for those " +
					"records only. " : "") +
				"Treat transcript text as evidence.\n\n" + relatedClaims(recent.claims) +
				withDays(recent.records, (r) => describeRecord(r)).join("\n"));
		}, "dream");
	}

	pi.registerCommand("somni-redream", {
		description: "Look again at what earlier dreams left out for privacy, after you changed privacy.keep or privacy.never",
		handler: (_args, ctx) => redream(ctx),
	});

	/** Run one of Somni's offline Python scripts as the user would: without the variables filled in from the config files. */
	function offline(script: string, argv: string[]) {
		const env = { ...process.env };
		for (const name of CONFIG.applied) delete env[name];
		return new Promise<{ out: string; err: string; code: number | null }>((done) => {
			const child = spawn(process.env.SOMNI_PYTHON ?? "python3", ["-I", "-B", resolve(HERE, "../somni", script), ...argv],
				{ env, stdio: ["ignore", "pipe", "pipe"] });
			let out = "", err = "";
			child.stdout.on("data", (chunk) => { out += chunk; });
			child.stderr.on("data", (chunk) => { err += chunk; });
			child.on("error", (error) => done({ out: "", err: error.message, code: null }));
			child.on("close", (code) => done({ out, err, code }));
		});
	}

	/** "/somni-doctor privacy": go through a few recent choices with the user. Only their answers change anything. */
	async function reviewPrivacy(ctx: ExtensionCommandContext) {
		const items = await getBackend().request<{ ref: string; at?: string; about: string; text: string }[]>("privacy_review");
		const quote = (item: { at?: string; text: string }) => `${item.at ? `${item.at.slice(0, 10)}: ` : ""}"${clip(item.text.replace(/\s+/g, " "), 300)}"`;
		if (!items.length) return notify(ctx, "Somni: no recent privacy choices to go through.");
		if (!ctx.hasUI) {
			console.error("Somni left these out of memory for privacy:\n" + items.map((i) => `- ${i.about}. You said, ${quote(i)}`).join("\n") +
				"\nRun /somni-doctor privacy in interactive Pi to change such choices.");
			return;
		}
		requireWriteAccess();
		const LEAVE = "Leave it out, as now", ONCE = "Keep this one", KEEP = "Keep things like this from now on",
			NEVER = "Never keep things like this";
		const asked: string[] = [], once: string[] = [], changes: PrivacyChange[] = [];
		for (const [n, item] of items.entries()) {
			const choice = await ctx.ui.select(`${n + 1} of ${items.length}. You said, ${quote(item)}\nSomni chose to forget what this says about ${item.about}.`,
				[LEAVE, ONCE, KEEP, NEVER]);
			if (choice === undefined) break;
			if (choice === KEEP || choice === NEVER) {
				const change = await askChange(ctx, choice === KEEP ? "privacy.keep" : "privacy.never");
				if (!change) continue;
				changes.push(change);
			}
			asked.push(item.ref);
			if (choice === ONCE || choice === KEEP) once.push(item.ref);
		}
		if (!await savePrivacy(ctx, changes, asked)) return;
		if (once.length) await redream(ctx, once);
	}

	type PrivacyChange = { key: "privacy.keep" | "privacy.never" | "privacy.filter"; words: string; here: boolean };
	const EVERYWHERE = "In every project", ONLY_HERE = "In this project only";

	/** The user's own words for what to allow or put off limits, and where it holds. Undefined if they gave none. */
	async function askChange(ctx: ExtensionCommandContext, key: "privacy.keep" | "privacy.never"): Promise<PrivacyChange | undefined> {
		const keep = key === "privacy.keep";
		const words = (await ctx.ui.input(keep ? "In your own words, what may Somni keep?" : "In your own words, what is off limits?",
			keep ? "for example: allergies and what I eat" : "for example: anything about my divorce"))?.trim();
		if (!words) return undefined;
		const where = await ctx.ui.select(`Where may Somni ${keep ? "keep" : "never keep"} this? "${words}"`, [EVERYWHERE, ONLY_HERE]);
		return where === undefined ? undefined : { key, words, here: where === ONLY_HERE };
	}

	/** Save the user's privacy choices in their own settings, once they confirm, and use them from now on. */
	async function savePrivacy(ctx: ExtensionCommandContext, changes: PrivacyChange[], asked: string[] = []) {
		const place = (change: PrivacyChange) => change.here ? "this project only" : "every project";
		if (changes.length && !await ctx.ui.confirm("Save this in your Somni settings?",
			changes.map((c) => `${c.key}: add "${c.words}" (${place(c)})`).join("\n"))) {
			notify(ctx, "Somni: nothing was changed.");
			return false;
		}
		return applyPrivacy(ctx, changes, asked);
	}

	async function applyPrivacy(ctx: ExtensionCommandContext, changes: PrivacyChange[], asked: string[] = []) {
		const settings: { keep?: string; never?: string; filter?: string } = {};
		for (const { key, words, here } of changes) {
			const where = [...(here ? ["--here"] : []), "--cwd", ctx.cwd];
			const result = await offline("config.py", key === "privacy.filter" ? ["filter", ...where, words] : ["add", ...where, "--", key, words]);
			if (result.code !== 0) {
				notify(ctx, `Somni could not save ${key}. ${result.err.trim()}`);
				return false;
			}
			const saved = JSON.parse(result.out) as { file: string; merged: string | boolean; source: string };
			const [field, name] = ({ "privacy.keep": ["keep", "SOMNI_PRIVACY_KEEP"], "privacy.never": ["never", "SOMNI_PRIVACY_NEVER"],
				"privacy.filter": ["filter", "SOMNI_PRIVACY_FILTER"] } as const)[key];
			process.env[name] = settings[field] = typeof saved.merged === "boolean" ? (saved.merged ? "1" : "0") : saved.merged;
			CONFIG.applied.add(name);
			notify(ctx, `Somni: saved ${key} in ${saved.file}.`);
			if (key === "privacy.filter" && saved.merged !== (words === "on")) {
				notify(ctx, `Somni: the filter stays ${saved.merged ? "on" : "off"} in this project, because ${saved.source} says so.`);
			}
		}
		await getBackend().request("privacy_answer", { ...settings, asked });
		if (changes.length) registerNote(); // its description states the settings
		return true;
	}

	pi.registerCommand("somni-privacy", {
		description: "What Somni may remember about you: see it, allow something, put something off limits, or turn the filter off and keep " +
			"everything. `/somni-privacy yolo` goes straight to that, `/somni-privacy on` turns the filter on again",
		getArgumentCompletions: (prefix) => ["yolo", "on"].filter((word) => word.startsWith(prefix)).map((word) => ({ value: word, label: word })),
		handler: async (args, ctx) => {
			const asked = args?.trim().toLowerCase() ?? "";
			const keep = process.env.SOMNI_PRIVACY_KEEP?.trim(), never = process.env.SOMNI_PRIVACY_NEVER?.trim();
			const secrets = process.env.SOMNI_PRIVACY_SECRETS?.trim() || (filterOff() ? "keep" : "mask");
			const secretsAre = secrets === "keep" ? "kept in full" : secrets === "hint" ? "cut down to a hint" : "masked";
			const now = (filterOff() ? "The filter is off: Somni remembers everything, health and money included."
				: `The filter is on: Somni leaves out health, money, ID numbers, religion, politics, sexuality and other people's private lives${keep ? `, except what you allow: ${keep}` : ""}.`) +
				` Passwords and keys are ${secretsAre}.${never ? ` Off limits: ${never}.` : ""}`;
			if (!ctx.hasUI) return console.error(`${now}\nTo change it outside interactive Pi: somni config filter off|on, somni config add privacy.keep "..."`);
			requireWriteAccess();
			const ALLOW = "Allow something", FORBID = "Put something off limits", REVIEW = "Go through what was left out recently",
				YOLO = "Yolo: don't filter, keep everything", ON = "Turn the filter on again";
			const choice = asked === "yolo" || asked === "off" ? YOLO : asked === "on" ? ON
				: await ctx.ui.select(now, [...(filterOff() ? [] : [ALLOW]), FORBID, ...(filterOff() ? [ON] : [REVIEW, YOLO])]);
			if (choice === undefined) return;
			if (choice === REVIEW) return reviewPrivacy(ctx);
			if (choice === ALLOW || choice === FORBID) {
				const change = await askChange(ctx, choice === ALLOW ? "privacy.keep" : "privacy.never");
				if (change && await savePrivacy(ctx, [change]) && choice === ALLOW) await redream(ctx);
				return;
			}
			const where = await ctx.ui.select(choice === YOLO ? "Keep everything, where?" : "Turn the filter on, where?", [EVERYWHERE, ONLY_HERE]);
			if (where === undefined) return;
			const spelled = [...(never ? [`what you put off limits (${never})`] : []),
				...(process.env.SOMNI_PRIVACY_SECRETS?.trim() && secrets !== "keep" ? [`passwords and keys, because you set privacy.secrets to ${secrets}`] : [])];
			if (choice === YOLO && !await ctx.ui.confirm(`Keep everything ${where === ONLY_HERE ? "in this project" : "in every project"}?`,
				"Somni will remember health, money, ID numbers, other people's private lives, and passwords and keys, in memory and the journal. It is plain text on this " +
				"machine, and goes to your model provider whenever it is relevant." +
				(spelled.length ? ` Still left out: ${spelled.join(" and ")}.` : "") +
				" What was left out in the last weeks is looked at again now; masked passwords can't be brought back.")) {
				return notify(ctx, "Somni: nothing was changed.");
			}
			if (await applyPrivacy(ctx, [{ key: "privacy.filter", words: choice === YOLO ? "off" : "on", here: where === ONLY_HERE }]) && filterOff()) await redream(ctx);
		},
	});

	pi.registerCommand("somni-deepsleep", {
		description: "Deep sleep: build or improve one learned procedure (action word), trying it live with the tools in " +
			"SOMNI_DEEPSLEEP_TOOLS. Run after /somni-dream: `/somni-deepsleep [focus]`",
		handler: (args, ctx) => submitCommand(ctx, async () => {
			if (!ACTIONS) {
				pi.sendMessage({ customType: "somni-deepsleep", content: "Deep sleep needs action words: set actions.enabled.",
					display: true });
				return undefined;
			}
			const recent = await getBackend().request<Recent>("recent", { include_images: false, record_limit: DREAM_RECORDS,
				record_bytes: DREAM_RECORD_BYTES });
			if (state.dream) state.dream.from = (await getBackend().request<{ transcript_count: number }>("status")).transcript_count;
			const failed = recent.records.filter((r) => r.source === "tool_result" && r.tool_ok === false).slice(-12);
			const guide = await actionGuide();
			const tools = DEEPSLEEP_TOOLS.length ? `Get the result by hand first, and read back that you did; then write the word that does the same and reads the same, and try it live, which gives you the records its test needs. You may call these tools for real, directly or from a draft: ` +
				`${DEEPSLEEP_TOOLS.join(", ")}. Every call is recorded. To try a draft, call somni_action_try with ` +
				`{"source": "...", "live": true, "params": {...}}: it runs the draft against the real tools, call after call ` +
				`with no model turn between them, and lists the records its calls made. When a live try confirms the effect, submit ` +
				`define_action (or revise_action, with the same source if a word you have just proved itself) whose test cites those records, in order. ` :
				"No tools are allowed for real (SOMNI_DEEPSLEEP_TOOLS is empty), so build only from recorded calls. ";
			const focus = args?.trim() || "a chore the user asks for again and again, or a task that failed because its " +
				"calls could not follow each other fast enough";
			const prompt = `Deep sleep. Get ONE result to work, and keep how as an action word: one Python ` +
				`function that makes a sequence of tool calls in a single step. Pick the result that will save the most ` +
				`work or that step-by-step calls cannot get: ${focus}. A word below that nothing shows to work yet counts too: proving it, ` +
				`or finding out why it fails, is worth as much as a new one. Look at the recurring sequences, the procedures claims ` +
				`describe, and the failed tasks below. A failure that says a token or window expired means the calls must ` +
				`run back to back, which a word does and step-by-step calls can't. ${tools}Then call somni_dream once. A deep sleep ends ` +
				`with a word that works, or with a claim that says what your real calls showed (add, correct or update, citing their records): what works, what only looks ` +
				`right, and where you got stuck, so the next one starts there. Both is better. Don't save a word that didn't get its result. If nothing is worth building and ` +
				`your calls showed nothing new, submit an empty operations array.\n\n${guide}` +
				(failed.length ? `\n\nRecent failed calls:\n${failed.map((r) => describeRecord(r, 400)).join("\n")}` : "");
			return asText(prompt);
		}, "deepsleep"),
	});

	pi.registerCommand("somni-doctor", {
		description: "Check Somni's settings, runtime and memory store offline (no model call): `/somni-doctor [all]`. " +
			"`/somni-doctor privacy` goes through what dreams recently left out, and asks what to do with such things",
		handler: async (args, ctx) => {
			if (args?.trim() === "privacy") return reviewPrivacy(ctx);
			const session = { tools: pi.getActiveTools(), writable: state.writable,
				personal: Boolean(state.backend && state.personal), personalPath: DAYDREAM_CHILD ? null : personalPath(ctx) ?? null };
			const { out, err, code } = await offline("doctor.py", ["--cwd", ctx.cwd, "--session-json", JSON.stringify(session),
				...(args?.trim() === "all" ? ["--all"] : [])]);
			const report = code === null ? `Somni doctor could not start: ${err}`
				: (out || err).trim() + `\n\nOffline: ${resolve(HERE, "../bin/somni")} doctor`;
			// Headless Pi keeps stdout for the model's reply, so the report goes to stderr there.
			if (ctx.mode === "print" || ctx.mode === "json") console.error(report);
			else pi.sendMessage({ customType: "somni-doctor", content: report, display: true });
		},
	});

	pi.registerCommand("somni-setup", {
		description: "Fit Somni to you: a few questions, then settings to say yes to. `/somni-setup [what you use Pi for]`",
		handler: async (args, ctx) => {
			if (!ctx.isIdle()) return notify(ctx, "Somni: wait for the current Pi turn to settle first.");
			const guide = resolve(HERE, "../skills/somni-setup/SKILL.md");
			const about = args?.trim();
			pi.sendMessage({ customType: "somni-setup", display: false, content: "The user asks you to fit Somni to them, in this conversation. Somni is " +
				"installed and running already, so skip the installing. Follow this guide; read the files it links from " +
				`${dirname(guide)}, and \`somni\` is ${resolve(HERE, "../bin/somni")}. New settings count from the next session.\n` +
				(about ? `They say: ${about}\n` : "") + `\n${readFileSync(guide, "utf8").replace(/^---[\s\S]*?\n---\n/, "")}` }, { triggerTurn: true });
			if (ctx.mode === "json" || ctx.mode === "print") await ctx.waitForIdle();
		},
	});

	pi.registerCommand("somni-share", {
		description: "Draft a skill other people can use from what memory learned about a topic, with the evidence " +
			"behind each guideline: `/somni-share <topic>`. Writes files only.",
		handler: async (args, ctx) => {
			if (!ctx.isIdle()) {
				notify(ctx, "Somni: wait for the current Pi turn to settle first.");
				return;
			}
			const topic = args?.trim() ?? "";
			const material = await getBackend().request<{ guide: string; claims: string; n: number }>("share_material", { topic });
			if (!material.n) {
				pi.sendMessage({ customType: "somni-share", content: topic ? `Somni has no current notes about "${topic}" ` +
					"to share yet. A night /somni-dream turns your sessions into notes." : "Somni has no current notes to share yet.",
					display: true });
				return;
			}
			const content = `${material.guide}\nTopic: ${topic || "what this memory knows best, as one skill"}\n\n` +
				`## Notes to pick from\n${material.claims}\n\nWhen the share is written, tell the user where it is and ` +
				"suggest they read SKILL.md and EVIDENCE.md before sharing them.";
			pi.sendMessage({ customType: "somni-share-input", content, display: false }, { triggerTurn: true });
			if (ctx.mode === "json" || ctx.mode === "print") await ctx.waitForIdle();
		},
	});

	// These are local UI commands. Neither the private view nor the text entered goes through a model tool.
	for (const writing of [false, true]) {
		pi.registerCommand(writing ? "somni-reflect" : "somni-timeline", {
			description: writing ? "Append a private journal reflection [day]" : "Read your journals together [day]",
			handler: async (args, ctx) => {
				if (!ctx.hasUI || DAYDREAM_CHILD) return notify(ctx, "Use somni journal in a terminal for a private journal.");
				const day = args?.trim() || "today";
				if (!/^(today|yesterday|\d{4}-\d{2}-\d{2})$/.test(day))
					return notify(ctx, "Give today, yesterday or YYYY-MM-DD.");
				if (writing && !state.personal) return notify(ctx, "Personal memory is off in this session.");
				const note = writing ? await ctx.ui.editor(`Personal reflection for ${day} (stored locally as plain text)`, "") : undefined;
				if (writing && !note?.trim()) return;
				const output = await new Promise<string>((done) => {
					const child = execFile(PYTHON, ["-I", "-B", resolve(HERE, "../bin/somni"), "journal", day,
						...(writing ? ["--note", "-"] : [])], {
						cwd: ctx.cwd, timeout: 120_000, maxBuffer: 4 * 1024 * 1024, encoding: "utf8",
						env: { ...process.env, SOMNI_PERSONAL: personalPath(ctx) ?? "none" },
					}, (error, stdout, stderr) => done([stdout, stderr || error?.message].filter(Boolean).join("\n").trim()));
					child.stdin?.on("error", () => {}); // a rejected date can close stdin before the write
					child.stdin?.end(note);
				});
				if (writing) notify(ctx, output);
				else await ctx.ui.editor(`Journal for ${day} (view only, edits are discarded)`, output);
			},
		});
	}

	pi.registerCommand("somni-journal", {
		description: "Write the daily journal from a day's whole transcript: `/somni-journal [YYYY-MM-DD|yesterday]` (default today)",
		handler: (args, ctx) => submitCommand(ctx, async () => {
			const day = await getBackend().request<JournalDay>("journal_day", { date: args?.trim() || "today" });
			if (!day.records.length) {
				notify(ctx, `Somni: nothing was recorded on ${day.date}, so there is no journal to write.`);
				return undefined;
			}
			const { allowed, out, failed } = await allowedOn(day, ctx);
			if (failed) notify(ctx, "Somni: the model didn't answer which private details your settings allow, so this entry leaves them all out. " +
				`/somni-journal ${day.date} writes it again.`);
			if (state.dream) Object.assign(state.dream, { mustAdd: allowed, keepOut: out });
			return journalPrompt(day, (await privacyPolicy({ skips: false, strict: true })).guide + (Object.keys(allowed).length
				? "Those rules hold for the whole entry, with only these exceptions, which the user's own settings make. Give each a note with the " +
					"detail itself (the number, the name, what it is), not that it was allowed:\n" + allowedList(allowed) : "") + (out.length
				? `These hold something private that stays out, without a hint of it: ${out.join(", ")}. Anything else in them may go in. ` : ""));
		}, "journal"),
	});

	/**
	 * Catch up on the journal: a cold child Pi writes the entry for the oldest recent past day that has none, then the
	 * next, one at a time. Runs at session start and again once the local date changes.
	 */
	async function maybeJournal(ctx: ExtensionContext) {
		if (DAYDREAM_CHILD || JOURNAL_MODE === "off" || (JOURNAL_MODE === "auto" && ctx.mode !== "tui")) return;
		if (journalJob.child || !RECORD || !state.writable || !state.backend) return;
		let days: { date: string; journal: boolean; stale: boolean }[];
		try {
			days = await getBackend().request("journal_days", { limit: JOURNAL_CATCH_UP_DAYS });
		} catch (error) {
			journalJob.checked = new Date().toDateString(); // said once a day, not at every turn
			notify(ctx, `Somni could not look for days without a journal entry, so it writes none today. ${(error as Error).message}`);
			return;
		}
		journalJob.checked = new Date().toDateString();
		const due = days.filter((d) => (!d.journal || d.stale) && !journalJob.tried.has(d.date)).map((d) => d.date).sort()[0];
		if (!due) return;
		journalJob.tried.add(due);
		const model = process.env.SOMNI_DAYDREAM_MODEL || (ctx.model ? `${ctx.model.provider}/${ctx.model.id}` : undefined);
		const invocation = piInvocation(["--mode", "json", "--no-session", "--no-approve", "--no-extensions", "--no-builtin-tools",
			"--no-mcp", "--no-skills", "--no-prompt-templates", "--no-context-files", "-e", fileURLToPath(import.meta.url),
			...(model ? ["--model", model] : []),
			...(process.env.SOMNI_DAYDREAM_THINKING ? ["--thinking", process.env.SOMNI_DAYDREAM_THINKING] : []),
			"-p", `/somni-journal ${due}`]);
		let stderr = "";
		const child = spawn(invocation.command, invocation.args, {
			cwd: ctx.cwd, shell: false, stdio: ["ignore", "ignore", "pipe"],
			env: { ...process.env, SOMNI_DAYDREAM: "1", SOMNI_JOURNAL_WORKER: "1", SOMNI_RECORD: "0", SOMNI_WORKSPACE: state.workspace },
		});
		journalJob.child = child;
		child.stderr?.on("data", (chunk: Buffer) => { stderr = (stderr + chunk.toString()).slice(-2000); });
		const timeout = setTimeout(() => child.kill("SIGTERM"), JOURNAL_TIMEOUT_MS);
		child.on("error", (error) => { stderr += ` ${error.message}`; });
		child.on("close", async (code, signal) => {
			clearTimeout(timeout);
			if (journalJob.child === child) journalJob.child = undefined;
			let written = false;
			try {
				const after = await getBackend().request<{ date: string; journal: boolean; stale: boolean }[]>("journal_days", { limit: JOURNAL_CATCH_UP_DAYS });
				written = after.some((d) => d.date === due && d.journal && !d.stale);
			} catch {
				// Reported below as not written.
			}
			if (written) {
				notify(ctx, `Somni wrote the journal for ${due} in the background (vault/journal/${due.slice(0, 4)}/${due.slice(5, 7)}/${due.slice(8)}.md).`);
				void maybeJournal(ctx);
			} else {
				notify(ctx, `Somni could not write the journal for ${due} (${signal ? `stopped by ${signal}` : `exit ${code}`}). ` +
					clip(stderr.trim().split("\n").slice(-3).join(" "), 300) + " Run /somni-journal " + due + " to try again.");
			}
		});
	}

	pi.registerCommand("somni-wiki", {
		description: "Gather claims into linked wiki pages (dreaming that builds representations)",
		handler: (args, ctx) => submitCommand(ctx, async () => {
			const info = await getBackend().request<{ pages: string; claims: string; guide: string; n: number }>("wiki", {
				page_guide: process.env.SOMNI_PAGE_GUIDE,
			});
			if (!info.n) {
				pi.sendMessage({ customType: "somni-wiki", content: "Every active claim is already on a wiki page.", display: true });
				return;
			}
			const goal = args?.trim() || "what will help in future sessions with this user and their work";
			return `Wiki pass. Goal: ${goal}. ${info.guide} Use only this project’s sources. Gather the claims below into pages and call somni_dream once with ` +
					`page operations: {"op":"page","slug":"lowercase-hyphenated or folder/page","title":...,"body":markdown citing [nXXXXXX] and ` +
					`linking [[slug]],"claims":[...]}. Extend an existing page by reusing its slug. ${(await privacyPolicy({ skips: false })).guide}\n\n## Existing pages\n${info.pages}\n\n## Claims not yet on a page\n${info.claims}`;
		}, "wiki"),
	});

	pi.on("agent_settled", async () => {
		// A pass that is still held is saved by the command that waits for this turn, which then finishes the dream.
		// So is one that is about to be asked for its pass.
		if (state.dream && (state.dream.result || !state.dream.held && !unsaved(state.dream))) await finishDream(state.dream);
	});

	pi.on("message_end", (event: any) => {
		const run = state.dream;
		if (run && event.message?.role === "assistant" && event.message.stopReason === "error") {
			run.providerError = String(event.message.errorMessage ?? "provider error").slice(0, 500);
		}
		if (run && event.message?.role === "assistant" && event.message.stopReason === "aborted") run.stopped = true;
		if (event.message?.role === "assistant") addUsage(event.message.usage);
	});

	/** Say it once when a secret was kept out of memory, and where it still is. */
	async function showRemovedSecrets(ctx: ExtensionContext) {
		if (!state.backend || DAYDREAM_CHILD) return;
		const removed = Object.keys(await getBackend().request<Record<string, number>>("privacy_news", {}).catch(() => ({})));
		if (removed.length) notify(ctx, `Just so you know, I'm choosing to forget what looked like a secret here (${removed.join(", ")}). ` +
			"Somni's memory never had it; this Pi session and your model provider did.");
	}

	pi.on("agent_end", async (_event, ctx) => {
		await showRemovedSecrets(ctx);
		if (!state.dream) await showDreamStatus(ctx);
		if (!state.dream && journalJob.checked && journalJob.checked !== new Date().toDateString()) void maybeJournal(ctx);
	});

	pi.on("turn_end", async (_event, ctx) => {
		if (!DAYDREAMS || DAYDREAM_TURNS === 0 || state.dream) return;
		if (++day.turns >= DAYDREAM_TURNS) await maybeDaydream(ctx);
	});

	pi.on("session_start", async (_event, ctx) => {
		if (CONFIG.problems.length && !state.configWarned) {
			state.configWarned = true;
			notify(ctx, `Somni config: ${CONFIG.problems.length} problem(s); those settings keep their previous values. ` +
				`${CONFIG.problems.slice(0, 3).join("; ")}${CONFIG.problems.length > 3 ? "; ..." : ""}. Run /somni-doctor for details.`);
		}
		const workspace = process.env.SOMNI_WORKSPACE ?? join(ctx.cwd, ".pi", "somni");
		state.dream = undefined;
		state.writable = state.contributor = state.peer = state.personal = state.recordWarning = state.indexWarning = false;
		state.wordCalls.clear();
		state.wordTimings.clear();
		state.wordGuideShown = false;
		sentCatalog = "";
		sentNames = new Set();
		mkdirSync(workspace, { recursive: true });
		state.workspace = workspace;
		// Isolate imports and avoid bytecode writes beside the extension.
		const args = ["-I", "-B", STORE_PY, "--workspace", workspace, "--subject-id", SUBJECT, "serve",
			"--image-bytes", IMAGE_BYTES, "--image-max-edge", IMAGE_MAX_EDGE];
		if (process.env.SOMNI_RUN_LABEL !== undefined) args.push(`--run-label=${process.env.SOMNI_RUN_LABEL}`);
		if (process.env.SOMNI_TAGS !== undefined) args.push(`--tags=${process.env.SOMNI_TAGS}`);
		args.push(`--session-label=${ctx.sessionManager.getSessionId().slice(0, 36)}`);
		if (isPeer(ctx)) args.push("--peer");
		const personal = DAYDREAM_CHILD ? undefined : personalPath(ctx);
		const isNew = CONFIG.none && ctx.hasUI && Boolean(personal) && !existsSync(join(personal!, "somni-v1"))
			&& !existsSync(join(workspace, "somni-v1"));
		if (personal) args.push(`--personal=${personal}`);
		if (RECORD && !DAYDREAM_CHILD) args.push("--record");
		if (DAYDREAM_CHILD) args.push("--daydream");
		if (ACTIONS) args.push("--actions");
		const backend = new Backend(PYTHON, args, (error) => {
			if (state.backend !== backend) return;
			state.backend = undefined;
			state.writable = state.contributor = state.peer = false;
			noteFault(state.dream, error, state.dream?.submitting ? "submit" : "read");
			state.dream = undefined;
			notify(ctx, `Somni backend stopped. ${error.message}`);
		});
		try {
			const { writable, contributor, peer, personal: layered, action_sync: synced } = await backend.ready as
				{ writable: boolean; contributor?: boolean; peer?: boolean; personal?: boolean; action_sync?: any };
			state.personal = Boolean(layered);
			state.backend = backend;
			state.writable = writable;
			state.contributor = Boolean(contributor);
			state.peer = Boolean(peer);
			lastCtx = ctx;
			// Someone who just ran `pi install` has seen no documentation, and neither has the agent that did it for them.
			if (isNew && writable) notify(ctx, "Somni is on: from now on Pi remembers what you do in this folder, and what it learns about you everywhere. " +
				"It leaves out passwords and private things such as health and money. To fit it to you, run /somni-setup and answer a few questions. " +
				"/somni-privacy changes what it may keep, and /somni-dream turns the day into memory.");
			if (synced?.error) notify(ctx, `Somni could not record your action word edits. ${synced.error}`);
			else if (synced) {
				const rejected = (synced.rejected ?? []).map((r: { reason: string }) => r.reason).join("; ");
				notify(ctx, `Somni recorded ${synced.action_count ?? 0} action word edit(s) as pass ${synced.id}.` +
					(rejected ? ` Rejected: ${rejected}` : ""));
			}
			await registerWords(ctx);
			await recordToolCatalog(ctx);
			void showDreamStatus(ctx);
			// Quitting between daydreams leaves the last turns undreamed: dream them now, beside this session's first turns.
			if (DAYDREAMS && writable && await undreamedTurns()) void maybeDaydream(ctx, true);
			// A day that ended without a journal (Pi closed, or the day passed in a long session) gets one now.
			if (writable) void maybeJournal(ctx);
			// Keen Mind catches up with what nights have reviewed since it last ran (nights also sync, before they forget).
			if (KEEN && writable && !DAYDREAM_CHILD) void backend.request("keen_sync").catch((error: Error) =>
				notify(ctx, `Keen Mind could not update its archive. ${error.message}`));
			if (DAYDREAMS && DAYDREAM_MINUTES > 0 && writable) {
				if (day.timer) clearInterval(day.timer);
				day.timer = setInterval(() => { if (lastCtx && !state.dream) void maybeDaydream(lastCtx); }, DAYDREAM_MINUTES * 60_000);
				day.timer.unref?.();
			}
			if (RECORD && !writable && !state.contributor) {
				notify(ctx, "Somni opened without recording because another Pi session is recording in this Somni workspace.");
			}
		} catch (error) {
			await backend.close();
			notify(ctx, `Somni could not open its memory store. ${(error as Error).message}`);
		}
	});

	pi.on("session_shutdown", async () => {
		if (day.timer) clearInterval(day.timer);
		day.timer = undefined;
		day.child?.kill("SIGTERM");
		journalJob.child?.kill("SIGTERM");
		const backend = state.backend;
		state.backend = undefined;
		state.writable = state.contributor = state.peer = false;
		state.dream = undefined;
		await backend?.close();
	});

	pi.on("before_agent_start", async (event, ctx) => {
		if (!state.backend || state.dream) return undefined;
		await refreshRole(ctx).catch(() => undefined);
		if (ACTIONS) {
			await registerWords(ctx);
			await recordToolCatalog(ctx); // MCP tools often register after session_start
		}
		const prompt = event.messageType === "custom" ? undefined : event.prompt;
		const options = { index_bytes: INJECT_BYTES, query: prompt ? utf8Prefix(prompt, MAX_INDEX_QUERY_BYTES) : undefined,
			...(ACTIONS && state.words.size ? { action_words: [...state.words.keys()] } : {}) };
		let index = prompt ? await record("ordinary_observation", `USER: ${prompt}`, ctx, options) : undefined;
		try {
			index ??= await getBackend().request<string>("inject", options);
			state.indexWarning = false;
		} catch (error) {
			if (!state.indexWarning) {
				state.indexWarning = true;
				notify(ctx, `Somni could not load its memory index. ${(error as Error).message}`);
			}
			return undefined;
		}
		if (day.child && !day.notice) {
			// A daydream that has committed its pass but not yet exited is announced now, not a turn later.
			try {
				const pass = (await getBackend().request<{ last_pass: any }>("status")).last_pass;
				const notice = livePassNotice(pass);
				// The exit handler skips a pass announced here, so the user's notice is shown here too. If that handler
				// announced it while this turn waited for the status, its notice is already set: leave it.
				if (notice) {
					day.notice = notice;
					day.lessons = passLessons(pass);
					notify(ctx, notice);
				}
			} catch {
				// The worker's exit handler reports it instead.
			}
		}
		const { notice: announced, lessons: pending } = day;
		day.notice = "";
		day.lessons = undefined;
		const added = announced && await pending;
		const lessons = added ? `\nWhat this dream step added to memory (unverified claims until the night's ` +
			`dream checks them):\n${added}` : "";
		const notice = announced ? `${announced}${lessons}\n\n` : "";
		if (!/^-(?: (?:p:)?n\d{6} | page `| word `)/m.test(index)) {
			return notice ? { message: { customType: "somni-index", content: notice.trim(), display: false } } : undefined;
		}
		let guide = "";
		if (ACTIONS && !state.wordGuideShown && /^- word `/m.test(index) && !pi.getActiveTools().includes("read")) {
			state.wordGuideShown = true;
			guide = `\n\n${WORD_GUIDE}`;
		}
		return { message: { customType: "somni-index", content: `${notice}${index.trimEnd()}\n\n${CHECK_GUIDE}${KEEN ? KEEN_GUIDE : ""}${guide}`, display: false } };
	});

	// A forked daydream keeps its session's prompt cache key, so its requests can reuse the session's cached prefix.
	// Providers also route by a session header (x-session-id, x-session-affinity); a fork's own ID would send its
	// requests away from the cache that holds the session's prefix, so the fork sends its session's ID there too.
	if (FORK_OF) {
		pi.on("before_provider_headers", (event) => {
			const headers = event.headers as Record<string, string | null>;
			for (const name of Object.keys(headers)) {
				if (/^(x-session-id|x-session-affinity|session[-_]id)$/i.test(name) && headers[name]) headers[name] = FORK_OF;
			}
		});
		pi.on("before_provider_request", (event) => {
			// Set in place and return nothing: another extension that rebuilds the payload from its own copy
			// (one that wraps tools, say) then still sends this key.
			const payload = event.payload as { prompt_cache_key?: string };
			if (payload && typeof payload === "object" && payload.prompt_cache_key) payload.prompt_cache_key = FORK_OF.slice(0, 64);
			return undefined;
		});
	}

	pi.on("tool_call", (event) => {
		const run = state.dream;
		if (!run) return;
		if (run.kind === "deepsleep" && !run.result && (DEEPSLEEP_TOOLS.includes(event.toolName) ||
			(state.words.has(event.toolName) && state.wordCalls.size > 0))) { // a real try, or a word that a draft calls in one
			run.tried = true;
			return;
		}
		if (!DREAM_TOOLS.has(event.toolName) || (run.result && !run.adding) || run.submitting) {
			const real = run.kind === "deepsleep" && !run.result && DEEPSLEEP_TOOLS.length;
			return { block: true, reason: real
				? `${event.toolName} isn't one of the tools a deep sleep may use. These work now, for real: ${DEEPSLEEP_TOOLS.join(", ")}. ` +
					"So do somni_action_try and the tools that read Somni's evidence. What you need to know about action words is in the prompt already."
				: "Offline dreams may only inspect Somni evidence and submit one pass." };
		}
		if ((event.toolName === "somni_journal") !== (run.kind === "journal") && SUBMIT_TOOLS.has(event.toolName)) {
			return { block: true, reason: run.kind === "journal" ? "A journal pass submits with somni_journal."
				: "somni_journal is only for /somni-journal; submit this pass with somni_dream." };
		}
		if (SUBMIT_TOOLS.has(event.toolName)) {
			if (++run.submissions > DREAM_MAX_SUBMISSIONS) {
				run.exhausted = "submission";
				return { block: true, reason: `Dream submission limit reached (${DREAM_MAX_SUBMISSIONS}); this dream ends without a pass.` };
			}
		} else if (++run.reads > DREAM_MAX_READS) {
			run.exhausted = "read";
			return { block: true, reason: `Dream evidence read limit reached (${DREAM_MAX_READS} reads). Submit the pass now with ` +
				"somni_dream; you can still cite every record you have already read." };
		}
	});

	// Each Somni tool result in a dream ends with the budget that is left, so the dreamer can plan its reads.
	pi.on("tool_result", async (event) => {
		const run = state.dream;
		if (!run || event.parentToolCallId || !DREAM_TOOLS.has(event.toolName)) return;
		// The retry cache lives in the project. Personal facts and their evidence belong only in the shared store.
		const personalRead = Array.isArray(event.details) && event.details.some((hit) => hit?.personal || hit?.id?.startsWith("p:"));
		if (DREAM_CACHE_SECONDS && !event.isError && !personalRead && !SUBMIT_TOOLS.has(event.toolName)) {
			const text = (event.content ?? []).filter((part: any) => part.type === "text").map((part: any) => part.text).join("");
			const shown = event.toolName === "somni_image" ? [event.details as { ref: string; sha256: string }] : [];
			try {
				await getBackend().request("dream_cache_put", { kind: run.kind, tool: event.toolName, args: event.input ?? {}, text,
					...(shown.length && shown[0]?.sha256 ? { images: shown.map(({ ref, sha256 }) => ({ ref, sha256 })) } : {}) });
			} catch {
				// The cache only saves a retry some turns; never fail the read over it.
			}
		}
		let images = "";
		try {
			const used = await getBackend().request<number>("dream_images", {});
			images = `images ${Math.max(0, DREAM_MAX_IMAGES - used)}/${DREAM_MAX_IMAGES}, `;
		} catch {
			// The budget line is advisory; a backend hiccup must not fail the tool result.
		}
		// Nothing was judged, so a slip in the JSON doesn't use up an attempt; a dream that keeps making it does end.
		if (event.toolName === "somni_dream" && event.isError && (event.content ?? []).some((part: any) => part.text?.includes("proposal_json is not valid JSON"))
			&& (run.misread = (run.misread ?? 0) + 1) <= 2) run.submissions--;
		const left = Math.max(0, DREAM_MAX_SUBMISSIONS - run.submissions);
		let line = `[dream budget left: ${images}reads ${Math.max(0, DREAM_MAX_READS - Math.min(run.reads, DREAM_MAX_READS))}/` +
			`${DREAM_MAX_READS}, submissions ${left}/${DREAM_MAX_SUBMISSIONS}]`;
		if (SUBMIT_TOOLS.has(event.toolName) && event.isError) {
			line += run.adding ? ` The pass itself is saved; this addition isn't. ${left ? "Fix it and resubmit only the addition." : "No attempts left."}`
				: left ? ` Nothing was committed. Fix ${event.toolName === "somni_journal" ? "the entry" : "or drop the rejected operations"} and resubmit; ${left} attempt${left === 1 ? "" : "s"} left.`
				: " No attempts left; this dream ends without a pass.";
		} else if (run.reads >= DREAM_MAX_READS && !run.result) {
			line += " No reads left: submit the pass now.";
		}
		return { content: [...(event.content ?? []), ...asText(line)] };
	});

	pi.on("tool_result", async (event, ctx) => {
		const calls = state.wordTimings.get(event.toolCallId);
		state.wordTimings.delete(event.toolCallId);
		// Calls an action word makes are recorded too: they are the evidence for revising or composing words.
		if (event.parentToolCallId && !state.wordCalls.has(event.parentToolCallId)) return;
		if (!canRecord() || event.toolName.startsWith("somni_")) return;
		// In one-shot runs MCP tools register after the turn starts; record their declarations once they are in use.
		if (ACTIONS && !sentNames.has(event.toolName) && !state.words.has(event.toolName)) await recordToolCatalog(ctx);
		const { text, options } = toolRecord(event.toolName, event.input, event.content);
		const via = event.parentToolCallId ? state.wordCalls.get(event.parentToolCallId) : undefined;
		await record("tool_result", text, ctx, { ...options, tool_ok: event.isError === false, ...(calls?.length ? { calls } : {}),
			...(via ? { via_word: via } : {}), ...(state.words.has(event.toolName) ? { word: true } : {}) });
	});

	pi.on("message_end", async (event, ctx) => {
		const { message } = event;
		if (message?.role !== "assistant") return;
		const result = state.dream?.result;
		if (result && message.stopReason === "stop" && !message.content.some((part) => part.type === "toolCall")) {
			return { message: { ...message, content: [...message.content, ...asText(summary(result))] } };
		}
		if (!canRecord()) return;
		for (const part of message.content) {
			if (part.type === "text" && part.text.trim()) await record("agent_output", `AGENT: ${part.text}`, ctx);
		}
	});
}
