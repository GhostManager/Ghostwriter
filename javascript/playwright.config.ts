import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.GW_BASE_URL ?? "http://localhost:8000";
const firefoxReportFinding = "**/report_finding_firefox.spec.ts";

export default defineConfig({
    testDir: "./tests/e2e",
    outputDir: "../test-artifacts/playwright/results",
    fullyParallel: false,
    retries: 0,
    reporter: [["list"], ["html", { outputFolder: "../test-artifacts/playwright/html-report", open: "never" }]],
    use: {
        baseURL,
        trace: "retain-on-failure",
        screenshot: "only-on-failure",
        video: "on",
    },
    projects: [
        {
            name: "chromium",
            testIgnore: firefoxReportFinding,
            use: { ...devices["Desktop Chrome"] },
        },
        {
            name: "firefox",
            testMatch: [firefoxReportFinding, "**/case_change.spec.ts", "**/report_notifications.spec.ts", "**/oplog_reconnect.spec.ts"],
            use: {
                ...devices["Desktop Firefox"],
                trace: "off",
                screenshot: "off",
                video: "off",
            },
        },
    ],
});
