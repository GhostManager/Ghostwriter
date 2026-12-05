import { expect, test } from "@playwright/test";
import { fileURLToPath } from "node:url";

const staticRoot = new URL("../../../ghostwriter/static/", import.meta.url);

test("finding text uses its card width inside a centered, bounded layout", async ({
    page,
}) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setContent(`
        <!doctype html>
        <body class="has-scroll-to-top">
            <div class="d-flex">
                <nav id="sidebar" aria-label="Navigation"></nav>
                <main id="content" class="flex-fill">
                    <aside class="engagement-context" aria-label="Working on">Working report</aside>
                    <div id="globalBanner" class="container-fluid">Maintenance notice</div>
                    <div class="page-content">
                        <div class="finding-detail-page">
                            <div class="detail-layout finding-overview-layout">
                                <section class="detail-panel finding-detail-panel-wide" aria-label="Description">
                                    <h4>Description</h4>
                                    <div class="detail-prose"><p>Old configuration values remain in the repository history. See <a href="https://example.com/history">https://example.com/history/${"0123456789".repeat(16)}</a>.</p></div>
                                </section>
                                <section class="detail-panel" aria-label="Impact">
                                    <h4>Impact</h4>
                                    <div class="detail-prose"><p>Readers can view historical configuration values.</p></div>
                                </section>
                                <section class="detail-panel" aria-label="Recommendations">
                                    <h4>Recommendations</h4>
                                    <div class="detail-prose"><p>Review historical configuration values.</p></div>
                                </section>
                            </div>
                        </div>
                    </div>
                </main>
            </div>
        </body>
    `);
    for (const stylesheet of [
        "vendor/bootstrap/5.3.8/css/bootstrap.min.css",
        "css/app_shell.css",
        "css/design_system.css",
    ]) {
        await page.addStyleTag({
            path: fileURLToPath(new URL(stylesheet, staticRoot)),
        });
    }

    const finding = page.locator(".finding-detail-page");
    const description = page.getByRole("region", { name: "Description" });
    const impact = page.getByRole("region", { name: "Impact" });
    const recommendations = page.getByRole("region", {
        name: "Recommendations",
    });

    for (const width of [390, 768, 1024, 1152, 1440, 1720, 1920, 3440]) {
        await test.step(`${width}px viewport`, async () => {
            await page.setViewportSize({ width, height: 1080 });

            const layout = (await finding.boundingBox())!;
            const sidebarWidth = width < 768 ? 0 : 64;
            expect(layout.width).toBe(Math.min(width - sidebarWidth - 80, 1792));
            for (const selector of [
                ".page-content",
                ".engagement-context",
                "#globalBanner",
            ]) {
                const shellSurface = (await page
                    .locator(selector)
                    .boundingBox())!;
                expect(shellSurface.width).toBe(layout.width);
                expect(shellSurface.x).toBe(layout.x);
            }
            expect(layout.x).toBe((width + sidebarWidth - layout.width) / 2);

            const descriptionCard = (await description.boundingBox())!;
            const prose = (await description.locator("p").boundingBox())!;
            expect(descriptionCard.width).toBe(layout.width);
            expect(prose.width).toBe(descriptionCard.width - 34);
            expect(prose.x).toBe(descriptionCard.x + 17);

            const impactCard = (await impact.boundingBox())!;
            const recommendationsCard = (await recommendations.boundingBox())!;
            if (width === 390) {
                expect(recommendationsCard.x).toBe(impactCard.x);
                expect(recommendationsCard.y).toBeGreaterThan(impactCard.y);
            } else {
                expect(recommendationsCard.x).toBeGreaterThan(impactCard.x);
                expect(recommendationsCard.y).toBe(impactCard.y);
            }
            expect(
                await page.evaluate(() => document.documentElement.scrollWidth)
            ).toBe(width);
        });
    }
});
