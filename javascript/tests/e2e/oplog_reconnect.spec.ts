import { verifyEditedPageBoundary, verifyRevokedReconnect, withLiveOplog } from "./fixtures/ws_live";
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
            <input id="searchInput" value="needle"><button id="clearSearchBtn">Clear</button><button id="oplogEmptyAction"></button><div id="edit-modal"></div>
            <div id="connectionStatus"></div><div id="oplogTableLoading">Loading</div><div id="oplogEmptyTitle"></div>`,
    }));
    const requests: unknown[] = [];
    const sockets: WebSocketRoute[] = [];
    await page.routeWebSocket("ws://oplog.test/ws/oplog/17/entries", (socket) => {
        sockets.push(socket);
        const interruptSync = sockets.length <= 2;
        socket.onMessage(async (message) => {
            const request = JSON.parse(message.toString());
            requests.push(request);
            if (interruptSync) {
                await socket.close({ code: 1011 });
            } else {
                socket.send(JSON.stringify({ ...request, data: [] }));
            }
        });
    });
    await page.goto(url);
    await page.clock.install({ time: new Date('2030-01-01T12:00:00Z') });
    await page.addScriptTag({ content: 'const protocol = "ws://"; function displayToastTop() {}' });
    for (const name of ["jquery-3.6.1.min.js", "jquery.tablesorter.js", "oplog.js"]) {
        await page.addScriptTag({ path: scriptPath(name) });
    }

    const sync = { action: "sync", oplog_id: 17, offset: 0, filter: "needle", cursor: null, request_id: expect.any(Number) };
    const status = page.locator("#connectionStatus");
    await expect(status).toHaveText("Disconnected");
    await page.clock.pauseAt(new Date('2030-01-01T12:00:02Z'));
    await page.clock.fastForward(5000);
    await expect.poll(() => requests).toEqual([sync, sync]);
    await expect(status).toHaveText("Disconnected");
    await page.clock.fastForward(9999);
    expect(sockets).toHaveLength(2);
    await page.clock.fastForward(1);
    await expect.poll(() => requests).toEqual([sync, sync, sync]);
    await expect(page.locator("#oplogEmptyTitle")).toHaveText("No matching entries");
    await expect(page.locator("#oplogTableLoading")).toBeHidden();

    // Once the replacement stays open, its next retry uses the initial delay.
    await page.clock.fastForward(30000);
    await sockets[2].close({ code: 1011 });
    await expect(status).toHaveText("Disconnected");
    await page.clock.fastForward(5000);
    await expect.poll(() => requests).toEqual([sync, sync, sync, sync]);
    const search = page.locator("#searchInput");
    await expect(search).toBeEnabled();
    await page.locator("#oplogEmptyAction").click();
    await expect(search).toHaveValue("");
    await expect(page.locator("#oplogEmptyTitle")).toHaveText("No entries yet");
    await search.fill("restored");
    await search.press("Enter");
    await expect(page.locator("#oplogEmptyTitle")).toHaveText("No matching entries");
    await sockets[3].close({ code: 4403 });
    await expect(status).toHaveText("Access ended");
    await expect(search).toBeDisabled();
    await expect(page.locator("#clearSearchBtn")).toBeDisabled();
    await expect(page.locator("#oplogEmptyAction")).toBeDisabled();
    await expect(page.locator("#oplogEmptyTitle")).toHaveText("Access ended");
    await page.clock.fastForward(60_000);
    expect(sockets).toHaveLength(4);
});

test("oplog mutations require an open socket and recover after reconnect", async ({ page }) => {
    const url = "http://oplog.test/oplog/17/entries";
    await page.route(url, (route) => route.fulfill({
        contentType: "text/html",
        body: `<div class="oplog-split-container" data-oplog-id="17" data-evidence-upload-base-url="/entry/"></div>
            <script type="application/json" id="oplog_entry_extra_fields_spec">[]</script>
            <input id="searchInput" value="   "><button id="clearSearchBtn">Clear search</button>
            <div id="oplogTableLoading">Loading</div><button id="createNewEntryButton" onclick="createEntry(17)" disabled>Create</button>
            <button id="oplogEmptyAction" disabled>Create Entry</button><div id="connectionStatus"></div>
            <div id="oplogListScroll"></div><div id="checkboxList" hidden></div><table><tbody id="oplogTableBody"></tbody></table><div id="oplogDetailContent"></div>
            <div id="edit-modal"></div><div id="oplog-entry-delete-modal" class="modal">
                <div class="modal-dialog"><div class="modal-content"><button id="confirmOplogEntryDelete" disabled>Delete permanently</button></div></div>
            </div><div id="notices"></div>`,
    }));
    await page.route("**/evidence/list", (route) => route.fulfill({ json: { result: "success", evidence: [] } }));
    const sockets: WebSocketRoute[] = [];
    const actions: string[] = [];
    const offsets: number[] = [];
    await page.routeWebSocket("ws://oplog.test/ws/oplog/17/entries", (socket) => {
        sockets.push(socket);
        socket.onMessage((message) => {
            const request = JSON.parse(message.toString());
            actions.push(request.action);
            if (request.action === "sync") {
                offsets.push(request.offset);
                if (offsets.length === 1) {
                    socket.send(JSON.stringify({ action: "create", data: { id: 41, operator_name: "Live" } }));
                }
                const rows = request.offset === 0 ? [{ id: 41, operator_name: "First" }, { id: 42, operator_name: "Second" }] : request.offset === 2 ? [{ id: 43 }, { id: 44 }] : [];
                socket.send(JSON.stringify({ ...request, data: rows }));
            } else if (request.action === "create") {
                socket.send(JSON.stringify({ action: "create_modal_ack", modal_request_id: request.modal_request_id, entry_id: 45 }));
            } else {
                expect(Number(request.oplogEntryId)).toBe(41);
            }
        });
    });
    await page.goto(url);
    await page.clock.install();
    await page.addScriptTag({ content: `
        const protocol = "ws://";
        function jsEscape(value) { return String(value ?? ""); }
        function displayToastTop({type, string}) {
            if (type === "success") document.querySelector("#notices").append(string + "\\n");
        }
    ` });
    for (const name of ["jquery-3.6.1.min.js", "../vendor/bootstrap/5.3.8/js/bootstrap.bundle.min.js", "jquery.tablesorter.js", "oplog.js"]) {
        await page.addScriptTag({ path: scriptPath(name) });
    }

    await page.addStyleTag({ path: scriptPath("../vendor/bootstrap/5.3.8/css/bootstrap.min.css") });
    const create = page.locator("#createNewEntryButton");
    const emptyCreate = page.locator("#oplogEmptyAction");
    const clone = page.getByRole("button", { name: "Copy entry", exact: true });
    const remove = page.getByRole("button", { name: "Delete entry", exact: true });
    const confirm = page.locator("#confirmOplogEntryDelete");
    const status = page.locator("#connectionStatus");
    await expect(clone).toBeEnabled();
    await expect(page.locator("#entry-41")).toHaveCount(1);
    await expect(page.locator("#entry-41")).toContainText("Live");
    sockets[0].send(JSON.stringify({ action: "create", data: { id: 44, operator_name: "Added" } }));
    await expect(page.locator("#entry-44")).toBeVisible();
    // Row 44 is live-only. The next page starts after the two server rows.
    await page.locator("#oplogListScroll").dispatchEvent("scroll");
    await expect.poll(() => offsets).toEqual([0, 2]);
    await expect(page.locator("#entry-43")).toHaveCount(1);
    await page.locator("#oplogListScroll").dispatchEvent("scroll");
    await expect.poll(() => offsets).toEqual([0, 2, 4]);
    expect(actions).toEqual(["sync", "sync", "sync"]);
    await remove.press("Space");
    await expect(confirm).toBeEnabled();
    await page.locator("#searchInput").fill("pending edit");
    await sockets[0].close({ code: 1011 });
    await expect(status).toHaveText("Disconnected");
    await expect(page.locator("#searchInput")).toBeDisabled();
    await expect(page.locator("#searchInput")).toHaveValue("   ");
    await expect(page.locator("#clearSearchBtn")).toBeDisabled();
    await expect(create).toBeDisabled();
    await expect(confirm).toBeDisabled();
    await expect(clone).toBeDisabled();
    await expect(remove).toBeDisabled();

    await page.clock.fastForward(5000);
    await expect(status).toHaveText("Connected");
    await expect(clone).toBeEnabled();
    await page.addScriptTag({ content: 'window.editEntry = (id) => document.querySelector("#edit-modal").textContent = id;' });
    await create.click();
    await expect(page.locator("#edit-modal")).toHaveText("45");
    await expect(create).toBeEnabled();
    await clone.click();
    await remove.press("Space");
    await confirm.click();
    await expect.poll(() => actions).toEqual(["sync", "sync", "sync", "sync", "create", "copy", "delete"]);

    await remove.press("Space");
    await sockets[1].close({ code: 4403 });
    await expect(status).toHaveText("Access ended");
    for (const control of [create, emptyCreate, clone, remove, confirm]) {
        await expect(control).toBeDisabled();
    }
    await expect(page.locator("#searchInput")).toBeDisabled();
    await expect(page.locator("#clearSearchBtn")).toBeDisabled();
    await expect(page.locator("#oplogTableLoading")).toBeHidden();
    await expect(page.locator("#entry-41")).toBeVisible();
    // Selecting another cached entry rebuilds its action buttons after revocation.
    await page.locator("#entry-42").click();
    await expect(clone).toBeDisabled();
    await expect(remove).toBeDisabled();
    const notices = await page.locator("#notices").textContent();
    await page.evaluate(`
        WebSocket.prototype.send = () => document.body.dataset.closedSend = "attempted";
        createEntry(17);
        copyEntry(document.querySelector('[aria-label="Copy entry"]'));
        requestDeleteEntry(document.querySelector('[aria-label="Delete entry"]'));
        $('#confirmOplogEntryDelete').triggerHandler('click');
    `);
    await page.keyboard.press("Control+n");
    await expect(page.locator("#oplog-entry-delete-modal")).toBeHidden();
    expect(await page.locator("#notices").textContent()).toBe(notices);
    expect(await page.locator("body").getAttribute("data-closed-send")).toBeNull();
    expect(actions).toHaveLength(7);
});


test.describe("live oplog edge cases", () => {
    test.skip(!process.env.GW_LIVE_WS, "Requires the local Compose stack");
    test.setTimeout(90_000);

    test("a repeated search accepts only its own response and page boundary", async ({ page, baseURL }) => {
        await withLiveOplog(page, baseURL!, async (url, action) => {
            const { newest, unseen } = JSON.parse(action("seed-pages"));
            await page.addInitScript(() => {
                const held: (() => void)[] = [];
                Object.assign(window, { held });
                window.WebSocket = class extends WebSocket {
                    constructor(url: string | URL, protocols?: string | string[]) {
                        super(url, protocols);
                        if (!this.url.includes("/ws/oplog/")) return;
                        this.addEventListener("message", e => {
                            const m = JSON.parse(e.data);
                            if (!e.isTrusted || m.action !== "sync" || !m.filter) return;
                            e.stopImmediatePropagation();
                            held.push(() => this.dispatchEvent(new MessageEvent("message", { data: e.data })));
                        });
                    }
                };
            });
            await page.goto(url);
            const rows = page.locator("#oplogTableBody tr[data-entry-id]");
            await expect(rows).toHaveCount(100, { timeout: 20_000 });
            const search = page.locator("#searchInput");
            const submit = async (value: string, count: number) => {
                await search.fill(value);
                await search.press("Enter");
                await expect.poll(() => page.evaluate("held.length")).toBe(count);
            };
            await submit("ws", 1);
            action("delete-newest");
            await submit("absent", 2);
            await submit("ws", 3);
            await page.evaluate("held.splice(0).forEach(deliver => deliver())");
            await expect(rows).toHaveCount(100, { timeout: 20_000 });
            await expect(page.locator(`#entry-${newest}`)).toHaveCount(0);
            await expect(page.locator(`#entry-${unseen}`)).toHaveCount(1);
        });
    });

    test("a full page of existing live rows continues to the next unseen entry", async ({ page, baseURL }) => {
        await withLiveOplog(page, baseURL!, async (url, action) => {
            const { unseen } = JSON.parse(action("seed-three-pages"));
            // Deliver the middle page's real entries as live updates just before its sync
            // response. All 100 IDs are consequently already in the DOM at reconciliation.
            await page.addInitScript(() => {
                window.WebSocket = class extends WebSocket {
                    constructor(url: string | URL, protocols?: string | string[]) {
                        super(url, protocols);
                        if (!this.url.includes("/ws/oplog/")) return;
                        this.addEventListener("message", event => {
                            const message = JSON.parse(event.data);
                            if (message.action === "sync" && message.offset === 100) {
                                for (const data of message.data) {
                                    this.dispatchEvent(new MessageEvent("message", {
                                        data: JSON.stringify({ action: "create", data }),
                                    }));
                                }
                            }
                        });
                    }
                };
            });
            await page.goto(url);
            const rows = page.locator("#oplogTableBody tr[data-entry-id]");
            await expect(rows).toHaveCount(100, { timeout: 20_000 });
            await page.locator("#oplogListScroll").evaluate(el => { el.scrollTop = el.scrollHeight; });
            await expect(page.locator(`#entry-${unseen}`)).toHaveCount(1);
            await expect(rows).toHaveCount(201);
        });
    });

    test("a live delete clears the detail pane when the selected row is filtered out", async ({ page, baseURL }) => {
        await withLiveOplog(page, baseURL!, async (url, action) => {
            const { boundary, newest } = JSON.parse(action("seed-pages"));
            const opening = page.waitForEvent("websocket", ws => ws.url().includes("/ws/oplog/"));
            await page.goto(url);
            const socket = await opening;
            const filtered = socket.waitForEvent("framereceived", frame => JSON.parse(String(frame.payload)).filter === "ws");
            const search = page.locator("#searchInput");
            await search.fill("ws");
            await search.press("Enter");
            await filtered;

            const row = page.locator(`#entry-${boundary}`);
            await row.click();
            await expect(row).toHaveAttribute("aria-selected", "true");
            action("move-page-boundary");
            const detail = page.locator("#oplogDetailContent");
            const operator = detail.locator(".oplog-detail-operator");
            await expect(operator).toHaveText("Moved boundary");
            await expect(row).toHaveCount(0);

            await expect(page.locator(`#entry-${newest}`)).toHaveCount(1);
            action("delete-newest");
            await expect(page.locator(`#entry-${newest}`)).toHaveCount(0);
            await expect(detail).toBeVisible();
            await expect(operator).toHaveText("Moved boundary");

            await page.locator("#entryDefaultsButton").click();
            const peer = await page.context().newPage();
            await peer.goto(`${url}?entry=${boundary}`);
            await expect(peer.locator("#oplogDetailContent .oplog-detail-operator")).toHaveText("Moved boundary");
            await peer.getByRole("button", { name: "Delete entry", exact: true }).click();
            const deleted = socket.waitForEvent("framereceived", frame => {
                const message = JSON.parse(String(frame.payload));
                return message.action === "delete" && message.data === boundary;
            });
            await peer.locator("#confirmOplogEntryDelete").click();
            await deleted;
            await peer.close();
            await expect(detail).toBeHidden();
            await expect(page.locator(".oplog-split-container")).not.toHaveClass(/oplog-has-selection/);
            await expect(page.locator("#oplog-entry-defaults-modal")).toBeVisible();
        });
    });

    test("losing a committed Create acknowledgement warns before retry", async ({ page, baseURL }) => {
        await withLiveOplog(page, baseURL!, async (url) => {
            await page.addInitScript(() => {
                window.WebSocket = class extends WebSocket {
                    constructor(url: string | URL, protocols?: string | string[]) {
                        super(url, protocols);
                        if (!this.url.includes("/ws/oplog/")) return;
                        this.addEventListener("message", e => {
                            const m = JSON.parse(e.data);
                            if (m.action !== "create_modal_ack") return;
                            e.stopImmediatePropagation();
                            Object.assign(window, { committedEntry: m.entry_id });
                            this.close(4000, "test lost acknowledgement");
                        });
                    }
                };
            });
            await page.goto(url);
            await page.locator("#createNewEntryButton").click();
            await expect.poll(() => page.evaluate("window.committedEntry")).toBeGreaterThan(0);
            await expect(page.getByText("Entry creation unconfirmed", { exact: true })).toBeVisible();
            await expect(page.locator("#createNewEntryButton")).toBeEnabled({ timeout: 15_000 });
            await expect(page.locator("#oplogTableBody tr[data-entry-id]")).toHaveCount(1);
        });
    });
});

test("pagination keeps the next entry when the previous page boundary moves", async ({ page, baseURL }) => {
    test.skip(!process.env.GW_LIVE_WS, "Requires the local Compose stack");
    test.setTimeout(90_000);
    await verifyEditedPageBoundary(page, baseURL!);
});

test("oplog reconnect handles assignment revocation on the local stack", async ({ page, baseURL }) => {
    test.skip(!process.env.GW_LIVE_WS, "Requires the local Compose stack");
    test.setTimeout(90_000);
    await verifyRevokedReconnect(page, baseURL!, "oplog");
});

test("a late detail response cannot restore a deleted deep link", async ({ page }) => {
    const url = "http://oplog.test/oplog/17/entries?entry=42";
    await page.route(url, route => route.fulfill({
        contentType: "text/html",
        body: `<div class="oplog-split-container" data-oplog-id="17" data-evidence-upload-base-url="/entry/"></div>
            <script type="application/json" id="oplog_entry_extra_fields_spec">[]</script>
            <input id="searchInput"><div id="checkboxList" hidden></div>
            <table><tbody id="oplogTableBody"></tbody></table>
            <div id="oplogDetailContent" style="display:none"></div><div id="oplogDetailEmpty">Select an entry</div>`,
    }));
    await page.route("**/evidence/list", route => route.fulfill({ json: { result: "success", evidence: [] } }));
    await page.routeWebSocket("ws://oplog.test/ws/oplog/17/entries", socket => {
        socket.onMessage(frame => {
            const request = JSON.parse(frame.toString());
            if (request.action === "sync") {
                socket.send(JSON.stringify({ ...request, data: [] }));
            } else if (request.action === "fetch_entry" && request.oplogEntryId === 42) {
                socket.send(JSON.stringify({ action: "delete", data: 42 }));
                socket.send(JSON.stringify({ action: "fetch_entry", data: { id: 42, operator_name: "Deleted" } }));
                socket.send(JSON.stringify({ action: "create", data: { id: 43, operator_name: "Surviving entry" } }));
            }
        });
    });
    await page.goto(url);
    await page.addScriptTag({ content: 'const protocol = "ws://"; function jsEscape(v) { return String(v ?? ""); } function displayToastTop() {}' });
    for (const name of ["jquery-3.6.1.min.js", "../vendor/bootstrap/5.3.8/js/bootstrap.bundle.min.js", "jquery.tablesorter.js", "oplog.js"]) {
        await page.addScriptTag({ path: scriptPath(name) });
    }

    const survivor = page.locator("#entry-43");
    await expect(survivor).toBeVisible();
    await expect(page.locator("#oplogDetailContent")).toBeHidden();
    await expect(page.locator("#oplogDetailEmpty")).toBeVisible();
    await survivor.click();
    await expect(page.locator(".oplog-detail-operator")).toHaveText("Surviving entry");
});

test("reconnect restores a paginated deep link and then the user's latest selection", async ({ page }) => {
    const url = "http://oplog.test/oplog/17/entries?entry=42";
    const fallbackConnections: number[] = [];
    let interruptedRestore = false;
    await page.route(url, route => route.fulfill({
        contentType: "text/html",
        body: `<div class="oplog-split-container" data-oplog-id="17" data-evidence-upload-base-url="/entry/"></div>
            <script type="application/json" id="oplog_entry_extra_fields_spec">[]</script>
            <div id="connectionStatus"></div><input id="searchInput" value="Entry"><div id="checkboxList" hidden></div>
            <table><tbody id="oplogTableBody"></tbody></table><div id="oplogDetailContent"></div><div id="edit-modal"></div>`,
    }));
    await page.route("**/evidence/list", route => route.fulfill({ json: { result: "success", evidence: [] } }));
    const sockets: WebSocketRoute[] = [];
    await page.routeWebSocket("ws://oplog.test/ws/oplog/17/entries", socket => {
        sockets.push(socket);
        const connection = sockets.length;
        socket.onMessage(message => {
            const request = JSON.parse(message.toString());
            if (request.action === "fetch_entry") {
                fallbackConnections.push(connection);
                socket.send(JSON.stringify({action: "entry_unavailable", oplogEntryId: request.oplogEntryId}));
                return;
            }
            // Interrupt the second page with a filtered live update before its stale reply arrives.
            if (connection === 2 && request.offset === 1 && !interruptedRestore) {
                interruptedRestore = true;
                socket.send(JSON.stringify({ action: "create", data: { id: 41, operator_name: "Entry updated" } }));
            }
            const id = (connection >= 4 ? [42] : [41, 42])[request.offset];
            const data = id ? [{ id, operator_name: `Entry ${id}, connection ${connection}` }] : [];
            socket.send(JSON.stringify({ ...request, data }));
        });
    });
    await page.goto(url + "#entry-42");
    await page.clock.install();
    await page.addScriptTag({ content: 'const protocol = "ws://"; function jsEscape(v) { return String(v ?? ""); } function displayToastTop() {}' });
    for (const name of ["jquery-3.6.1.min.js", "../vendor/bootstrap/5.3.8/js/bootstrap.bundle.min.js", "jquery.tablesorter.js", "oplog.js"]) {
        await page.addScriptTag({ path: scriptPath(name) });
    }

    const detail = page.locator("#oplogDetailContent .oplog-detail-operator");
    await expect(detail).toHaveText("Entry 42, connection 1");
    await sockets[0].close({ code: 1011 });
    await expect(page.locator("#connectionStatus")).toHaveText("Disconnected");
    await page.clock.fastForward(5000);
    await expect(detail).toHaveText("Entry 42, connection 2");
    expect(interruptedRestore).toBe(true);
    await expect(page.locator("#entry-42")).toHaveAttribute("aria-selected", "true");

    await page.locator("#entry-41").click();
    await expect(detail).toHaveText("Entry 41, connection 2");
    await sockets[1].close({ code: 1011 });
    await expect(page.locator("#connectionStatus")).toHaveText("Disconnected");
    await page.clock.fastForward(10000);
    await expect(detail).toHaveText("Entry 41, connection 3");
    await expect(page.locator("#entry-41")).toHaveAttribute("aria-selected", "true");
    // Entry 41 disappears while offline. Later reconnects must not scan for it again.
    await sockets[2].close({ code: 1011 });
    await expect(page.locator("#connectionStatus")).toHaveText("Disconnected");
    await page.clock.fastForward(20000);
    await expect.poll(() => fallbackConnections).toEqual([4]);
    await expect(page.locator("#entry-42")).toBeVisible();
    await sockets[3].close({ code: 1011 });
    await expect(page.locator("#connectionStatus")).toHaveText("Disconnected");
    await page.clock.fastForward(30000);
    await expect(page.locator("#entry-42")).toContainText("connection 5");
    expect(fallbackConnections).toEqual([4]);
});
