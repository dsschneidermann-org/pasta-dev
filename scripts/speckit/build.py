"""Regenerate the Spec Kit page types from a spec-kit checkout.

    git clone https://github.com/github/spec-kit <dir> && git -C <dir> checkout f201054
    uv run python scripts/speckit/build.py <dir>

texts.py cuts each field instruction and stage guidance text out of the checkout, failing on any
text it cannot find. pasta_words.py and file_words.py then put pasta's words in place of skills, the
constitution, go and kill, and Spec Kit's files, each edit matching exactly where it is listed, and
clean.py makes the reading pass: brackets, lone list markers and line breaks. The result fills the
placeholders in the speckit_*.py.tmpl templates, written to src/pagetypes/speckit_*.py, and the
stage guidance is written to src/pagetypes/_stage_guidance_speckit.py, keeping its docstring.
"""
import os
import re
import sys
from pathlib import Path

if len(sys.argv) != 2:
    sys.exit(__doc__)
os.environ["SPECKIT_DIR"] = sys.argv[1]
T = str(Path(__file__).resolve().parent) + "/"
sys.path.insert(0, T)
from texts import D as RAW_D, G as RAW_G
from clean import clean
from pasta_words import adapt
from file_words import adapt_files
D = {k: clean(adapt_files("D", k, adapt("D", k, v)[0])[0], field=True) for k, v in RAW_D.items()}
G = {k: clean(adapt_files("G", k, adapt("G", k, v)[0])[0], field=False) for k, v in RAW_G.items()}
W = str(Path(__file__).resolve().parents[2]).replace("\\", "/") + "/"


def put(text, indent):
    return "\n".join((indent + l if l.strip() else "") for l in text.split("\n"))


used = set()


def fill(m):
    used.add(m.group(2))
    return put(D[m.group(2)], m.group(1))


for name in ("idea", "spec", "bug"):
    src = open(T + f"speckit_{name}.py.tmpl", encoding="utf-8").read()
    out = re.sub(r"^( *)«([\w.]+)»$", fill, src, flags=re.M)
    assert "«" not in out, name
    open(W + f"src/pagetypes/speckit_{name}.py", "w", encoding="utf-8", newline="\n").write(out)
print("unused field texts:", set(D) - used or "none")

p = W + "src/pagetypes/_stage_guidance_speckit.py"
s = open(W + "src/pagetypes/_stage_guidance.py", encoding="utf-8").read()
assert "\n# --- Spec Kit " not in s, "the Spec Kit texts belong in _stage_guidance_speckit.py"
current = open(p, encoding="utf-8").read()
SPECKIT_DOC = current[:current.index('\n"""\n') + 5]  # the module docstring, kept as written
assert SPECKIT_DOC.startswith('"""') and "SPECKIT_" not in SPECKIT_DOC, "module docstring not found"
heads = {"PREPARE": "speckit-spec, speckit-idea and speckit-bug", "INTAKE": "speckit-idea", "SPECIFY": "speckit-spec", "DRAFTING": "speckit-tasks", "ASSESS": "speckit-bug"}
out = [SPECKIT_DOC.rstrip("\n"), "",
       "",
       "# --- Spec Kit -------------------------------------------------------------------",
       "# Every text from here on is GitHub Spec Kit's own words (github/spec-kit at f201054, MIT): what its",
       "# skills, and its workflow gates where a status is a gate, say about the stage, except the note that",
       "# opens SPECKIT_PREPARE, which is pasta's. Every name carries SPECKIT_, whatever its status. Left",
       "# out are the parts a page replaces - scripts, templates, slugs, file writing, hooks and completion",
       "# reports - and the steps the field instructions already carry. Four kinds of word are pasta's: a",
       "# skill is named as the command into its status, the constitution as the speckitConstitution",
       "# workspace guidance field, go and kill as ship or close and abandon, and a Spec Kit file as the",
       "# section or field that holds it; docs/speckit-workflows.md logs each change. Otherwise only marks",
       "# and line breaks differ from spec-kit: angle brackets around a whole sentence are dropped and lines",
       "# are rewrapped. Do not reword these; refresh them from spec-kit instead.",
       ""]
order = ["PREPARE", "INTAKE", "RESEARCH", "DEFINE", "SHAPE", "DECIDE", "VERDICT_REVIEW", "CLARIFYING",
         "SPECIFY", "CLARIFY", "PLAN", "CHECKLIST", "TASKS", "ANALYZE", "IMPLEMENT", "CONVERGE", "DRAFTING",
         "ASSESS", "ASSESSMENT_REVIEW", "FIX", "TEST", "RESULT_REVIEW"]
assert set(order) == set(G)
existing = set(re.findall(r"^([A-Z_]+) = ", s, re.M))
assert not existing & {f"SPECKIT_{k}" for k in order}, existing
for k in order:
    if k in heads:
        out += ["", f"# --- {heads[k]} ".ljust(80, "-")]
    out += [f'SPECKIT_{k} = """', G[k], '"""', ""]
open(p, "w", encoding="utf-8", newline="\n").write("\n".join(out).rstrip("\n") + "\n")
print("built")
