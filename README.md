# pasta

**A structured wiki over MCP that tells your coding agent what to do next, and won't let it skip ahead.**

Pasta is an MCP server. Your project's features, bug reports, decision records and architecture notes live in it as **typed pages**, and every page carries a **status state machine**. On each write the server answers with the moves that are legal right now and the gates only a human is allowed to cross, and when the work enters a new stage, with the instruction for that stage.

So a process you write down once (TDD, reproduce-before-you-fix, spec-then-plan) stops being something the agent read 40,000 tokens ago and starts being something it is handed at the moment it applies.

> *Pages are driven by an **FSM**, and an FSM is of course the Flying Spaghetti Monster. Hence pasta.*

<img src="docs/pasta-ui-example.png" width="550" alt="A feature page in the pasta web UI">

Code documentation lives at [pasta.dennis-s.dk](https://pasta.dennis-s.dk).

## The problem with putting your process in a prompt

Agents don't fail because they can't write code. They fail at the seams: they fix the symptom without reproducing the bug, plan against code they never opened, mark a test passed they never ran, and declare victory one step before the part that actually matters.

"Always work test-first" in a `CLAUDE.md` is read once, at the top of the session, and then competes with every token that follows. Pasta takes the opposite approach: the instruction is stored against the *state*, and the state machine decides when you get to see it.

## The loop

Every create and every write returns a `next` block. A write that does not move the page to a new status leaves out `available` and the stage guidance; `nextActions` always returns the whole block. There is nothing else to consult, and nothing to ask the user about:

```jsonc
{
  "next": {
    "do":         [ /* edges legal right now: drive these */ ],
    "available":  [ /* commands that became available here: use one when the work calls for it */ ],
    "blocked":    [ /* not legal yet, with the unmet precondition named */ ],
    "humanGates": [ /* sign-off transitions: stop here */ ],
    "attention":  [ /* escalated questions waiting on a person */ ]
  }
}
```

| bucket | what it means | who |
| --- | --- | --- |
| `do` | transitions that are legal, plus the field setters *this stage* needs, each carrying its own authoring instruction (a write that does not move the page to a new status leaves it off a field that is already filled; `nextActions` always carries it) and the `requiredArgs` and `optionalArgs` its command takes | agent |
| `available` | each command on a field, listed once in the first status it is legal in, whatever the field holds: setters for fields no transition requires, with the same instruction and argument lists as a `do` field edge, and the field's other commands with a short description; nothing while the page is on hold for its parent; sent when a page enters a status and by `nextActions` | agent, when the work calls for it |
| `blocked` | an edge that isn't available yet; `reason` names the fix ("requires: steps.items (addStep)", or the parent status that hasn't unlocked it) | agent |
| `humanGates` | sign-offs such as shipping a feature or closing a bug, listed whether or not their preconditions are met, so the agent can never silently drive past one | you |
| `attention` | a question the agent escalated instead of guessing | you |

`do` is deliberately narrow. It surfaces the setters whose fields gate the *current* stage, not every command that happens to be legal. So an agent in `grounding` is shown how to read the codebase, and is not yet shown the authoring surface for a plan it has no business writing. Commands no stage requires, such as recording a plan review's findings or marking a step done, are listed under `available` where they apply instead.

## Quick start

```text
uv sync                      # Python 3.14
uv run python main.py        # http://localhost:8000
```

That serves the MCP endpoint at `/pasta/mcp` and the read-only web UI at `/` from one process. The web UI opens on a front page with a panel for each workspace (its approximate word count over its lifetime, size on disk, pages, archive and work in progress) and a prompt to give your agent for creating a workspace of your own. Leave a page open in the browser and it refreshes live as the agent writes. Every page, and the workspace's page index, opens with an **activity timeline** of the last 24 hours: each MCP call that touched the page or a page beneath it, with the bytes the agent sent or got back, each link and page reference it added, and each status change, playing on live as the agent works. Each workspace also has a **Timeline** (`/ws:<id>/timeline`), which replays how its work moved through the workflow from start to finish, and a **Guidance** page (`/ws:<id>/guidance`), which shows the rules the workspace has.

Point your MCP client at it:

```json
{
  "mcpServers": {
    "pasta": { "type": "http", "url": "http://localhost:8000/pasta/mcp" }
  }
}
```

Workspaces are plain JSON files under `./.pasta-data` (override with `PASTA_DATA_DIR`). One file per workspace, backed up before the hourly cleanup sweep ever deletes anything. Beside each one, `ws_<id>.events.jsonl` is an append-only log of every page's creation, status transitions and archiving, which the timeline replays, and `ws_<id>.activity.jsonl` keeps the last 24 hours of MCP calls, links and page references for the activity timelines.

### Give your agent the habit

An MCP server the agent *can* use isn't one it *will* use. Copy the bundled skill so the workflow starts in pasta rather than in an unplanned code edit:

```text
mkdir -p .claude/skills && cp -R path/to/pasta/.claude/skills/cook .claude/skills/
```

The skill is three lines. All it does is tell the agent to call the servers instructions tool.

**Now ask your agent to `/cook` a feature, a simple change, a bug report or some documentation.**

## A process, written out

Here is the feature lifecycle that ships with pasta. It is not hardcoded anywhere; it's a page type declaring its statuses and its edges.

```text
draft
  │
grounding    read the code this feature touches; record only what you
  │          opened, and turn what reading cannot settle into a question
  │
spec         settle the design once, in the feature-spec child, then seal it
  │
planning     turn the sealed spec into steps and cases detailed enough to
  │          build from without deciding anything further
  │
planReview   read the plan against the spec, while fixing it is still cheap
  │
building     write the code, test-first, one step at a time
  │
review       verify every step and case against a run you actually saw
  │
done         record the work as finished, ready to ship
  │          <- human gate
shipped
```

Each status carries the instruction for the work it is for. Reach `building`, and this is what comes back with the write, not as advice at the start of the session but as the response to the transition itself:

> **building** - the plan is approved, and this is where code is written. Work the steps in their order and let the plan, not improvisation, decide what gets built.
>
> - Work test-first: write the failing test, watch it fail, write the least code that passes it, watch it pass, commit. Mark a step done or a case passed only from a run you actually saw.
> - Keep the pure logic pure […] and the code that performs effects stays a thin shell that calls them and applies what they return.
> - Stay surgical. Touch only what the step needs; leave adjacent code, comments and formatting exactly as found […]
>
> Anything the plan did not anticipate is a question, or a reopened plan, not a quiet improvisation.

Bug reports get their own discipline (`draft → open → review → done → closed`), where `draft` insists on a repro someone else can follow and an expected behaviour grounded in something outside the agent itself, and `open` opens with *reproduce it yourself first*.

None of this needs a restart to change. The dev server hot reloads its modules in place, so an edit to a status, an edge or a line of stage guidance is live on the very next MCP request; connected agent sessions stay connected and are simply told the tool list changed. You can tune your process against a session that is already running, which is the only practical way to find out whether an instruction actually lands.

### The model is readable, by you and by the agent

A read-only web UI serves the same pages, and every page can flip from **Page** to **Model**: the state diagram for its own type, the transitions available from where it currently sits, and the exact authoring commands legal here. Agents get the same thing over `describePageType` / `describeMutations`.

<img src="docs/pasta-ui-bug-model.png" width="550" alt="The Model view: the bug-report state machine and its authoring commands">

## Gates that actually hold

Some gates are about content: grounding does not begin without a summary, and a plan is not approved without a review verdict. Some read across pages: a feature cannot reach review while an implementation step is still todo or a test case still pending, because the parent's gate looks at its children. Some are about order: the spec has to be sealed before a single plan step can be written. And every edge is declared as belonging to the agent or to a human, so a sign-off is never something the agent can quietly fire on its own.

None of this makes the agent honest. What it does is turn "the test passed" and "the step is done" into separate, recorded, gated claims instead of a sentence in a summary.

## Page types

A feature brief is the root of new work, and it is the lifecycle above. It creates its spec, its implementation plan and its testing plan in the same commit, then keeps each one locked until the stage that unlocks it, so an agent still grounding is not handed the authoring surface for a plan it has no business writing yet.

An epic is for work too large for one brief: it decomposes into child briefs that are dispatched to subagents. A spike is for when you are unsure about the outcome - what it should be, or which way gets there: subagents investigate a few solution directions and each builds a proof you can open, the user picks one, and the spike hands off a single brief for another agent to plan. A simple change is the compressed version for something small and self-contained, where the whole discipline has to fit in one working status, and a bug report, shown above, is its counterpart for a defect.

Pages are not free-form text either. A field is a scalar, a prose body, a list of elements that may each carry their own small state machine, or structured blocks with typed inline runs. An agent cannot quietly turn a spec into a paragraph of vibes.

## Write your own process

The lifecycles above are data, not framework internals. Each page type is one module under `src/pagetypes/`, holding its sections, fields, commands, guards and state machine, so adding a status or an edge is a declaration rather than a code path. The stage prose lives together in `src/pagetypes/_stage_guidance.py`, which means you can read and revise your whole process as prose, in one file. And `setWorkspaceGuidance` sets per-field house rules at runtime, without touching either.

Want your agent to always run the linter before review, or always write the ADR before the code? Add it to the status that owns that moment, and it will be there when the moment arrives.

To design a completely new one with your agent, run the `just dev` recipe to start the server and import the bundled pasta-dev workspace file, then instruct your agent from the repo root:

```text
/pasta-workflow-creation Create a workflow that lets me...
```

**Follow up with `/cook` to build the designed workflow and the server hot-reloads when it lands on main.**

## Development

Tasks run through [just](https://github.com/casey/just):

```text
just test        # full suite
just testincr    # incremental (pytest --testmon)
just types       # basedpyright - passes only with 0 errors and 0 warnings
just main        # run the server
just docs        # generate page-type docs + Sphinx site
just dev         # server and a live docs site, in parallel
```

The core is pure and I/O-free (`model`, `pagetypes`, `fsm`, `commands`, `serialize`) with a thin stateful shell (`store`, `server`) around it, the same split the stage guidance keeps asking agents to respect.

## License

[AGPL-3.0](LICENSE)
