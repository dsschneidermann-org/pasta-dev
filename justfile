_list:
    #!/bin/bash
    just --list --unsorted

# Call MCP tools and see the results. Server must be running.
probe:
    uv run python scripts/mcp_probe.py

# Walk a feature-brief through its lifecycle, then archive it.
probe-brief *ARGS:
    uv run python scripts/feature_brief_probe.py {{ARGS}}

# Run tests.
test:
    uv run pytest

# Run tests with testmon (incremental).
testincr:
    uv run pytest --testmon

# Basedpyright type checks.
types:
    uv run basedpyright

# Run validation on the pasta workspace file.
validate:
    uv run python scripts/validate_workspace.py

# Build sphinx docs for page-types.
docs:
    rm -rf docsite/page-types
    uv run python scripts/gen_page_type_docs.py
    uv run sphinx-build -a docsite -b html docsite/_build/html

# Start pasta MCP server (use this or `dev`).
main:
    uv run python main.py

# Start pasta MCP server with live page-type docs rebuild.
[parallel]
dev: _dev _sphinx

_dev: restore-workspace
    uv run python main.py

_sphinx:
    uv run sphinx-autobuild docsite -q -b html docsite/_build/html \
    --watch src --port 8081 \
    --pre-build 'uv run python scripts/gen_page_type_docs.py'

# Update gitnexus wiki.
sync-wiki:
    gitnexus analyze --index-only --force
    uv run python scripts/reset_stale_wiki.py
    gitnexus wiki
    cp -f .gitnexus/wiki/index.html ../pasta.dennis-s.dk/index.html

# Move version to next dev and update the README. PART eg. `major`.
version-next PART="":
    uv run python scripts/project_version.py next-dev {{PART}}

# Drop the dev suffix before a Version increment and update the README.
version-release:
    uv run python scripts/project_version.py release

# Copy pasta's own workspace into `.pasta-data/snapshot` and commit. Only the copies are tracked.
commit-workspace:
    #!/bin/bash
    set -e
    mkdir -p .pasta-data/snapshot
    cp .pasta-data/ws_mrteq0c5-238cf6.json .pasta-data/ws_mrteq0c5-238cf6.events.jsonl .pasta-data/snapshot/
    files=".pasta-data/snapshot/ws_mrteq0c5-238cf6.json .pasta-data/snapshot/ws_mrteq0c5-238cf6.events.jsonl"
    git add -f $files
    if git diff --cached --quiet -- $files; then
        echo "pasta's workspace is unchanged since its last commit."
        exit 0
    fi
    git commit -m "Snapshot pasta's workspace and its event log" -- $files

# Copy each workspace in the data dir's `.pasta-data/snapshot` back in. A live file is never replaced.
restore-workspace:
    #!/bin/bash
    set -e
    data="${PASTA_DATA_DIR:-.pasta-data}"
    for snapshot in "$data"/snapshot/ws_*.json; do
        [ -e "$snapshot" ] || continue
        name="$(basename "$snapshot" .json)"
        [ -e "$data/$name.json" ] && continue
        cp "$snapshot" "$data/$name.json"
        if [ -e "$data/snapshot/$name.events.jsonl" ] && [ ! -e "$data/$name.events.jsonl" ]; then
            cp "$data/snapshot/$name.events.jsonl" "$data/$name.events.jsonl"
        fi
        echo "Restored $name from $data/snapshot/"
    done
