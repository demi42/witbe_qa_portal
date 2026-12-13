/* Check of a triage answer: the comment is needed when the chosen group is not triage's. The server checks it too. */
document.querySelectorAll(".ck").forEach(function (box) {
  var text = box.querySelector("textarea");
  function need() {
    var on = box.querySelector("input[name=group]:checked");
    text.required = !box.dataset.ai || !!on && on.value !== box.dataset.ai;
  }
  box.addEventListener("change", need);
  need();
});
