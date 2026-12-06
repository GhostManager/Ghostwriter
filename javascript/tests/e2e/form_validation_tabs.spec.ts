import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const ghostwriterRoot = new URL("../../../ghostwriter/", import.meta.url);

for (const templateName of ["base_generic.html", "base_generic_empty.html"]) {
    for (const submission of [
        "click",
        "dynamic click",
        "requestSubmit",
    ] as const) {
        test(`${templateName} opens the first invalid tab on ${submission}`, async ({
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
                throw new Error(
                    `Validation script missing from ${templateName}`
                );

            const errors: string[] = [];
            page.on("pageerror", (error) => errors.push(error.message));
            const markup = `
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
            </form>`;
            await page.setContent(
                submission === "dynamic click"
                    ? '<main id="form-container"></main>'
                    : markup
            );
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
            if (submission === "dynamic click") {
                await page
                    .locator("#form-container")
                    .evaluate((container, html) => {
                        container.innerHTML = html;
                    }, markup);
            }
            const form = page.locator("#test-form");
            await form.evaluate((form) => {
                form.addEventListener("submit", (event) => {
                    event.preventDefault();
                    form.setAttribute("data-submitted", "true");
                });
            });

            const submit = () =>
                submission === "requestSubmit"
                    ? form.evaluate((element: HTMLFormElement) =>
                          element.requestSubmit()
                      )
                    : page.getByRole("button", { name: "Save" }).click();
            await submit();
            await expect(
                page.getByRole("tab", { name: "Project" })
            ).toHaveAttribute("aria-selected", "true");
            await page
                .getByRole("combobox", { name: "Project" })
                .selectOption("demo");
            await submit();
            await expect(
                page.getByRole("tab", { name: "Notes" })
            ).toHaveAttribute("aria-selected", "true");
            await page.getByRole("textbox", { name: "Notes" }).fill("Ready");
            await submit();
            await expect(form).toHaveAttribute("data-submitted", "true");
            expect(errors).toEqual([]);
        });
    }
}
