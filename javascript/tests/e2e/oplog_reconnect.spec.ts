import { expect, test, type WebSocketRoute } from "@playwright/test";
import { fileURLToPath } from "node:url";

const scriptPath = (name: string) =>
    fileURLToPath(new URL(`../../../ghostwriter/static/js/${name}`, import.meta.url));

test("oplog retries an interrupted sync and stops reconnecting after access denial", async ({ page }) => {
    const url = "http://oplog.test/oplog/17/entries";
    await page.route(url, (route) => route.fulfill({
        contentType: "text/html",
        body: `<div class="oplog-split-container" data-oplog-id="17"></div>
            <script type="application/json" id="oplog_entry_extra_fields_spec">[]</script>
            <input id="searchInput" value="needle"><div id="edit-modal"></div>
            <div id="connectionStatus"></div><div id="oplogTableLoading">Loading</div><div id="oplogEmptyTitle"></div>`,
    }));
    const requests: unknown[] = [];
    const sockets: WebSocketRoute[] = [];
    await page.routeWebSocket("ws://oplog.test/ws/oplog/17/entries", (socket) => {
        sockets.push(socket);
        const first = sockets.length === 1;
        socket.onMessage(async (message) => {
            const request = JSON.parse(message.toString());
            requests.push(request);
            if (first) {
                await socket.close({ code: 1011 });
            } else {
                socket.send(JSON.stringify({ ...request, data: [] }));
            }
        });
    });
    await page.goto(url);
    await page.clock.install();
    await page.addScriptTag({ content: 'const protocol = "ws://"; function displayToastTop() {}' });
    for (const name of ["jquery-3.6.1.min.js", "jquery.tablesorter.js", "oplog.js"]) {
        await page.addScriptTag({ path: scriptPath(name) });
    }

    const sync = { action: "sync", oplog_id: 17, offset: 0, filter: "needle" };
    await expect.poll(() => requests, { timeout: 12_000 }).toEqual([sync, sync]);
    await expect(page.locator("#oplogEmptyTitle")).toHaveText("No matching entries");
    await expect(page.locator("#oplogTableLoading")).toBeHidden();
    expect(sockets).toHaveLength(2);

    await sockets[1].close({ code: 4403 });
    await expect(page.locator("#connectionStatus")).toHaveText("Access ended");
    await page.clock.fastForward(60_000);
    expect(sockets).toHaveLength(2);
});
