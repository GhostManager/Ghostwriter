import { expect, test } from "@playwright/test";
import { withLiveOplog } from "./fixtures/oplog_integrity";

test.describe("committed oplog updates", () => {
    test.skip(!process.env.GW_LIVE_WS, "Requires the local Compose stack");
    test.setTimeout(90_000);

    test("a connected viewer sees committed recording uploads and removals", async ({ page, baseURL }) => {
        await withLiveOplog(page, baseURL!, async (url, action) => {
            const id = JSON.parse(action("create-recording-entry"));
            await page.goto(url);
            const empty = page.locator(`#recording-dropzone-${id}`);
            await expect(empty).toBeVisible();
            const headers = { "X-CSRFToken": (await page.locator(".oplog-split-container").getAttribute("data-csrf-token"))! };
            const endpoint = new URL(`/oplog/entry/${id}/recording/`, url);
            const uploaded = await page.request.post(new URL("upload", endpoint).href, {
                headers,
                multipart: { recording_file: {
                    name: "live.cast", mimeType: "application/json",
                    buffer: Buffer.from('{"version":2,"width":80,"height":24}\n[0.1,"o","hello"]\n'),
                } },
            });
            expect(uploaded.ok()).toBeTruthy();
            const recording = await uploaded.json();
            expect(recording.result).toBe("success");
            await expect(page.getByRole("link", { name: "Download Recording" })).toHaveAttribute("href", recording.recording_url);
            const removed = await page.request.post(new URL("delete", endpoint).href, { headers });
            expect((await removed.json()).result).toBe("success");
            await expect(empty).toBeVisible();
        });
    });

    test("a delayed callback publishes clean rich text and preserves a cleared date", async ({ page, baseURL }) => {
        await withLiveOplog(page, baseURL!, async (url, action) => {
            action("create-entry");
            const broadcasts: { start_date: string; description: string; comments: string }[] = [];
            page.on("websocket", socket => {
                if (!socket.url().includes("/ws/oplog/")) return;
                socket.on("framereceived", frame => {
                    const message = JSON.parse(frame.payload.toString());
                    if (message.action === "create" && message.data.operator_name === "Callback verified")
                        broadcasts.push(message.data);
                });
            });
            await page.goto(url);
            await expect(page.locator("#oplogTableBody tr[data-entry-id]")).toHaveCount(1);
            const clean = { description: "<p>Reviewed description</p>", comments: "<p>Reviewed comment</p>" };
            expect(JSON.parse(action("deliver-edited-entry"))).toEqual({ ...clean, start_date: null });
            await expect.poll(() => broadcasts.length).toBeGreaterThan(0);
            for (const entry of broadcasts) expect(entry).toMatchObject({ ...clean, start_date: "" });
            await expect(page.locator(".oplog-detail-operator")).toHaveText("Callback verified");
            await expect(page.locator(".oplog-detail-date")).toHaveText("");
        });
    });

    test("an unrelated edit keeps a sanitized start date empty", async ({ page, baseURL }) => {
        await withLiveOplog(page, baseURL!, async (url, action) => {
            action("create-entry");
            action("sanitize-dates");
            await page.goto(url);
            await page.getByRole("button", { name: "Edit entry", exact: true }).click();
            const modal = page.locator("#edit-modal");
            const start = modal.locator('[name="start_date"]');
            await expect(start).toHaveValue("");
            await expect(start).toHaveJSProperty("required", false);
            await modal.locator('[name="operator_name"]').fill("Edited after sanitization");
            await modal.getByRole("button", { name: "Save Entry" }).click();
            await expect(modal).toBeHidden();
            await page.reload();
            await expect(page.locator(".oplog-detail-operator")).toHaveText("Edited after sanitization");
            await expect(page.locator(".oplog-detail-date")).toHaveText("");
        });
    });

    test("date sanitization refreshes an active page boundary", async ({ page, baseURL }) => {
        await withLiveOplog(page, baseURL!, async (url, action) => {
            const ids: number[] = JSON.parse(action("seed-pages"));
            await page.goto(url);
            const rows = page.locator("#oplogTableBody tr[data-entry-id]");
            await expect(rows).toHaveCount(100, { timeout: 20_000 });
            await expect(page.locator(`#entry-${ids[0]}`)).toHaveCount(0);
            action("sanitize-dates");
            await expect(page.locator(".oplog-detail-date")).toHaveText("");
            await expect(rows).toHaveCount(100);
            await page.locator("#oplogListScroll").evaluate(el => { el.scrollTop = el.scrollHeight; });
            await expect(rows).toHaveCount(ids.length);
            const loaded = await rows.evaluateAll(elements => elements.map(el => Number(el.getAttribute("data-entry-id"))));
            expect(loaded.sort((a, b) => a - b)).toEqual(ids.sort((a, b) => a - b));
        });
    });
});
