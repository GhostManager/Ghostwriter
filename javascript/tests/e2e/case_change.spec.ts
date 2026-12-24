import { expect, test } from "@playwright/test";
import {
    buildEditorAssets,
    renderEditor,
    type EditorAssets,
} from "./fixtures/editor";

let assets: EditorAssets;

test.beforeAll(async () => {
    assets = await buildEditorAssets();
});

test("Shift+F3 cycles selected text and preserves formatting", async ({
    page,
}) => {
    await renderEditor(
        page,
        assets,
        "light",
        "<p>before '<strong>gHo</strong>st's <em>WRITER</em>' after</p>"
    );
    const paragraph = page.locator(".tiptap p");
    await paragraph.evaluate((element) => {
        (element.parentElement as HTMLElement).focus();
        window
            .getSelection()!
            .setBaseAndExtent(
                element.firstChild!,
                "before ".length,
                element.querySelector("em")!.firstChild!,
                6
            );
    });

    for (const [first, rest, last] of [
        ["gho", "st's", "writer"],
        ["Gho", "st's", "Writer"],
        ["GHO", "ST'S", "WRITER"],
        ["gho", "st's", "writer"],
    ]) {
        await page.keyboard.press("Shift+F3");
        await expect(paragraph).toHaveText(
            `before '${first}${rest} ${last}' after`
        );
        await expect(paragraph.locator("strong")).toHaveText(first);
        await expect(paragraph.locator("em")).toHaveText(last);
        await expect
            .poll(() => page.evaluate(() => window.getSelection()!.toString()))
            .toBe(`'${first}${rest} ${last}`);
    }
});

test("case cycling keeps the selection when uppercase expands a character", async ({
    page,
}) => {
    await renderEditor(page, assets, "dark", "<p>große auﬂage</p>");
    const paragraph = page.locator(".tiptap p");
    await paragraph.click();
    await page.keyboard.press("Shift+F3");
    await expect(paragraph).toHaveText("große auﬂage");

    await page.keyboard.press("ControlOrMeta+a");
    await page.getByRole("button", { name: "Misc" }).click();
    await page
        .getByRole("menuitem", { name: "Cycle Text Case (Shift+F3)" })
        .click();
    await expect(paragraph).toHaveText("Große Auﬂage");
    await expect(page.locator(".tiptap")).toBeFocused();
    await page.keyboard.press("Shift+F3");
    await expect(paragraph).toHaveText("GROßE AUFLAGE");
    await page.keyboard.press("Shift+F3");
    await expect(paragraph).toHaveText("große auflage");
});

test("read-only selection disables the case menu and rejects case changes", async ({
    page,
}) => {
    await renderEditor(page, assets, "light", "<p>Read Only</p>");
    const editor = page.locator(".tiptap");
    const changed = await editor.evaluate((element) => {
        const { editor } = element as HTMLElement & {
            editor: import("@tiptap/core").Editor;
        };
        editor.commands.selectAll();
        editor.setEditable(false);
        return editor.commands.changeCase("cycle");
    });
    expect(changed).toBe(false);
    await page.getByRole("button", { name: "Misc" }).click();
    await expect(
        page.getByRole("menuitem", { name: "Cycle Text Case (Shift+F3)" })
    ).toHaveAttribute("aria-disabled", "true");
    await expect(editor).toHaveText("Read Only");
});

test("Word case cycling preserves an initial sharp S", async ({ page }) => {
    await renderEditor(page, assets, "light", "<p>ßeta</p>");
    const paragraph = page.locator(".tiptap p");
    await paragraph.click();
    await page.keyboard.press("ControlOrMeta+a");
    for (const expected of ["ßeta", "ßETA", "ßeta", "ßeta", "ßETA"]) {
        await page.keyboard.press("Shift+F3");
        await expect(paragraph).toHaveText(expected);
    }
});

test("lowercase uses word context across marks and preserves their boundaries", async ({
    page,
}) => {
    await renderEditor(page, assets, "light", "<p>İΟ<strong>Σ</strong> ΟΣ</p>");
    const paragraph = page.locator(".tiptap p");
    await paragraph.click();
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.press("Shift+F3");
    await expect(paragraph).toHaveText("i\u0307ος ος");
    await expect(paragraph.locator("strong")).toHaveText("ς");
});

test("case cycling preserves ech-yiwn in Armenian names", async ({ page }) => {
    await renderEditor(page, assets, "light", "<p>երևան տաթև</p>");
    const paragraph = page.locator(".tiptap p");
    await paragraph.click();
    await page.keyboard.press("ControlOrMeta+a");
    for (const expected of ["Երևան Տաթև", "ԵՐևԱՆ ՏԱԹև", "երևան տաթև"]) {
        await page.keyboard.press("Shift+F3");
        await expect(paragraph).toHaveText(expected);
    }
});

test("distinguishes Unicode title and uppercase forms", async ({ page }) => {
    await renderEditor(page, assets, "light", "<p>ǆungla ᾳ აბ</p>");
    const paragraph = page.locator(".tiptap p");
    await paragraph.click();
    await page.keyboard.press("ControlOrMeta+a");
    for (const expected of ["ǅungla ᾼ აბ", "ǄUNGLA ΑΙ ᲐᲑ", "ǆungla αι აბ"]) {
        await page.keyboard.press("Shift+F3");
        await expect(paragraph).toHaveText(expected);
    }
});

test("moving the selection starts a fresh cycle after an invisible title step", async ({
    page,
}) => {
    await renderEditor(page, assets, "light", "<p>ßeta</p>");
    const paragraph = page.locator(".tiptap p");
    await paragraph.click();
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.press("Shift+F3");
    const selectionIsEmpty = () =>
        paragraph.evaluate((element) => {
            const view = element.closest(".tiptap") as HTMLElement & {
                editor: import("@tiptap/core").Editor;
            };
            return view.editor.state.selection.empty;
        });
    await page.keyboard.press("ArrowRight");
    await expect.poll(selectionIsEmpty).toBe(true);
    await page.keyboard.press("ControlOrMeta+a");
    await expect.poll(selectionIsEmpty).toBe(false);
    await page.keyboard.press("Shift+F3");
    await expect(paragraph).toHaveText("ßeta");
    await page.keyboard.press("Shift+F3");
    await expect(paragraph).toHaveText("ßETA");
});

test("case changes sync expanded text and its marks to another editor", async ({
    page,
    context,
}) => {
    const collaborativeAssets = await buildEditorAssets(
        "tests/e2e/fixtures/collaborative_editor.tsx"
    );
    const peer = await context.newPage();
    await renderEditor(
        page,
        collaborativeAssets,
        "light",
        "<p>auﬂage <strong>ﬂuss</strong> groß</p>"
    );
    await renderEditor(peer, collaborativeAssets, "light", "");
    const source = page.locator(".tiptap p");
    await expect(source).toHaveText("auﬂage ﬂuss groß");
    await source.click();
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.press("Shift+F3");
    await expect(source).toHaveText("Auﬂage Fluss Groß");
    await page.keyboard.press("Shift+F3");
    await expect(source).toHaveText("AUFLAGE FLUSS GROß");
    const update = await page.evaluate(() =>
        window.commentTestSync.readUpdate()
    );
    await peer.evaluate(
        (update) => window.commentTestSync.applyUpdate(update),
        update
    );
    const synced = peer.locator(".tiptap");
    await expect(synced).toHaveText("AUFLAGE FLUSS GROß");
    await expect(synced.locator("strong")).toHaveText("FLUSS");
});
