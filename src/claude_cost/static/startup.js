// Expand or collapse an MCP server's tool rows in place.
document.addEventListener("click", function (e) {
  var button = e.target.closest && e.target.closest("button.expand");
  if (!button) return;
  var open = button.getAttribute("aria-expanded") !== "true";
  button.setAttribute("aria-expanded", open ? "true" : "false");
  button.textContent = open ? "−" : "+";
  button.getAttribute("aria-controls").split(" ").forEach(function (id) {
    document.getElementById(id).hidden = !open;
  });
});
