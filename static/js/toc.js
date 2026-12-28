// Marks the table-of-contents entry of the section being read (aria-current).
(function () {
  var links = Array.prototype.slice.call(document.querySelectorAll('.post-toc a[href^="#"]'));
  if (!links.length) return;

  var items = links.map(function (a) {
    var id = decodeURIComponent(a.getAttribute('href').slice(1));
    return { link: a, heading: document.getElementById(id) };
  }).filter(function (item) { return item.heading; });

  var current = null;
  var ticking = false;

  function update() {
    ticking = false;
    var offset = window.innerHeight * 0.25;
    var active = null;
    for (var i = 0; i < items.length; i++) {
      if (items[i].heading.getBoundingClientRect().top - offset <= 0) active = items[i];
      else break;
    }
    if (active === current) return;
    if (current) current.link.removeAttribute('aria-current');
    current = active;
    if (current) current.link.setAttribute('aria-current', 'true');
  }

  window.addEventListener('scroll', function () {
    if (!ticking) { ticking = true; window.requestAnimationFrame(update); }
  }, { passive: true });
  update();
})();
