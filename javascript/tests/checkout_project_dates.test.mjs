import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { Window } from "happy-dom";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");

function runCheckoutTemplateScript(window, filename) {
    const template = window.document.createElement("template");
    template.innerHTML = read(`../../ghostwriter/shepherd/templates/snippets/${filename}`);
    const scripts = template.content.querySelectorAll("script:not([src])");
    assert.equal(scripts.length, 1, `Expected one inline script in ${filename}`);
    window.eval(scripts[0].textContent);
}

test("checkout dates follow the latest selection and preserve manual edits", () => {
    const window = new Window({ settings: { enableJavaScriptEvaluation: true } });
    try {
        window.document.body.innerHTML = `
            <form id="checkout-form" data-project-url="/projects/">
                <select id="id_client"></select>
                <select id="id_project"><option>A</option><option>B</option></select>
                <input type="date" id="id_start_date"><input type="date" id="id_end_date">
            </form>`;
        window.eval(read("../../ghostwriter/static/js/jquery-3.6.1.min.js"));
        const $ = window.jQuery;
        const replies = [];
        $.getJSON = (_url, _params, callback) => replies.push(callback);
        runCheckoutTemplateScript(window, "checkout_project_dates.html");
        const select = (project) => $("#id_project").val(project).trigger("change");
        const dates = (start, end = start) => ({ start_date: start, end_date: end });

        select("A");
        select("B");
        replies[1](dates("2026-05-10", "2026-05-20"));
        replies[0](dates("2026-04-10"));
        assert.equal($("#id_start_date").val(), "2026-05-10");
        assert.equal($("#id_end_date").val(), "2026-05-20");

        select("A");
        $("#id_end_date").val("2026-06-01").trigger("input");
        replies[2](dates("2026-04-10"));
        assert.equal($("#id_end_date").val(), "2026-06-01");

        select("B");
        $("#id_client").trigger("change");
        replies[3](dates("2026-07-01"));
        assert.equal($("#id_start_date").val(), "2026-05-10");
    } finally {
        window.close();
    }
});

test("changing or clearing the client discards stale project choices", () => {
    const window = new Window({ settings: { enableJavaScriptEvaluation: true } });
    try {
        window.document.body.innerHTML = `
            <form id="checkout-form" data-projects-url="/projects/">
                <select id="id_client"><option></option><option>A</option><option>B</option></select>
                <select id="id_project"><option>Old project</option></select>
            </form>`;
        window.eval(read("../../ghostwriter/static/js/jquery-3.6.1.min.js"));
        const $ = window.jQuery;
        const replies = [];
        $.get = (_url, _params, callback) => replies.push(callback);
        runCheckoutTemplateScript(window, "checkout_projects.html");
        const select = (client) => $("#id_client").val(client).trigger("change");
        const options = () => $("#id_project option").map((_, item) => item.value).get().join(",");
        select("A");
        assert.equal(options(), "");
        select("B");
        replies[1]("<option>B project</option>");
        replies[0]("<option>A project</option>");
        assert.equal(options(), "B project");
        select("A");
        select("");
        replies[2]("<option>A project</option>");
        assert.equal(options(), "");
        assert.equal(replies.length, 3);
    } finally {
        window.close();
    }
});
