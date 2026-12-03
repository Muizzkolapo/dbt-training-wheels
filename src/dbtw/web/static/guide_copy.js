/*
  The Copy button of a your-turn block. It copies the text of the <pre> in the
  same block, exactly as shown. The tool never runs the command: the person
  pastes it into a terminal.

  When the browser has no clipboard (an insecure context, an old browser) or
  refuses the copy, the block shows its hidden `turn.copy.failed` text. The
  script writes no text of its own.
*/
(function () {
  "use strict";
  function failed(block) {
    var said = block.querySelector("[data-copy-failed]");
    if (said) {
      said.hidden = false;
    }
  }
  var buttons = document.querySelectorAll("[data-copy-button]");
  Array.prototype.forEach.call(buttons, function (button) {
    button.addEventListener("click", function () {
      var block = button.closest("[data-command]");
      var pre = block.querySelector("pre");
      if (!navigator.clipboard || !navigator.clipboard.writeText) {
        failed(block);
        return;
      }
      navigator.clipboard.writeText(pre.textContent).catch(function () {
        failed(block);
      });
    });
  });
})();
