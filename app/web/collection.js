"use strict";

function createObserverCollection() {
  const nav = byId("observer-nav");
  const panel = byId("observer-collection");
  const grid = byId("collection-grid");
  const query = byId("collection-query");
  const group = byId("collection-group");
  const status = byId("collection-status");
  const pages = byId("collection-pages");
  const retry = byId("collection-retry");
  let view, offset, request, timer;

  function element(tag, text, className) {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function duration(seconds) {
    if (seconds < 60) return Number(seconds.toFixed(3)) + " sec";
    if (seconds < 3600) return Number((seconds / 60).toFixed(1)) + " min";
    return Number((seconds / 3600).toFixed(2)) + " h";
  }

  function card(row) {
    const article = element("article", "", "hosted-schedule-block");
    const header = element("div", "", "collection-heading");
    const title = element("div", "");
    title.append(element("h2", row.object));
    if (row.common_name && row.common_name !== row.object) title.append(element("strong", row.common_name));
    header.append(title, buildTargetIllustrationSvg(row));
    article.append(header);
    const description = [row.object_type, row.constellation,
      row.fit == null ? "" : row.fit ? "Fits one frame" : "Larger than one frame"].filter(Boolean);
    if (description.length) article.append(element("p", description.join(" · ")));
    const seconds = row.total_integration_seconds;
    const goal = row.goal_hours * 3600;
    if (row.session_count && seconds != null) {
      const progress = element("progress", "");
      progress.max = goal;
      progress.value = Math.min(seconds, goal);
      progress.setAttribute("aria-label", row.object + " imaging progress");
      article.append(element("strong", duration(seconds) + " / " + row.goal_hours + " h"), progress,
        element("span", seconds >= goal ? "Goal reached" : duration(goal - seconds) + " remaining", "collection-state"));
    } else {
      article.append(element("span", "No recorded time · " + row.goal_hours + " h goal"));
    }
    const details = element("details", "");
    details.append(element("summary", row.session_count ? row.session_count +
      (row.session_count === 1 ? " session" : " sessions") + " · Target details" : "Target details"));
    if (row.stack_count) details.append(element("p", "Includes " + duration(row.stack_seconds) +
      " from " + row.stack_count + (row.stack_count === 1 ? " stacked image" : " stacked images")));
    const excluded = row.legacy_record_count - (row.stack_count || 0);
    if (excluded > 0) details.append(element("p", excluded +
      (excluded === 1 ? " record excluded" : " records excluded") + " to avoid unconfirmed or duplicate time."));
    for (const filter of row.filters) {
      details.append(element("p", filter.filter + " · " + filter.captured_frames + " frames · " + duration(filter.captured_seconds)));
    }
    if (row.aliases.length) details.append(element("p", "Also known as " + row.aliases.join(", ")));
    if (row.ra) details.append(element("p", "RA " + row.ra + " · Dec " + row.dec));
    if (row.extent != null) details.append(element("p", "Angular size " + row.extent + "′"));
    if (row.magnitude != null) details.append(element("p", "Visual magnitude " + row.magnitude));
    if (details.children.length > 1) article.append(details);
    return article;
  }

  function cancel() {
    clearTimeout(timer);
    request?.abort();
    grid.replaceChildren();
    pages.hidden = retry.hidden = true;
    status.textContent = "";
  }

  async function load(start = 0) {
    cancel();
    const controller = request = new AbortController();
    const params = new URLSearchParams({view, offset: start, q: query.value.trim(),
      group: group.value, rig: hostedObservatory?.rig_profile_key || ""});
    status.textContent = "Loading targets…";
    try {
      const response = await apiFetch("/capture-history/collection?" + params, {
        signal: controller.signal, cache: "no-store",
      });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (controller.signal.aborted) return;
      offset = start;
      const end = start + data.items.length;
      grid.replaceChildren(...data.items.map(card));
      status.textContent = data.total ? (start + 1) + "–" + end + " of " + data.total.toLocaleString() + " targets"
        : query.value || group.value !== "all" ? "No matches. Try a different name or group." : "No captures yet.";
      if (view === "portfolio") byId("collection-label").textContent =
        (data.sessions - (data.stacks || 0)) + " raw sessions · " +
        (data.stacks ? data.stacks + " stacks · " : "") + duration(data.seconds) + " total";
      pages.hidden = !start && end >= data.total;
      byId("collection-prev").disabled = !start;
      byId("collection-next").disabled = end >= data.total;
    } catch {
      if (controller.signal.aborted) return;
      status.textContent = "Couldn’t load targets. Check your connection and try again.";
      retry.hidden = false;
    }
  }

  function hide() {
    cancel();
    panel.hidden = nav.hidden = true;
    query.value = "";
    group.value = "all";
    document.body.classList.remove("viewing-collection");
  }

  function show(path) {
    hide();
    nav.hidden = false;
    const current = [...nav.querySelectorAll("a")].find(link => link.pathname === path);
    for (const link of nav.querySelectorAll("a")) {
      if (link === current) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    const tonight = path === "/operator";
    byId("hosted-tonight-panel").hidden = !tonight;
    document.body.classList.toggle("viewing-collection", !tonight);
    if (tonight) {
      alignHostedNavigation();
      return;
    }
    view = path.split("/").pop();
    panel.hidden = false;
    const label = current.textContent;
    document.title = "Project Polaris — " + label;
    const skip = document.querySelector(".skip-link");
    skip.href = "#collection-title";
    skip.textContent = "Skip to " + label;
    byId("collection-title").textContent = label;
    byId("collection-label").textContent = view === "portfolio" ? "My captures" : "Deep sky";
    group.querySelector('[value="mine"]').hidden = view === "portfolio";
    group.querySelector('[value="other"]').hidden = view === "catalogue";
    load();
  }

  function navigate(path) {
    if (path === "/operator" && !latestHostedTonightData) loadHostedTonight();
    else show(path);
    window.scrollTo(0, 0);
  }
  nav.addEventListener("click", event => {
    const link = event.target.closest("a");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (link.pathname !== location.pathname) history.pushState({}, "", link.pathname);
    navigate(link.pathname);
  });
  window.addEventListener("popstate", () => {
    if (!nav.hidden && [...nav.querySelectorAll("a")].some(link => link.pathname === location.pathname)) navigate(location.pathname);
  });
  query.addEventListener("input", () => {
    cancel();
    timer = setTimeout(() => load(), 250);
  });
  group.addEventListener("change", () => load());
  retry.addEventListener("click", () => load());
  for (const [id, delta] of [["collection-prev", -24], ["collection-next", 24]]) {
    byId(id).addEventListener("click", () => {
      load(offset + delta);
      window.scrollTo(0, 0);
      byId("collection-title").focus({preventScroll:true});
    });
  }
  return {hide, show};
}
