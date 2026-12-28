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
    await sockets[1].close({ code: 4403 });
    await expect(page.locator("#status")).toHaveText("Access ended");
    await page.clock.fastForward(60_000);
    expect(sockets).toHaveLength(2);
});

test("report reconnect handles assignment revocation on the local stack", async ({ page, baseURL, browserName }) => {
    test.skip(browserName !== "chromium" || !process.env.GW_LIVE_WS, "Requires the local Compose stack");
    test.setTimeout(90_000);
    await verifyRevokedReconnect(page, baseURL!);
});
