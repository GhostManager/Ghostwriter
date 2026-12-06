import { copyFileSync, existsSync, readFileSync } from "node:fs";

const installed = new URL("../node_modules/dompurify/dist/purify.min.js", import.meta.url);
const bundled = new URL("../../ghostwriter/static/js/purify.min.js", import.meta.url);

if (process.argv.includes("--check")) {
    if (!existsSync(bundled) || !readFileSync(bundled).equals(readFileSync(installed))) {
        console.error("The activity log's offline DOMPurify copy is out of date. Run npm run sync:dompurify.");
        process.exitCode = 1;
    }
} else {
    copyFileSync(installed, bundled);
}
