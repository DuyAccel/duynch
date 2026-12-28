// Adds a copy button to every code block. Labels come from <body data-copy / data-copied>.
document.addEventListener('DOMContentLoaded', function () {
  var label = document.body.dataset.copy || 'Copy';
  var done = document.body.dataset.copied || 'Copied';
  var blocks = document.querySelectorAll('.highlight, pre:not(.highlight pre)');

  blocks.forEach(function (block) {
    if (block.querySelector('.copy-btn')) return;

    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'copy-btn';
    button.textContent = label;

    button.addEventListener('click', function () {
      // With line numbers, the code is in the last cell of the table.
      var cell = block.querySelector('.lntable .lntd:last-child');
      var code = cell || block.querySelector('code') || block;
      navigator.clipboard.writeText(code.innerText.replace(/\n$/, '')).then(function () {
        button.textContent = done;
        button.classList.add('copied');
        setTimeout(function () {
          button.textContent = label;
          button.classList.remove('copied');
        }, 2000);
      }).catch(function (err) {
        console.error('Copy failed:', err);
      });
    });

    block.style.position = 'relative';
    block.appendChild(button);
  });
});
