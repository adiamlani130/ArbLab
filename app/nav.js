// One navigation bar for every page. To add or rename a page, change PAGES here.
(function () {
  // Five pages, in the order a newcomer needs them. Older pages (zoo, strategy search, forward test, case studies,
  // vs stocks) still work at their old links and are reached from Results and Hedging.
  const PAGES = [
    { href: "index.html", label: "Home" },
    { href: "arb.html", label: "Arbitrage" },
    { href: "sports.html", label: "Builder" },
    { href: "strategies.html", label: "Hedging" },
    { href: "results.html", label: "Results" },
  ];
  const ALIAS = { "zoo.html": "results.html", "findings.html": "results.html", "forward.html": "results.html",
                  "research.html": "results.html", "stocks.html": "strategies.html" };
  const page = (location.pathname.split("/").pop() || "index.html").toLowerCase(), here = ALIAS[page] || page;
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const links = PAGES.map((p) => p.group ? `<span class="navgroup">${esc(p.group)}</span>`
    : `<a href="${p.href}"${p.href === here ? ' aria-current="page"' : ""}>${esc(p.label)}</a>`).join("");
  const bar = document.createElement("header");
  bar.className = "sitebar";
  bar.innerHTML = `<div class="sitebar-in"><a class="brand" href="index.html"><span class="brandmark" aria-hidden="true"></span>ArbLab</a>
    <nav class="sitenav" aria-label="Site">${links}</nav>
    <a class="gh" href="https://github.com/adiamlani130/ArbLab" target="_blank" rel="noopener">GitHub ↗</a></div>`;
  document.body.prepend(bar);
  document.querySelectorAll("nav.pages").forEach((n) => n.remove());     // old per-page link rows
})();
