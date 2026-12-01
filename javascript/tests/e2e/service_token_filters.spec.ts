import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const staticScripts = new URL(
    "../../../ghostwriter/static/js/",
    import.meta.url
);
const formTemplate = new URL(
    "../../../ghostwriter/api/templates/service_token_form.html",
    import.meta.url
);

test.beforeEach(async ({ page }) => {
    const template = await readFile(formTemplate, "utf8");
    const scopeScript = template.match(
        /\{% block morescripts %\}[\s\S]*?<script>([\s\S]*?)<\/script>/
    )?.[1];
    if (!scopeScript) throw new Error("Missing service token form script");

    await page.setContent(`
        <form onsubmit="event.preventDefault(); this.dataset.submitted = 'true';">
            <select id="id_token_preset" name="token_preset">
                <option value="oplog_rw">Oplog Read/Write</option>
                <option value="project_read">Project Read-Only</option>
            </select>
            <div id="service-token-project-scope-row">
                <select id="id_project_scope" name="project_scope">
                    <option value="selected">Selected Projects</option>
                    <option value="selected_clients">Selected Clients</option>
                    <option value="all_accessible">All Accessible Projects</option>
                </select>
            </div>
            <div id="service-token-oplog-row">
                <div data-token-filter="oplogs" hidden>
                    <input type="search" aria-label="Filter oplog choices" aria-controls="id_oplog">
                    <button type="button" disabled>Clear filter</button>
                    <div role="status"></div>
                    <div data-filter-hint>The choices below update as you type.</div>
                </div>
                <label for="id_oplog">Oplog</label>
                <select id="id_oplog" name="oplog">
                    <option value="">Select an oplog</option>
                    <option value="1">Initial Access : Acme (EMBER)</option>
                    <option value="2">Evidence Review : Beacon (HARBOR)</option>
                </select>
            </div>
            <div id="service-token-projects-row">
                <div data-token-filter="projects" hidden>
                    <input type="search" aria-label="Filter project choices" aria-controls="id_projects">
                    <button type="button" disabled>Reset filters</button>
                    <select aria-label="Project status">
                        <option value="active" selected>Active</option>
                        <option value="completed">Completed</option>
                        <option value="">All projects</option>
                    </select>
                    <div role="status"></div>
                    <div data-filter-hint>The choices below update as you type.</div>
                </div>
                <label for="id_projects">Projects</label>
                <select id="id_projects" name="projects" multiple>
                    <option value="10" data-project-status="active">Acme (EMBER)</option>
                    <option value="11" data-project-status="completed">Acme (VAULT)</option>
                    <option value="12" data-project-status="completed">Beacon (HARBOR)</option>
                </select>
            </div>
            <div id="service-token-clients-row">
                <div data-token-filter="clients" hidden>
                    <input type="search" aria-label="Filter client choices" aria-controls="id_clients">
                    <button type="button" disabled>Clear filter</button>
                    <div role="status"></div>
                    <div data-filter-hint>The choices below update as you type.</div>
                </div>
                <label for="id_clients">Select Projects by Client</label>
                <select id="id_clients" name="clients" multiple>
                    <option value="20">Acme</option>
                    <option value="21">Beacon</option>
                </select>
            </div>
            <button type="submit">Create Service Token</button>
        </form>`);
    for (const script of ["jquery-3.6.1.min.js", "service_token_filters.js"]) {
        await page.addScriptTag({
            path: fileURLToPath(new URL(script, staticScripts)),
        });
    }
    await page.addScriptTag({ content: scopeScript });
    await expect(page.locator("#id_project_scope")).toBeDisabled();
});

test("a sole oplog match fills an empty picker and never replaces a manual choice", async ({
    page,
}) => {
    const search = page.getByRole("searchbox", {
        name: "Filter oplog choices",
    });
    const choices = page.locator("#id_oplog");
    const filters = page.locator('[data-token-filter="oplogs"]');
    const clear = filters.getByRole("button", { name: "Clear filter" });
    const count = page.locator('label[for="id_oplog"] + [role="status"]');
    await expect(clear).toBeDisabled();
    await expect(choices).toHaveValue("");
    await expect(count).toHaveText("2 available");

    await search.fill("  ember ACCESS  ");
    await expect(choices.locator("option")).toHaveText([
        "Select an oplog",
        "Initial Access : Acme (EMBER)",
    ]);
    await expect(choices).toHaveValue("1");
    await expect(count).toHaveText("1 match");
    await search.fill("harbor");
    await expect(choices).toHaveValue("2");
    await search.fill("no-such-oplog");
    await expect(count).toHaveText("No matches");
    await expect(choices).toHaveValue("");

    await search.fill("ember");
    await search.press("Enter");
    expect(
        await page.locator("form").getAttribute("data-submitted")
    ).toBeNull();

    await search.fill("harbor");
    await expect(choices).toHaveValue("1");
    await choices.selectOption("2");
    await expect(choices.locator('option[value="1"]')).toHaveCount(0);

    await search.fill("no-such-oplog");
    await expect(count).toHaveText("No matches");
    await clear.click();
    await expect(search).toHaveValue("");
    await expect(search).toBeFocused();
    await expect(clear).toBeDisabled();
    await expect(choices.locator("option")).toHaveCount(3);
    await expect(choices).toHaveValue("2");
});

test("project search combines with status and preserves selections for submission", async ({
    page,
}) => {
    await page.locator("#id_token_preset").selectOption("project_read");
    const search = page.getByRole("searchbox", {
        name: "Filter project choices",
    });
    const status = page.getByRole("combobox", { name: "Project status" });
    const choices = page.locator("#id_projects");
    const reset = page.getByRole("button", { name: "Reset filters" });
    await expect(reset).toBeDisabled();

    await expect(status).toHaveValue("active");
    await expect(choices.locator("option")).toHaveText(["Acme (EMBER)"]);
    await choices.selectOption("10");

    await status.selectOption("completed");
    await search.fill("acme");
    await expect(choices.locator("option")).toHaveText([
        "Acme (EMBER)",
        "Acme (VAULT)",
    ]);
    await expect(choices).toHaveValues(["10"]);
    await search.press("Enter");
    await expect(choices).toHaveValues(["10", "11"]);

    await search.fill("no-such-project");
    await expect(
        page.locator('label[for="id_projects"] + [role="status"]')
    ).toHaveText("No matches");
    expect(
        await choices.evaluate((select: HTMLSelectElement) =>
            new FormData(select.form!).getAll("projects")
        )
    ).toEqual(["10", "11"]);

    await search.clear();
    await status.selectOption({ label: "All projects" });
    await expect(choices.locator("option")).toHaveCount(3);
    await expect(choices).toHaveValues(["10", "11"]);

    await expect(reset).toBeEnabled();
    await search.fill("VAULT");
    await reset.click();
    await expect(search).toHaveValue("");
    await expect(status).toHaveValue("active");
    await expect(reset).toBeDisabled();
    await expect(choices.locator("option")).toHaveText([
        "Acme (EMBER)",
        "Acme (VAULT)",
    ]);
    await expect(choices).toHaveValues(["10", "11"]);
});

test("client filtering requires selection and clearing the filter keeps it", async ({
    page,
}) => {
    await page.locator("#id_token_preset").selectOption("project_read");
    await page.locator("#id_project_scope").selectOption("selected_clients");
    const filters = page.locator('[data-token-filter="clients"]');
    const search = filters.getByRole("searchbox", {
        name: "Filter client choices",
    });
    const choices = page.locator("#id_clients");

    const count = page.locator('label[for="id_clients"] + [role="status"]');
    await expect(count).toHaveText("2 available");
    await search.fill("beac");
    await expect(count).toHaveText("1 match");
    await expect(choices.locator("option")).toHaveText(["Beacon"]);
    await expect(choices).toHaveValues([]);

    await search.press("Enter");
    await expect(choices).toHaveValues(["21"]);
    await filters.getByRole("button", { name: "Clear filter" }).click();
    await expect(choices.locator("option")).toHaveCount(2);
    await expect(choices).toHaveValues(["21"]);
});

test("changing scope clears and excludes the previous pickers", async ({
    page,
}) => {
    const preset = page.locator("#id_token_preset");
    const scope = page.locator("#id_project_scope");
    const oplog = page.locator("#id_oplog");
    const projects = page.locator("#id_projects");
    const clients = page.locator("#id_clients");
    const scopeFieldNames = () =>
        page
            .locator("form")
            .evaluate((form: HTMLFormElement) =>
                Array.from(new FormData(form).keys()).filter((name) =>
                    ["oplog", "projects", "clients"].includes(name)
                )
            );

    await oplog.selectOption("1");
    expect(await scopeFieldNames()).toEqual(["oplog"]);

    await preset.selectOption("project_read");
    await projects.selectOption("10");
    await page
        .getByRole("searchbox", { name: "Filter project choices" })
        .fill("VAULT");
    expect(await scopeFieldNames()).toEqual(["projects"]);
    await expect(oplog).toBeDisabled();
    await expect(oplog).toHaveValue("");

    await scope.selectOption("selected_clients");
    await clients.selectOption("21");
    expect(await scopeFieldNames()).toEqual(["clients"]);
    await expect(projects).toBeDisabled();
    await expect(projects).toHaveValues([]);
    await expect(projects.locator('option[value="10"]')).toHaveCount(0);

    await scope.selectOption("all_accessible");
    expect(await scopeFieldNames()).toEqual([]);
    await expect(clients).toBeDisabled();
    await expect(clients).toHaveValues([]);
});
