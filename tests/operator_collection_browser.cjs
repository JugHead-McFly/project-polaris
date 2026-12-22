// Synthetic signed-in shell, with every request intercepted before it reaches the network.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "../app/web");
const html = fs.readFileSync(path.join(root, "operator.html"), "utf8")
  .replace("__POLARIS_AUTH_CONFIG__", JSON.stringify({mode:"supabase", supabaseUrl:"test", supabasePublishableKey:"test"}))
  .replace("__SUPABASE_CLIENT_SCRIPT__", "");
(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROME_PATH});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(() => {
      window.supabase = {createClient: (_url, _key, options) => ({auth:{
        onAuthStateChange() {}, getSession: async () => {
          window.sessionOptions = options.auth;
          return {data:{session:localStorage.getItem("signedOut") ? null : {user:{id:"fake"},access_token:"fake"}}};
        },
        signOut: async ({scope}) => localStorage.setItem("signedOut", scope),
      }})};
    });
    let plans = 0, homeWrites = 0;
    const sites = [{id:"home", name:"Test site", latitude:33, longitude:-112, timezone_name:"America/Phoenix"}];
    await page.context().route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.pathname.startsWith("/operator-assets/")) {
        return route.fulfill({path:path.join(root, url.pathname.slice(17))});
      }
      if (url.pathname.startsWith("/operator")) return route.fulfill({contentType:"text/html",body:html});
      if (url.pathname === "/observatories/home/obstruction-spots") return route.fulfill({json:[]});
      if (url.pathname === "/sky-view/catalog") return route.fulfill({json:[{id:"M31",name:"Andromeda"}]});
      if (url.pathname === "/observatories" && route.request().method() === "POST") {
        const site = {...route.request().postDataJSON(), id:"camp"};
        sites.push(site);
        return route.fulfill({json:site});
      }
      if (url.pathname === "/observatories") return route.fulfill({json:sites});
      if (url.pathname.startsWith("/observatories/") || (url.pathname === "/profile" && route.request().method() !== "GET")) homeWrites++;
      if (url.pathname === "/tonight") {
        plans++;
        return route.fulfill({json:{schedule:{decision:"Proceed", blocks:[]}}});
      }
      if (url.pathname === "/capture-history/finished") return route.fulfill({json:["M31"]});
      if (url.pathname === "/capture-history/finished/M31") {
        assert.equal(route.request().headers().authorization, "Bearer fake");
        return route.fulfill({body:fs.readFileSync(path.join(root,"polaris-north-star.png")),contentType:"image/jpeg"});
      }
      if (url.pathname === "/capture-history/quality") {
        const quality = {quality_score:85,confidence:"high",star_sample_count:50,advice:"Review focus.",
          median_fwhm:1.9,sharpness_points:26,roundness_points:21,signal_points:19,uniformity_points:10,clipping_points:9};
        const stack = {object:"M31",kind:"stack",night:"2026-06-01",start:"2026-06-01T20:30:00",seconds:3600,quality};
        return route.fulfill({json:{targets:{M31:{object:"M31",common_name:"Andromeda Galaxy",aliases:["NGC224"]},
          M57:{object:"M57",aliases:[]}},items:[stack,{...stack,night:"2026-05-25",quality:{...quality,quality_score:91}},
          {object:"M57",kind:"raw"}]}});
      }
      if (url.pathname === "/capture-history/sessions") {
        const session = {object:"M31",night:"2026-10-06",start:"2026-10-07T01:30:00",
          kind:"raw",seconds:3600,frames:120,filter:"Astro",camera:"TELE",exposure:"30",gain:"60"};
        return route.fulfill({json:{targets:{M31:{object:"M31",common_name:"Andromeda Galaxy",aliases:["NGC224"]}},
          items:[...Array(24).fill(session),{...session,kind:"stack",filter:null,night:"2026-06-01",start:"2026-06-01T20:30:00"}]}});
      }
      if (url.pathname === "/capture-history/collection") {
        const match = url.searchParams.get("q") !== "missing";
        const row = {object:"M31",common_name:"Andromeda Galaxy",goal_hours:7,session_count:1,
          total_integration_seconds:3600,legacy_record_count:2,stack_count:1,stack_seconds:3600,aliases:["NGC224"],filters:[]};
        return route.fulfill({json:{total:match ? 1 : 0,items:match ? [row] : [],sessions:1,seconds:3600}});
      }
      return route.fulfill({json:{}});
    });
    await page.goto("http://localhost/operator/portfolio");
    const grid = page.locator("#collection-grid");
    await grid.getByText("Andromeda Galaxy").waitFor();
    async function checkFinished() {
      assert.equal(await grid.locator('input[type="file"]').count(),0);
      await grid.getByRole("button",{name:"View M31 finished image"}).first().click();
      await page.locator("#finished-viewer[open]").waitFor();
      await page.locator("#finished-image").evaluate(img => img.decode());
      await page.locator("#finished-close").click();
    }
    await checkFinished();
    assert.equal(plans, 0);
    assert.deepEqual(await page.evaluate(() => window.sessionOptions), {persistSession:true,autoRefreshToken:true});
    assert.equal(await page.locator("#hosted-feedback-panel").count(), 0);
    assert.match(await grid.innerText(), /6 h remaining/);
    for (const width of [1440, 390, 320]) {
      await page.setViewportSize({width,height:850});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      assert(await page.evaluate(() => {
        const nav = document.querySelector("#observer-nav");
        return nav.scrollWidth <= nav.clientWidth;
      }));
    }
    await page.locator("#observer-nav").getByText("Catalogue").click();
    await page.locator("#collection-query").fill("missing");
    await page.getByText(/No matches. Try/).waitFor();
    await page.goBack();
    await grid.locator("summary").click();
    await grid.getByText(/Includes 1 h from 1 stacked image/).waitFor();
    await grid.getByText(/1 record excluded/).waitFor();
    await grid.getByText(/NGC224/).waitFor();
    await page.locator("#observer-nav").getByText("Tonight").click();
    await page.locator("#hosted-decision").getByText("Proceed").waitFor();
    await page.locator("#observer-nav").getByText("Portfolio").click();
    await grid.locator("summary").waitFor();
    await page.locator("#observer-nav").getByText("Tonight").click();
    assert.equal(plans, 1);
    await page.goto("http://localhost/operator/catalogue");
    await grid.locator("summary").waitFor();
    assert.equal(plans, 1);
    await page.locator("#observer-nav").getByText("History").click();
    await grid.getByText("Night of Oct 6, 2026").waitFor();
    assert.equal(await grid.locator("article").count(), 24);
    assert.match(await grid.innerText(), /1:30 AM/);
    assert.match(await grid.innerText(), /Gain 60/);
    await checkFinished();
    for (const width of [1440, 390, 320]) {
      await page.setViewportSize({width,height:850});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
    await page.locator("#collection-next").click();
    await grid.getByText("Reviewed FITS stack").waitFor();
    await page.selectOption("#session-filter","Astro");
    assert.equal(await grid.locator("article").count(),24);
    await page.selectOption("#session-kind","stack");
    assert.equal(await grid.locator("article").count(),1);
    await page.fill("#collection-query","NGC 224");
    assert.equal(await grid.locator("article").count(),1);
    await page.selectOption("#session-night","2026-10-06");
    await page.getByText(/No matches. Try/).waitFor();
    await page.reload();
    await grid.getByText("Night of Oct 6, 2026").waitFor();
    assert.equal(plans,1);
    await page.locator("#observer-nav").getByText("Quality").click();
    await grid.getByText(/85 . 100/).waitFor();
    assert.match(await grid.innerText(), /Best 91/);
    await grid.locator("summary").first().click();
    await grid.getByText("Review focus.").first().waitFor();
    assert.equal(await grid.locator(".quality-component:visible").count(), 5);
    await grid.getByLabel("About Sharpness").first().click();
    await page.locator("#quality-info-close").click();
    await checkFinished();
    assert.match(await grid.innerText(), /85 . 100/);
    await page.selectOption("#assessment-filter","pending");
    assert.equal(await grid.locator("article").count(),1);
    await grid.getByText("Not scored").waitFor();
    await page.reload();
    await grid.getByText(/85 . 100/).waitFor();
    assert.equal(plans,1);
    await page.locator("#observer-nav").getByText("Locations").click();
    await page.reload();
    const locations = page.locator("#observer-locations");
    await locations.getByText("Test site").waitFor();
    await locations.getByText("Add location", {exact:true}).first().click();
    await page.fill("#location-form [name=name]", "Camp");
    await page.fill("#location-form [name=latitude]", "32");
    await page.fill("#location-form [name=longitude]", "-111");
    await locations.getByText("Save location").click();
    await locations.getByText("Camp").waitFor();
    await locations.getByText("View sky").last().click();
    assert.equal(await locations.locator("[data-lat]").inputValue(), "32");
    await locations.getByText(/M31 .*Andromeda/).first().waitFor();
    const editor = locations.locator(".obstruction-editor > summary");
    await editor.click();
    const popup = page.waitForEvent("popup");
    await locations.locator(".obstruction-editor a[href*=photo-reference]").click();
    const photo = await popup;
    photo.setDefaultTimeout(4000);
    await photo.getByText("Mark true north (0\u00b0)").first().waitFor({state:"attached"});
    await photo.close();
    await locations.locator("[data-action=example]").click();
    await editor.click();
    await editor.click();
    for (const width of [320,390,1440]) {
      await page.setViewportSize({width,height:850});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Locations overflow at " + width);
    }
    await locations.getByText("Edit home").click();
    await page.locator("#home-tools-slot .obstruction-editor > summary").click();
    await page.locator("#home-tools-slot .obstruction-editor > summary").click();
    await page.locator("#hosted-account-cancel").click();
    await locations.getByText("Camp").waitFor();
    assert.equal(homeWrites,0);
    assert.equal(plans,1);
    await page.setViewportSize({width:390,height:850});
    await page.locator("#mobile-account-menu-button").click();
    await page.locator("#sign-out-button").click();
    await page.locator("#auth-gate").waitFor();
    assert.equal(await grid.innerText(), "");
    assert.equal(await page.locator("#observer-nav").isVisible(), false);
    assert.equal(await page.evaluate(() => localStorage.getItem("signedOut")), "local");
    await page.reload();
    await page.locator("#sign-in-form").waitFor();
    assert.deepEqual(errors, []);
    console.log("Portfolio, Catalogue, History, Quality and Locations browser checks passed");
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
