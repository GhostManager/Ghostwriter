import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const ghostwriterRoot = new URL("../../../ghostwriter/", import.meta.url);

for (const templateName of ["base_generic.html", "base_generic_empty.html"]) {
    test(`${templateName} opens the first invalid tab in the submitted form`, async ({
        page,
    }) => {
        const template = readFileSync(
            new URL(`templates/${templateName}`, ghostwriterRoot),
            "utf8"
        );
        const validation = template.match(
            /\{% comment %\} Switch to Tab with Invalid Inputs \{% endcomment %\}\s*<script>([\s\S]*?)<\/script>/
        )?.[1];
        if (!validation)
            throw new Error(`Validation script missing from ${templateName}`);

        const errors: string[] = [];
        page.on("pageerror", (error) => errors.push(error.message));
        await page.setContent(`
            <form><input required aria-label="Unrelated required field"></form>
            <form id="test-form">
                <nav class="nav nav-tabs" role="tablist">
                    <a class="nav-link active" data-bs-toggle="tab" href="#general" role="tab">General</a>
                    <a class="nav-link" data-bs-toggle="tab" href="#project" role="tab">Project</a>
                    <a class="nav-link" data-bs-toggle="tab" href="#notes" role="tab">Notes</a>
                </nav>
                <div class="tab-content">
                    <div id="general" class="tab-pane active"><input value="Test log"></div>
                    <div id="project" class="tab-pane">
                        <select required aria-label="Project">
                            <option value="">Choose a project</option>
                            <option value="demo">Demo</option>
                        </select>
                    </div>
                    <div id="notes" class="tab-pane"><textarea required aria-label="Notes"></textarea></div>
                </div>
                <input id="submit-id-test" type="submit" value="Save">
            </form>`);
        await page.addStyleTag({
            path: fileURLToPath(
                new URL(
                    "static/vendor/bootstrap/5.3.8/css/bootstrap.min.css",
                    ghostwriterRoot
                )
            ),
        });
        for (const asset of [
            "js/jquery-3.6.1.min.js",
            "vendor/bootstrap/5.3.8/js/bootstrap.bundle.min.js",
        ]) {
            await page.addScriptTag({
                path: fileURLToPath(
                    new URL(`static/${asset}`, ghostwriterRoot)
                ),
            });
        }
        await page.addScriptTag({ content: validation });
        await page.locator("#test-form").evaluate((form) => {
            form.addEventListener("submit", (event) => {
                event.preventDefault();
                form.setAttribute("data-submitted", "true");
            });
        });

        const save = page.getByRole("button", { name: "Save" });
        await save.click();
        await expect(
            page.getByRole("tab", { name: "Project" })
        ).toHaveAttribute("aria-selected", "true");
        await page
            .getByRole("combobox", { name: "Project" })
            .selectOption("demo");
        await save.click();
        await expect(page.getByRole("tab", { name: "Notes" })).toHaveAttribute(
            "aria-selected",
            "true"
        );
        await page.getByRole("textbox", { name: "Notes" }).fill("Ready");
        await save.click();
        await expect(page.locator("#test-form")).toHaveAttribute(
            "data-submitted",
            "true"
        );
        expect(errors).toEqual([]);
    });
}
