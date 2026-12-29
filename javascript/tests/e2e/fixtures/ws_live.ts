import { expect, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const fixtureSource = readFileSync(new URL("./ws_live_fixture.py", import.meta.url), "utf8");
const root = fileURLToPath(new URL("../../../../", import.meta.url));

function fixture(action: string, name: string, cookie = "") {
    const args = [action, name, cookie].map((value) => JSON.stringify(value)).join(", ");
    return execFileSync("docker", ["compose", "-f", "local.yml", "exec", "-T", "django",
        "python", "manage.py", "shell", "--no-imports"], {
        cwd: root, encoding: "utf8",
        input: fixtureSource + "\nimport json\nprint(json.dumps(fixture(" + args + ")))\n",
    }).trim();
}

export async function verifyRevokedReconnect(page: Page, baseURL: string, kind: "report" | "oplog") {
    const name = "ws-test-" + randomUUID();
    const { path, socket, cookieName, cookie } = JSON.parse(fixture("setup-" + kind, name));
    try {
        await page.context().addCookies([{ name: cookieName, value: cookie, url: baseURL }]);
        await page.addInitScript((target) => {
            const connections: WebSocket[] = [];
            const closes: number[] = [];
            const messages: string[] = [];
            Object.assign(window, { connections, closes, messages });
            window.WebSocket = class extends WebSocket {
                constructor(url: string | URL, protocols?: string | string[]) {
                    super(url, protocols);
                    if (new URL(this.url).pathname === target) {
                        connections.push(this);
                        this.addEventListener("close", (e) => closes.push(e.code));
                        this.addEventListener("message", (e) => messages.push(e.data));
                    }
                }
            };
        }, socket);
        await page.goto(new URL(path, baseURL).href);
        const states = () => page.evaluate<number[]>("connections.map(s => s.readyState)");
        await expect.poll(states).toEqual([1]);
        await page.clock.install({ time: new Date("2030-01-01T12:00:00Z") });
        await page.clock.pauseAt(new Date("2030-01-01T12:00:01Z"));
        const interrupt = () => page.evaluate("connections.at(-1).close(4000, 'test interruption')");
        await interrupt();
        await expect.poll(states).toEqual([3]);
        if (kind === "oplog") fixture("create-entry", name);
        await page.clock.fastForward(5000);
        await expect.poll(states).toEqual([3, 1]);
        if (kind === "report") fixture("publish", name);
        await expect.poll(() => page.evaluate<string[]>("messages.slice()"))
            .toContainEqual(expect.stringContaining(name));

        await interrupt();
        await expect.poll(() => page.evaluate("closes.slice()")).toEqual([4000, 4000]);
        fixture("revoke", name);
        const delivered = await page.evaluate("messages.length");
        // The second interruption occurs before the replacement is healthy.
        await page.clock.fastForward(10000);
        await expect.poll(() => page.evaluate("closes.slice()")).toEqual([4000, 4000, 4403]);
        if (kind === "oplog") {
            await expect(page.locator("#oplogEmptyTitle")).toHaveText("Access ended");
            await expect(page.locator("#oplogTableNoEntries")).toBeVisible();
            await expect(page.locator("#oplogTableLoading")).toBeHidden();
            await expect(page.locator("#searchInput")).toBeDisabled();
        }
        await page.clock.fastForward(60_000);
        expect(await states()).toEqual([3, 3, 3]);
        expect(await page.evaluate("messages.length")).toBe(delivered);
    } finally {
        await page.close();
        fixture("cleanup", name, cookie);
    }
}

export async function withLiveOplog(page: Page, baseURL: string, run: (
    url: string, action: (name: string) => string
) => Promise<void>) {
    const name = "ws-page-" + randomUUID();
    const { path, cookieName, cookie } = JSON.parse(fixture("setup-oplog", name));
    try {
        await page.context().addCookies([{ name: cookieName, value: cookie, url: baseURL }]);
        // Hasura can echo bulk fixture inserts long after setup. Exercise the page as if
        // those historical notifications arrived before the browser connected.
        await page.addInitScript((fixtureName) => {
            window.WebSocket = class extends WebSocket {
                constructor(url: string | URL, protocols?: string | string[]) {
                    super(url, protocols);
                    if (!this.url.includes("/ws/oplog/")) return;
                    this.addEventListener("message", event => {
                        const message = JSON.parse(event.data);
                        if (event.isTrusted && message.action === "create" && message.data.operator_name === fixtureName)
                            event.stopImmediatePropagation();
                    });
                }
            };
        }, name);
        await run(new URL(path, baseURL).href, action => fixture(action, name));
    } finally {
        await page.close();
        fixture("cleanup", name, cookie);
    }
}

export async function verifyEditedPageBoundary(page: Page, baseURL: string) {
    await withLiveOplog(page, baseURL, async (url, action) => {
        const { unseen, boundary } = JSON.parse(action("seed-pages"));
        await page.goto(url);
        const rows = page.locator("#oplogTableBody tr[data-entry-id]");
        await expect(rows).toHaveCount(100, { timeout: 20_000 });
        await expect(page.locator(`#entry-${unseen}`)).toHaveCount(0);
        action("move-page-boundary");
        await expect(page.locator(`#entry-${boundary}`)).toContainText("Moved boundary");
        await page.locator("#oplogListScroll").evaluate(element => { element.scrollTop = element.scrollHeight; });
        await expect(page.locator(`#entry-${unseen}`)).toHaveCount(1);
        await expect(rows).toHaveCount(101);
    });
}
