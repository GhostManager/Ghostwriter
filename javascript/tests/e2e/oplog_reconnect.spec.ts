import { expect, test } from "@playwright/test";
import { fileURLToPath } from "node:url";

const scriptPath = (name: string) =>
    fileURLToPath(new URL(`../../../ghostwriter/static/js/${name}`, import.meta.url));

test("a replacement oplog socket retries an interrupted initial sync", async ({ page }) => {
    const url = "http://oplog.test/oplog/17/entries";
    await page.route(url, (route) => route.fulfill({
        contentType: "text/html",
        body: `<div class="oplog-split-container" data-oplog-id="17"></div>
            <script type="application/json" id="oplog_entry_extra_fields_spec">[]</script>
            <input id="searchInput" value="needle"><div id="edit-modal"></div>
            <div id="oplogTableLoading">Loading</div><div id="oplogEmptyTitle"></div>`,
    }));
    const requests: unknown[] = [];
    let connections = 0;
    await page.routeWebSocket("ws://oplog.test/ws/oplog/17/entries", (socket) => {
        const first = ++connections === 1;
        socket.onMessage(async (message) => {
            const request = JSON.parse(message.toString());
            requests.push(request);
            if (first) {
                await socket.close();
            } else {
                socket.send(JSON.stringify({ ...request, data: [] }));
            }
        });
    });
    await page.goto(url);
    await page.addScriptTag({ content: 'const protocol = "ws://"; function displayToastTop() {}' });
    for (const name of ["jquery-3.6.1.min.js", "jquery.tablesorter.js", "oplog.js"]) {
        await page.addScriptTag({ path: scriptPath(name) });
    }

    const sync = { action: "sync", oplog_id: 17, offset: 0, filter: "needle" };
    await expect.poll(() => requests, { timeout: 12_000 }).toEqual([sync, sync]);
    await expect(page.locator("#oplogEmptyTitle")).toHaveText("No matching entries");
    await expect(page.locator("#oplogTableLoading")).toBeHidden();
    expect(connections).toBe(2);
});
