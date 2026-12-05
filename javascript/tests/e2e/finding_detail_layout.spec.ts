import { expect, test } from "@playwright/test";
import { fileURLToPath } from "node:url";

const staticRoot = new URL("../../../ghostwriter/static/", import.meta.url);

test("finding text uses its card width inside a centered, bounded layout", async ({
    page,
}) => {
    await page.setContent(`
        <!doctype html>
        <main class="p-3">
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

    const finding = page.locator(".finding-detail-page");
    const description = page.getByRole("region", { name: "Description" });
    const impact = page.getByRole("region", { name: "Impact" });
    const recommendations = page.getByRole("region", {
        name: "Recommendations",
    });

    for (const width of [390, 768, 1024, 1440, 1920, 3440]) {
        await test.step(`${width}px viewport`, async () => {
            await page.setViewportSize({ width, height: 1080 });

            const layout = (await finding.boundingBox())!;
            expect(layout.width).toBe(Math.min(width - 32, 1152));
            expect(layout.x).toBe((width - layout.width) / 2);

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
