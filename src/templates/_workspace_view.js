// Flip the workspace page between its rows and its board. The server sends both; a class on the root
// element picks the one shown, so an in-place update, which never touches the root, keeps the choice.
// The choice is kept in localStorage; with none stored, no storage or no script, rows show.
function initWorkspaceView() {
  const root = document.documentElement;
  const storageKey = "workspace-view";
  const show = function (view) {
    root.classList.toggle("workspace-view-board", view === "board");
  };
  let stored = null;
  try {
    stored = localStorage.getItem(storageKey);
  } catch (error) {}
  root.classList.add("workspace-views");
  show(stored === "board" ? "board" : "rows");
  // Delegated to the document, so the listener outlives a morph of the switch link.
  document.addEventListener("click", function (event) {
    const link = event.target instanceof Element ? event.target.closest("#view-switch") : null;
    if (!link) {
      return;
    }
    event.preventDefault();
    const view = root.classList.contains("workspace-view-board") ? "rows" : "board";
    show(view);
    try {
      localStorage.setItem(storageKey, view);
    } catch (error) {}
  });
}

if (!window.__workspace_view_loaded) {
  window.__workspace_view_loaded = true;
  initWorkspaceView();
}
