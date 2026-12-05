---
name: pasta-workflow-creation
description: Brainstorm a new pasta workflow as a page type in pseudocode - its fields, statuses, gates and stage guidance - without reading the pasta source or setting anything up. Use when the user wants to design, sketch or rethink a workflow, process or page type.
---

# Pasta workflow creation

Design the workflow the user describes as a pasta page type, using the brief below.
This is design on paper:

- Don't read the project's source code, install anything or start a server. The brief
  is the whole model.
- If the pasta MCP is loaded, you may call `listPageTypes` and `describePageType` to see
  the existing types and pick the neighbours for the `instead:` line. Don't create pages.
- Restate the workflow in one sentence first. If who signs off or what counts as done is
  unclear, ask once before designing; otherwise state your assumptions and go.

Hand back what section 6 of the brief lists.

---

You are designing a *page type*: a reusable, typed document that also runs a workflow.
Work only with the model and pseudocode notation below. Do not write Python, name
libraries, or discuss installing, hosting or storing anything. A person will turn your
design into the real system later.

## 1. What a page type is

A page type is declared as data, not code. It has six parts:

1. **Identity**: a kebab-case tag (`dependency-upgrade`), a display name, and one
   paragraph saying when to use this type and which neighbouring type to use instead
   when it doesn't fit.
2. **Sections and fields**: the page's shape. Each section holds typed fields. Every
   field has an *instruction*, the text an agent reads when it is told to fill that field.
3. **Commands**: the only way a page ever changes. There is no free-form editing.
4. **A status lifecycle**: a finite state machine over the page's status. Every edge
   is fired by a command.
5. **Guidance**: optional prose per status saying what the stage is for, plus optional
   *workspace slots* (for example "how this team merges" or "which test runner to use")
   that each workspace fills in and that appear at chosen statuses.
6. **Relationships** (optional): child pages created with the parent, and guards that
   tie one page's progress to another's.

### Field kinds

| Kind    | Holds                                                         | Example |
|---------|---------------------------------------------------------------|---------|
| scalar  | one short value, optionally restricted to an enum of choices  | `component`, `verdict: enum(ready \| needs-changes)` |
| prose   | a paragraph of text                                           | `summary` |
| list    | ordered elements; each is a record of named fields and gets an id | `criteria {text}`, `contracts {name, owner, shape}` |
| blocks  | structured rich text: paragraphs, headings, lists, code, tables, quotes, links to other pages | `details` |
| fixed   | text set by the type itself; no command can write it          | a standing notice |
| fixed web-only | like fixed, but shown only on the web UI, under a note that agents cannot see it | a note for human readers |

A list element can also have:
- **its own lifecycle**, e.g. `todo -> done | skipped`, `pending -> passed | failed | skipped`,
  `open -> answered`. One state can be drawn as a checked box.
- **flags** that a command sets, e.g. `stale`, or `needsHuman`, which puts the element
  in attention (section 2).
- **a checked reference** to an element on another page, which must exist (e.g. a spec's
  decision points at a question id on its parent brief).

### Command kinds

Every command has a name, arguments, an *agency* (`agent`, `human` or `either`), and
optionally the statuses it is allowed in. Names follow the field they write:

- `set<Field>` writes a scalar or prose field.
- `add<Noun>` / `remove<Noun>` / `reorder<Noun>`, and optionally `edit<Noun>`, manage a
  list. The noun is singular: `addCriterion`.
- An **element transition** moves one element through its own lifecycle (`markStepDone`,
  `answerQuestion`).
- A **flag setter** sets a flag on one element (`escalateQuestion`, `markCommitStale`).
- Block add/remove/reorder edit a blocks field. There is no in-place replace: remove,
  then add at the same position.
- A **transition** moves the page's status along one edge (`beginGrounding`,
  `submitForReview`, `ship`).
- A **compound** runs some authoring commands and then exactly one transition, all at
  once (`close` = record the final commit and close). It cannot fire a second transition.
- Every type gets `addLink` (a typed link to another page) and `setTitle` for free.

### The lifecycle

- One initial status and one or more **terminal** statuses - the statuses where the work
  is finished. The terminal list alone decides what the web UI shows as Ended; the initial
  status shows as To do and every other status as In progress. Declare every finished
  status terminal, including one that can still be reopened: a `reopen` edge does not make
  it unfinished, and a finished status left off the list shows as In progress.
- In a terminal status, all content commands are frozen and only transitions (like
  `reopen`) remain. A content command can opt back in by naming the terminal status as
  one it is allowed in; a type whose only status is terminal has to opt every command
  back in.
- Each edge is declared once, on the transition that fires it: event, source
  status(es), destination, agency.
- An edge can **require** fields to be non-empty before it fires. This checks only that
  the field has content, not what the value is.
- A content command can be **locked** to some statuses (a review verdict only during review).
- Every status must be reachable from the initial status, and only terminal statuses
  may lack an exit. Loading the page types rejects a status with no exit that is not
  declared terminal, but it cannot see a finished status that has one, such as a
  `reopen` - declaring those is up to the designer.
- A status and an event may share a name (`open` can be both).

### Relationships across pages

- **Pinned children** are declared on the parent and created in the same step as the
  parent (a feature brief creates its spec, implementation plan and testing plan).
  Give a pinned child's first status no guidance. The parent's creation answers with the
  parent's guidance only, and the child never moves into its first status, so the text would
  never be shown; loading the page types rejects it. Put that direction in the parent's
  guidance for the status that releases the child, or in the child's field instructions.
- **Ordinary children** are created later, as the work needs them.
- A **child guard** holds a parent's transition until its direct children of a given type
  are in an accepted set of states (ship waits until every plan step is done or skipped
  and every test case has passed or been skipped). It ignores archived children and
  fails while no live child of its type exists, so a parent can't pass a gate over
  children it never created. Archiving a child is how it is dropped.
- A **parent guard** holds one transition until the child's parent is in one of the listed
  statuses. The rest of the child's work goes on: the fields of the status it is in are
  still offered, so the agent can do the work and then wait to leave (a task list closes
  once its spec has shipped).
- A **hold** keeps the child waiting in a status until its parent reaches a stage. While
  the parent is outside the listed statuses, the held transition can't fire and none of
  that status's fields are offered. Use it for a child that exists before its stage
  starts (pinned plans are held until their brief reaches planning). Other transitions
  out of the status, such as abandon, stay available while it waits.
- To choose, ask: should the agent fill this status's fields before the parent gets
  there? If not, use a hold; if so, use a parent guard.
- A **link guard** holds a transition until the page links, with a given role, to a live
  page of a given type. A link to an archived page or to a page of another type does not
  count.
- There is no gate on the states of elements on the same page. To require "every step
  is done", put the steps on a child page and give the parent a child guard.
- To make one sibling child wait for another, add a status to the parent. Never order
  them by nesting one child under another: guards only see direct children, so a
  moved child leaves its parent's guard with none of its type, and that transition is
  held shut.

### The Timeline

The workspace Timeline replays a workspace's history, with a coloured line for each page it
draws. Which types it draws is not part of a page type's declaration, and a new page type is
not on it until it is added. If people will want to follow the type's pages there from start
to finish, pick a line colour for it: one that is easy to tell from the Timeline's other
lines in every theme.

## 2. How the workflow drives an agent

You do not write a script of steps. The system recomputes what comes next from the
declaration after every change and gives the agent five lists:

- **do**: agent transitions that are legal now, plus the setters for fields that a
  transition *out of the current status* requires, while that field is empty, each with
  that field's instruction.
- **available**: each command on a field, listed once, in the first status it is legal
  in, whatever the field holds: setters for fields no transition requires, with that
  field's instruction, and the field's other commands - element transitions such as
  `markStepDone`, edits, flags, removes and reorders - with a short description. Once a
  field the current status's transitions require holds content, its setter moves here
  from `do`, with its instruction. Nothing is offered while the page is on hold. It is
  sent when a page enters a status and by every nextActions call, not on other writes.
- **blocked**: agent transitions that can't fire yet, with the reason (missing fields,
  an unfinished child, the parent status still needed).
- **humanGates**: human edges. The agent works up to them and stops.
- **attention**: list elements waiting on a person: each one in a state named `open`
  with its `needsHuman` flag set, such as an escalated open question.

Status guidance and the workspace slots reach an agent only for the page they belong to:
when that page is created, when a write moves it into a new status, and on nextActions for
it. A parent never carries its children's guidance, not even in a status that waits on them;
a child's guidance is read when the child itself moves.

What this means for your design:
- **The agent is told to fill a field in a stage (`do`) only if the transition leaving
  that stage requires it.** If work belongs to a stage, put its field in the `requires`
  of the transition leaving it. Every other command on a field is offered under available
  in the first status it is legal in, so give each a `legal_in` that starts at the stage
  it is used in; one left unset is listed in the page's first status. Work that isn't a
  field (writing code, running tests) belongs in the status guidance.
- A required field leaves `do` once it holds content - a list after its first element -
  so a list field's instruction must say how many elements the stage needs.
- Element transitions, flag setters, removes and reorders never appear in `do`; they
  are listed under available in the first status they are legal in.
- Field instructions and status guidance *are* the agent's instructions. Write them as
  directives.
- Use a human gate wherever a person must sign off. Make everything else an agent edge
  so the work keeps moving.
- Give every review stage a send-back edge (`requestChanges`, `reviseDecomposition`) so
  problems found in review go back to the right stage instead of being patched past it.
- To have an element wait on a person, give its lifecycle a state named `open` and its
  record a `needsHuman` flag, set when the element is added or later by a flag setter
  (`escalateQuestion`). It is in attention while it is `open` with the flag set, and
  leaves once a transition moves it out of `open`. The flag stays set, so an element
  that can return to `open` comes back. Attention holds no transition: where the page
  must wait on a person's decision, use a human gate. If the workflow needs another
  name for that state, use it and mark it `EXTENSION:` so the rule is changed with it.

## 3. Notation

```
pagetype <tag> "<Display name>"
  use-when: <one sentence>
  instead:  <other-type> for <case>; <other-type> for <case>

  section <key> "<Name>"
    <field>: scalar | scalar enum(a | b) | prose | blocks | fixed "<text>" | fixed web-only "<text>"
      > <instruction the agent reads>
    <field>: list {<f1>, <f2>, <flag>?}
      lifecycle: <state> -> <state> | <state>     checkbox: <state>
      ref <f1> -> <other-type>.<section>.<field>
      > <instruction>
    <field>: ...   locked-to: <status>, <status>

  children: <type>, <type>                        # pinned, created with this page

  lifecycle
    initial:  <status>
    terminal: <status>, <status>
    <from>[|<from>] --<event>/<agency>--> <to>
        requires: <section.field>, ...
        guard child <type>: <section.field> all in {<state>, <state>}
        guard parent <type>: status in {<status>, ...}
        hold until parent <type>: status in {<status>, ...}
        guard link <role> -> <type>
        steps: <command>(<args>)                  # makes the edge a compound

  commands                                        # only the non-obvious ones; set/add/remove/reorder are implied
    <name>: element <section.field>  <state> -> <state>
    <name>: flag <section.field>.<flag>

  guidance <status>: |
    <stage prose>

  workspace-slot <name> at <status>, ...: "<what a workspace fills in>"
```

If your workflow needs something this model can't express, write it on its own line as
`EXTENSION: <what> - <why the workflow needs it>`. Never quietly pretend it exists.

## 4. Writing the prose

**Field instruction**: say what one entry is, how specific it has to be, and what goes
wrong if it is vague.
> Each one part of the system this epic touches, named as a real path you confirmed
> exists. A component missed here is one no agent owns.

**Status guidance** follows one shape:
```
<status> - what state the work is in, and what this status is for. The work of it:
- a concrete activity
- a concrete activity
What is deliberately not due here. When to fire the exit transition, and which
send-back edge to use if something turns up.
```

## 5. Worked example

```
pagetype dependency-upgrade "Dependency upgrade"
  use-when: moving one third-party dependency to a new version, including fixing what the move breaks.
  instead:  simple-change for a version bump with nothing to fix; feature-brief when the upgrade
            is a vehicle for new behaviour.

  section target "Target"
    package: scalar
      > The one dependency being upgraded, named exactly as the manifest names it.
    versions: scalar
      > From and to, as "1.4.2 -> 2.0.0". Pin the exact target; "latest" is not a version.
  section why "Why"
    body: prose
      > What the upgrade buys or what staying costs: a CVE, an end-of-life date, a feature
      > something else is waiting on.
  section impact "Impact"
    breaking: list {text}                           locked-to: assessing
      > Each one breaking change from the upstream changelog that this codebase actually hits,
      > with its call site. A changelog entry nothing here uses does not belong.
    affected: list {path}                           locked-to: assessing
      > Each one file or module that has to change, confirmed by reading it.
  section work "Work"
    steps: list {text}                              locked-to: assessing
      lifecycle: todo -> done | skipped     checkbox: done
      > Each one edit small enough to verify on its own, in the order it will be made.
  section review "Review"
    verdict: scalar enum(ready | needs-changes)     locked-to: review
      > ready only when the full test suite passed on the new version in a run you saw.
    commits: list {sha, message, stale?}            locked-to: upgrading, review, done, closed
      > Each commit that delivers the upgrade, recorded as you make it. Flag it stale after a rebase.

  lifecycle
    initial:  draft
    terminal: closed, abandoned
    draft       --beginAssessment/agent-->  assessing   requires: target.package, target.versions, why.body
    assessing   --planUpgrade/agent-->      upgrading   requires: impact.breaking, impact.affected, work.steps
    upgrading   --submitForReview/agent-->  review
    review      --approve/agent-->          done        requires: review.verdict
    review|done --requestChanges/either-->  upgrading
    done        --close/human-->            closed      steps: recordCommit(sha, message)
    draft|assessing|upgrading|review --abandon/human--> abandoned
    closed      --reopen/agent-->           upgrading

  commands
    markStepDone:    element work.steps      todo -> done      locked-to: upgrading
    skipStep:        element work.steps      todo -> skipped   locked-to: upgrading
    markCommitStale: flag review.commits.stale    locked-to: upgrading, review, done, closed

  guidance assessing: |
    assessing - the target version is chosen and nothing has changed yet. This status is for
    finding out what the move actually breaks here, before any edit. The work of it:
    - Read the upstream changelog between the two versions and keep only the entries this
      codebase hits, each with its call site.
    - Find every file that touches the dependency and read it; list the ones that must change.
    - Break the work into steps small enough to verify one at a time.
    Nothing is edited here. Plan the upgrade once a stranger could make the edits from this
    page alone.

  workspace-slot testingTool  at upgrading: "the test runner and command this workspace uses"
  workspace-slot mergeProcess at done:      "how this workspace integrates finished work"
```

What the agent sees as the page moves:
- **draft**: do = `setPackage`, `setVersions`, `setWhy`; blocked = `beginAssessment`
  (needs those fields); humanGates = `abandon`.
- **assessing**: do = `addBreaking`, `addAffected`, `addStep`; available =
  `removeBreaking`, `reorderBreaking`, `removeAffected`, `reorderAffected`, `removeStep`,
  `reorderStep`; blocked = `planUpgrade`.
- **upgrading**: do = `submitForReview` only; available = `recordCommit`, `removeCommit`,
  `reorderCommit`, `markStepDone`, `skipStep` and `markCommitStale`. Nothing is required
  here, so the actual editing is driven entirely by this status's guidance.
- **review**: do = `setVerdict`; blocked = `approve` until a verdict is set.
- **done**: humanGates = `close`. The agent stops here.

Two limits this example exposes:
- `approve` only checks that a verdict exists, so `needs-changes` would not block it.
  The guidance has to say to use `requestChanges` in that case.
- `submitForReview` cannot wait for every step to be done, because the steps are on the
  same page. Moving them to a pinned child with a child guard would fix that, which is
  why a feature brief keeps its plan on a separate page.

## 6. What to hand back

1. The declaration in the notation above.
2. A state diagram (Mermaid `stateDiagram-v2`).
3. A walk-through: for each non-terminal status, what is in do, available, blocked and
   humanGates when the page arrives there.
4. Whether the Timeline should draw this type and, if so, the line colour you suggest.
5. The self-check below, answered item by item.

## Self-check

- The type's description says when to use it and what to use instead.
- Every status is reachable from the initial status, and every non-terminal status has an exit.
- Each stage's field work appears in its exit edge's `requires`; non-field work is in its guidance.
- Human gates sit exactly where a person must sign off, and abandoning is a human edge.
- Every review stage has a send-back edge.
- Every field instruction is specific enough for a stranger to act on.
- Locks are deliberate: verdicts only in review, records only once the work has started.
- Every element meant to wait on a person has an `open` state and a `needsHuman` flag, or
  an `EXTENSION:` line for the state it uses instead.
- Any "all items done" gate uses a child page and a child guard; siblings are ordered
  through a parent status.
- Every child guard names children that will exist when it is checked: it fails while
  none of its type is live.
- Anything the model can't express is marked `EXTENSION:`.
- A hold is used only where the child's work in that status must wait for its parent, and
  a parent guard only where that work goes on while it waits.
