// Read-only live layout verification. The short-lived owner token remains in
// this process and non-persistent browser contexts; screenshots remain in memory.
const { execFileSync } = require('node:child_process');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_CORE_PATH);
const { CHROMIUM_PATH, EXPECTED_IMAGE } = process.env;
if (!CHROMIUM_PATH || !EXPECTED_IMAGE) throw new Error('CHROMIUM_PATH and EXPECTED_IMAGE required');
const kubectl = (args) => execFileSync('kubectl', args, { encoding: 'utf8', stdio: ['ignore','pipe','pipe'], timeout: 15000 });
const pods = JSON.parse(kubectl(['-n','ai','get','pods','-l','app=openwebui','-o','json']));
const pod = pods.items.find(p => p.status.phase === 'Running' && p.status.containerStatuses?.some(c => c.name === 'openwebui' && c.ready) && p.spec.containers.some(c => c.name === 'openwebui' && c.image === EXPECTED_IMAGE));
if (!pod) throw new Error('No ready expected Open WebUI pod');
const py = "from datetime import timedelta; from open_webui.utils.auth import create_token; print(create_token({'id':'419462d1-74ec-4696-ad97-8dfb88c4cb9f'}, timedelta(minutes=2)))";
const token = kubectl(['-n','ai','exec',pod.metadata.name,'-c','openwebui','--','python','-c',py]).trim().split(/\r?\n/).find(x => /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(x));
if (!token) throw new Error('Could not create owner smoke token');
(async () => {
  const browser = await chromium.launch({executablePath:CHROMIUM_PATH,headless:true,args:['--no-sandbox']});
  const colors = {};
  try {
    for (const theme of ['light','dark']) for (const mobile of [false,true]) {
      const context = await browser.newContext({viewport:mobile ? {width:390,height:844} : {width:1440,height:900}});
      const page = await context.newPage();
      await page.addInitScript(({token,theme}) => { localStorage.token=token; localStorage.theme=theme; localStorage.sidebar='true'; }, {token,theme});
      await page.goto('https://chat.rcrumana.xyz/agent-platform?pane=research',{waitUntil:'domcontentloaded',timeout:30000});
      await page.getByRole('heading',{name:'Research',exact:true}).waitFor({timeout:30000});
      await page.locator('#brief').waitFor({timeout:30000});
      await page.waitForTimeout(400);
      assert.equal(await page.evaluate(() => document.documentElement.classList.contains('dark')),theme==='dark');
      colors[theme] = await page.evaluate(() => getComputedStyle(document.querySelector('.app > div')).backgroundColor);
      const shell=page.locator('[data-agent-shell]');
      let rect=await shell.boundingBox();
      assert(rect && rect.x >= -1 && rect.x+rect.width <= (mobile ? 391 : 1441));
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth+1),true,'horizontal overflow');
      const assertDistinctResearchIcon = async () => {
        const nav=page.getByRole('navigation',{name:'Agent platform'});
        await nav.waitFor({timeout:10000});
        const research=await nav.getByRole('link',{name:'Research',exact:true}).locator('svg').innerHTML();
        const search=await page.locator('#sidebar-search-button svg').first().innerHTML();
        assert.notEqual(research,search,'Research icon matches Search');
      };
      if (mobile) {
        await page.locator('#sidebar-toggle-button').click();
        await assertDistinctResearchIcon();
        await page.getByRole('link',{name:'Assistant',exact:true}).click();
        await page.getByRole('heading',{name:'Assistant',exact:true}).waitFor();
        await page.waitForTimeout(400);
        assert.equal(await page.locator('#sidebar-toggle-button').getAttribute('aria-label'),'Open Sidebar');
      } else {
        await assertDistinctResearchIcon();
        let sidebar=await page.locator('#sidebar').first().boundingBox();
        assert(sidebar && rect.x >= sidebar.x+sidebar.width-2,'expanded sidebar covers content');
        await page.getByRole('button',{name:'Close Sidebar',exact:true}).first().click();
        await page.waitForTimeout(400);
        rect=await shell.boundingBox(); sidebar=await page.locator('#sidebar').first().boundingBox();
        assert(rect && sidebar && rect.x >= sidebar.x+sidebar.width-2,'collapsed rail covers content');
        await page.locator('#sidebar-open-button').click();
        await page.waitForTimeout(400);
        rect=await shell.boundingBox(); sidebar=await page.locator('#sidebar').first().boundingBox();
        assert(rect && sidebar && rect.x >= sidebar.x+sidebar.width-2,'reopened sidebar covers content');
        await page.getByRole('link',{name:'Assistant',exact:true}).click();
        await page.getByRole('heading',{name:'Assistant',exact:true}).waitFor();
      }
      const workspace=page.getByRole('region',{name:'Assistant workspace'});
      await workspace.waitFor();
      const workspaceBox=await workspace.boundingBox();
      assert(workspaceBox && workspaceBox.width<=769,'Assistant is not a single column');
      assert.equal(await page.getByRole('region',{name:'Agent inbox'}).count(),1);
      assert.equal(await page.getByRole('region',{name:'Memories',exact:true}).count(),0);
      await page.getByRole('button',{name:'Memories',exact:true}).click();
      await page.locator('#memory').waitFor();
      assert.equal(await page.getByRole('region',{name:'Agent inbox'}).count(),0);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth+1),true);
      const image = await page.screenshot();
      assert(image.length>1000,'empty screenshot');
      console.log(`PASS: live ${mobile ? 'mobile' : 'desktop'} ${theme} layout and sidebar`);
      await context.close();
    }
    assert.notEqual(colors.light,colors.dark,'light and dark backgrounds are identical');
  } finally { await browser.close(); }
})().catch(error => {console.error('Live layout test failed:',error.message);process.exitCode=1;});
