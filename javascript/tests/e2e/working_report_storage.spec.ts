import { expect, test, type Page } from "@playwright/test";
import { fileURLToPath } from "node:url";

const staticJs = new URL("../../../ghostwriter/static/js/", import.meta.url);

async function initializeWorkingReport(page: Page) {
    for (const script of ["jquery-3.6.1.min.js", "active-report.js"]) {
        await page.addScriptTag({
            path: fileURLToPath(new URL(script, staticJs)),
        });
    }
    await page.addScriptTag({
        content: `
            function csrfSafeMethod() { return false; }
            GhostwriterActiveReport.init({channelId: 'test-login-session'});
            $(function () { document.body.dataset.ready = 'true'; });
        `,
    });
    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
}

test("working report activation removes legacy browser data and does not store the new selection", async ({
    page,
    context,
}) => {
    await context.route("**/working-report-test", (route) =>
        route.fulfill({
            contentType: "text/html",
            body: `<!doctype html><button class="js-activate-report" activate-report-id="12"
                activate-report-url="/activate/12">Set as working report</button>`,
        })
    );
    await page.route("**/activate/12", (route) =>
        route.fulfill({ json: { result: "success", report: "New report" } })
    );

    await page.goto("/working-report-test");
    await page.evaluate(() => {
        localStorage.setItem(
            "ghostwriter-active-report",
            '{"id":1,"title":"Old report"}'
        );
        localStorage.setItem(
            "ghostwriter-active-report:1",
            '{"id":2,"title":"Another report"}'
        );
        localStorage.setItem("ghostwriter-theme", "dark");
    });
    await initializeWorkingReport(page);
    const button = page.getByRole("button", { name: "Set as working report" });
    await expect(button).not.toHaveClass(/selected-report/);
    expect(await page.evaluate(() => Object.keys(localStorage))).toEqual([
        "ghostwriter-theme",
    ]);

    const peer = await context.newPage();
    await peer.goto("/working-report-test");
    await initializeWorkingReport(peer);
    await button.click();
    await expect(button).toHaveClass(/selected-report/);
    await expect(
        peer.getByRole("button", { name: "Set as working report" })
    ).toHaveClass(/selected-report/);
    expect(await page.evaluate(() => Object.keys(localStorage))).toEqual([
        "ghostwriter-theme",
    ]);
});

test("a stale browser can explicitly reselect the report it still displays", async ({
    browser,
    page,
}) => {
    let saved = 12;
    const other = await browser.newPage();
    for (const view of [page, other]) {
        await view.route("**/stale-picker", (route) =>
            route.fulfill({
                contentType: "text/html",
                body: `<aside class="engagement-context" data-active-report-id="${saved}"></aside>
                ${[12, 13]
                    .map(
                        (
                            id
                        ) => `<button class="js-activate-report" activate-report-id="${id}"
                activate-report-url="/select/${id}">Select ${id}</button>`
                    )
                    .join("")}`,
            })
        );
        await view.route("**/select/*", (route) => {
            saved = Number(
                new URL(route.request().url()).pathname.split("/").pop()
            );
            return route.fulfill({ json: { result: "success" } });
        });
        await view.goto("http://localhost:8000/stale-picker");
        await initializeWorkingReport(view);
    }
    await other.getByText("Select 13").click();
    await expect.poll(() => saved).toBe(13);
    await expect(page.locator(".engagement-context")).toHaveAttribute(
        "data-active-report-id",
        "12"
    );
    await page.getByText("Select 12").click();
    await expect.poll(() => saved).toBe(12);
    await other.reload();
    await expect(other.locator(".engagement-context")).toHaveAttribute(
        "data-active-report-id",
        "12"
    );
    await other.close();
});

test("a peer selection cannot submit or dismiss a pending quick-add", async ({
    page,
    context,
}) => {
    const select =
        '<button class="js-activate-report" activate-report-id="12" activate-report-url="/activate/12">Select report</button>';
    await context.route("**/quick-picker", (route) =>
        route.fulfill({
            contentType: "text/html",
            body: `
        ${select}
        <button class="js-quick-add" data-quick-add-kind="finding" data-quick-add-id="3" data-quick-add-url="/add">Add finding</button>
        <button data-bs-toggle="modal" data-bs-target="#picker">Open picker</button>
        <div id="picker" class="modal" tabindex="-1" data-working-context-modal data-catalog-url="/catalog">
          <div class="modal-dialog"><input data-working-context-search><input data-working-context-completed type="checkbox">
          <div data-working-context-list></div><div data-working-context-loading></div><div data-working-context-empty></div>
          ${select}<button data-bs-dismiss="modal">Cancel</button></div>
        </div>`,
        })
    );
    await context.route("**/catalog", (route) =>
        route.fulfill({ json: { groups: [], pinned_items: [] } })
    );
    await context.route("**/activate/12", (route) =>
        route.fulfill({ json: { result: "success" } })
    );
    const adds: string[] = [];
    await context.route("**/add", (route) => {
        adds.push(route.request().postData() || "");
        return route.fulfill({ json: { result: "success" } });
    });
    await page.goto("/quick-picker");
    await initializeWorkingReport(page);
    for (const path of [
        "../vendor/bootstrap/5.3.8/js/bootstrap.bundle.min.js",
        "working-context.js",
    ]) {
        await page.addScriptTag({
            path: fileURLToPath(new URL(path, staticJs)),
        });
    }
    await page.addScriptTag({ content: "function displayToastTop() {}" });
    const peer = await context.newPage();
    await peer.goto("/quick-picker");
    await initializeWorkingReport(peer);
    const picker = page.locator("#picker");
    await page.getByText("Add finding").click();
    await peer.locator("body > .js-activate-report").click();
    await expect(picker.locator(".js-activate-report")).toHaveClass(
        /selected-report/
    );
    await expect(picker).toHaveClass(/show/);
    expect(adds).toEqual([]);
    await picker.getByText("Cancel").click();
    await page.getByText("Open picker").click();
    await picker.getByText("Select report").click();
    await expect(picker).not.toHaveClass(/show/);
    expect(adds).toEqual([]);
    await page.getByText("Add finding").click();
    await picker.getByText("Select report").click();
    await expect.poll(() => adds).toEqual(["report=12&finding=3"]);
});
