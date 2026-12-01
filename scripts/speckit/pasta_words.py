"""Pasta's words in place of three kinds of Spec Kit reference, applied to the cut text before the
reading pass. Each edit names the text it changes and must match there exactly (count times)."""

# How a text that tells the agent to read the constitution says where it is.
F = ("the `speckitConstitution` workspace guidance field (fetch it with `getWorkspaceGuidance` if the "
     "`prepare` status response did not already show it)")
F_IN_PARENS = ("the `speckitConstitution` workspace guidance field, fetched with `getWorkspaceGuidance` if "
               "the `prepare` status response did not already show it")
FIELD = "the `speckitConstitution` workspace guidance field"
NEW_SPEC = "specify (`proceed` on a new speckit-spec page)"

GO, CONST, SKILL = "go and kill", "constitution", "skill"

# (rule, text key, old, new, count)
EDITS = [
    # --- go and kill ----------------------------------------------------------------------------
    (GO, "G:DECIDE", "a **go** hands the idea off", "a **ship or close** hands the idea off", 1),
    (GO, "G:DECIDE", "a **kill** stops it", "an **abandon** stops it", 1),
    (GO, "G:DECIDE", "Killing ideas here is a success", "Abandoning ideas here is a success", 1),
    (GO, "G:DECIDE", "but a `go` verdict without", "but a `ship or close` verdict without", 1),
    (GO, "G:DECIDE", "— a go should not hand", "— a ship or close should not hand", 1),
    (GO, "G:DECIDE", "Never over-claim a `go`:", "Never over-claim a `ship or close`:", 1),
    (GO, "G:DECIDE", "`needs-clarification`, not `go`.", "`needs-clarification`, not `ship or close`.", 1),
    (GO, "G:DECIDE", "a `go` only *hands off*", "a `ship or close` only *hands off*", 1),
    (GO, "G:DECIDE", "Never bury a `kill`", "Never bury an `abandon`", 1),
    (GO, "G:VERDICT_REVIEW", "A go verdict is handed off", "A ship or close verdict is handed off", 1),
    (GO, "G:VERDICT_REVIEW", "- **go** →", "- **ship or close** →", 1),
    (GO, "G:VERDICT_REVIEW", "- **kill** →", "- **abandon** →", 1),
    (GO, "D:decision.verdict", "- **go** —", "- **ship or close** —", 1),
    (GO, "D:decision.verdict", "not `go`.", "not `ship or close`.", 1),
    (GO, "D:decision.verdict", "- **kill** —", "- **abandon** —", 1),
    (GO, "D:handoff.summary", "(go only)", "(ship or close only)", 1),
    # --- the constitution -----------------------------------------------------------------------
    (CONST, "G:PREPARE", "the speckitConstitution workspace guidance shown beside this text, or getWorkspaceGuidance when",
     "the `speckitConstitution` workspace guidance field shown beside this text, or `getWorkspaceGuidance` when", 1),
    (CONST, "G:PREPARE", "Update it with setWorkspaceGuidance", "Update it with `setWorkspaceGuidance`", 1),
    (CONST, "G:PREPARE", "prior constitution versions if embedded", f"prior versions of {FIELD} if embedded", 1),
    (CONST, "G:PREPARE", "Draft the updated constitution content", f"Draft the updated content of {FIELD}", 1),
    (CONST, "G:SPECIFY", "Load `.specify/memory/constitution.md` for", f"Load {F} for", 1),
    (CONST, "G:CLARIFY", "Load `.specify/memory/constitution.md` for", f"Load {F} for", 1),
    (CONST, "G:CHECKLIST", "Load `.specify/memory/constitution.md` for", f"Load {F} for", 1),
    (CONST, "G:TASKS", "Load `.specify/memory/constitution.md` for", f"Load {F} for", 1),
    (CONST, "G:PLAN", "Read FEATURE_SPEC and `.specify/memory/constitution.md`.", f"Read FEATURE_SPEC and {F}.", 1),
    (CONST, "G:PLAN", "Constitution Check section from constitution", f"Constitution Check section from {FIELD}", 1),
    (CONST, "G:ANALYZE", "The project constitution (`.specify/memory/constitution.md`) is",
     f"The project constitution ({F_IN_PARENS}) is", 1),
    (CONST, "G:ANALYZE", "quality gates from constitution", f"quality gates from {FIELD}", 1),
    (CONST, "G:IMPLEMENT", "Read /memory/constitution.md for", f"Read {F} for", 1),
    (CONST, "G:CONVERGE", "(with the constitution as governing constraints)", f"(with {FIELD} as governing constraints)", 1),
    (CONST, "G:CONVERGE", "The project constitution (`.specify/memory/constitution.md`) is",
     f"The project constitution ({F_IN_PARENS}) is", 1),
    (CONST, "G:CONVERGE", "If the constitution is an unfilled template,", f"If {FIELD} is an unfilled template,", 1),
    (CONST, "G:CONVERGE", "the spec, plan, tasks, and constitution;", f"the spec, plan, tasks, and {FIELD};", 1),
    (CONST, "D:decision.scorecard", "the project's constitution/goals, if known?",
     f"the project's constitution/goals, if known? The constitution is {F}.", 1),
    (CONST, "D:plan.constitutionCheck", "[Gates determined based on constitution file]", f"[Gates determined based on {F}]", 1),
    (CONST, "D:plan.constitutionCheck", "Constitution Check section from constitution", f"Constitution Check section from {FIELD}", 1),
    # --- skills ---------------------------------------------------------------------------------
    (SKILL, "G:RESEARCH", "the later `/speckit-assess-define` and `/speckit-assess-decide` stages",
     "the later define (`beginDefine`) and decide (`beginDecide`) stages", 1),
    (SKILL, "G:RESEARCH", "URL Trust Policy used by `/speckit-assess-intake`:", "URL Trust Policy used by intake (`proceed`):", 1),
    (SKILL, "G:DEFINE", "re-running `/speckit-assess-intake` or `/speckit-assess-research`",
     "re-running intake (`proceed`) or research (`beginResearch`)", 1),
    (SKILL, "G:SHAPE", "stays with `/speckit-specify` and the rest", f"stays with {NEW_SPEC} and the rest", 1),
    (SKILL, "G:SHAPE", "That work belongs to `/speckit-specify` onward.", f"That work belongs to {NEW_SPEC} onward.", 1),
    (SKILL, "G:DECIDE", "hands the idea off to `/speckit-specify`;", f"hands the idea off to {NEW_SPEC};", 1),
    (SKILL, "G:DECIDE", "should not hand `specify` an unshaped idea.", f"should not hand {NEW_SPEC} an unshaped idea.", 1),
    (SKILL, "G:DECIDE", "*hands off* to `/speckit-specify`;", f"*hands off* to {NEW_SPEC};", 1),
    (SKILL, "G:VERDICT_REVIEW", "handed off manually with the specify command;", f"handed off manually with {NEW_SPEC};", 1),
    (SKILL, "G:VERDICT_REVIEW", "→ `/speckit-specify` using the handoff summary", f"→ {NEW_SPEC} using the handoff summary", 1),
    (SKILL, "G:VERDICT_REVIEW", "(e.g. `/speckit-assess-research slug=<ASSESS_SLUG>`)", "(e.g. research, with `beginResearch`)", 1),
    (SKILL, "G:CLARIFY", "BEFORE invoking `/speckit-plan`.", "BEFORE invoking plan (`approveSpec`).", 1),
    (SKILL, "G:CHECKLIST", "maintained by `/speckit-specify` and `/speckit-clarify`;",
     "maintained by specify (`proceed`) and clarify (`submitSpec`);", 1),
    (SKILL, "G:ANALYZE", "only after `/speckit-tasks` has successfully produced",
     "only after tasks (`approvePlan`) has successfully produced", 1),
    (SKILL, "G:ANALYZE", "outside `/speckit-analyze`", "outside analyze (`beginAnalyze`)", 1),
    (SKILL, "G:ANALYZE", "Recommend resolving before `/speckit-implement`", "Recommend resolving before implement (`beginImplement`)", 1),
    (SKILL, "G:ANALYZE", "\"Run /speckit-specify with refinement\", \"Run /speckit-plan to adjust architecture\"",
     "\"Run reviseSpec with refinement\", \"Run revisePlan to adjust architecture\"", 1),
    (SKILL, "G:IMPLEMENT", "maintained by `/speckit-specify` and `/speckit-clarify`; custom checklists generated by `/speckit-checklist`",
     "maintained by specify (`proceed`) and clarify (`submitSpec`); custom checklists generated by checklist (`submitPlan`)", 1),
    (SKILL, "G:CONVERGE", "`/speckit-implement` can complete it.", "implement (`appendWork`) can complete it.", 1),
    (SKILL, "G:CONVERGE", "`/speckit-implement` has run on the current `tasks.md`, and after `/speckit-tasks` has produced",
     "implement (`beginImplement`) has run on the current `tasks.md`, and after tasks (`approvePlan`) has produced", 1),
    (SKILL, "G:CONVERGE", "job of `/speckit-implement`.", "job of implement (`appendWork`).", 1),
    (SKILL, "G:CONVERGE", "running `/speckit-implement` to complete them", "running implement (`appendWork`) to complete them", 1),
    (SKILL, "G:FIX", "recommend re-running `/speckit-bug-assess`.", "recommend re-running assess (`reassess`).", 1),
    (SKILL, "G:TEST", "recorded by `/speckit-bug-fix` actually resolves the bug described by `/speckit-bug-assess`.",
     "recorded by fix (`approveAssessment`) actually resolves the bug described by assess (`proceed`).", 1),
    (SKILL, "G:RESULT_REVIEW", "re-running `/speckit-bug-assess` with", "re-running assess (`reassess`) with", 1),
    (SKILL, "D:problem.inaction", "This is what `/speckit-assess-decide` weighs against.", "This is what decide (`beginDecide`) weighs against.", 1),
    (SKILL, "D:concept.options", "so `/speckit-assess-decide` sees them.", "so decide (`beginDecide`) sees them.", 1),
    (SKILL, "D:handoff.summary", "summarize what `/speckit-specify` should receive", f"summarize what {NEW_SPEC} should receive", 1),
    (SKILL, "D:input.description", "The text the user typed after `/speckit-specify` in the triggering message **is** the feature description.",
     "The text the user typed in the message that asked for specify (`proceed`) **is** the feature description.", 1),
    (SKILL, "D:remediation.files", "that is `/speckit-bug-fix`'s job", "that is the job of fix (`approveAssessment`)", 1),
    (SKILL, "D:verification.recommendation", "rerun `/speckit-bug-assess`.", "rerun assess (`reassess`).", 1),
]


def adapt(scope, key, text):
    """The text with every edit for it applied, and the (rule, before line, after line) of each change."""
    lines_before = text.split("\n")
    for rule, where, old, new, count in EDITS:
        if where != f"{scope}:{key}":
            continue
        found = text.count(old)
        if found != count:
            raise SystemExit(f"{where}: {found} matches, expected {count}: {old[:70]!r}")
        text = text.replace(old, new)
    lines_after = text.split("\n")
    assert len(lines_before) == len(lines_after)
    return text, [(a, b) for a, b in zip(lines_before, lines_after) if a != b]
