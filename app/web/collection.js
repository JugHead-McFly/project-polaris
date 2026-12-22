"use strict";

function createLocationsView() {
  const list = byId("location-list");
  const form = byId("location-form");
  const submit = form.querySelector('[type="submit"]');
  let sites = [], editing = null, generation = 0;

  function close() {
    generation++;
    form.reset();
    editing = null;
    form.hidden = true;
    submit.disabled = false;
    byId("location-message").textContent = "";
  }

  function edit(site) {
    close();
    editing = site;
    byId("location-heading").textContent = site ? "Edit location" : "Add location";
    for (const input of form.querySelectorAll("input")) {
      input.value = site?.[input.name] ?? (input.name === "timezone_name" ? sites[0]?.timezone_name || "" : "");
    }
    form.hidden = false;
    form.elements.namedItem("name").focus();
  }

  function explore(site) {
    const sky = byId("hosted-site-tools").querySelector("[data-sky-view]");
    const fields = {lat: site.latitude, lon: site.longitude, height: site.elevation_m ?? 0, zone: site.timezone_name};
    const changed = Object.entries(fields).some(([key, value]) => sky.querySelector("[data-" + key + "]").value !== String(value));
    if (changed && sky.querySelector("[data-lat]").value &&
        !window.confirm("Switch sites and clear the temporary sky sketch? Export it first to keep it.")) return;
    if (changed) {
      for (const [key, value] of Object.entries(fields)) sky.querySelector("[data-" + key + "]").value = value;
      sky.querySelector("[data-lat]").dispatchEvent(new Event("input"));
    }
    sky.querySelector("details").open = true;
    if (!sky.querySelector("[data-time]").value) sky.querySelector("[data-now]").click();
    sky.querySelector("summary").focus();
    sky.scrollIntoView({block: "start"});
  }

  function render() {
    list.replaceChildren();
    sites.forEach((site, index) => {
      const card = document.createElement("article");
      card.className = "panel";
      const add = (tag, text, style = "") => {
        const node = document.createElement(tag);
        node.textContent = text;
        node.className = style;
        card.append(node);
        return node;
      };
      add("p", index ? "Saved location" : "Observing home \u00b7 Used for Tonight", "eyebrow");
      add("h2", site.name);
      add("p", [site.latitude + "\u00b0, " + site.longitude + "\u00b0", site.timezone_name,
        site.elevation_m != null && site.elevation_m + " m", site.bortle_class && "Bortle " + site.bortle_class
      ].filter(Boolean).join(" \u00b7 "));
      add("button", "View sky", "account-button").onclick = () => explore(site);
      add("button", index ? "Edit location" : "Edit home", "account-button").onclick = () => {
        if (index) return edit(site);
        byId("hosted-edit-home-button").click();
        window.scrollTo(0, 0);
      };
      list.append(card);
    });
  }

  byId("location-add").onclick = () => edit(null);
  byId("location-cancel").onclick = close;
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !sites.length || editing === sites[0]) return;
    const stamp = generation;
    const payload = {};
    for (const input of form.querySelectorAll("input")) {
      payload[input.name] = input.type === "number" ? (input.value ? input.valueAsNumber : null) : input.value.trim();
    }
    submit.disabled = true;
    try {
      const result = await apiFetch(editing ? "/observatories/" + encodeURIComponent(editing.id) : "/observatories", {
        method: editing ? "PATCH" : "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
      });
      if (!result.ok) throw Error();
      const saved = await result.json();
      if (stamp !== generation) return;
      if (editing) sites[sites.indexOf(editing)] = saved;
      else sites.push(saved);
      close();
      render();
    } catch {
      if (stamp === generation) {
        submit.disabled = false;
        byId("location-message").textContent = "Save unconfirmed. Check the coordinates and time zone, then reload before retrying.";
      }
    }
  });
  return {
    setSites(values) { close(); sites = [...values]; render(); },
    updateHome(site) { sites[0] = site; render(); }
  };
}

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
    if (view === "portfolio") addFinished(article, row.object);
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

  const night = byId("session-night");
  const kind = byId("session-kind");
  const filter = byId("session-filter");
  const dateLabel = date => new Date(date + "T12:00:00").toLocaleDateString("en-US",
    {month:"short", day:"numeric", year:"numeric"});
  let sessions;

  function sessionCard(row) {
    const target = sessions.targets[row.object];
    const article = element("article", "", "hosted-schedule-block");
    const heading = element("div", "", "collection-heading");
    const title = element("div", "");
    title.append(element("h3", row.object));
    if (target.common_name && target.common_name !== row.object) title.append(element("strong", target.common_name));
    heading.append(title, buildTargetIllustrationSvg(target));
    const hour = Number(row.start.slice(11, 13));
    const time = (hour % 12 || 12) + row.start.slice(13, 16) + (hour < 12 ? " AM" : " PM");
    article.append(element("p", dateLabel(row.start.slice(0, 10)) + " \u00b7 " + time), heading,
      element("strong", duration(row.seconds) + " integration", "collection-state"));
    addFinished(article, row.object);
    if (row.kind === "stack") {
      article.append(element("p", "Reviewed FITS stack"));
    } else {
      article.append(element("p", row.frames.toLocaleString() + " frames \u00b7 " + row.filter));
      if (row.camera) article.append(element("p", [row.camera === "TELE" ? "Telephoto" : "Wide",
        Number(row.exposure) + " sec", "Gain " + row.gain].join(" \u00b7 ")));
    }
    return article;
  }

  function renderSessions(start = 0) {
    if (!sessions) return;
    const key = value => value.toLowerCase().replace(/[\s-]/g, "");
    const search = key(query.value);
    const rows = sessions.items.filter(row => {
      if (night.value && night.value !== row.night || kind.value && kind.value !== row.kind ||
          filter.value && filter.value !== row.filter) return false;
      const target = sessions.targets[row.object];
      return !search || [row.object, target.common_name, ...target.aliases].some(name => name && key(name).includes(search));
    });
    const nights = new Set(rows.map(row => row.night)).size;
    const seconds = rows.reduce((sum, row) => sum + row.seconds, 0);
    byId("collection-label").textContent = nights + (nights === 1 ? " night" : " nights") +
      " \u00b7 " + rows.length + (rows.length === 1 ? " capture" : " captures") + " \u00b7 " + duration(seconds);
    offset = start;
    const end = Math.min(start + 24, rows.length);
    grid.replaceChildren();
    let previousNight;
    for (const row of rows.slice(start, end)) {
      if (row.night !== previousNight) {
        grid.append(element("h2", "Night of " + dateLabel(row.night), "eyebrow session-heading"));
        previousNight = row.night;
      }
      grid.append(sessionCard(row));
    }
    status.textContent = rows.length ? (start + 1) + "\u2013" + end + " of " + rows.length +
      " \u00b7 Newest first \u00b7 Arizona time" : sessions.items.length ?
      "No matches. Try a different target, night or filter." : "No captures yet.";
    pages.hidden = !start && end >= rows.length;
    byId("collection-prev").disabled = !start;
    byId("collection-next").disabled = end >= rows.length;
  }

  const assessment = byId("assessment-filter");
  let finished = new Set();
  const images = new Map();
  const viewer = byId("finished-viewer");
  const fullImage = byId("finished-image");
  byId("finished-close").addEventListener("click", () => viewer.close());
  viewer.addEventListener("close", () => fullImage.removeAttribute("src"));

  async function loadImage(name, signal) {
    const response = await apiFetch("/capture-history/finished/" + encodeURIComponent(name),
      {signal, cache:"no-store"});
    if (!response.ok || response.headers.get("content-type") !== "image/jpeg") throw new Error();
    const blob = await response.blob();
    if (signal.aborted) throw new Error();
    return URL.createObjectURL(blob);
  }

  function addFinished(article, name) {
    if (!finished.has(name)) return;
    const button = element("button", "", "finished-thumb");
    button.type = "button";
    button.setAttribute("aria-label", "View " + name + " finished image");
    const thumb = element("img", "");
    thumb.alt = "";
    button.append(thumb, element("span", "View finished image"));
    article.append(button);
    button.disabled = true;
    const signal = request.signal;
    if (!images.has(name)) images.set(name, loadImage(name, signal));
    images.get(name).then(url => {
      if (signal.aborted) return;
      thumb.src = url;
      button.disabled = false;
      button.addEventListener("click", () => {
        byId("finished-title").textContent = name + " · Finished image";
        fullImage.alt = name + " finished image";
        fullImage.src = url;
        viewer.showModal();
      });
    }).catch(() => {
      if (!signal.aborted) {
        images.delete(name);
        button.replaceWith(element("p", "Preview unavailable. Reload to retry."));
      }
    });
  }

  function qualityCard({target, stacks, scored}) {
    const article = element("article", "", "hosted-schedule-block stack-card");
    const header = element("div", "", "collection-heading");
    const title = element("div", "");
    title.append(element("h2", target.object));
    if (target.common_name && target.common_name !== target.object) title.append(element("strong", target.common_name));
    header.append(title, buildTargetIllustrationSvg(target));
    article.append(header);
    if (scored.length) {
      const latest = scored[0];
      const score = latest.quality.quality_score;
      const best = Math.max(...scored.map(s => s.quality.quality_score));
      article.append(element("strong", score + " / 100 \u00b7 " + qualityInterpretation(score)),
        element("p", "Last scored " + dateLabel(latest.night) + " \u00b7 " + duration(latest.seconds) +
          (scored.length > 1 ? " \u00b7 Best " + best + "/100" : "")));
      const progress = element("progress", "");
      progress.max = 100;
      progress.value = score;
      progress.setAttribute("aria-label", target.object + " latest stack quality");
      article.append(progress);
    } else {
      article.append(element("strong", "Not scored"),
        element("p", stacks[0]?.quality?.advice || (stacks.length ?
          "Stack measurements unavailable." : "No analyzed stack is linked to this target.")));
    }
    for (const stack of stacks) {
      const c = stack.quality;
      if (!c || c.quality_score == null && !scored.length) continue;
      const details = element("details", "");
      details.append(element("summary", dateLabel(stack.night) + " \u00b7 " +
        (c.quality_score == null ? "Not scored" : c.quality_score + "/100 \u00b7 Score details")));
      details.append(element("p", c.advice));
      if (c.quality_score != null) {
        details.append(element("p", c.star_sample_count + " stars \u00b7 " + c.confidence + " confidence"));
        const components = element("div", "", "quality-component-grid");
        appendStackComponents(components, c);
        details.append(components);
      }
      article.append(details);
    }
    addFinished(article, target.object);
    return article;
  }

  function renderQuality(start = 0) {
    if (!sessions) return;
    const key = value => value.toLowerCase().replace(/[\s-]/g, "");
    const search = key(query.value);
    const targets = new Map(Object.values(sessions.targets).map(target =>
      [target.object, {target, stacks:[], scored:[]}]));
    for (const row of sessions.items) {
      if (row.kind !== "stack") continue;
      const item = targets.get(row.object);
      item.stacks.push(row);
      if (row.quality?.quality_score != null) item.scored.push(row);
    }
    const rows = [...targets.values()].filter(({target, scored}) =>
      (!assessment.value || assessment.value === (scored.length ? "scored" : "pending")) &&
      (!search || [target.object, target.common_name, ...target.aliases].some(n => n && key(n).includes(search))));
    rows.sort((a,b) => (b.scored[0]?.start || "").localeCompare(a.scored[0]?.start || ""));
    const count = rows.reduce((sum, r) => sum + r.scored.length, 0);
    byId("collection-label").textContent = count + (count === 1 ? " scored stack" : " scored stacks") + " \u00b7 Quality v2";
    offset = start;
    const end = Math.min(start + 24, rows.length);
    grid.replaceChildren(...rows.slice(start, end).map(qualityCard));
    status.textContent = rows.length ? (start + 1) + "\u2013" + end + " of " + rows.length + " targets" :
      targets.size ? "No matches. Try another target or assessment." : "No captures yet.";
    pages.hidden = !start && end >= rows.length;
    byId("collection-prev").disabled = !start;
    byId("collection-next").disabled = end >= rows.length;
  }

  function cancel() {
    clearTimeout(timer);
    request?.abort();
    if (viewer.open) viewer.close();
    fullImage.removeAttribute("src");
    finished.clear();
    for (const pending of images.values()) pending.then(url => URL.revokeObjectURL(url)).catch(() => {});
    images.clear();
    grid.replaceChildren();
    pages.hidden = retry.hidden = true;
    status.textContent = "";
  }

  async function load(start = 0) {
    if (view === "quality" && sessions) return renderQuality(start);
    if (view === "history" && sessions) return renderSessions(start);
    cancel();
    const controller = request = new AbortController();
    const params = new URLSearchParams({view, offset: start, q: query.value.trim(),
      group: group.value, rig: hostedObservatory?.rig_profile_key || ""});
    status.textContent = view === "history" ? "Loading captures..." : "Loading targets...";
    try {
      const url = view === "history" ? "/capture-history/sessions" :
        view === "quality" ? "/capture-history/quality" : "/capture-history/collection?" + params;
      const options = {signal: controller.signal, cache: "no-store"};
      const [response, names] = await Promise.all([
        apiFetch(url, options),
        view === "catalogue" ? [] : apiFetch("/capture-history/finished", options)
          .then(r => r.ok ? r.json() : []).catch(() => []),
      ]);
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (controller.signal.aborted) return;
      finished = new Set(Array.isArray(names) ? names : []);
      if (view === "quality") {
        sessions = data;
        return renderQuality();
      }
      if (view === "history") {
        sessions = data;
        const nights = new Set(data.items.map(row => row.night));
        night.replaceChildren(new Option("All nights", ""), ...Array.from(nights, d => new Option(dateLabel(d), d)));
        const filters = new Set(data.items.map(row => row.filter).filter(Boolean));
        filter.replaceChildren(new Option("All filters", ""), ...Array.from(filters, f => new Option(f, f)));
        return renderSessions();
      }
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
    sessions = null;
    assessment.value = "";
    night.replaceChildren();
    filter.replaceChildren();
    kind.value = "";
    filter.disabled = false;
    byId("collection-label").textContent = "";
    panel.hidden = nav.hidden = true;
    byId("observer-locations").hidden = true;
    byId("home-tools-slot").append(byId("hosted-site-tools"));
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
    const label = current.textContent;
    document.title = "Project Polaris — " + label;
    const skip = document.querySelector(".skip-link");
    skip.href = "#collection-title";
    skip.textContent = "Skip to " + label;
    if (view === "locations") {
      skip.href = "#locations-title";
      byId("observer-locations").hidden = false;
      byId("locations-tools-slot").append(byId("hosted-site-tools"));
      return;
    }
    panel.hidden = false;
    byId("collection-title").textContent = label;
    byId("collection-label").textContent = view === "portfolio" ? "My captures" : "Deep sky";
    byId("collection-group-label").hidden = view === "history" || view === "quality";
    assessment.parentElement.hidden = byId("quality-guide").hidden = view !== "quality";
    if (view === "quality") byId("collection-label").textContent = "Stack quality";
    for (const select of [night, kind, filter]) select.parentElement.hidden = view !== "history";
    if (view === "history") byId("collection-label").textContent = "Capture log";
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
    if (view === "quality") return renderQuality();
    if (view === "history") return renderSessions();
    cancel();
    timer = setTimeout(() => load(), 250);
  });
  for (const select of [night, kind, filter]) select.addEventListener("change", () => {
    filter.disabled = kind.value === "stack";
    if (filter.disabled) filter.value = "";
    renderSessions();
  });
  assessment.addEventListener("change", () => renderQuality());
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
