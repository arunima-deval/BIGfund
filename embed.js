/* BIG fund dashboard loader. Squarespace Code Block:
   <script src="https://arunima-deval.github.io/BIGfund/embed.js"></script>
   Pulls the latest dashboard from GitHub Pages, so design and data updates show up without re-pasting. */
(function () {
  var me = document.currentScript;
  if (!me) return;
  var base = me.src.replace(/embed\.js.*$/, '');
  var host = document.createElement('div');
  me.parentNode.insertBefore(host, me);
  fetch(base + 'dashboard.html', { cache: 'no-store' })
    .then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); })
    .then(function (html) {
      host.innerHTML = html;
      // scripts added via innerHTML don't run; re-create them so they do
      [].forEach.call(host.querySelectorAll('script'), function (old) {
        var s = document.createElement('script');
        s.textContent = old.textContent;
        old.parentNode.replaceChild(s, old);
      });
    })
    .catch(function () {
      host.innerHTML = '<p style="font-family:Garamond,serif;color:#898781">Fund dashboard is temporarily unavailable.</p>';
    });
})();
