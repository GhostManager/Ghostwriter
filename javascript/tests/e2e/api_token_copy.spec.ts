import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const token = "sample.api-token.for-testing";
const templates = new URL("../../../ghostwriter/users/templates/users/", import.meta.url);
const jquery = new URL("../../../ghostwriter/static/js/jquery-3.6.1.min.js", import.meta.url);

test.beforeEach(async ({ page }) => {
    const [profile, modal] = await Promise.all([
        readFile(new URL("profile.html", templates), "utf8"),
        readFile(new URL("snippets/token_value_modal.html", templates), "utf8"),
    ]);
    const copyScript = profile.match(/let tokenCopyPending = false;[\s\S]*?(?=function showReplacementTokenModal)/)?.[0];
    if (!copyScript) throw new Error("Missing token copy handler");

    await page.setContent(
        modal
            .replaceAll("{{ modal_id }}", "confirm-token-modal")
            .replace("{{ title }}", "Your New Token")
            .replace('{{ token|default_if_none:"" }}', token)
            .replace('aria-hidden="true">', 'role="dialog">'),
    );
    await page.addScriptTag({ path: fileURLToPath(jquery) });
    await page.addScriptTag({ content: copyScript });
});

test("repeated keyboard activation starts only one pending clipboard write", async ({ page }) => {
    const writes: string[] = [];
    let finishWrite!: () => void;
    const pendingWrite = new Promise<void>((resolve) => {
        finishWrite = resolve;
    });
    await page.exposeFunction("writeTestClipboard", (value: string) => {
        writes.push(value);
        return pendingWrite;
    });
    await page.evaluate(() => {
        Object.defineProperty(navigator, "clipboard", {
            value: { writeText: Reflect.get(window, "writeTestClipboard") },
        });
    });

    const copy = page.getByRole("button", { name: "Copy", exact: true });
    await copy.focus();
    try {
        await page.keyboard.press("Enter");
        await expect(copy).toHaveAttribute("aria-disabled", "true");
        await page.keyboard.press("Enter");
        await expect.poll(() => writes).toEqual([token]);
    } finally {
        finishWrite();
    }

    const copied = page.getByRole("button", { name: "Copied" });
    await expect(copied).toBeEnabled();
    await expect(copied).toBeFocused();
    await expect(page.getByRole("status")).toHaveText("Token copied to clipboard.");
    expect(writes).toEqual([token]);
});

test("clipboard rejection focuses and selects the read-only token for keyboard copying", async ({ page }) => {
    await page.evaluate(() => {
        Object.defineProperty(navigator, "clipboard", {
            value: { writeText: () => Promise.reject(new Error("Clipboard denied")) },
        });
    });

    const field = page.getByRole("textbox", { name: "Token value" });
    await page.keyboard.press("Tab");
    await expect(field).toBeFocused();
    await expect(field).not.toBeEditable();
    await expect(field).toHaveValue(token);
    await page.keyboard.press("Tab");
    const copy = page.getByRole("button", { name: "Copy", exact: true });
    await expect(copy).toBeFocused();
    await page.keyboard.press("Enter");

    await expect(page.getByRole("status")).toContainText("Select and copy the token manually");
    await expect(copy).toBeEnabled();
    await expect(field).toBeFocused();
    const selection = await field.evaluate((textarea: HTMLTextAreaElement) =>
        textarea.value.slice(textarea.selectionStart, textarea.selectionEnd),
    );
    expect(selection).toBe(token);
});
