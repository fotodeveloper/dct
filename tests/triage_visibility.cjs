const assert = require("node:assert/strict");
const { chromium } = require("playwright-core");
const { html, plain } = JSON.parse(require("node:fs").readFileSync(0, "utf8"));

async function checkRows() {
    const browser = await chromium.launch({executablePath: process.env.DCT_TEST_CHROMIUM});
    try {
        const page = await browser.newPage();
        const base = "https://triage.invalid/";
        await page.route("**/*", route => {
            const url = route.request().url();
            if (url === base) return route.fulfill({contentType: "text/html", body: html});
            if (url === base + "plain.json") return route.fulfill({json: plain});
            return route.abort();
        });
        await page.goto(base);
        await page.locator("#plain-panel").waitFor({state: "visible", timeout: 5000});
        for (const mode of ["prosty", "pelny", "oba"]) {
            await page.locator('input[name="plain-mode"][value="' + mode + '"]').check({force: true});
            for (const [index, summary] of [["1", ["Brief"]], ["2", ["Before", "After"]], ["3", []]]) {
                const card = page.locator("#card-K-" + index);
                const details = card.locator(".row-more");
                for (const open of [false, true]) {
                    if (await details.evaluate(el => el.open) !== open) await details.locator("summary").click();
                    const text = await card.innerText();
                    const original = !summary.length || mode === "pelny" || (open && mode === "oba");
                    const scenario = JSON.stringify({mode, index, open, text});
                    assert.equal(text.includes("Original context"), original, scenario);
                    assert.equal(text.includes("Technical detail"), original && open, scenario);
                    for (const part of summary) {
                        assert.equal(text.split(part).length - 1, mode === "pelny" ? 0 : 1, scenario);
                    }
                    assert.equal(text.includes("Proposal"), open && mode !== "pelny", scenario);
                }
            }
        }
    } finally {
        await browser.close();
    }
}

checkRows().catch(error => { console.error(error); process.exitCode = 1; });
