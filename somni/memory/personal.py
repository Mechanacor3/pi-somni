"""Personal memory: one memory of the user for all projects, layered over the project's."""

import os
import pathlib

from .constants import (
    CLAIM_ID, MAX_DREAM_OPERATIONS, MAX_INPUT_BYTES, PERSONAL, PERSONAL_SUBJECT, SCHEMA, VAULT_DIR, _LOCAL_ID,
)
from .errors import AllRejected, NothingCommitted, SomniError
from .evidence import _strip_personal
from .hashing import _is_erased, _record_hash, canonical, sha
from .memory import SomniMemory
from .siblings import _claimcheck_module, _trace_module


def _personal_ids(text):
    return _LOCAL_ID.sub(lambda m: PERSONAL + m[1], text)


def _open_personal(path, *, scheduled_verification=False):
    """The personal store: one memory of the user shared by all their projects. It records no sessions itself;
    dreams copy into it the records its claims cite. A serving backend verifies its chains on a schedule, as it
    does the project's, instead of on every turn's index."""
    workspace = pathlib.Path(path).expanduser()
    workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
    memory = SomniMemory(workspace, PERSONAL_SUBJECT)
    if not os.path.lexists(memory.store):
        SomniMemory.create(workspace, PERSONAL_SUBJECT, "personal", "personal")
    return SomniMemory(workspace, PERSONAL_SUBJECT, scheduled_verification=scheduled_verification)


def _layered_index(memory, personal, max_bytes, *, query="", words=None):
    """The project's index with a personal section after its header: personal standing preferences first, then the
    personal claims that best match the prompt, in up to a third of the space, named with p: IDs."""
    if personal is None:
        return memory.inject(max_bytes, query=query, words=words)
    section = ""
    budget = max_bytes // 3
    if budget >= 256 and any(c["state"] == "active" for c in personal.load().claims.values()):
        lines = personal.inject(budget, query=query, prefix=PERSONAL).splitlines(keepends=True)
        body = [line for line in lines if line.startswith(("- ", "How the user wants"))]
        if body:
            section = ("From the user's personal memory (shared by all their projects; IDs start with p:):\n"
                       + "".join(body))
            while section and len(section.encode("utf-8")) > budget:
                section = section[:section.rstrip("\n").rfind("\n") + 1]
    project = memory.inject(max_bytes - len(section.encode("utf-8")), query=query, words=words)
    if not section:
        return project
    lines = project.splitlines(keepends=True)
    head = 0
    while head < len(lines) and lines[head].startswith(("# Subject memory index", "Claims are interpretations", "Dates say")):
        head += 1
    return "".join(lines[:head]) + section + "".join(lines[head:])


def _personal_record(record):
    return {**{k: record[k] for k in ("source", "at", "text", "forgotten") if k in record},
            "id": PERSONAL + record["id"]}


def _personal_claim(claim):
    """Qualify references only. A literal ID in a quote must remain exactly as the user wrote it."""
    out = {**claim, "personal": True}
    for key in ("id", "until_ref", "replaces", "superseded_by"):
        if out.get(key):
            out[key] = PERSONAL + out[key]
    for key in ("links", "merged_from", "claims", "outcome_evidence", "refs"):
        if key in out:
            out[key] = [PERSONAL + ref for ref in out[key]]
    if "evidence" in out:
        out["evidence"] = [{**item, "ref": PERSONAL + item["ref"]} for item in out["evidence"]]
    if "history" in out:
        out["history"] = [_personal_claim(c) for c in out["history"]]
    return out


def _layered_recall(memory, personal, query, limit, scope):
    """Interleave independently ranked results. IDs are local to one store, even in a combined search."""
    if (scope not in ("both", "personal", "project") or not isinstance(query, str) or len(query) > 2000
            or type(limit) is not int or not 1 <= limit <= 50):
        raise SomniError("recall needs text, a limit and scope project, personal or both")
    query = query.strip()
    if query.startswith("page:"):
        if scope == "personal":
            raise SomniError("wiki pages belong to the project")
        slug = query[5:]
        page = memory.load().pages.get(slug)
        return [page] if page and slug not in memory.stale_pages() else []
    if query.startswith(PERSONAL):
        if scope == "project":
            raise SomniError("a p: reference is personal")
        scope, query = "personal", _strip_personal(query)
    elif CLAIM_ID.fullmatch(query) and scope == "both":
        scope = "project"
    if scope == "personal" and personal is None:
        raise SomniError("personal memory is off in this session")

    local, mine = [], []
    if scope != "personal":
        memory.load()
        if not CLAIM_ID.fullmatch(query):
            local = memory.recall_pages(query, limit)
        local += memory.recall(query, limit)
    if personal is not None and scope != "project":
        mine = [_personal_claim(c) for c in personal.load().recall(query, limit)]
    return [layer[i] for i in range(limit) for layer in (local, mine) if i < len(layer)][:limit]


def _is_personal(op):
    if not isinstance(op, dict):
        return False
    targets = [op.get("claim_id"), *(op["claim_ids"] if isinstance(op.get("claim_ids"), list) else [])]
    return op.get("scope") == "personal" or any(isinstance(t, str) and t.startswith(PERSONAL) for t in targets)


def _refiles(op):
    """A personal fact that a session without personal memory keeps in the project instead, as 0.12 did: scope
    "personal" and no p: target. Changes to p: claims can't be applied there and are skipped."""
    if not isinstance(op, dict) or op.get("scope") != "personal":
        return False
    targets = [op.get("claim_id"), *(op["claim_ids"] if isinstance(op.get("claim_ids"), list) else [])]
    return not any(isinstance(t, str) and t.startswith(PERSONAL) for t in targets)


def _claim_question(memory, personal, operations, passed):
    """What the claim check asks about these operations. The trace graph is built once per store, and only when needed."""
    T, graphs = _trace_module(), {}

    def sources(store, claim_id):
        graph = graphs.get(id(store)) or graphs.setdefault(id(store), T.Graph(store, "likely"))
        return [row for row in T.sources(store, claim_id, "likely", graph=graph) if row["kind"] == "record"]

    return _claimcheck_module().question(memory, personal, operations, lambda store, text, n: store.rivals(text, n), sources, passed)


def _personal_operation(memory, personal, op, snapshot):
    """Check both namespaces before assigning any new personal IDs."""
    if op.get("op") not in ("add", "update", "correct", "retract", "promote", "merge"):
        raise SomniError("only claims belong in personal memory")
    op = dict(op)
    for key in ("claim_id", "claim_ids", "links"):
        if key in op:
            ids = [op[key]] if key == "claim_id" else op[key]
            if not isinstance(ids, list) or any(not isinstance(i, str) or not i.startswith(PERSONAL) for i in ids):
                raise SomniError("personal targets and links need p: IDs, never mix stores")
            op[key] = _strip_personal(op[key])
    if "evidence" in op:
        items = op["evidence"]
        if not isinstance(items, list) or not 1 <= len(items) <= 16:
            raise SomniError("expected 1-16 personal evidence references")
        normalized, sources = {}, []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("ref"), str) or "image_sha256" in item:
                raise SomniError("cite a text record for a personal fact")
            ref = item["ref"]
            mine = ref.startswith(PERSONAL)
            records = personal._records_by_id if mine else memory._records_by_id
            local = _strip_personal(ref)
            if local not in records or _is_erased(records[local]) or (not mine and snapshot is not None and records[local]["seq"] > snapshot):
                raise SomniError(f"evidence reference {ref!r} missing or outside this pass")
            valid, = memory._validate_evidence([{**item, "ref": local}], records)
            # Match _validate_evidence: keep only the first quote per source before staging any excerpts.
            if ref not in normalized:
                normalized[ref] = {**valid, "ref": ref}
                sources.append(records[local])
            elif "quote" in valid:
                normalized[ref].setdefault("quote", valid["quote"])
        op["evidence"] = list(normalized.values())
        if op["op"] == "update" and isinstance(op.get("claim_id"), str) and (old := personal.claims.get(op["claim_id"])):
            # Import order can differ from event order when another project catches up on old sessions.
            prior = [personal._records_by_id[item["ref"]] for item in old["evidence"]]
            cutoff = max(r.get("at", "") for r in prior)

            def origin(record):
                return record["imported"]["sha256"] if "imported" in record else _record_hash(record)

            origins = {origin(r) for r in prior}
            if not any(r.get("at", "") >= cutoff and origin(r) not in origins for r in sources):
                raise SomniError("a personal update needs new evidence dated at least as recently as the old fact")
    return op


def _personal_pass(memory, personal, operations, project, rejected, options):
    """Commit accepted excerpts and claims together under one personal-store lock."""
    checks, insisted, all_insisted = options.get("checks") or {}, options.get("insisted", ()), options.get("insisted_all", False)
    with personal._locked():
        personal._load_locked()
        if personal.state["phase"] != "closed" or personal.state["dream_count"] >= personal._limit("max_dream_passes"):
            raise SomniError("personal memory is open or at its dream pass limit")
        pending = {}
        for i, op in operations:
            try:
                op = _personal_operation(memory, personal, op, options.get("snapshot"))
                if i in checks and checks[i]["verdict"] != "full":
                    op["status"] = "uncertain"
                pending[i] = personal._mask_operation(op, all_insisted)
            except SomniError as exc:
                rejected.append({"index": i, "reason": f"personal: {str(exc)[:290]}"})
        while pending:
            if rejected and (options.get("check") or not options.get("partial")):
                raise NothingCommitted("nothing committed: " + rejected[0]["reason"])
            mapped, copies, added, imports = personal._plan_excerpts(memory._records_by_id, str(memory.store), pending.values())
            skips = [{**op, "ref": copies[op["ref"]]} for _, op in project if isinstance(op, dict)
                     and op.get("op") == "skip" and isinstance(op.get("ref"), str) and op["ref"] in copies]
            ops = mapped + skips[:MAX_DREAM_OPERATIONS - len(mapped)]
            records = personal._records_by_id
            personal._records_by_id = {**records, **{r["id"]: r for r in added}}
            personal._image_downgrades = None
            try:
                prepared, next_claim, errors = personal._prepare_dream(ops, True, None, None)
            finally:
                personal._records_by_id = records
            indexes = list(pending)
            for error in errors:
                if error["index"] >= len(indexes):
                    raise SomniError(error["reason"])
                i = indexes[error["index"]]
                rejected.append({"index": i, "reason": "personal: " + error["reason"]})
                del pending[i]
            if errors:
                continue  # rebuild without any words quoted only by rejected operations
            proposal = canonical({"schema": SCHEMA, "operations": ops}).encode()
            if len(proposal) > MAX_INPUT_BYTES:
                raise SomniError("personal proposal exceeds byte limit")
            if options.get("dry"):
                return {}
            checked = {body["id"]: checks[i] for i, (op, body) in zip(indexes, prepared) if op == "add" and i in checks}
            allowed = {copies[r] for r in insisted if r in copies}
            keep = {body["id"] for op, body in prepared if op == "add" and
                    (all_insisted or any(item["ref"] in allowed for item in body["evidence"]))}
            forget = personal._plan_forgetting(prepared) if options.get("forgetting", True) else {}
            personal._commit_dream(proposal, prepared, next_claim, [], merge=imports, claim_checks=checked, insisted_claims=keep,
                                   forgot={str(seq): sha(stub) for seq, stub in forget.items()})
            personal._load_locked(force=True)
            if forget:
                personal._write_forgotten(forget)
            if personal.pages or os.path.isdir(personal.store / VAULT_DIR):
                personal.write_vault()
            return personal.dreams[-1]


def _dream_layered(memory, personal, parsed, *, project_pass=True, defer_personal=False, **options):
    """Separate project documentation from personal facts. Only the project records a review of the session."""
    operations = parsed.get("operations") if isinstance(parsed, dict) else None
    if (not isinstance(operations, list) or len(operations) > MAX_DREAM_OPERATIONS
            or parsed.get("schema") != SCHEMA or set(parsed) != {"schema", "operations"}):
        return memory.dream(parsed, **options), None
    # Without personal memory (and no parent night to hand them to), personal facts are kept in the project.
    refile = personal is None and project_pass and not defer_personal
    project_ops, personal_ops = [], []
    for index, op in enumerate(operations):
        if not isinstance(op, dict):
            project_ops.append((index, op))
            continue
        mine = _is_personal(op) and not (refile and _refiles(op))
        if op.get("scope") not in (None, "personal", "project") or (_is_personal(op) and op.get("scope") == "project"):
            # Reject in the ordinary simulation so a final partial attempt can still save its valid neighbours.
            project_ops.append((index, op))
            continue
        op = {key: value for key, value in op.items() if key != "scope"}
        (personal_ops if mine else project_ops).append((index, op))
    if not personal_ops:
        return memory.dream({**parsed, "operations": [op for _, op in project_ops]}, **options), None
    checks = options.get("checks") or {}
    project_checks = {n: checks[i] for n, (i, _) in enumerate(project_ops) if i in checks}
    project = {"schema": SCHEMA, "operations": [op for _, op in project_ops]}
    if personal is None:
        if not project_pass:
            raise SomniError("personal memory is off in this session")
        # A skipped personal operation is not a failed project validation. Keep the review boundary even
        # on an all-personal pass, but leave privacy skips eligible for a future re-dream.
        cited = {item["ref"] for _, op in personal_ops if isinstance(op.get("evidence"), list)
                 for item in op["evidence"] if isinstance(item, dict) and isinstance(item.get("ref"), str)}
        if options.get("redreamed"):
            options["redreamed"] = [ref for ref in options["redreamed"] if ref not in cited]
        deferred = set()
        if defer_personal and options.get("snapshot"):
            memory.load()
            deferred = {ref for ref in cited if (r := memory._records_by_id.get(ref)) and r["seq"] <= options["snapshot"]
                        and "forgotten" not in r and not _is_erased(r)}
        committed = memory.dream(project, **{**options, "checks": project_checks, "allow_empty": True,
                                             "personal_deferred": deferred, "personal_skipped": 0 if deferred else len(personal_ops)})
        rejected = [{"index": project_ops[r["index"]][0], "reason": r["reason"]}
                    for r in (committed or {}).get("rejected", [])]
        return committed, {"personal": None, "rejected": rejected}
    memory.load()
    if project_pass:
        try:
            memory.dream(project, **{**options, "allow_empty": True, "dry": True, "checks": project_checks})
        except NothingCommitted:
            if options.get("check"):
                raise
    rejected = []
    personal_pass = _personal_pass(memory, personal, personal_ops, project_ops, rejected, options)
    if rejected and (options.get("check") or not options.get("partial")):
        raise NothingCommitted("nothing committed: " + rejected[0]["reason"])
    if personal_pass is None and not project_ops:
        raise AllRejected(f"nothing committed: all {len(personal_ops)} personal operation(s) were rejected. "
                          + "; ".join(f"op {r['index']}: {r['reason']}" for r in rejected)[:1500])
    layered = {"personal": personal_pass}
    if not project_pass:  # a daytime personal note: the project's session is still open
        return None, {**layered, "rejected": rejected}
    if options.get("dry"):
        return None, {**layered, "rejected": rejected}
    options["checks"] = project_checks
    try:
        committed = memory.dream(project, **{**options, "allow_empty": True})
        rejected += [{"index": project_ops[r["index"]][0], "reason": r["reason"]} for r in committed.get("rejected", [])]
    except NothingCommitted as exc:
        if personal_pass is None:
            raise
        # The personal operations stand. Commit an empty project pass so the records count as reviewed.
        rejected += [{"index": index, "reason": f"project: {str(exc)[:290]}"} for index, _ in project_ops]
        committed = memory.dream({"schema": 1, "operations": []}, **{**options, "allow_empty": True, "checks": None})
    return committed, {**layered, "rejected": sorted(rejected, key=lambda r: r["index"])}
