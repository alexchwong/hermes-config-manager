/* Check the real native renderer in a disposable Desktop fixture. */
const assert = require('node:assert/strict');
const { chromium } = require(process.env.HCM_DESKTOP_PLAYWRIGHT || 'playwright');

async function check() {
    const [debug, server, answer = 'HCM-CONTAINED-CONTROL'] = process.argv.slice(2);
    for (const endpoint of [debug, server]) {
        const parsed = new URL(endpoint);
        assert.equal(parsed.protocol, 'http:');
        assert.equal(parsed.hostname, '127.0.0.1');
        assert.ok(parsed.port && !parsed.username && !parsed.password);
    }
    // Do not use a client credential for this negative control.
    const unauthenticated = await fetch(new URL('/api/profiles', server));
    assert.equal(unauthenticated.status, 401);

    const browser = await chromium.connectOverCDP(debug);
    try {
        const [page] = browser.contexts()[0].pages();
        const authority = new URL(server).host;
        const device = page.getByRole('button', { name: 'Device details and actions: ' + authority });
        await device.getByText('Connected', { exact: true }).waitFor({ timeout: 45000 });
        const classic = page.getByRole('button', { name: 'Switch back to classic' });
        const newChat = page.getByRole('button', { name: 'New chat with this agent: Hermes' });
        const composer = page.locator('[contenteditable=true]:visible').first();
        await classic.or(newChat).or(composer).first().waitFor({ timeout: 25000 });
        if (await classic.isVisible()) await classic.click();
        if (await newChat.isVisible()) await newChat.click();
        await composer.fill('Native Desktop synthetic marker', { timeout: 25000 });
        await composer.press('Enter');
        await page.getByText(answer, { exact: true }).last().waitFor({ timeout: 45000 });
        console.log('PASS native Hermes Desktop displayed a reply from the contained inference fixture');
    } catch (error) {
        const [page] = browser.contexts()[0].pages();
        if (page) console.error((await page.locator('body').innerText()).slice(-1600));
        throw error;
    } finally {
        await browser.close();
    }
}

check().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
