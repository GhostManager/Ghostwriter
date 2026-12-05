import { expect, test } from "@playwright/test";

const username = process.env.GW_E2E_USERNAME ?? "";
const password = process.env.GW_E2E_PASSWORD ?? "";
const image =
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGMI2FD4HwAFNgJxTNAAbAAAAABJRU5ErkJggg==";

test.skip(
    !username || !password,
    "Set GW_E2E_USERNAME and GW_E2E_PASSWORD for an account with access to an editable report finding."
);

test("a report finding starts the editor and opens evidence upload on image paste", async ({
    page,
}) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));

    await page.goto("/reporting/findings/?on_reports=on");
    const login = page.locator(".auth-login-form");
    await login.locator('[name="login"]').fill(username);
    await login.locator('[name="password"]').fill(password);
    await login.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/reporting\/findings\/\?on_reports=on$/);

    const editFinding = page
        .locator('a[href^="/reporting/reports/findings/update/"]')
        .first();
    await expect(
        editFinding,
        "The account needs an editable report finding"
    ).toBeVisible();
    await editFinding.click();
    await expect(page).toHaveURL(
        /\/reporting\/reports\/findings\/update\/\d+$/
    );

    await page.getByRole("tab", { name: "Technical" }).click();
    const editor = page
        .getByRole("tabpanel", { name: "Technical" })
        .locator(".tiptap")
        .first();
    await expect(editor).toBeVisible();
    await expect(editor).toHaveAttribute("contenteditable", "true");
    await editor.focus();

    // Supply the clipboard file without depending on the host clipboard or uploading evidence.
    const handled = await editor.evaluate((element, png) => {
        const clipboardData = new DataTransfer();
        const bytes = Uint8Array.from(atob(png), (char) => char.charCodeAt(0));
        clipboardData.items.add(
            new File([bytes], "pasted-evidence.png", { type: "image/png" })
        );
        const paste = new ClipboardEvent("paste", {
            clipboardData,
            bubbles: true,
            cancelable: true,
        });
        element.dispatchEvent(paste);
        return paste.defaultPrevented;
    }, image);

    expect(handled).toBe(true);
    const upload = page.getByRole("dialog", { name: "Upload evidence" });
    await expect(upload).toBeVisible();
    await expect(upload.getByLabel("Friendly name")).toHaveValue(
        "pasted-evidence"
    );
    expect(errors).toEqual([]);
});
