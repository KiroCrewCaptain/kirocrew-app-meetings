// Draws the diagrams of a Meetings sketch with the Mermaid runtime loaded before it.
// The sketch frame loads this file by URL and the exported sketch inlines it, so this
// is the only copy (ui/src/lib/sketchSrcdoc.ts says why each setting is as it is).
// It reads nothing but the diagram blocks. Without Mermaid it does nothing, and the
// diagram's source stays on screen.
(function(){
  var m = window.mermaid;
  if (!m) return;
  function promote(){
    var nodes = document.querySelectorAll('code.language-mermaid, code.mermaid, pre.mermaid > code');
    for (var i = 0; i < nodes.length; i++){
      var code = nodes[i];
      var host = code.closest('pre') || code;
      var div = document.createElement('div');
      div.className = 'mermaid';
      div.textContent = code.textContent || '';
      if (host.parentNode) host.parentNode.replaceChild(div, host);
    }
  }
  function start(){
    try { promote(); } catch (e) {}
    try {
      m.initialize({
        startOnLoad: false,
        securityLevel: 'strict',
        suppressErrorRendering: true,
        fontFamily: 'inherit',
        theme: 'default'
      });
    } catch (e) {}
    try { m.run({ querySelector: '.mermaid', suppressErrors: true }); } catch (e) {}
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
