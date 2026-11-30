"""The front page's figures for one workspace. Pure: a loaded Workspace and its disk usage in, numbers out.

Lifetime figures are what the file still holds plus what cleanup deleted (Workspace.deleted), and the
To do, In progress and Ended counts are the board view's own (board_counts), so the front page and the
workspace's board never disagree.
"""

from __future__ import annotations

from dataclasses import dataclass

from .archive_state import archive_state
from .model import Deleted, Workspace
from .render_listing import board_counts
from .serialize import page_file_bytes
from .status_category import IN_PROGRESS, TODO
from .store import DiskUsage, ended_items, tree

# Bytes of workspace file per word written, measured on the real workspaces; never shown to the reader.
BYTES_PER_WORD = 10
# Below this an estimate is mostly page skeleton rather than writing, so none is given.
MIN_ESTIMATED_WORDS = 1_000


@dataclass(frozen=True)
class WorkspaceFigures:
    """What the front page shows of one workspace that comes from its parsed file."""
    id: str
    name: str
    updated_at: str
    pages_now: int
    lifetime_pages: int
    deleted_bytes: int
    archive_bytes: int
    todo: int
    in_progress: int
    lifetime_ended: int


@dataclass(frozen=True)
class WorkspaceStats:
    """One workspace's figures with what its files take on disk and how many events its log holds."""
    figures: WorkspaceFigures
    usage: DiskUsage
    events: int

    @property
    def total_bytes(self) -> int:
        """The workspace file and its two logs; backups are never counted."""
        return self.usage.workspace_bytes + self.usage.events_bytes + self.usage.activity_bytes

    @property
    def lifetime_bytes(self) -> int:
        """The workspace file as it is plus every byte cleanup deleted from it."""
        return self.usage.workspace_bytes + self.figures.deleted_bytes


def workspace_figures(workspace: Workspace, newline: str) -> WorkspaceFigures:
    """The figures of `workspace`; a workspace not yet backfilled counts as having deleted nothing."""
    deleted = workspace.deleted or Deleted()
    live = board_counts(tree(workspace))
    state = archive_state(workspace)
    archive_bytes = sum(page_file_bytes(page, newline) for page_id, page in workspace.pages.items()
                        if not state.is_live(page_id))
    return WorkspaceFigures(
        id=workspace.id,
        name=workspace.name,
        updated_at=workspace.updated_at,
        pages_now=len(workspace.pages),
        lifetime_pages=len(workspace.pages) + deleted.pages,
        deleted_bytes=deleted.bytes,
        archive_bytes=archive_bytes,
        todo=live[TODO],
        in_progress=live[IN_PROGRESS],
        lifetime_ended=ended_items(workspace) + deleted.ended,
    )


def estimated_words(lifetime_bytes: int) -> int | None:
    """About how many words `lifetime_bytes` of workspace file hold, to two significant figures, or None
    when there is too little to estimate."""
    words = lifetime_bytes / BYTES_PER_WORD
    if words < MIN_ESTIMATED_WORDS:
        return None
    step = 10 ** max(len(str(int(words))) - 2, 0)
    return round(words / step) * step
