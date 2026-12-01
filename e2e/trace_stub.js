(function () {
  const debug = new URLSearchParams(location.search).get("debug");
  const on = ["1", "true", "yes", "on"].indexOf(String(debug || "").toLowerCase()) !== -1;
  if (on && !document.getElementById("debug-toggle")) {
    const button = document.createElement("button");
    button.id = "debug-toggle";
    button.type = "button";
    button.setAttribute("aria-label", "Toggle Zeus Tracer");
    button.style.position = "fixed";
    button.style.left = "12px";
    button.style.bottom = "12px";
    document.body.appendChild(button);
  }
  window.appendTraceCard = function (query) {
    const card = document.createElement("aside");
    card.className = "trace-card";
    card.textContent = String(query || "");
    document.body.appendChild(card);
  };
  window.openDebugPanel = function () {
    document.body.dataset.debugPanel = "open";
  };
})();
