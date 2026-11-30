// The front page's one clock: every panel's last tile and the totals' last tile show the same face. A
// figure is never switched while a panel is hovered or focused, and leaving one restarts the full 5 s.
// An in-place update never runs this again, and it leaves the body's data-rot alone.
(function () {
  var face = 0, waited = 0, STEP = 100, EVERY = 5000;
  setInterval(function () {
    if (document.querySelector("a.st-panel:hover, a.st-panel:focus-within")) {
      waited = 0;
      return;
    }
    waited += STEP;
    if (waited < EVERY) return;
    waited = 0;
    face = (face + 1) % 2;
    document.body.setAttribute("data-rot", String(face));
  }, STEP);

  // The prompt is a template: the typed project name takes the place of its placeholder.
  document.addEventListener("input", function (event) {
    if (event.target.id !== "st-project") return;
    var prompt = document.getElementById("st-prompt");
    var name = event.target.value.trim();
    prompt.value = prompt.defaultValue.split("<project name>").join(name || "<project name>");
  });

  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("[data-copy]");
    if (!button) return;
    var text = document.getElementById(button.dataset.copy).value;
    function failed() { button.textContent = "Select the text and copy it"; }
    try {
      navigator.clipboard.writeText(text).then(function () { button.textContent = "Copied"; }, failed);
    } catch (error) {
      failed();
    }
  });
})();
