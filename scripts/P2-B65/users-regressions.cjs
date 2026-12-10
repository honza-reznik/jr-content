// Run in the jrc-p2b65 ingress network with Ideas enabled and the seed JSON on stdin.
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const net = require("node:net");
const {after, before, test} = require("node:test");
const {chromium} = require("playwright");

const fixture = JSON.parse(readFileSync(0, "utf8"));
const origin = "http://127.0.0.1:13965";
const usersUrl = new URL(fixture.usersPath, origin).href;
const forwarder = net.createServer(client => {
    const upstream = net.connect(8080, "jrc-proxy");
    client.pipe(upstream).pipe(client);
    client.on("error", () => upstream.destroy());
    upstream.on("error", () => client.destroy());
});
let browser;

before(async () => {
    await new Promise((resolve, reject) => {
        forwarder.on("error", reject);
        forwarder.listen(13965, "127.0.0.1", resolve);
    });
    browser = await chromium.launch({args: ["--disable-dev-shm-usage"]});
});

after(async () => {
    await browser?.close();
    forwarder.close();
});

async function chooseRole(page, row, role) {
    await row.locator(".jrc-select-trigger").click();
    await page.getByRole("option", {name: role, exact: true}).click();
}

async function openUsers(t, viewport) {
    const mobile = viewport.width === 390;
    const context = await browser.newContext({viewport, isMobile: mobile, hasTouch: mobile});
    t.after(() => context.close());
    await context.route(/^https?:\/\//, route =>
        new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    await page.goto(origin + "/jrc/accounts/login/");
    await page.locator('input[name="login"]').fill(fixture.email);
    await page.locator('input[name="password"]').fill(fixture.password);
    await Promise.all([page.waitForNavigation(), page.locator('button[type="submit"]').click()]);
    assert.equal((await page.goto(usersUrl)).status(), 200);
    return page;
}

for (const viewport of [{width: 1440, height: 900}, {width: 390, height: 844}]) {
    test(`Users keeps role drafts during Create Idea and skips Unassigned at ${viewport.width}px`, async t => {
        const mobile = viewport.width === 390;
        const page = await openUsers(t, viewport);

        const save = page.getByRole("button", {name: "Save", exact: true});
        const leave = page.getByRole("dialog", {name: "Unsaved role changes"});
        const unassigned = page.getByRole("row").filter({has: page.getByText("Unassigned Member", {exact: true})});
        const assigned = page.getByRole("row").filter({has: page.getByText("Assigned Member", {exact: true})});
        const assignedRole = assigned.locator("select[data-role-revision]");
        const unassignedRole = unassigned.locator("select[data-role-revision]");
        const newRole = (await assignedRole.inputValue()) === "editor" ? "Viewer" : "Editor";

        await page.getByText("Add existing users", {exact: true}).click();
        await chooseRole(page, unassigned, "Viewer");
        assert(await save.isEnabled());
        await chooseRole(page, unassigned, "Unassigned");
        assert.equal(await unassignedRole.inputValue(), "");
        assert(await save.isDisabled());

        await chooseRole(page, assigned, newRole);
        const navigation = page.getByRole("button", {name: "Open navigation"});
        if (mobile) await navigation.click();
        await page.getByRole("button", {name: "New", exact: true}).click();
        await page.locator(".sidebar-new-wrap").getByRole("button", {name: /\bIdea\b/}).click();
        const idea = page.locator(".idea-modal");
        await idea.locator('input[name="title"]').fill(`TEST P2-B65 Idea ${viewport.width}`);
        const [created] = await Promise.all([
            page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith("/ideas/create/")),
            idea.getByRole("button", {name: "Save Idea"}).click(),
        ]);
        assert.equal(created.status(), 204);
        await idea.waitFor({state: "hidden"});
        assert.equal(page.url(), usersUrl);
        assert(!(await leave.isVisible()));
        assert.equal(await assignedRole.inputValue(), newRole.toLowerCase());
        assert(await save.isEnabled());
        if (mobile) await page.keyboard.press("Escape");

        await assigned.getByRole("button", {name: "Remove from workspace"}).click();
        const removal = page.getByRole("dialog", {name: "Remove from workspace"});
        await removal.getByRole("button", {name: "Remove from workspace"}).click();
        await leave.getByRole("button", {name: "Stay"}).click();
        await removal.getByRole("button", {name: "Cancel"}).click();
        assert.equal(await assignedRole.inputValue(), newRole.toLowerCase());

        const [saved] = await Promise.all([
            page.waitForResponse(response => response.request().method() === "POST" && response.url() === usersUrl),
            page.waitForNavigation(),
            save.click(),
        ]);
        assert.equal(saved.status(), 200);
        assert.equal(await assignedRole.inputValue(), newRole.toLowerCase());
        await page.getByText("Add existing users", {exact: true}).click();
        assert.equal(await unassignedRole.inputValue(), "");
    });

    test(`Save changes persists the role and follows a link or submits a form at ${viewport.width}px`, async t => {
        const page = await openUsers(t, viewport);
        const assigned = page.getByRole("row").filter({has: page.getByText("Assigned Member", {exact: true})});
        const assignedRole = assigned.locator("select[data-role-revision]");
        const saveChanges = page.getByRole("dialog", {name: "Unsaved role changes"})
            .getByRole("button", {name: "Save changes", exact: true});
        const originalRole = await assignedRole.inputValue();
        const newRole = originalRole === "editor" ? "Viewer" : "Editor";
        const savedRoles = () => page.waitForResponse(response =>
            response.request().method() === "POST" && response.url() === usersUrl);

        await chooseRole(page, assigned, newRole);
        const organizationLink = page.getByRole("navigation", {name: "User scopes"})
            .getByRole("link", {name: "Organization", exact: true});
        const organizationUrl = new URL(await organizationLink.getAttribute("href"), origin).href;
        await organizationLink.click();
        const [linkSave] = await Promise.all([
            savedRoles(),
            page.waitForURL(organizationUrl),
            saveChanges.click(),
        ]);
        assert.equal(linkSave.status(), 200);
        assert.equal((await page.goto(usersUrl)).status(), 200);
        assert.equal(await assignedRole.inputValue(), newRole.toLowerCase());

        await chooseRole(page, assigned, originalRole === "editor" ? "Editor" : "Viewer");
        if (viewport.width === 390) await page.getByRole("button", {name: "Open navigation"}).click();
        const profileButton = page.locator(".sidebar-org-expanded button").first();
        await profileButton.click();
        const switchForm = page.locator(`form[action="${fixture.switchPath}"]`);
        await chooseRole(page, switchForm, fixture.otherOrganization);
        await switchForm.getByRole("button", {name: "Switch organization"}).click();
        const [formSave, switched] = await Promise.all([
            savedRoles(),
            page.waitForResponse(response => response.request().method() === "POST"
                && new URL(response.url()).pathname === fixture.switchPath, {timeout: 10000}),
            page.waitForNavigation({timeout: 10000}),
            saveChanges.click(),
        ]);
        assert.equal(formSave.status(), 200);
        assert.equal(switched.status(), 302);
        await profileButton.getByText(fixture.otherOrganization, {exact: true}).waitFor({state: "attached"});
        assert.equal((await page.goto(usersUrl)).status(), 200);
        assert.equal(await assignedRole.inputValue(), originalRole);
    });
}
