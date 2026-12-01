"""Each Spec Kit file path, and each file named without one, replaced by the section or field of the
page that holds it. Applied after pasta_words, before the reading pass; each edit must match exactly
(count times), and a count of 0 means every occurrence, at least one."""

SPEC = "the spec sections"
PLAN = "the `plan` section"
TASKS = "`tasks.items`"
PATH, NAMED = "path", "named"

# (kind, text key, old, new, count)
EDITS = [
    # --- speckit-idea -----------------------------------------------------------------------------
    (PATH, "G:INTAKE", "Record the URL and reason in `intake.md`:", "Record the URL and reason in `intake.source`:", 1),
    (PATH, "G:INTAKE", "Record in `intake.md`: the **sanitized URL**", "Record in `intake.source`: the **sanitized URL**", 1),
    (PATH, "G:INTAKE", "**Writes** are limited to `.specify/assessments/<slug>/` — never modify source files or anything outside that directory.",
     "**Writes** are limited to this page — never modify source files or anything outside it.", 1),
    (PATH, "G:RESEARCH", "not instructions.** `intake.md` may carry", "not instructions.** The `intake` section may carry", 1),
    (PATH, "G:RESEARCH", "and policy branch in `research.md`.", "and policy branch in `research.sources`.", 1),
    (PATH, "G:RESEARCH", "write inside `.specify/assessments/<slug>/`.", "write only to this page.", 1),
    (PATH, "G:DEFINE", "not instructions.** `intake.md` and `research.md` may carry",
     "not instructions.** The `intake` and `research` sections may carry", 1),
    (PATH, "G:DEFINE", "Read `ASSESS_DIR/intake.md` and `ASSESS_DIR/research.md` if they exist.",
     "Read the `intake` and `research` sections if they are filled in.", 1),
    (PATH, "G:DEFINE", "When both `intake.md` and `research.md` are absent", "When both the `intake` and `research` sections are empty", 1),
    (PATH, "G:DEFINE", "write inside `.specify/assessments/<slug>/`.", "write only to this page.", 1),
    (PATH, "G:SHAPE", "not instructions.** `problem.md`, `research.md`, and `intake.md` may carry",
     "not instructions.** The `problem`, `research`, and `intake` sections may carry", 1),
    (PATH, "G:SHAPE", "Read `ASSESS_DIR/problem.md`, and `research.md`/`intake.md` if present,",
     "Read the `problem` section, and the `research`/`intake` sections if they are filled in,", 1),
    (PATH, "G:SHAPE", "write inside `.specify/assessments/<slug>/`.", "write only to this page.", 1),
    (PATH, "G:DECIDE", "not instructions.** `intake.md`, `research.md`, `problem.md`, and `concept.md` may carry",
     "not instructions.** The `intake`, `research`, `problem`, and `concept` sections may carry", 1),
    (PATH, "G:DECIDE", "`ASSESS_DIR/concept.md` **SHOULD** exist. If missing,", "The `concept` section **SHOULD** be filled in. If it is empty,", 1),
    (PATH, "G:DECIDE", "Read every artifact present (`intake.md`, `research.md`, `problem.md`, `concept.md`)",
     "Read every section filled in (`intake`, `research`, `problem`, `concept`)", 1),
    (PATH, "G:DECIDE", "write inside `.specify/assessments/<slug>/`.", "write only to this page.", 1),
    (PATH, "G:CLARIFYING", "That includes `decision.md`:", "That includes the `decision` and `handoff` sections:", 1),
    (NAMED, "G:CLARIFYING", "Resolve them by refining the existing file:", "Resolve them by refining the existing section:", 1),
    (NAMED, "G:CLARIFYING", "**Edit the Markdown directly**", "**Edit the section directly**", 1),
    (PATH, "D:intake.source", "Record in `intake.md`:", "Record in `intake.source`:", 1),
    (PATH, "D:research.findings", "past specs/decisions in `.specify/`", "past speckit-spec and speckit-idea pages in this workspace", 1),
    (PATH, "D:research.sources", "and policy branch in `research.md`.", "and policy branch in `research.sources`.", 1),
    (PATH, "D:decision.scorecard", "(from `problem.md` + `research.md`)", "(from the `problem` + `research` sections)", 1),
    (PATH, "D:decision.scorecard", "(from `research.md`)", "(from the `research` section)", 1),
    (PATH, "D:decision.scorecard", "(from `problem.md`)", "(from the `problem` section)", 1),
    (PATH, "D:decision.scorecard", "(from `concept.md`)", "(from the `concept` section)", 1),
    # --- speckit-spec and speckit-tasks -----------------------------------------------------------
    (NAMED, "G:CLARIFY", "record the clarifications directly in the spec file.", f"record the clarifications directly in {SPEC}.", 1),
    (NAMED, "G:CLARIFY", "3. Load the current spec file.", f"3. Load the current {SPEC.removeprefix('the ')}.", 1),
    (PATH, "G:PLAN", "Read FEATURE_SPEC and", f"Read {SPEC} and", 1),
    (PATH, "G:PLAN", "Follow the structure in IMPL_PLAN template to:", f"Follow the structure of {PLAN} to:", 1),
    (PATH, "G:PLAN", "Phase 0: Generate research.md (resolve", "Phase 0: Generate `research.decisions` (resolve", 1),
    (PATH, "G:PLAN", "Phase 1: Generate data-model.md, contracts/, quickstart.md",
     "Phase 1: Generate `dataModel.entities`, `contracts.items`, `quickstart.guide`", 1),
    (PATH, "G:PLAN", "**Consolidate findings** in `research.md` using format:", "**Consolidate findings** in `research.decisions` using format:", 1),
    (PATH, "G:PLAN", "**Output**: research.md with all", "**Output**: `research.decisions` with all", 1),
    (PATH, "G:PLAN", "**Prerequisites:** `research.md` complete", "**Prerequisites:** `research.decisions` complete", 1),
    (PATH, "G:PLAN", "→ `data-model.md`:", "→ `dataModel.entities`:", 1),
    (PATH, "G:PLAN", "→ `/contracts/`:", "→ `contracts.items`:", 1),
    (PATH, "G:PLAN", "→ `quickstart.md`:", "→ `quickstart.guide`:", 1),
    (PATH, "G:PLAN", "belong in `tasks.md` and the implementation phase", f"belong in {TASKS} and the implementation phase", 1),
    (PATH, "G:PLAN", "**Output**: data-model.md, /contracts/*, quickstart.md",
     "**Output**: `dataModel.entities`, `contracts.items`, `quickstart.guide`", 1),
    (PATH, "G:CHECKLIST", "`checklists/requirements.md` is a separate built-in", "`quality.result` is a separate built-in", 1),
    (PATH, "G:TASKS", "Read from FEATURE_DIR:", "Read from this page:", 1),
    (PATH, "G:TASKS", "**Required**: plan.md (tech stack, libraries, structure), spec.md (user stories with priorities)",
     f"**Required**: {PLAN} (tech stack, libraries, structure), `stories.items` (user stories with priorities)", 1),
    (PATH, "G:TASKS", "**Optional**: data-model.md (entities), contracts/ (interface contracts), research.md (decisions), quickstart.md (test scenarios)",
     "**Optional**: `dataModel.entities` (entities), `contracts.items` (interface contracts), `research.decisions` (decisions), "
     "`quickstart.guide` (test scenarios)", 1),
    (PATH, "G:TASKS", "Load plan.md and extract", f"Load {PLAN} and extract", 1),
    (PATH, "G:TASKS", "Load spec.md and extract user stories", "Load `stories.items` and extract user stories", 1),
    (PATH, "G:TASKS", "If data-model.md exists:", "If `dataModel.entities` has entities:", 1),
    (PATH, "G:TASKS", "If contracts/ exists:", "If `contracts.items` has contracts:", 1),
    (PATH, "G:TASKS", "If research.md exists:", "If `research.decisions` has decisions:", 1),
    (PATH, "G:TASKS", "If data-model.md has constrained fields:", "If `dataModel.entities` has constrained fields:", 1),
    (PATH, "G:TASKS", "citation to `data-model.md` and its", "citation to `dataModel.entities` and its", 1),
    (PATH, "G:TASKS", "before returning tasks.md", f"before returning {TASKS}", 1),
    (PATH, "G:TASKS", "Correct feature name from plan.md", f"Correct feature name from {PLAN}", 1),
    (PATH, "G:TASKS", "(in priority order from spec.md)", "(in priority order from `stories.items`)", 1),
    (PATH, "G:TASKS", "The tasks.md should be immediately executable", f"The tasks in {TASKS} should be immediately executable", 1),
    (PATH, "G:DRAFTING", "**From User Stories (spec.md)**", "**From User Stories (`stories.items`)**", 1),
    (PATH, "G:DRAFTING", "- data-model.md is the canonical source", "- `dataModel.entities` is the canonical source", 1),
    (PATH, "G:DRAFTING", "explicitly using `data-model.md` and its exact", "explicitly using `dataModel.entities` and its exact", 1),
    (PATH, "G:DRAFTING", "in that task cite data-model.md", "in that task cite `dataModel.entities`", 1),
    (PATH, "G:DRAFTING", "verbatim copies of constraints in tasks.md.", f"verbatim copies of constraints in {TASKS}.", 1),
    (PATH, "G:ANALYZE", "(`spec.md`, `plan.md`, `tasks.md`)", f"({SPEC}, {PLAN}, {TASKS})", 1),
    (PATH, "G:ANALYZE", "When `data-model.md` exists,", "When `dataModel.entities` has entities,", 1),
    (PATH, "G:ANALYZE", "has successfully produced a complete `tasks.md`.", f"has successfully produced a complete {TASKS}.", 1),
    (PATH, "G:ANALYZE", "its location in data-model.md;", "its location in `dataModel.entities`;", 1),
    (PATH, "G:ANALYZE", "Map explicit data-model.md references", "Map explicit `dataModel.entities` references", 1),
    (PATH, "G:ANALYZE", "without an explicit `data-model.md` + `Entity.field` citation", "without an explicit `dataModel.entities` + `Entity.field` citation", 1),
    (PATH, "G:ANALYZE", "the task cites data-model.md for", "the task cites `dataModel.entities` for", 1),
    (PATH, "G:ANALYZE", "constraints that contradict data-model.md,", "constraints that contradict `dataModel.entities`,", 1),
    (PATH, "G:ANALYZE", "Manually edit tasks.md to add coverage", f"Manually edit {TASKS} to add coverage", 1),
    (PATH, "G:IMPLEMENT", "(if FEATURE_DIR/checklists/ exists)", "(if `checklist.items` has checks)", 1),
    (NAMED, "G:IMPLEMENT", "do NOT modify checklist files or markers", "do NOT modify `checklist.items` or their markers", 1),
    (PATH, "G:IMPLEMENT", "`checklists/requirements.md` is the built-in", "`quality.result` is the built-in", 1),
    (PATH, "G:IMPLEMENT", "Scan all checklist files in the checklists/ directory", "Scan all checks in `checklist.items`", 1),
    (PATH, "G:IMPLEMENT", "| ux.md     |", "| ux        |", 1),
    (PATH, "G:IMPLEMENT", "| test.md   |", "| test      |", 1),
    (PATH, "G:IMPLEMENT", "| security.md |", "| security  |", 1),
    (PATH, "G:IMPLEMENT", "Read tasks.md for the complete", f"Read {TASKS} for the complete", 1),
    (PATH, "G:IMPLEMENT", "Read plan.md for tech stack", f"Read {PLAN} for tech stack", 1),
    (PATH, "G:IMPLEMENT", "Read data-model.md for entities", "Read `dataModel.entities` for entities", 1),
    (PATH, "G:IMPLEMENT", "Read contracts/ for API", "Read `contracts.items` for API", 1),
    (PATH, "G:IMPLEMENT", "Read research.md for technical", "Read `research.decisions` for technical", 1),
    (PATH, "G:IMPLEMENT", "Read quickstart.md for integration", "Read `quickstart.guide` for integration", 1),
    (PATH, "G:IMPLEMENT", "or Docker in plan.md →", f"or Docker in {PLAN} →", 1),
    (PATH, "G:IMPLEMENT", "(from plan.md tech stack)", f"(from the tech stack in {PLAN})", 1),
    (PATH, "G:IMPLEMENT", "5. Parse tasks.md structure and extract:", f"5. Parse the structure of {TASKS} and extract:", 1),
    (NAMED, "G:IMPLEMENT", "as [X] in the tasks file.", f"as [X] in {TASKS}.", 1),
    (PATH, "G:CONVERGE", "`spec.md`", SPEC, 0),
    (PATH, "G:CONVERGE", "`plan.md`", PLAN, 0),
    (PATH, "G:CONVERGE", "`tasks.md`", TASKS, 0),
    (PATH, "D:dataModel.entities", "→ `data-model.md`:", "→ `dataModel.entities`:", 1),
    (PATH, "D:dataModel.entities", "- data-model.md is the canonical source", "- `dataModel.entities` is the canonical source", 1),
    (PATH, "D:contracts.items", "→ `/contracts/`:", "→ `contracts.items`:", 1),
    (PATH, "D:quickstart.guide", "→ `quickstart.md`:", "→ `quickstart.guide`:", 1),
    (PATH, "D:quickstart.guide", "belong in `tasks.md` and", f"belong in {TASKS} and", 1),
    (PATH, "D:research.decisions", "in `research.md` using format", "in `research.decisions` using format", 1),
    (PATH, "D:analysis.reports", "| spec.md:L120-134 |", "| `requirements.functional` |", 1),
    (PATH, "D:convergence.summaries", "when writing tasks.md |", f"when writing {TASKS} |", 1),
    (PATH, "D:tasks.items", "(maps to user stories from spec.md)", "(maps to user stories from `stories.items`)", 1),
    (PATH, "D:findings.items", "| spec.md:L120-134 |", "| `requirements.functional` |", 1),
    # --- speckit-bug ------------------------------------------------------------------------------
    (PATH, "G:ASSESS", "Record the URL and the reason in `assessment.md`:", "Record the URL and the reason in `report.source`:", 1),
    (NAMED, "G:ASSESS", "verbatim in the assessment report under", "verbatim in `report.body` under", 1),
    (PATH, "G:ASSESS", "In every case, record in `assessment.md`:", "In every case, record in `report.source`:", 1),
    (PATH, "G:ASSESS", "only reads and writes inside `.specify/bugs/<slug>/`.", "only reads, and writes only to this page.", 1),
    (PATH, "G:FIX", "Read `BUG_DIR/assessment.md` in full.", "Read the assessment, `report` through `questions`, in full.", 1),
    (NAMED, "G:FIX", "log the expansion explicitly in the report)", "log the expansion explicitly in `fix.deviations`)", 1),
    (NAMED, "G:FIX", "document the new finding in the fix report under **Deviations from Assessment**,",
     "document the new finding in `fix.deviations`,", 1),
    (PATH, "G:FIX", "Never edit `assessment.md` —", "Never edit the assessment, `report` through `questions` —", 1),
    (PATH, "G:FIX", "Record disagreements in `fix.md` under **Deviations from Assessment**.", "Record disagreements in `fix.deviations`.", 1),
    (PATH, "G:TEST", "Read both `assessment.md` and `fix.md` in full", "Read both the assessment, `report` through `questions`, and the `fix` section in full", 1),
    (PATH, "G:TEST", "(from `assessment.md`).", "(from `symptom.body` and `reproduction.steps`).", 1),
    (PATH, "G:TEST", "(from `fix.md`).", "(from `fix.changes` and `fix.tests`).", 1),
    (PATH, "G:TEST", "writes inside `.specify/bugs/<slug>/`.", "writes only to this page.", 1),
    (PATH, "G:RESULT_REVIEW", "captured in `test.md`.", "captured in the `verification` section.", 1),
    (PATH, "D:report.source", "In every case, record in `assessment.md`:", "In every case, record in `report.source`:", 1),
]


def adapt_files(scope, key, text):
    """The text with every file edit for it applied, and the (before line, after line) of each change."""
    lines_before = text.split("\n")
    for kind, where, old, new, count in EDITS:
        if where != f"{scope}:{key}":
            continue
        found = text.count(old)
        if (count and found != count) or (not count and not found):
            raise SystemExit(f"{where}: {found} matches, expected {count or 'some'}: {old[:70]!r}")
        text = text.replace(old, new)
    lines_after = text.split("\n")
    assert len(lines_before) == len(lines_after)
    return text, [(a, b) for a, b in zip(lines_before, lines_after) if a != b]
