import { expect, test } from "@playwright/test";
import { fileURLToPath } from "node:url";

const staticRoot = new URL("../../../ghostwriter/static/", import.meta.url);

for (const [workCount, engagementCount] of [
    [0, 24],
    [12, 0],
    [1, 4],
    [5, 1],
]) {
    test(`dashboard cards align with ${workCount} work items and ${engagementCount} projects`, async ({
        page,
    }) => {
        await page.setViewportSize({ width: 1920, height: 1080 });
        await page.setContent(`
            <!doctype html>
            <main class="operator-dashboard">
                <div class="operator-dashboard-grid">
                    <section class="operator-dashboard-panel operator-work-panel" aria-labelledby="work-heading">
                        <header class="operator-panel-header"><h2 id="work-heading">Your work</h2></header>
                        ${workCount ? `<div class="operator-work-list">${'<a class="operator-work-item" href="#work-heading">Review finding</a>'.repeat(workCount)}</div>` : '<div class="empty-state operator-empty-state">No report work is assigned to you.</div>'}
                    </section>
                    <section class="operator-dashboard-panel operator-runway-panel" aria-labelledby="runway-heading">
                        <header class="operator-panel-header"><h2 id="runway-heading">Engagement runway</h2></header>
                        ${engagementCount ? `<ol class="engagement-runway">${'<li class="engagement-runway-item"><div class="engagement-runway-content">Project assignment</div></li>'.repeat(engagementCount)}</ol>` : '<div class="empty-state operator-empty-state">No active project assignments.</div>'}
                    </section>
                </div>
                <section class="operator-schedule-panel" aria-label="Project calendar">Calendar</section>
            </main>
        `);
        for (const stylesheet of [
            "vendor/bootstrap/5.3.8/css/bootstrap.min.css",
            "css/design_system.css",
        ]) {
            await page.addStyleTag({
                path: fileURLToPath(new URL(stylesheet, staticRoot)),
            });
        }

        const work = page.getByRole("region", { name: "Your work" });
        const runway = page.getByRole("region", { name: "Engagement runway" });
        const calendar = page.getByRole("region", { name: "Project calendar" });
        const workDesktop = (await work.boundingBox())!;
        const runwayDesktop = (await runway.boundingBox())!;
        const calendarDesktop = (await calendar.boundingBox())!;
        expect(workDesktop.y).toBe(runwayDesktop.y);
        expect(workDesktop.height).toBe(runwayDesktop.height);
        expect(calendarDesktop.y - (workDesktop.y + workDesktop.height)).toBe(
            16
        );
        for (const card of [work, runway]) {
            const emptyState = card.locator(".operator-empty-state");
            if (await emptyState.count()) {
                const header = (await card.locator("header").boundingBox())!;
                const message = (await emptyState.boundingBox())!;
                expect(message.y).toBe(header.y + header.height + 16);
                expect(message.height).toBeLessThan(120);
            }
        }

        await page.setViewportSize({ width: 390, height: 844 });
        const workMobile = (await work.boundingBox())!;
        const runwayMobile = (await runway.boundingBox())!;
        const calendarMobile = (await calendar.boundingBox())!;
        expect(runwayMobile.y - (workMobile.y + workMobile.height)).toBe(16);
        expect(calendarMobile.y - (runwayMobile.y + runwayMobile.height)).toBe(
            16
        );
        expect(workMobile.height).not.toBe(runwayMobile.height);
    });
}
