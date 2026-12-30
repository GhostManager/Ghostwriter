import { verifyRevokedReconnect } from "./fixtures/ws_live";
import { expect, test, type WebSocketRoute } from "@playwright/test";
import { fileURLToPath } from "node:url";

test("report notifications recover from a transient close and stop on access denial", async ({ page }) => {
    const sockets: WebSocketRoute[] = [];
    await page.routeWebSocket("ws://report.test/ws/reports/17/", (socket) => { sockets.push(socket); });
    await page.route("http://report.test/", (route) => route.fulfill({
        contentType: "text/html", body: '<div id="spinner">Generating report</div><div id="status"></div>',
    }));
    await page.goto("http://report.test/");
    await page.clock.install();
    await page.addScriptTag({ path: fileURLToPath(new URL(
        "../../../ghostwriter/static/js/report-notifications.js", import.meta.url
    )) });
    await page.addScriptTag({ content: `
        Math.random = () => 0.5;
        function displayToastTop({title}) { document.querySelector('#status').textContent = title; }
        connectReportNotifications('ws://report.test/ws/reports/17/', {
            hide() { document.querySelector('#spinner').hidden = true; }
        });
    ` });
    const spinner = page.locator("#spinner");
    await expect(spinner).toBeHidden();
    await sockets[0].close({ code: 1011 });
    await expect.poll(() => sockets.length).toBe(2);
    await spinner.evaluate((element) => { element.hidden = false; });
    sockets[1].send(JSON.stringify({ message: { status: "success" } }));
    await expect(spinner).toBeHidden();
    // A second short-lived upgrade must retain the increased retry delay.
    await page.clock.pauseAt(new Date(Date.now() + 10000));
    await page.evaluate(() => {
        const schedule = window.setTimeout.bind(window);
        window.setTimeout = (handler, delay, ...args) => {
            if (delay === 3000) document.body.dataset.retryDelay = String(delay);
            return schedule(handler, delay, ...args);
        };
    });
    await sockets[1].close({ code: 1012 });
    await expect(page.locator("body")).toHaveAttribute("data-retry-delay", "3000");
    await page.clock.fastForward(2999);
    expect(sockets).toHaveLength(2);
    await page.clock.fastForward(1);
    await expect.poll(() => sockets.length).toBe(3);
    await sockets[2].close({ code: 4403 });
    await expect(page.locator("#status")).toHaveText("Access ended");
    await page.clock.fastForward(60_000);
    expect(sockets).toHaveLength(3);
});

test("report reconnect handles assignment revocation on the local stack", async ({ page, baseURL }) => {
    test.skip(!process.env.GW_LIVE_WS, "Requires the local Compose stack");
    test.setTimeout(90_000);
    await verifyRevokedReconnect(page, baseURL!, "report");
});
