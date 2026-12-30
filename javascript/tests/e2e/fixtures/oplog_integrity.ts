import type { Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const fixtureSource = readFileSync(new URL("./oplog_integrity.py", import.meta.url), "utf8");
const root = fileURLToPath(new URL("../../../../", import.meta.url));

function fixture(action: string, name: string, cookie = "") {
    const args = [action, name, cookie].map((value) => JSON.stringify(value)).join(", ");
    return execFileSync("docker", ["compose", "-f", "local.yml", "exec", "-T", "django",
        "python", "manage.py", "shell", "--no-imports"], {
        cwd: root, encoding: "utf8",
        input: fixtureSource + "\nimport json\nprint(json.dumps(fixture(" + args + ")))\n",
    }).trim();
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
