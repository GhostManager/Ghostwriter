import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";

const ghostwriterRoot = new URL("../../../ghostwriter/", import.meta.url);
const origin = "http://ghostwriter.test";
const scripts = {
    "/jquery.js": "static/js/jquery-3.6.1.min.js",
    "/bootstrap.js": "static/vendor/bootstrap/5.3.8/js/bootstrap.bundle.min.js",
};
const navigationTemplate = "snippets/tab_navigation.html";

for (const layout of ["base_generic.html", "base_generic_empty.html"]) {
    test(`${layout} keeps tab links without adding Back stops`, async ({
        page,
    }) => {
        const source = await readFile(
            new URL(`templates/${layout}`, ghostwriterRoot),
            "utf8"
        );
        expect(source).toContain(`{% include "${navigationTemplate}" %}`);
        const tabNavigation = await readFile(
            new URL(`templates/${navigationTemplate}`, ghostwriterRoot),
            "utf8"
        );

        await page.route(`${origin}/**`, async (route) => {
            const url = new URL(route.request().url());
            const scriptPath = scripts[url.pathname as keyof typeof scripts];
            if (scriptPath) {
                await route.fulfill({
                    contentType: "application/javascript",
                    body: await readFile(new URL(scriptPath, ghostwriterRoot)),
                });
            } else if (url.pathname === "/previous") {
                await route.fulfill({
                    contentType: "text/html",
                    body: '<a href="/detail?filter=open">Open detail</a>',
                });
            } else {
                await route.fulfill({
                    contentType: "text/html",
                    body: `<!doctype html>
                        <script src="/jquery.js"></script>
                        <script src="/bootstrap.js"></script>
                        <ul id="tab-bar" class="nav nav-tabs" role="tablist">
                            <li><a class="nav-link active" data-bs-toggle="tab" href="#overview">Overview</a></li>
                            <li><a class="nav-link" data-bs-toggle="tab" href="#notes">Notes</a></li>
                            <li><a class="nav-link" data-bs-toggle="tab" href="#people" data-tab-hash="#people" data-bs-target="#tab-pane-people">People</a></li>
                        </ul>
                        <div class="tab-content">
                            <div id="overview" class="tab-pane active">Overview content</div>
                            <div id="notes" class="tab-pane">Notes content</div>
                            <div id="tab-pane-people" class="tab-pane">People content</div>
                        </div>
                        ${tabNavigation}`,
                });
            }
        });

        await page.goto(`${origin}/previous`);
        await page.getByRole("link", { name: "Open detail" }).click();
        await page.evaluate(() =>
            history.replaceState({ scrollMarker: 42 }, "")
        );

        const overview = page.getByRole("tab", { name: "Overview" });
        await overview.click();
        await expect(page).toHaveURL(`${origin}/detail?filter=open#overview`);

        await overview.press("ArrowRight");
        await expect(page).toHaveURL(`${origin}/detail?filter=open#notes`);
        await expect(page.locator("#notes")).toHaveClass(/\bactive\b/);

        await page.locator("#tab-bar").evaluate((bar) => {
            // The project dashboard replaces the links when it refreshes badges.
            bar.replaceChildren(
                ...Array.from(bar.children, (link) => link.cloneNode(true))
            );
        });
        await page.getByRole("tab", { name: "People" }).click();
        const peopleUrl = `${origin}/detail?filter=open#people`;
        await expect(page).toHaveURL(peopleUrl);
        await expect(page.locator("#tab-pane-people")).toHaveClass(
            /\bactive\b/
        );
        expect(await page.evaluate(() => history.state)).toEqual({
            scrollMarker: 42,
        });

        await page.reload();
        await expect(page.locator("#tab-pane-people")).toHaveClass(
            /\bactive\b/
        );

        await page.goBack();
        await expect(page).toHaveURL(`${origin}/previous`);
        await page.goForward();
        await expect(page).toHaveURL(peopleUrl);
        await expect(page.locator("#tab-pane-people")).toHaveClass(
            /\bactive\b/
        );
    });
}
