import { expect, test } from "@playwright/test";
import {
    buildEditorAssets,
    renderEditor,
    type EditorAssets,
} from "./fixtures/editor";

let assets: EditorAssets;
test.beforeAll(async () => {
    assets = await buildEditorAssets(
        "tests/e2e/fixtures/collaborative_editor.tsx"
    );
});

test("the inline comment listener waits for the editor view", async ({
    page,
}) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    const deferredAssets = await buildEditorAssets(
        "tests/e2e/fixtures/deferred_editor_view.tsx"
    );
    const comments = encodeURIComponent(
        JSON.stringify([
            {
                author: "Reviewer",
                comment: "Review this",
                timestamp: "2026-11-06T12:00:00Z",
            },
        ])
    );
    await renderEditor(
        page,
        deferredAssets,
        "light",
        `<p><span data-gw-comments="${comments}">Commented text</span></p>`
    );

    const editor = page.locator(".tiptap");
    await editor.locator(".gw-comment").click();
    const thread = page.getByRole("dialog", { name: "Comments", exact: true });
    await expect(thread.locator(".gw-comment-text")).toHaveText("Review this");
    expect(pageErrors).toEqual([]);
});

test("evidence controls wait for the editor view", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    await page.addInitScript(() => {
        window.deferredEditorControl = "evidence";
    });
    const deferredAssets = await buildEditorAssets(
        "tests/e2e/fixtures/deferred_editor_view.tsx"
    );
    await renderEditor(page, deferredAssets);

    const editor = page.locator(".tiptap");
    await editor.dispatchEvent("openevidencemodal");
    await expect(
        page.getByRole("dialog", { name: "Insert evidence", exact: true })
    ).toBeVisible();
    expect(pageErrors).toEqual([]);
});

test("standalone editors do not offer comments", async ({ page }) => {
    const standaloneAssets = await buildEditorAssets();
    await renderEditor(
        page,
        standaloneAssets,
        "light",
        '<p>Project description</p><div class="richtext-evidence" data-evidence-id="42"></div>'
    );
    await page.locator(".tiptap").selectText();
    await expect(
        page.getByRole("button", { name: "Bold", exact: true })
    ).toBeVisible();
    await expect(
        page.getByRole("button", { name: "Comment", exact: true })
    ).toHaveCount(0);
    await expect(
        page.getByRole("button", { name: /evidence comment/i })
    ).toHaveCount(0);
});

const evidenceInsertion =
    '<div class="richtext-evidence" data-evidence-id="42"></div>';

test("comments pane groups text marks, jumps to both anchors, and filters resolved threads", async ({
    page,
}, testInfo) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const entry = {
        author: "Reviewer",
        comment: "Check wording",
        timestamp: "2026-11-06T12:00:00Z",
    };
    const textMark = encodeURIComponent(JSON.stringify([entry]));
    const overlappingMark = encodeURIComponent(
        JSON.stringify([
            entry,
            {
                author: "Author",
                comment: "Already updated",
                timestamp: "2026-11-06T12:01:00Z",
            },
        ])
    );
    const independentMark = encodeURIComponent(
        JSON.stringify([
            {
                author: "Reviewer",
                comment: "Separate note",
                timestamp: "2026-11-06T12:02:00Z",
            },
        ])
    );
    await renderEditor(
        page,
        assets,
        "dark",
        `<p><span data-gw-comments="${textMark}">Review <strong><span data-gw-comments="${overlappingMark}"><span data-gw-comments="${independentMark}">this</span></span></strong> passage</span></p>${"<p>Narrative detail</p>".repeat(45)}${evidenceInsertion}`
    );
    await page.getByRole("button", { name: "Add evidence comment" }).click();
    const dialog = page.getByRole("dialog");
    await dialog
        .getByLabel("Comment", { exact: true })
        .fill("Verify attachment");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();

    const toggle = page.getByRole("button", { name: "Comments", exact: true });
    const pane = page.getByRole("complementary", { name: "Editor comments" });
    await toggle.focus();
    const tooltip = page.getByRole("tooltip");
    await expect(tooltip.locator(".tooltip-inner")).toHaveText(
        "Show/hide comment threads on the side"
    );
    await expect(pane).toHaveCount(0);
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await page.mouse.move(0, 0);
    await toggle.hover();
    await expect(tooltip).toHaveText("Hide the comments pane");
    await page.mouse.move(0, 0);
    await expect(tooltip).toHaveCount(0);
    await expect(pane.getByRole("article")).toHaveCount(3);
    const text = pane
        .getByRole("article")
        .filter({ hasText: "Review this passage" });
    const evidence = pane
        .getByRole("article")
        .filter({ hasText: "Example evidence" });
    await expect(text).toContainText("2 comments");
    await expect(evidence).toContainText("Verify attachment");
    const canvas = (await page
        .locator(".collab-editor-content")
        .boundingBox())!;
    expect((await pane.boundingBox())!.x).toBeGreaterThanOrEqual(
        canvas.x + canvas.width - 1
    );
    await expect(pane).toBeInViewport();
    await page.screenshot({ path: testInfo.outputPath("comments-pane.png") });

    await text.getByRole("button", { name: "Jump to comment" }).click();
    await expect(text).toHaveAttribute("aria-current", "true");
    await expect(page.locator(".tiptap .gw-comment").first()).toBeInViewport();
    await evidence.getByRole("button", { name: "Jump to comment" }).click();
    await expect(
        page.locator(".node-evidence.ProseMirror-selectednode")
    ).toHaveCount(1);
    await expect(page.locator(".node-evidence")).toBeInViewport();
    await expect(evidence).toHaveAttribute("aria-current", "true");
    await page
        .getByRole("button", { name: "View evidence comments (1)" })
        .click();
    await expect(dialog).toHaveCount(0);
    await evidence.getByRole("button", { name: "Open thread" }).click();
    await expect(dialog).toContainText("Verify attachment");
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await text.getByRole("button", { name: "Open thread" }).click();
    await expect(dialog.locator(".gw-comment-text")).toHaveText([
        "Check wording",
        "Already updated",
    ]);
    await dialog.getByLabel("Add a reply").fill("Looks good");
    await dialog.getByRole("button", { name: "Resolve", exact: true }).click();
    await expect(text).toHaveCount(0);
    await expect(
        pane.getByRole("article").filter({ hasText: "Separate note" })
    ).toBeVisible();
    await pane.getByLabel("Show resolved").check();
    await expect(text).toContainText("3 comments");
    await expect(text).toContainText("Resolved");

    await page.setViewportSize({ width: 390, height: 844 });
    await expect(pane).toBeVisible();
    expect(
        await page.evaluate(() => document.documentElement.scrollWidth)
    ).toBeLessThanOrEqual(390);
    await pane.getByRole("button", { name: "Close comments pane" }).click();
    await expect(toggle).toBeFocused();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(pane).toHaveCount(0);
});

for (const theme of ["light", "dark"]) {
    test(`text evidence keeps its theme colors when selected in ${theme} mode`, async ({
        page,
    }, testInfo) => {
        await renderEditor(page, assets, theme, "<p>Narrative</p>");
        await page.route("**/reporting/evidence/download/43", (route) =>
            route.fulfill({
                contentType: "text/plain",
                body: "Example transcript\nSecond line",
            })
        );
        const editor = page.locator(".tiptap");
        await editor.evaluate((element) => {
            const { editor } = element as HTMLElement & {
                editor: import("@tiptap/core").Editor;
            };
            editor.commands.setContent(
                '<p>Narrative</p><div class="richtext-evidence" data-evidence-id="43"></div>'
            );
        });
        const preview = editor.locator("pre.richtext-evidence-text");
        const code = preview.locator("code");
        await expect(code).toHaveText("Example transcript\nSecond line");
        const color =
            theme === "dark" ? "rgb(240, 241, 242)" : "rgb(48, 57, 67)";
        await expect(code).toHaveCSS("color", color);
        const addComment = editor.getByRole("button", {
            name: "Add evidence comment",
        });
        await expect(addComment).toHaveCSS("color", color);
        await expect(addComment).toHaveCSS(
            "background-color",
            theme === "dark" ? "rgb(35, 37, 39)" : "rgb(255, 255, 255)"
        );
        await expect(addComment).not.toHaveCSS(
            "border-top-color",
            "rgba(0, 0, 0, 0)"
        );
        await expect(addComment).toHaveAttribute(
            "title",
            "Add evidence comment"
        );
        await expect(
            addComment.locator(".gw-evidence-comment-count")
        ).toHaveCount(0);
        await expect(addComment).toHaveCSS("position", "absolute");
        const card = editor.locator(".richtext-evidence");
        const inset = await card.evaluate((element) => {
            const cardBox = element.getBoundingClientRect();
            const buttonBox = element
                .querySelector(".gw-evidence-comment-button")!
                .getBoundingClientRect();
            return {
                top: buttonBox.top - cardBox.top,
                right: cardBox.right - buttonBox.right,
            };
        });
        expect(inset.top).toBeCloseTo(12, 0);
        expect(inset.right).toBeCloseTo(16, 0);
        await card.screenshot({
            path: testInfo.outputPath(`add-evidence-comment-${theme}.png`),
        });
        await editor.evaluate((element) => {
            const { editor } = element as HTMLElement & {
                editor: import("@tiptap/core").Editor;
            };
            editor.commands.setNodeSelection(
                editor.state.doc.firstChild!.nodeSize
            );
        });
        const selected = editor.locator(
            ".node-evidence.ProseMirror-selectednode"
        );
        const selectedCard = selected.locator(".richtext-evidence");
        await expect(selectedCard).toHaveCSS("outline-width", "2px");
        await expect(selectedCard).toHaveCSS("outline-offset", "-2px");
        await expect(selectedCard).toHaveCSS(
            "background-color",
            /^color\(srgb /
        );
        await expect(selected.locator("pre code")).toHaveCSS("color", color);
        await selected.screenshot({
            path: testInfo.outputPath(`text-evidence-${theme}.png`),
        });
        await addComment.click();
        const dialog = page.getByRole("dialog");
        await dialog
            .getByLabel("Comment", { exact: true })
            .fill("Check alignment");
        await dialog.getByRole("button", { name: "Save", exact: true }).click();
        const badge = card.locator(".gw-evidence-comment-count");
        await expect(badge).toHaveText("1");
        const edgeDifference = await card.evaluate((element) => {
            const buttonBox = element
                .querySelector(".gw-evidence-comment-button")!
                .getBoundingClientRect();
            const previewBox = element
                .querySelector(".richtext-evidence-text")!
                .getBoundingClientRect();
            return Math.abs(buttonBox.right - previewBox.right);
        });
        expect(edgeDifference).toBeLessThan(1);
        await card.screenshot({
            path: testInfo.outputPath(`evidence-comment-aligned-${theme}.png`),
        });
    });
}

test("evidence threads belong to the individual insertion", async ({
    page,
}, testInfo) => {
    await renderEditor(
        page,
        assets,
        "dark",
        `<p>Narrative</p>${evidenceInsertion}${evidenceInsertion}`
    );
    const cards = page.locator(".tiptap .richtext-evidence");
    const first = cards.nth(0);
    const second = cards.nth(1);
    const dialog = page.getByRole("dialog", { name: /comment/i });
    const button = (name: string) =>
        dialog.getByRole("button", { name, exact: true });

    await first.getByRole("button", { name: "Add evidence comment" }).click();
    await dialog.getByLabel("Comment", { exact: true }).fill("First placement");
    await button("Save").click();
    await second.getByRole("button", { name: "Add evidence comment" }).click();
    await dialog
        .getByLabel("Comment", { exact: true })
        .fill("Second placement");
    await button("Save").click();

    const openThread = first.getByRole("button", {
        name: "View evidence comments (1)",
        exact: true,
    });
    await page.mouse.move(0, 0);
    await expect(openThread).toHaveCSS("background-color", "rgb(74, 62, 0)");
    await expect(openThread.locator(".gw-evidence-comment-count")).toHaveText(
        "1"
    );
    await expect(
        second.getByRole("button", { name: "View evidence comments" })
    ).toHaveCSS("border-bottom-color", "rgb(200, 148, 10)");
    await page.screenshot({
        path: testInfo.outputPath("evidence-comment-highlight.png"),
    });
    await openThread.click();
    await expect(dialog.locator(".gw-comment-text")).toHaveText(
        "First placement"
    );
    await dialog.getByLabel("Add a reply").fill("Follow-up");
    await button("Resolve").click();
    const resolvedThread = first.getByRole("button", {
        name: "View resolved evidence comments (2)",
        exact: true,
    });
    await page.mouse.move(0, 0);
    await expect(resolvedThread).toHaveCSS(
        "background-color",
        "rgb(35, 37, 39)"
    );
    await expect(
        resolvedThread.locator(".gw-evidence-comment-count")
    ).toHaveText("2");
    await resolvedThread.click();
    await expect(dialog.getByText("Resolved", { exact: true })).toBeVisible();
    await expect(dialog.locator(".gw-comment-text")).toHaveText([
        "First placement",
        "Follow-up",
    ]);
    await page.screenshot({
        path: testInfo.outputPath("evidence-comment.png"),
    });
    await button("Unresolve").click();
    await page.evaluate(() => {
        const editor = (
            document.querySelector(".tiptap") as HTMLElement & {
                editor: import("@tiptap/core").Editor;
            }
        ).editor;
        editor.commands.setNodeSelection(editor.state.doc.firstChild!.nodeSize);
    });
    await page.getByRole("button", { name: "Comment", exact: true }).click();
    await button("Remove All").click();
    await expect(
        first.getByRole("button", { name: "Add evidence comment" })
    ).toBeVisible();
    await second
        .getByRole("button", { name: "View evidence comments" })
        .click();
    await expect(dialog.locator(".gw-comment-text")).toHaveText(
        "Second placement"
    );
});

test("evidence replies merge when collaborators save before syncing", async ({
    browser,
    page: first,
}) => {
    const second = await browser.newPage();
    try {
        await renderEditor(
            first,
            assets,
            "light",
            `<p>Narrative</p>${evidenceInsertion}`
        );
        await renderEditor(second, assets, "light", "");
        await first
            .getByRole("button", { name: "Add evidence comment" })
            .click();
        const firstDialog = first.getByRole("dialog", { name: /comment/i });
        await firstDialog
            .getByLabel("Comment", { exact: true })
            .fill("Evidence discussion");
        await firstDialog
            .getByRole("button", { name: "Save", exact: true })
            .click();
        await first.mouse.move(0, 0);
        await expect(
            first.getByRole("button", { name: "View evidence comments" })
        ).toHaveCSS("background-color", "rgb(255, 243, 176)");
        await second.evaluate(
            (update) => window.commentTestSync.applyUpdate(update),
            await first.evaluate(() => window.commentTestSync.readUpdate())
        );
        for (const [page, username] of [
            [first, "Alice"],
            [second, "Bob"],
        ] as const) {
            await page.evaluate((name) => {
                const user = document.createElement("span");
                user.id = "yjs-username";
                user.hidden = true;
                user.textContent = name;
                document.body.append(user);
            }, username);
            await page
                .getByRole("button", { name: "View evidence comments" })
                .click();
            const dialog = page.getByRole("dialog", {
                name: "Comments",
                exact: true,
            });
            await dialog
                .getByLabel("Add a reply")
                .fill(`${username}'s evidence reply`);
            await dialog
                .getByRole("button", { name: "Save", exact: true })
                .click();
        }
        const aliceUpdate = await first.evaluate(() =>
            window.commentTestSync.readUpdate()
        );
        const bobUpdate = await second.evaluate(() =>
            window.commentTestSync.readUpdate()
        );
        await first.evaluate(
            (update) => window.commentTestSync.applyUpdate(update),
            bobUpdate
        );
        await second.evaluate(
            (update) => window.commentTestSync.applyUpdate(update),
            aliceUpdate
        );

        for (const page of [first, second]) {
            await page
                .getByRole("button", { name: "View evidence comments" })
                .click();
            await expect(page.locator(".gw-comment-text")).toHaveText([
                "Evidence discussion",
                "Alice's evidence reply",
                "Bob's evidence reply",
            ]);
        }
    } finally {
        await second.close();
    }
});

test("removing an evidence insertion leaves its open draft unattached", async ({
    page,
}) => {
    await renderEditor(
        page,
        assets,
        "light",
        `<p>Narrative</p>${evidenceInsertion}${evidenceInsertion}`
    );
    await page
        .getByRole("button", { name: "Add evidence comment" })
        .first()
        .click();
    const dialog = page.getByRole("dialog", { name: "Add Comment" });
    await dialog
        .getByLabel("Comment", { exact: true })
        .fill("Deleted placement");
    await page.evaluate(() => {
        const editor = (
            document.querySelector(".tiptap") as HTMLElement & {
                editor: import("@tiptap/core").Editor;
            }
        ).editor;
        const position = editor.state.doc.firstChild!.nodeSize;
        const evidence = editor.state.doc.nodeAt(position)!;
        editor.view.dispatch(
            editor.state.tr.delete(position, position + evidence.nodeSize)
        );
    });
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog.getByRole("alert")).toHaveText(
        "This evidence insertion is no longer available."
    );
    await expect(dialog.getByLabel("Comment", { exact: true })).toHaveValue(
        "Deleted placement"
    );
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(
        page.getByRole("button", { name: "Add evidence comment" })
    ).toHaveCount(1);
    await expect(
        page.getByRole("button", { name: "View evidence comments" })
    ).toHaveCount(0);
});

test("pasting commented evidence creates a new placement without a thread", async ({
    page,
}) => {
    await renderEditor(
        page,
        assets,
        "light",
        `<p>Narrative</p>${evidenceInsertion}`
    );
    await page.getByRole("button", { name: "Add evidence comment" }).click();
    const dialog = page.getByRole("dialog", { name: "Add Comment" });
    await dialog
        .getByLabel("Comment", { exact: true })
        .fill("Original placement");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    const ids = await page.evaluate(() => {
        const editor = (
            document.querySelector(".tiptap") as HTMLElement & {
                editor: import("@tiptap/core").Editor;
            }
        ).editor;
        const html = new DOMParser().parseFromString(
            editor.getHTML(),
            "text/html"
        );
        editor.commands.setTextSelection(1);
        editor.view.pasteHTML(
            html.querySelector(".richtext-evidence")!.outerHTML
        );
        const insertions: string[] = [];
        editor.state.doc.descendants((node) => {
            if (node.type.name === "evidence")
                insertions.push(node.attrs.insertionId);
        });
        return insertions;
    });
    expect(ids).toHaveLength(2);
    expect(new Set(ids).size).toBe(2);
    await expect(
        page.getByRole("button", { name: "View evidence comments" })
    ).toHaveCount(1);
    await expect(
        page.getByRole("button", { name: "Add evidence comment" })
    ).toHaveCount(1);
});

test("deleting the final comment can be saved or cancelled", async ({
    page,
}) => {
    const comments = encodeURIComponent(
        JSON.stringify([
            {
                author: "Unknown",
                comment: "Review this",
                timestamp: "2026-11-06T12:00:00Z",
            },
        ])
    );
    await renderEditor(
        page,
        assets,
        "light",
        `<p><span data-gw-comments="${comments}">Commented text</span> plain text</p>`
    );
    await page.locator(".tiptap .gw-comment").click();
    const dialog = page.getByRole("dialog", { name: "Comments", exact: true });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(
        dialog.getByRole("button", { name: "Save", exact: true })
    ).toBeEnabled();
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(page.locator(".tiptap .gw-comment")).toHaveText(
        "Commented text"
    );
    await page.locator(".tiptap .gw-comment").click();
    await dialog.getByRole("button", { name: "Delete", exact: true }).click();
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(page.locator(".tiptap .gw-comment")).toHaveCount(0);
    await expect(page.locator(".tiptap")).toContainText(
        "Commented text plain text"
    );
});

for (const action of ["Save", "Resolve", "Remove All"]) {
    test(`${action} targets the same text after a document insertion`, async ({
        page,
    }) => {
        const comments = encodeURIComponent(
            JSON.stringify([
                {
                    author: "Unknown",
                    comment: "Review this",
                    timestamp: "2026-11-06T12:00:00Z",
                },
            ])
        );
        await renderEditor(
            page,
            assets,
            "light",
            `<p>Before <span data-gw-comments="${comments}">Commented text</span> after</p>`
        );
        await page.locator(".tiptap .gw-comment").click();
        const dialog = page.getByRole("dialog", {
            name: "Comments",
            exact: true,
        });
        await expect(dialog).toBeVisible();
        await page.evaluate(() => {
            const editor = (
                document.querySelector(".tiptap") as HTMLElement & {
                    editor: import("@tiptap/core").Editor;
                }
            ).editor;
            editor.view.dispatch(
                editor.state.tr.insertText("Inserted remotely. ", 1)
            );
        });
        await dialog.getByRole("button", { name: action, exact: true }).click();
        await expect(dialog).toBeHidden();
        await expect(page.locator(".tiptap")).toHaveText(
            "Inserted remotely. Before Commented text after"
        );
        if (action === "Remove All") {
            await expect(page.locator(".tiptap .gw-comment")).toHaveCount(0);
        } else {
            await expect(page.locator(".tiptap .gw-comment")).toHaveText(
                "Commented text"
            );
            if (action === "Resolve")
                await expect(page.locator(".gw-comment-resolved")).toHaveCount(
                    1
                );
        }
    });
}

for (const theme of ["light", "dark"]) {
    for (const width of [1440, 1024, 768, 390]) {
        test(`creates and edits a plain text comment at ${width}px in ${theme}`, async ({
            page,
        }, testInfo) => {
            await page.setViewportSize({ width, height: 900 });
            await renderEditor(page, assets, theme, "<p>Review this text</p>");
            await page.locator(".tiptap").selectText();
            await page
                .getByRole("button", { name: "Comment", exact: true })
                .click();
            const dialog = page.getByRole("dialog", {
                name: "Add Comment",
                exact: true,
            });
            await expect(dialog).toBeVisible();
            const input = dialog.getByLabel("Comment", { exact: true });
            await expect(input).toBeVisible();
            await expect(
                dialog.getByRole("button", { name: "Save", exact: true })
            ).toBeDisabled();
            await input.fill("Test comment");
            await expect(
                dialog.getByRole("button", { name: "Save", exact: true })
            ).toBeEnabled();
            await expect(dialog.locator(".tiptap")).toHaveCount(0);
            const bounds = (await dialog.boundingBox())!;
            expect(bounds.x).toBeGreaterThanOrEqual(0);
            expect(bounds.x + bounds.width).toBeLessThanOrEqual(width);
            await expect(
                dialog.getByRole("button", { name: "Save", exact: true })
            ).toBeInViewport();
            await expect(dialog.locator(".modal-content")).toHaveCSS(
                "background-color",
                theme === "dark" ? "rgb(35, 37, 39)" : "rgb(255, 255, 255)"
            );
            await page.screenshot({
                path: testInfo.outputPath(`comment-${theme}-${width}.png`),
            });
            await dialog
                .getByRole("button", { name: "Save", exact: true })
                .click();
            await expect(dialog).toBeHidden();
            await page.locator(".tiptap .gw-comment").click();
            const thread = page.getByRole("dialog", {
                name: "Comments",
                exact: true,
            });
            await expect(thread.locator(".gw-comment-text")).toHaveText(
                "Test comment"
            );
            await thread
                .getByRole("button", { name: "Edit", exact: true })
                .click();
            await thread
                .getByLabel("Edit comment", { exact: true })
                .fill("Updated comment");
            await expect(thread.locator(".tiptap")).toHaveCount(0);
            await thread
                .locator(".gw-comment-edit-buttons")
                .getByRole("button", { name: "Save", exact: true })
                .click();
            await thread
                .getByRole("button", { name: "Save", exact: true })
                .click();
            await page.locator(".tiptap .gw-comment").click();
            await expect(thread.locator(".gw-comment-text")).toHaveText(
                "Updated comment"
            );
        });
    }
}

for (const syncBetweenSaves of [true, false]) {
    test(`two users keep both replies when saves are ${syncBetweenSaves ? "synced in sequence" : "made before either syncs"}`, async ({
        browser,
        page: first,
    }) => {
        const second = await browser.newPage();
        try {
            const original = encodeURIComponent(
                JSON.stringify([
                    {
                        author: "Reviewer",
                        comment: "Review this",
                        timestamp: "2026-11-06T12:00:00Z",
                    },
                ])
            );
            await renderEditor(
                first,
                assets,
                "light",
                `<p><span data-gw-comments="${original}">Commented text</span></p>`
            );
            await renderEditor(second, assets, "light", "");
            const firstEditor = first.locator(".tiptap .gw-comment");
            const secondEditor = second.locator(".tiptap .gw-comment");
            await expect(firstEditor).toHaveText("Commented text");
            await second.evaluate(
                (update) => window.commentTestSync.applyUpdate(update),
                await first.evaluate(() => window.commentTestSync.readUpdate())
            );

            for (const [userPage, username] of [
                [first, "Alice"],
                [second, "Bob"],
            ] as const) {
                await userPage.evaluate((name) => {
                    const user = document.createElement("span");
                    user.id = "yjs-username";
                    user.hidden = true;
                    user.textContent = name;
                    document.body.append(user);
                }, username);
                await userPage.locator(".tiptap .gw-comment").click();
            }
            const alice = first.getByRole("dialog", {
                name: "Comments",
                exact: true,
            });
            const bob = second.getByRole("dialog", {
                name: "Comments",
                exact: true,
            });
            await alice.getByLabel("Add a reply").fill("Alice's reply");
            await bob.getByLabel("Add a reply").fill("Bob's reply");
            await alice
                .getByRole("button", { name: "Save", exact: true })
                .click();

            const aliceUpdate = await first.evaluate(() =>
                window.commentTestSync.readUpdate()
            );
            if (syncBetweenSaves) {
                await second.evaluate(
                    (update) => window.commentTestSync.applyUpdate(update),
                    aliceUpdate
                );
                await expect(secondEditor).toHaveAttribute(
                    "data-gw-comments",
                    /Alice/
                );
            }

            await bob
                .getByRole("button", { name: "Save", exact: true })
                .click();
            await expect(secondEditor).toHaveAttribute(
                "data-gw-comments",
                /Bob/
            );
            const bobUpdate = await second.evaluate(() =>
                window.commentTestSync.readUpdate()
            );
            if (!syncBetweenSaves) {
                await expect(firstEditor).not.toHaveAttribute(
                    "data-gw-comments",
                    /Bob/
                );
                await expect(secondEditor).not.toHaveAttribute(
                    "data-gw-comments",
                    /Alice/
                );
                await second.evaluate(
                    (update) => window.commentTestSync.applyUpdate(update),
                    aliceUpdate
                );
            }
            await first.evaluate(
                (update) => window.commentTestSync.applyUpdate(update),
                bobUpdate
            );

            for (const [userPage, dialog] of [
                [first, alice],
                [second, bob],
            ] as const) {
                await userPage.locator(".tiptap .gw-comment").first().click();
                await expect(dialog.locator(".gw-comment-text")).toHaveText([
                    "Review this",
                    "Alice's reply",
                    "Bob's reply",
                ]);
            }
        } finally {
            await second.close();
        }
    });
}

const reviewMark = encodeURIComponent(
    JSON.stringify([
        {
            author: "Reviewer",
            comment: "Check this wording",
            timestamp: "2026-12-16T12:00:00Z",
        },
    ])
);
const reviewText = `<p>Introduction</p><p><span data-gw-comments="${reviewMark}">Target passage</span></p>`;

for (const scenario of ["removed thread", "keyboard focus"] as const) {
    test(`two reviewers preserve ${scenario === "removed thread" ? "a draft after thread removal" : "pane keyboard focus after a remote insertion"}`, async ({
        page,
        browser,
    }) => {
        const other = await browser.newPage();
        try {
            await renderEditor(page, assets, "light", reviewText);
            await renderEditor(other, assets, "light", "");
            await other.evaluate(
                (update) => window.commentTestSync.applyUpdate(update),
                await page.evaluate(() => window.commentTestSync.readUpdate())
            );
            await page
                .getByRole("button", { name: "Comments", exact: true })
                .click();
            const action = page.getByRole("button", { name: "Open thread" });
            await action.focus();
            if (scenario === "removed thread") {
                await page.keyboard.press("Enter");
                await page.getByLabel("Add a reply").fill("My unsaved reply");
                await other.locator(".tiptap .gw-comment").click();
                await other.getByRole("button", { name: "Remove All" }).click();
            } else {
                await other.locator(".tiptap p").first().click();
                await other.keyboard.type("Remote addition");
            }
            await page.evaluate(
                (update) => window.commentTestSync.applyUpdate(update),
                await other.evaluate(() => window.commentTestSync.readUpdate())
            );
            if (scenario === "removed thread") {
                await expect(page.locator(".tiptap .gw-comment")).toHaveCount(
                    0
                );
                await page
                    .getByRole("dialog")
                    .getByRole("button", { name: "Save", exact: true })
                    .click();
                await expect(page.getByRole("alert")).toContainText(
                    "Your draft is still here"
                );
                await expect(page.getByLabel("Add a reply")).toHaveValue(
                    "My unsaved reply"
                );
            } else {
                await expect(page.locator(".tiptap")).toContainText(
                    "Remote addition"
                );
                await expect(action).toBeFocused();
                await page.keyboard.press("Enter");
                await expect(page.getByRole("dialog")).toContainText(
                    "Check this wording"
                );
            }
        } finally {
            await other.close();
        }
    });
}

test("clicking a resolved highlight reveals its card while the pane is open", async ({
    page,
}) => {
    const entries = Array.from({ length: 15 }, (_, i) => {
        const mark = encodeURIComponent(
            JSON.stringify([
                {
                    author: "Reviewer",
                    comment: "Note " + i,
                    timestamp:
                        "2026-12-16T12:00:" + String(i).padStart(2, "0") + "Z",
                },
            ])
        );
        return `<p><span data-gw-comments="${mark}" ${i === 14 ? "data-gw-comment-resolved" : ""}>Passage ${i}</span></p>`;
    }).join("");
    await renderEditor(page, assets, "light", entries);
    await page.getByRole("button", { name: "Comments", exact: true }).click();
    await page.locator(".tiptap .gw-comment").last().click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByLabel("Show resolved")).toBeChecked();
    const card = page.getByRole("article").filter({ hasText: "Passage 14" });
    await expect(card).toHaveAttribute("aria-current", "true");
    await expect(
        card.getByRole("button", { name: "Open thread" })
    ).toBeInViewport();
    await card.getByRole("button", { name: "Open thread" }).click();
    await expect(page.getByRole("dialog")).toContainText("Note 14");
    await page.getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("button", { name: "Close comments pane" }).click();
    await page.locator(".tiptap .gw-comment").last().click();
    await expect(page.getByRole("dialog")).toContainText("Note 14");
});

for (const copy of [false, true]) {
    test(`internal evidence drag ${copy ? "copies only the evidence" : "moves the thread with its insertion"}`, async ({
        page,
        context,
    }) => {
        await renderEditor(
            page,
            assets,
            "light",
            `<p>Start</p>${evidenceInsertion}<p>End</p>`
        );
        await page
            .getByRole("button", { name: "Add evidence comment" })
            .click();
        await page
            .getByLabel("Comment", { exact: true })
            .fill("Placement note");
        await page
            .getByRole("dialog")
            .getByRole("button", { name: "Save", exact: true })
            .click();
        await page
            .getByRole("button", { name: "View evidence comments (1)" })
            .click();
        await page
            .getByRole("button", { name: "Resolve", exact: true })
            .click();
        const reviewer = await context.newPage();
        await renderEditor(reviewer, assets, "light", "");
        await reviewer.evaluate(
            (update) => window.commentTestSync.applyUpdate(update),
            await page.evaluate(() => window.commentTestSync.readUpdate())
        );
        await reviewer
            .getByRole("button", {
                name: "View resolved evidence comments (1)",
            })
            .click();
        await reviewer.getByLabel("Add a reply").fill("Reply during drag");
        const canvas = page.locator(".tiptap");
        const original = await canvas.evaluate((element) => {
            const { editor } = element as HTMLElement & {
                editor: import("@tiptap/core").Editor;
            };
            return editor.state.doc.child(1).attrs.insertionId;
        });
        const modifier = (await page.evaluate(() =>
            /Mac/.test(navigator.platform)
        ))
            ? "Alt"
            : "Control";
        if (copy) await page.keyboard.down(modifier);
        try {
            await canvas
                .locator(".richtext-evidence-name")
                .dragTo(canvas.locator("p").first(), {
                    targetPosition: { x: 1, y: 1 },
                });
        } finally {
            if (copy) await page.keyboard.up(modifier);
        }
        const result = await canvas.evaluate((element) => {
            const { editor } = element as HTMLElement & {
                editor: import("@tiptap/core").Editor;
            };
            return {
                first: editor.state.doc.firstChild?.type.name,
                evidence: editor
                    .getJSON()
                    .content!.filter((node) => node.type === "evidence")
                    .map((node) => ({
                        id: node.attrs!.insertionId,
                        resolved: node.attrs!.commentsResolved,
                        comments:
                            node.content?.map(
                                (child) => child.attrs!.entry.comment
                            ) ?? [],
                    })),
            };
        });
        expect(result.first).toBe("evidence");
        expect(result.evidence).toHaveLength(copy ? 2 : 1);
        expect(result.evidence.at(-1)).toEqual({
            id: original,
            resolved: true,
            comments: ["Placement note"],
        });
        if (copy) {
            expect(result.evidence[0].id).not.toBe(original);
            expect(result.evidence[0].comments).toEqual([]);
            expect(result.evidence[0].resolved).toBe(false);
        }
        await reviewer.evaluate(
            (update) => window.commentTestSync.applyUpdate(update),
            await page.evaluate(() => window.commentTestSync.readUpdate())
        );
        await reviewer
            .getByRole("dialog")
            .getByRole("button", { name: "Save", exact: true })
            .click();
        await expect(reviewer.getByRole("dialog")).toHaveCount(0);
        await page.evaluate(
            (update) => window.commentTestSync.applyUpdate(update),
            await reviewer.evaluate(() => window.commentTestSync.readUpdate())
        );
        await expect(
            canvas.getByRole("button", {
                name: "View resolved evidence comments (2)",
            })
        ).toHaveCount(1);
        await expect(
            canvas.getByRole("button", { name: "Add evidence comment" })
        ).toHaveCount(copy ? 1 : 0);
    });
}

for (const anchor of ["text", "evidence"] as const) {
    test(`Remove All asks for confirmation after a second reviewer replies to ${anchor}`, async ({
        page,
        context,
    }) => {
        const other = await context.newPage();
        const evidence = anchor === "evidence";
        const sync = async (from: typeof page, to: typeof page) =>
            to.evaluate(
                (update) => window.commentTestSync.applyUpdate(update),
                await from.evaluate(() => window.commentTestSync.readUpdate())
            );
        await renderEditor(
            page,
            assets,
            "light",
            evidence ? `<p>Intro</p>${evidenceInsertion}` : reviewText
        );
        const openThread = async (browserPage: typeof page) => {
            if (evidence)
                await browserPage
                    .getByRole("button", { name: /View evidence comments/ })
                    .click();
            else await browserPage.locator(".tiptap .gw-comment").click();
        };
        if (evidence) {
            await page
                .getByRole("button", { name: "Add evidence comment" })
                .click();
            await page
                .getByLabel("Comment", { exact: true })
                .fill("Original evidence comment");
            await page
                .getByRole("dialog")
                .getByRole("button", { name: "Save", exact: true })
                .click();
        }
        await renderEditor(other, assets, "light", "");
        await sync(page, other);
        await openThread(page);
        await openThread(other);
        await page.getByLabel("Add a reply").fill("A local draft");
        await other.getByLabel("Add a reply").fill("A new reply");
        await other
            .getByRole("dialog")
            .getByRole("button", { name: "Save", exact: true })
            .click();
        await sync(other, page);
        const dialog = page.getByRole("dialog");
        await expect(dialog).not.toContainText("A new reply");
        await dialog.getByRole("button", { name: "Remove All" }).click();
        await expect(dialog.getByRole("alert")).toContainText(
            "New replies arrived"
        );
        await expect(dialog).toContainText("A new reply");
        await expect(dialog.getByLabel("Add a reply")).toHaveValue(
            "A local draft"
        );
        if (evidence) {
            await sync(page, other);
            await openThread(other);
            await other.getByLabel("Add a reply").fill("Draft after removal");
        }
        await dialog.getByRole("button", { name: "Remove All" }).click();
        await expect(dialog).toHaveCount(0);
        await sync(page, other);
        if (evidence) {
            await other
                .getByRole("dialog")
                .getByRole("button", { name: "Save", exact: true })
                .click();
            await expect(other.getByRole("alert")).toContainText(
                "Your draft is still here"
            );
            await expect(other.getByLabel("Add a reply")).toHaveValue(
                "Draft after removal"
            );
            await expect(
                other.getByRole("button", { name: "Add evidence comment" })
            ).toHaveCount(1);
        } else {
            await expect(other.locator(".tiptap .gw-comment")).toHaveCount(0);
        }
    });
}

test("pane keyboard focus follows a surviving text thread and then returns to Comments", async ({
    page,
    context,
}) => {
    const other = await context.newPage();
    await renderEditor(page, assets, "light", reviewText + evidenceInsertion);
    await page.evaluate(() => {
        const username = document.createElement("span");
        username.id = "yjs-username";
        username.hidden = true;
        username.textContent = "Reviewer";
        document.body.append(username);
    });
    await renderEditor(other, assets, "light", "");
    const sync = async (from: typeof page, to: typeof page) =>
        to.evaluate(
            (update) => window.commentTestSync.applyUpdate(update),
            await from.evaluate(() => window.commentTestSync.readUpdate())
        );
    await sync(page, other);
    await other.locator(".tiptap .gw-comment").click();
    await other.getByLabel("Add a reply").fill("Surviving reply");
    await other
        .getByRole("dialog")
        .getByRole("button", { name: "Save", exact: true })
        .click();
    await sync(other, page);
    const toggle = other.getByRole("button", { name: "Comments", exact: true });
    await toggle.focus();
    await other.keyboard.press("Enter");
    await expect(
        other.getByRole("button", { name: "Close comments pane" })
    ).toBeFocused();
    await other.keyboard.press("Tab");
    await expect(other.getByLabel("Show resolved")).toBeFocused();
    await other.keyboard.press("Tab");
    await expect(
        other.getByRole("button", { name: "Jump to comment" })
    ).toBeFocused();
    await other.keyboard.press("Tab");
    const action = other.getByRole("button", { name: "Open thread" });
    await expect(action).toBeFocused();
    await page.locator(".tiptap .gw-comment").click();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await page
        .getByRole("dialog")
        .getByRole("button", { name: "Save", exact: true })
        .click();
    await sync(page, other);
    await expect(other.getByRole("article")).toContainText("Surviving reply");
    await expect(action).toBeFocused();
    await page.locator(".tiptap .gw-comment").click();
    await page.getByRole("button", { name: "Remove All" }).click();
    await sync(page, other);
    await expect(action).toHaveCount(0);
    await expect(toggle).toBeFocused();
});

test("caption comments stay with their specific figure and appear in the shared pane", async ({
    page,
    context,
}, testInfo) => {
    const other = await context.newPage();
    const caption = '<div data-gw-caption="sample">Same figure caption</div>';
    await renderEditor(
        page,
        assets,
        "light",
        `<p>Intro</p>${caption}${caption}`
    );
    const first = page.locator(".node-caption").first();
    const second = page.locator(".node-caption").nth(1);
    const dialog = page.getByRole("dialog");
    const insets = await first.evaluate((node) => {
        const card = node
            .querySelector(".richtext-evidence")!
            .getBoundingClientRect();
        const field = node
            .querySelector(".richtext-evidence-text-field")!
            .getBoundingClientRect();
        const button = node
            .querySelector(".gw-evidence-comment-button")!
            .getBoundingClientRect();
        return {
            left: field.left - card.left,
            right: card.right - field.right,
            alignment: field.right - button.right,
        };
    });
    expect(insets.left).toBeGreaterThan(12);
    expect(insets.left).toBeCloseTo(insets.right, 0);
    expect(insets.alignment).toBeCloseTo(0, 0);
    await first.getByRole("button", { name: "Add caption comment" }).click();
    await dialog
        .getByLabel("Comment", { exact: true })
        .fill("Review this caption");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(
        first.getByRole("button", { name: "View caption comments (1)" })
    ).toBeVisible();
    await expect(
        second.getByRole("button", { name: "Add caption comment" })
    ).toBeVisible();

    await renderEditor(other, assets, "light", "");
    await other.evaluate(
        (update) => window.commentTestSync.applyUpdate(update),
        await page.evaluate(() => window.commentTestSync.readUpdate())
    );
    const remote = other.locator(".node-caption").first();
    const captionText = remote.locator(".richtext-evidence-text-field");
    await other.locator(".tiptap").evaluate((element) => {
        const { editor } = element as HTMLElement & {
            editor: import("@tiptap/core").Editor;
        };
        const position = editor.state.doc.firstChild!.nodeSize;
        const caption = editor.state.doc.nodeAt(position)!;
        editor.view.dispatch(
            editor.state.tr.insertText(
                "Updated Same figure caption",
                position + 1,
                position + caption.nodeSize - 1
            )
        );
    });
    await expect(captionText).toContainText("Updated Same figure caption");

    await remote
        .getByRole("button", { name: "View caption comments (1)" })
        .click();
    const remoteDialog = other.getByRole("dialog");
    await remoteDialog.getByLabel("Add a reply").fill("Caption updated");
    await remoteDialog
        .getByRole("button", { name: "Resolve", exact: true })
        .click();
    await page.evaluate(
        (update) => window.commentTestSync.applyUpdate(update),
        await other.evaluate(() => window.commentTestSync.readUpdate())
    );
    await expect(
        first.getByRole("button", {
            name: "View resolved caption comments (2)",
        })
    ).toBeVisible();
    await expect(first.locator(".richtext-evidence-text-field")).toContainText(
        "Updated Same figure caption"
    );
    await first.screenshot({
        path: testInfo.outputPath("caption-comments.png"),
    });
    await page.getByRole("button", { name: "Comments", exact: true }).click();
    const pane = page.getByRole("complementary", { name: "Editor comments" });
    await expect(pane).toContainText("No open comments.");
    await pane.getByLabel("Show resolved").check();
    const thread = pane
        .getByRole("article")
        .filter({ hasText: "Caption: Updated Same figure caption" });
    await thread.getByRole("button", { name: "Jump to comment" }).click();
    await expect(first).toHaveClass(/ProseMirror-selectednode/);
    await thread.getByRole("button", { name: "Open thread" }).click();
    await expect(dialog.locator(".gw-comment-text")).toHaveText([
        "Review this caption",
        "Caption updated",
    ]);
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("button", { name: "Close comments pane" }).click();
    await page.locator(".tiptap").evaluate((element) => {
        const { editor } = element as HTMLElement & {
            editor: import("@tiptap/core").Editor;
        };
        const html = new DOMParser().parseFromString(
            editor.getHTML(),
            "text/html"
        );
        editor.commands.setTextSelection(1);
        editor.view.pasteHTML(
            html.querySelector("[data-gw-caption]")!.outerHTML
        );
    });
    await expect(page.locator(".node-caption")).toHaveCount(3);
    await expect(
        page.getByRole("button", { name: "Add caption comment" })
    ).toHaveCount(2);
    await expect(
        page.getByRole("button", { name: "View resolved caption comments (2)" })
    ).toHaveCount(1);
});

for (const theme of ["light", "dark"]) {
    test(`figure labels and references use Ghostwriter text colors in ${theme} mode`, async ({
        page,
    }, testInfo) => {
        await renderEditor(
            page,
            assets,
            theme,
            '<div data-gw-caption="Test">Sample caption</div>'
        );
        const label = page.locator(".richtext-evidence-prefix");
        const color =
            theme === "dark" ? "rgb(240, 241, 242)" : "rgb(48, 57, 67)";
        await expect(label).toHaveCSS("color", color);
        await expect(label.locator("code")).toHaveCSS("color", color);
        await page.locator(".node-caption").screenshot({
            path: testInfo.outputPath(`figure-label-${theme}.png`),
        });
    });
}

test("caption formatting leaves object comments intact and Enter does not split the caption", async ({
    page,
    context,
}) => {
    const other = await context.newPage();
    await renderEditor(
        page,
        assets,
        "light",
        '<div data-gw-caption="figure">Caption text</div><p>After caption</p>'
    );
    await page.getByRole("button", { name: "Add caption comment" }).click();
    const dialog = page.getByRole("dialog");
    await dialog
        .getByLabel("Comment", { exact: true })
        .fill("Original caption comment");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();

    await renderEditor(other, assets, "light", "");
    await other.evaluate(
        (update) => window.commentTestSync.applyUpdate(update),
        await page.evaluate(() => window.commentTestSync.readUpdate())
    );
    await page.locator(".tiptap").evaluate((element) => {
        const { editor } = element as HTMLElement & {
            editor: import("@tiptap/core").Editor;
        };
        editor
            .chain()
            .focus()
            .setTextSelection({
                from: 1,
                to: editor.state.doc.firstChild!.nodeSize - 1,
            })
            .run();
    });
    await expect(page.locator(".tiptap")).toBeFocused();
    await page.keyboard.press("Enter");
    await page.keyboard.press("Shift+Enter");
    const caption = page.locator(".node-caption");
    await expect(caption).toHaveCount(1);
    await expect(caption.locator(".richtext-evidence-text-field")).toHaveText(
        "Caption text"
    );
    await expect(page.locator(".tiptap > p")).toHaveText("After caption");

    await page.getByRole("button", { name: "Bold", exact: true }).click();
    await expect(caption.locator("strong")).toHaveText("Caption text");
    await expect(
        caption.getByRole("button", { name: "View caption comments (1)" })
    ).toBeVisible();
    await expect(
        caption.locator("strong [data-gw-caption-comment]")
    ).toHaveCount(0);

    await other
        .getByRole("button", { name: "View caption comments (1)" })
        .click();
    await other.getByRole("button", { name: "Remove All" }).click();
    const formatted = await page.evaluate(() =>
        window.commentTestSync.readUpdate()
    );
    const removed = await other.evaluate(() =>
        window.commentTestSync.readUpdate()
    );
    await page.evaluate(
        (update) => window.commentTestSync.applyUpdate(update),
        removed
    );
    await other.evaluate(
        (update) => window.commentTestSync.applyUpdate(update),
        formatted
    );
    for (const reviewer of [page, other]) {
        await expect(
            reviewer.getByRole("button", { name: "Add caption comment" })
        ).toHaveCount(1);
        await expect(reviewer.locator(".node-caption strong")).toHaveText(
            "Caption text"
        );
    }
});
