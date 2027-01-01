// Draws the launchpad from the data in the page, then asks for it again every
// few seconds while the page is in view. Names of torrents and files come from
// strangers, so everything goes in as text, never as HTML.
"use strict";
{
  const url = document.currentScript.dataset.url;
  const $ = (id) => document.getElementById(id);
  const ICONS = {
    qbittorrent: ["#2f67ba", "M23 11v17M15 21l8 8 8-8M12 35h22"],
    filebrowser: ["#c4622d", "M10 33V14h9l4 4h13v15Z"],
    jackett: ["#8b3f7a", "M28.5 20a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0M27 27l8 8"],
    flaresolverr: ["#1f7f8c", "M23 10 34 14v9c0 7-5 11-11 13-6-2-11-6-11-13v-9ZM18 23l4 4 7-8"],
  };

  const el = (tag, props, ...children) => {
    const node = document.createElement(tag);
    Object.assign(node, props);
    node.append(...children.filter((c) => c != null));
    return node;
  };
  const icon = (id) => {
    const [color, path] = ICONS[id];
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 46 46");
    svg.setAttribute("aria-hidden", "true");
    for (const [tag, set] of [
      ["rect", { width: 46, height: 46, fill: color }],
      ["path", { d: path, fill: "none", stroke: "#fff", "stroke-width": 3.4, "stroke-linecap": "round", "stroke-linejoin": "round" }],
    ]) {
      const shape = document.createElementNS(svg.namespaceURI, tag);
      for (const [name, value] of Object.entries(set)) shape.setAttribute(name, value);
      svg.append(shape);
    }
    return svg;
  };
  const bar = (parts, full) => el("div", { className: full ? "bar full" : "bar" },
    ...parts.map(([percent, name]) => {
      const part = el("i", { className: name });
      part.style.width = `${percent}%`;
      return part;
    }));
  const when = (seconds) => {
    const then = new Date(seconds * 1000), now = new Date();
    const midnight = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
    const days = Math.round((midnight(now) - midnight(then)) / 86400000);
    if (days === 0) return `today, ${then.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
    if (days === 1) return "yesterday";
    return then.toLocaleDateString([], { month: "short", day: "numeric", year: then.getFullYear() === now.getFullYear() ? undefined : "numeric" });
  };

  const tile = (app, data) => {
    const node = el(app.url ? "a" : "div", { className: `tile ${app.id}` },
      icon(app.id), el("strong", { textContent: app.name }), el("small", { textContent: app.what }));
    if (app.url) node.href = app.url;
    if (app.id === "qbittorrent" && data.live) {
      node.append(el("div", { className: "live" }, ...data.live.map(([value, label]) =>
        el("span", {}, el("b", { textContent: value }), label))));
    }
    if (app.id === "qbittorrent" && data.problem) node.append(el("p", { className: "problem", textContent: data.problem }));
    if (app.id === "filebrowser") {
      node.append(el("div", { className: "space" }, ...data.disks.map((disk, i) => el("div", {},
        el("b", { textContent: disk.free }),
        el("span", { textContent: disk.name ? `${disk.name}: ${disk.used}` : disk.used }),
        bar([[disk.downloads, ""], [disk.other, "rest"]], disk.full),
        i === 0 && data.library ? el("span", { className: disk.downloads ? "library" : "", textContent: data.library }) : null))));
    }
    node.append(el("span", { className: `state ${app.tone}` }, el("span", { className: "dot" }), app.text));
    return node;
  };

  const lists = (data) => {
    const jobs = $("jobs"), newest = $("newest");
    jobs.hidden = data.active == null;
    if (jobs.hidden) {
      jobs.replaceChildren();
    } else if (data.jobs) {
      const more = data.active - data.jobs.length;
      jobs.replaceChildren(el("h2", { textContent: "Downloading now" }),
        data.jobs.length ? el("ul", {}, ...data.jobs.map((job) => el("li", {},
          el("b", { textContent: job.name }), el("span", { textContent: `${job.percent}%, ${job.note}` }),
          bar([[job.percent, ""]])))) : el("p", { textContent: "Nothing at the moment." }),
        ...(more > 0 ? [el("p", { textContent: `and ${more} more` })] : []));
    } else {
      const count = data.active === 1 ? "1 download in progress." : `${data.active || "No"} downloads in progress.`;
      jobs.replaceChildren(el("p", {}, el("b", { textContent: count }),
        data.active ? " Sign in to see their names and your newest files." : " Sign in to see your newest files."));
    }
    newest.hidden = !data.newest?.length;
    if (!newest.hidden) {
      newest.replaceChildren(el("h2", { textContent: "Newest files" }), el("ul", {}, ...data.newest.map((file) => {
        const name = el(file.url ? "a" : "b", { textContent: file.name });
        if (file.url) name.href = file.url;
        return el("li", {}, name, el("span", { textContent: `${file.size}, ${when(file.time)}` }));
      })));
    }
    $("lists").classList.toggle("two", !jobs.hidden && !newest.hidden);
  };

  let shown = "";
  const draw = (data) => {
    const now = JSON.stringify(data);
    if (now === shown) return;
    shown = now;
    const at = document.activeElement?.href;    // keep the keyboard's place
    $("vpn").className = data.vpn.tone;
    $("vpn").replaceChildren(el("span", { className: "dot" }), data.vpn.text);
    $("hint").textContent = data.hint;
    $("tiles").replaceChildren(...data.apps.map((app) => tile(app, data)));
    lists(data);
    if (at) [...document.querySelectorAll("#tiles a, #newest a")].find((a) => a.href === at)?.focus();
  };

  const ask = async () => {
    if (document.hidden) return;
    try {
      const reply = await fetch(url);
      if (!reply.ok) throw new Error(reply.status);
      draw(await reply.json());
    } catch {
      draw({ ...JSON.parse(shown), vpn: { tone: "wait", text: "The launchpad doesn't answer" },
        hint: "What you see below is from before. It may be restarting for an update.", live: null });
    }
  };
  draw(JSON.parse($("data").textContent));
  setTimeout(async function next() { await ask(); setTimeout(next, 5000); }, 1500);
  document.addEventListener("visibilitychange", ask);
}
