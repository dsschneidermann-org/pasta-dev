// Posts the workspace listing's Archive, Restore and Keep buttons and the archive banner's Set whole
// archive to delete with fetch, so the listing stays where it is and the in-place update that every
// change sends shows the result. The form's own post, which loads the listing again, is the fallback,
// as on the page view (_page_actions.js). Delegated to the document, so it outlives a morph.
function initListingActions() {
  document.addEventListener("submit", async function (event) {
    const form = event.target instanceof HTMLFormElement ? event.target.closest(".row-action, #delete-all-form") : null;
    if (!form) {
      return;
    }
    if (form.id === "delete-all-form") {
      const count = form.querySelectorAll('input[name="ids"]').length;
      const entries = count === 1 ? "1 archive entry" : count + " archive entries";
      if (!window.confirm("Set " + entries + " to delete? Kept entries are left out. Nothing is deleted now: " +
                          "each waits out the grace period of about five days, and Keep or Restore calls it off.")) {
        event.preventDefault();
        return;
      }
    }
    event.preventDefault();
    const action = form.action;
    let accepted = false;
    // Without the socket no update would arrive to show the change.
    if (window.__ws_reloader_open) {
      try {
        // Following the redirect would render the listing once more, for an answer nobody reads.
        const response = await fetch(action, {
          method: "POST",
          body: new URLSearchParams(new FormData(form)),
          redirect: "manual",
        });
        accepted = response.type === "opaqueredirect";
      } catch (error) {
        console.error("Posting the listing action failed, posting the form instead.", error);
      }
    }
    if (!accepted) {
      // The post lands on the listing or on the server's error. An update may have changed the form's action since.
      form.action = action;
      form.submit();
    }
  });
}

if (!window.__listing_actions_loaded) {
  window.__listing_actions_loaded = true;
  initListingActions();
}
