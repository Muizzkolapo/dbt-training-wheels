/*
  The Copy button of a your-turn command block. It copies the text of the
  <pre> in the same block, exactly as shown. The tool never runs the command:
  the person pastes it into a terminal. The button label stays the copy text.
*/
(function () {
  "use strict";
  var buttons = document.querySelectorAll("[data-copy-button]");
  Array.prototype.forEach.call(buttons, function (button) {
    button.addEventListener("click", function () {
      var block = button.closest("[data-command]");
      var pre = block ? block.querySelector("pre") : null;
      if (pre && navigator.clipboard) {
        navigator.clipboard.writeText(pre.textContent);
      }
    });
  });
})();
