// Local Vite-only visual/layout verification. Agent API calls are intercepted;
// no live Research/Assistant mutations are made and screenshots stay in memory.
const { execFileSync } = require('node:child_process');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_CORE_PATH);
const { CHROMIUM_PATH, EXPECTED_IMAGE } = process.env;
if (!CHROMIUM_PATH || !EXPECTED_IMAGE) throw new Error('CHROMIUM_PATH and EXPECTED_IMAGE required');
const kubectl = (args) => execFileSync('kubectl', args, { encoding: 'utf8', stdio: ['ignore','pipe','pipe'], timeout: 15000 });
const pods = JSON.parse(kubectl(['-n','ai','get','pods','-l','app=openwebui','-o','json']));
const pod = pods.items.find((p) => p.status.phase === 'Running' && p.status.containerStatuses?.some(c => c.name === 'openwebui' && c.ready) && p.spec.containers.some(c => c.name === 'openwebui' && c.image === EXPECTED_IMAGE));
if (!pod) throw new Error('No ready expected Open WebUI pod');
const py = "from datetime import timedelta; from open_webui.utils.auth import create_token; print(create_token({'id':'419462d1-74ec-4696-ad97-8dfb88c4cb9f'}, timedelta(minutes=5)))";
const token = kubectl(['-n','ai','exec',pod.metadata.name,'-c','openwebui','--','python','-c',py]).trim().split(/\r?\n/).find(x => /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(x));
if (!token) throw new Error('Could not create local test token');
(async () => {
  const browser = await chromium.launch({ executablePath: CHROMIUM_PATH, headless: true, args: ['--no-sandbox'] });
  let colors = {};
  try {
    for (const theme of ['light', 'dark']) {
      for (const mobile of [false, true]) {
        const context = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 900 } });
        await context.grantPermissions(['clipboard-read','clipboard-write']);
        const page = await context.newPage();
        await page.addInitScript(({token, theme}) => { localStorage.token = token; localStorage.theme = theme; localStorage.sidebar = 'true'; }, { token, theme });
        const requests = [];
        let incrementalMode = false, incrementalStopped = false, semanticCoverage = null, reportedUsage = null, stopCode = 'review_unresolved';
        let clarificationHistory = [], plannerStage = 'planning', plannerAttempt = 1, stepStarted = null;
        let mode = 'synthetic', schedulesEnabled = true, fixtureTitle = null, titlePosts = 0, titleGenerations = 0, createdRun = null, progressStage = 'finalize';
        await page.route('**/api/v1/tasks/title/completions', route => { titleGenerations++; return route.fulfill({status:200, contentType:'application/json', body:JSON.stringify({choices:[{message:{content:'{\"title\":\"Generated fixture\"}'}}]})}); });
        let schedules = [], delayNextSchedule = false, delayedPollStarted = false, activeScheduleReads = 0, maxScheduleReads = 0;
        let inbox = [{ id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', run_id:'cccccccc-cccc-4ccc-8ccc-cccccccccccc', title:'Fixture update', status:'failed', reason:'clarification_required', clarification:{id:'12121212-1212-4212-8212-121212121212',revision:1,questions:['Which location should the scheduled brief cover?'],created_at:'2026-01-01T00:00:00Z'},test_only:true }];
        await page.route('**/api/agent-platform-bridge/**', async route => {
          const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
          requests.push({path, method, key:request.headers()['idempotency-key'], body:request.postDataJSON()});
          let body = path.endsWith('/access') ? {allowed:true} : [];
          if (method === 'GET' && path.endsWith('/capabilities')) {
            if (mode === 'unavailable') return route.fulfill({ status: 503, body: '' });
            body = {research_mode:mode,schedules_enabled:schedulesEnabled,discord_enabled:false};
          }
          if (method === 'GET' && path.endsWith('/runs')) body = [{id:'dddddddd-dddd-4ddd-8ddd-dddddddddddd',title:fixtureTitle,state:{status:'completed',revision:1,artifact_id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',request:{brief:'Fixture research'},instructions:['Fixture research']}},{id:'ffffffff-ffff-4fff-8fff-ffffffffffff',title:'Long research',state:{status:incrementalStopped?'failed':'running',revision:1,artifact_id:null,request:{brief:'Long research '.repeat(80)},instructions:['Long research '.repeat(80)]}}, ...(createdRun ? [createdRun] : [])];
          else if (method === 'GET' && path.endsWith('/artifacts/eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee')) body = {id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',run_id:'dddddddd-dddd-4ddd-8ddd-dddddddddddd',kind:'report',revision:1,content:{partial:true,gaps:['A planned comparison was not completed.'],markdown:'# Example report\n\n[Source](https://example.com)\n\n<img src="https://example.invalid/tracker">\n\n```python\nprint(1)\n```'},test_only:false};
          else if (method === 'POST' && path.endsWith('/title')) { titlePosts++; fixtureTitle = request.postDataJSON().title; body = {id:'dddddddd-dddd-4ddd-8ddd-dddddddddddd',title:fixtureTitle,state:{status:'completed',revision:1,artifact_id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',request:{brief:'Fixture research'},instructions:['Fixture research']}}; }
          else if (method === 'POST' && path.endsWith('/runs')) {
            const input = request.postDataJSON();
            createdRun = {id:'abababab-abab-4bab-8bab-abababababab',title:'Question fixture',awaiting_input:true,state:{status:'running',revision:1,artifact_id:null,request:input,instructions:[input.brief]}};
            clarificationHistory = [{id:'88888888-8888-4888-8888-888888888888',revision:1,questions:['Which floor area should stay constant?','Should the garage stay the same in both scenarios?'],created_at:'2026-01-01T00:00:00Z',answer:null,answered_at:null}];
            body = createdRun;
          }
          else if (method === 'GET' && path.endsWith('/clarifications')) body = createdRun && path.includes(createdRun.id) ? clarificationHistory : [];
          else if (method === 'GET' && path.endsWith('/clarification')) body = createdRun?.awaiting_input ? {id:'88888888-8888-4888-8888-888888888888',revision:1,questions:['Which floor area should stay constant?','Should the garage stay the same in both scenarios?'],created_at:'2026-01-01T00:00:00Z'} : null;
          else if (method === 'POST' && path.includes('/clarification/')) {
            const answer = request.postDataJSON().answer;
            clarificationHistory = clarificationHistory.map(item => path.endsWith('/'+item.id) ? {...item,answer,answered_at:'2026-01-01T00:03:00Z'} : item);
            createdRun = {...createdRun,awaiting_input:false,state:{...createdRun.state,revision:createdRun.state.revision+1,instructions:[...createdRun.state.instructions,answer]}};
            body = createdRun;
          }
          else if (method === 'GET' && path.endsWith('/memories/search')) body = [{id:'77777777-7777-4777-8777-777777777777',content:'Private source preference fixture',scope:'private',confirmed:true,provenance:{source:'owner'}}];
          else if (method === 'GET' && path.endsWith('/artifacts')) body = [{id:'99999999-9999-4999-8999-999999999999',revision:1,provisional:incrementalMode,kind:'draft',created_at:'2026-01-01T00:01:00Z',partial:true,gaps:['An unfinished task']}];
          else if (method === 'GET' && path.endsWith('/artifacts/99999999-9999-4999-8999-999999999999')) body = {id:'99999999-9999-4999-8999-999999999999',run_id:'ffffffff-ffff-4fff-8fff-ffffffffffff',provisional:incrementalMode,kind:'draft',revision:1,content:{markdown:'# Saved partial draft',partial:true,gaps:['An unfinished task']},test_only:false};
          else if (method === 'GET' && path.endsWith('/progress')) {
            const wrapping = path.includes('ffffffff-ffff-4fff-8fff-ffffffffffff');
            body = {current_step:createdRun && path.includes(createdRun.id) && !createdRun.awaiting_input ? {stage:plannerStage,attempt:plannerAttempt,status:'running',created_at:null,started_at:stepStarted,updated_at:'2026-01-01T00:04:00Z',parent_started_at:'2026-01-01T00:03:00Z'} : null,clock_started:createdRun && path.includes(createdRun.id) ? !createdRun.awaiting_input : true,awaiting_input:createdRun && path.includes(createdRun.id) ? createdRun.awaiting_input : false,run_id:path.split('/')[4],revision:createdRun && path.includes(createdRun.id) ? createdRun.state.revision : 1,status:wrapping?'running':'completed',phase:createdRun && path.includes(createdRun.id) ? createdRun.awaiting_input ? 'clarify' : 'plan' : wrapping?progressStage:'review',counts_by_type:wrapping?{research:{planned:1,active:0,completed:1},edit:{planned:1,active:1,completed:0}}:undefined,wrapping_up:wrapping,max_concurrency:14,cycle:1,started_at:'2026-01-01T00:00:00Z',updated_at:'2026-01-01T00:01:00Z',counts:{planned:2,active:0,completed:2},tasks:wrapping?[{label:'Check sources',status:'completed',type:'research'},{label:'Clarify scope',status:'active',type:'edit'}]:[{label:'Check sources',status:'completed',type:'research'}]};
            if (incrementalMode && wrapping) {
              body.tasks = [{label:'Check unit costs',type:'research',status:'blocked',packet_id:'costs',slice:2,stop_reason:'The source endpoint was unavailable',next_action:'Try an independent source'}];
              body.stop_reason = incrementalStopped ? stopCode : null;
              body.latest_artifact = {id:'99999999-9999-4999-8999-999999999999',kind:'draft',provisional:true};
              body.evidence = {usage:reportedUsage ?? {settled_turns:0,provider_reported:null,budget_charge_tokens:4000,turns_reserved:3,searches_used:2},protocol:'incremental_evidence_v1',provenance_only:true,counts:{copied_passages:5,source_urls:3,checkpoints:2,claims_with_quote_links:4},latest_snapshot:{id:'snapshot',digest:'a'.repeat(64),sealed:false,gaps:['Basement area remains unknown']},coverage:{assessment:'evidence_presence_only',requirements:[{id:'costs',question:'What are the supported unit costs?',priority:'core',planned_packets:1,checkpoints:2}],unknowns:[{id:'area',description:'Basement area remains unknown',blocks:[]}]},review:{coverage:semanticCoverage,action:semanticCoverage?'accept':'unresolved',approved:semanticCoverage!==null,draft_id:'99999999-9999-4999-8999-999999999999',issues:semanticCoverage?[]:[{id:'claim',kind:'unsupported_claim',severity:'blocking',description:'The total lacks quote support.',acceptance:'Use supported unit costs instead.'}]}};
            }
          }
          else if (method === 'GET' && path.endsWith('/events')) return route.fulfill({status:503,body:''});
          else if (method === 'GET' && path.endsWith('/schedules')) {
            activeScheduleReads++; maxScheduleReads = Math.max(maxScheduleReads, activeScheduleReads);
            body = structuredClone(schedules);
            if (delayNextSchedule) { delayNextSchedule = false; delayedPollStarted = true; await new Promise(resolve => setTimeout(resolve, 1400)); }
            activeScheduleReads--;
          }
          else if (method === 'GET' && path.endsWith('/inbox')) body = inbox;
          else if (method === 'POST' && path.endsWith('/schedules')) {
            body = {id:'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', ...request.postDataJSON(), state:'active', sync_state:'pending'};
            schedules = [body];
          } else if (method === 'POST' && path.endsWith('/read')) { inbox = inbox.map(item => ({...item, read_at:'now'})); return route.fulfill({status:204}); }
          else if (method === 'POST' && path.endsWith('/dismiss')) { inbox = []; return route.fulfill({status:204}); }
          await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
        });
        await page.goto('http://127.0.0.1:5178/agent-platform?pane=research', {waitUntil:'domcontentloaded',timeout:45000});
        await page.getByRole('heading', {name:'Research', exact:true}).waitFor({timeout:45000});
        await page.locator('#brief').waitFor({timeout:30000});
        assert.equal(await page.getByLabel('Max concurrent investigators', {exact:true}).inputValue(), '4');
        for (const limit of ['2','4','6','14']) assert.equal(await page.getByLabel('Max concurrent investigators',{exact:true}).locator('option[value="'+limit+'"]').count(),1);
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Fixture research completed'}).click();
        await page.getByText('2 of 2 tasks completed').waitFor();
        assert.equal(await page.getByText('Fixture research',{exact:true}).count(), 1, 'brief should appear exactly once');
        await page.waitForFunction(() => document.querySelector('[aria-label=\"Research progress\"]'));
        await page.waitForTimeout(300);
        assert.equal(titlePosts, 1, 'untitled session should persist one title');
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:fixtureTitle + ' completed'}).click();
        await page.waitForTimeout(100);
        assert.equal(titlePosts, 1, 'selecting a titled session should not regenerate its title');
        assert(titleGenerations <= 1, 'native title generator called repeatedly');
        if (process.env.RESEARCH_SCREENSHOT && theme === 'light' && !mobile) await page.screenshot({path:process.env.RESEARCH_SCREENSHOT});
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Long research running'}).click();
        await page.getByRole('heading',{name:'Wrapping up research',exact:true}).waitFor();
        await page.getByText('Run details and controls',{exact:true}).click();
        await page.getByRole('button',{name:'Drafts',exact:true}).click();
        const savedDrafts = page.getByRole('region',{name:'Saved drafts',exact:true});
        await savedDrafts.getByRole('button',{name:/Draft · revision 1/}).click();
        await page.getByRole('article',{name:'Unpublished draft'}).getByRole('heading',{name:'Saved partial draft'}).waitFor();
        assert.equal(await page.getByRole('region',{name:'Report',exact:true}).count(),0,'draft was promoted to report');
        await savedDrafts.getByText('May be unfinished or rejected; use the published report for the final result.',{exact:true}).waitFor();
        progressStage = 'edit';
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Long research running'}).click();
        await page.getByRole('heading',{name:'Editing report',exact:true}).waitFor();
        await page.getByText('1 of 1 investigator jobs complete · 0 of 1 edit jobs complete',{exact:true}).waitFor();
        await page.getByText('Editor:',{exact:true}).waitFor();
        progressStage = 'assemble';
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Long research running'}).click();
        await page.getByRole('heading',{name:'Assembling revisions',exact:true}).waitFor();
        incrementalMode = true; progressStage = 'research';
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Long research running'}).click();
        const evidence = page.getByRole('region',{name:'Saved evidence',exact:true});
        await page.getByText('Investigator note: The source endpoint was unavailable',{exact:true}).waitFor();
        await page.getByText('Suggested next step: Try an independent source',{exact:true}).waitFor();
        await evidence.getByText('5 copied passages · 3 source URLs · 2 checkpoints · 4 claims with quote links',{exact:true}).waitFor();
        await evidence.getByText('Evidence by question (1)',{exact:true}).click();
        await evidence.getByText('What are the supported unit costs?',{exact:true}).waitFor();
        await evidence.getByText('2 saved checkpoints · 1 planned packets',{exact:true}).waitFor();
        await evidence.getByText('Basement area remains unknown',{exact:true}).waitFor();
        await evidence.getByText('Validity review',{exact:true}).click();
        await evidence.getByText('The latest draft has not been approved for publication.',{exact:true}).waitFor();
        await evidence.getByText('The total lacks quote support.',{exact:true}).waitFor();
        const assessed = page.getByRole('region',{name:'Reviewer-assessed coverage',exact:true});
        await assessed.getByText('Coverage assessment is unknown for this review.',{exact:true}).waitFor();
        await page.getByRole('region',{name:'Investigator usage',exact:true}).getByText('Provider-reported token usage is unavailable.',{exact:true}).waitFor();
        semanticCoverage = [{requirement_id:'costs',status:'partial',evidence_claim_ids:['claim-1'],explanation:'A saved cost unit does not establish a total.'},{requirement_id:'baseline',status:'unanswered',evidence_claim_ids:[],explanation:'No baseline cost was found.'},{requirement_id:'load',status:'blocked_by_owner',evidence_claim_ids:[],explanation:'A required load choice is unknown.'},{requirement_id:'scope',status:'answered',evidence_claim_ids:['claim-2'],explanation:'The scope question has support.'}];
        reportedUsage = {settled_turns:1,provider_reported:{prompt_tokens:100,output_tokens:20,total_tokens:120},budget_charge_tokens:4000,turns_reserved:3,searches_used:2};
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Long research running'}).click();
        for (const label of ['Partially answered','Unanswered','Blocked by owner choice','Answered']) await assessed.getByText(label,{exact:true}).waitFor();
        await assessed.getByText('A saved cost unit does not establish a total.',{exact:true}).waitFor();
        await page.getByRole('region',{name:'Investigator usage',exact:true}).getByText('Provider-reported tokens: 120 across 1 settled turns',{exact:true}).waitFor();
        await evidence.getByText('Validity review',{exact:true}).click();
        await evidence.getByText('A reviewer accepted the exact draft for publication validity. Coverage is assessed separately; findings remain unverified.',{exact:true}).waitFor();

        await page.getByRole('button',{name:'View provisional draft',exact:true}).click();
        await page.getByRole('article',{name:'Unpublished draft',exact:true}).getByText('Provisional draft · not approved for publication · Partial',{exact:true}).waitFor();
        assert.equal(await page.getByRole('region',{name:'Report',exact:true}).count(),0,'provisional draft was promoted to report');
        incrementalStopped = true;
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Long research failed'}).click();
        await page.getByText('Review left unresolved issues. Saved drafts were not approved for publication.',{exact:true}).waitFor();
        stopCode = 'coverage_budget_exhausted';
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Long research failed'}).click();
        await page.getByText('Remaining coverage work did not fit the available investigation budget.',{exact:true}).waitFor();
        stopCode = 'fallback_after_failure';
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Long research failed'}).click();
        await page.getByText('An approved partial report was kept after later work failed.',{exact:true}).waitFor();

        incrementalMode = false; incrementalStopped = false; progressStage = 'assemble';
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:'Long research running'}).click();
        const expandBrief = page.getByRole('button',{name:'Show more'});
        await expandBrief.waitFor();
        await expandBrief.click();
        assert.equal(await page.getByRole('button',{name:'Show less'}).getAttribute('aria-expanded'), 'true');
        await page.getByRole('button',{name:'Research sessions'}).click();
        await page.getByRole('button',{name:fixtureTitle + ' completed'}).click();
        const report = page.getByRole('region',{name:'Report'});
        await report.getByText('Unverified',{exact:true}).waitFor();
        await report.getByText('This report is partial. Some planned work was not completed.',{exact:true}).waitFor();
        await report.getByText('Unfinished work (1)',{exact:true}).click();
        await report.getByText('A planned comparison was not completed.',{exact:true}).waitFor();
        await report.getByRole('heading',{name:'Example report'}).waitFor();
        assert.equal(await report.getByRole('link',{name:'Source'}).count(), 1);
        assert.equal(await report.locator('img').count(), 0, 'report rendered a remote image');
        assert.equal(await report.getByRole('button',{name:/run code/i}).count(), 0, 'report exposed code execution');
        await page.waitForTimeout(400);
        assert.equal(await page.evaluate(() => document.documentElement.classList.contains('dark')), theme === 'dark');
        colors[theme] = await page.evaluate(() => getComputedStyle(document.querySelector('.app > div')).backgroundColor);
        const shell = page.locator('[data-agent-shell]');
        let rect = await shell.boundingBox();
        assert(rect && rect.x >= -1 && rect.x + rect.width <= (mobile ? 391 : 1441));
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true, 'horizontal overflow');
        const assertDistinctResearchIcon = async () => {
          const nav = page.getByRole('navigation', {name:'Agent platform'});
          await nav.waitFor({timeout:10000});
          const researchPath = await nav.getByRole('link',{name:'Research',exact:true}).locator('svg').innerHTML();
          const searchPath = await page.locator('#sidebar-search-button svg').first().innerHTML();
          assert.notEqual(researchPath, searchPath, 'Research icon matches Search');
        };
        if (mobile) {
          await page.locator('#sidebar-toggle-button').click();
          await assertDistinctResearchIcon();
          await page.getByRole('link', {name:'Assistant', exact:true}).click();
          await page.getByRole('heading', {name:'Assistant',exact:true}).waitFor();
          await page.waitForTimeout(400);
          assert.equal(await page.locator('#sidebar-toggle-button').getAttribute('aria-label'), 'Open Sidebar');
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true);
        } else {
          await assertDistinctResearchIcon();
          const sidebar = page.locator('#sidebar').first();
          const sr = await sidebar.boundingBox();
          assert(sr && rect.x >= sr.x + sr.width - 2, 'expanded sidebar covers page');
          await page.getByRole('button',{name:'Close Sidebar',exact:true}).first().click();
          await page.waitForTimeout(400);
          rect = await shell.boundingBox();
          const collapsed = await page.locator('#sidebar').first().boundingBox();
          assert(rect && collapsed && rect.x >= collapsed.x + collapsed.width - 2, 'collapsed rail covers page');
          await page.locator('#sidebar-open-button').click();
          await page.waitForTimeout(400);
          rect = await shell.boundingBox();
          const reopened = await page.locator('#sidebar').first().boundingBox();
          assert(rect && reopened && rect.x >= reopened.x + reopened.width - 2, 'reopened sidebar covers page');
          await page.getByRole('link',{name:'Assistant',exact:true}).click();
          await page.getByRole('heading',{name:'Assistant',exact:true}).waitFor();
        }
        const workspace = page.getByRole('region',{name:'Assistant workspace'});
        await workspace.waitFor();
        await workspace.getByText('This scheduled brief needs more detail before research can start.',{exact:true}).waitFor();
        await workspace.getByText('Which location should the scheduled brief cover?',{exact:true}).waitFor();
        const workspaceBox = await workspace.boundingBox();
        assert(workspaceBox && workspaceBox.width <= 769, 'Assistant is not constrained to a single column');
        assert.equal(await page.getByRole('region',{name:'Agent inbox'}).count(), 1);
        assert.equal(await page.getByRole('region',{name:'Memories',exact:true}).count(), 0);
        await page.getByRole('button',{name:'Memories',exact:true}).click();
        await page.locator('#memory').waitFor();
        const writesBeforeSearch = requests.filter(item => item.method !== 'GET').length;
        await page.getByLabel('Search confirmed memories',{exact:true}).fill('source preference');
        await workspace.getByRole('button',{name:'Search',exact:true}).click();
        const memorySearch = page.getByRole('region',{name:'Memory search results',exact:true});
        await memorySearch.getByRole('checkbox').check();
        await memorySearch.getByRole('button',{name:'Copy selected context',exact:true}).click();
        await page.getByText('Selected context copied. Nothing was sent to a research run.',{exact:true}).waitFor();
        assert.equal(await page.evaluate(() => navigator.clipboard.readText()),'Private source preference fixture');
        assert.equal(requests.filter(item => item.method !== 'GET').length,writesBeforeSearch,'memory search/copy wrote data');
        assert.equal(await page.getByRole('region',{name:'Agent inbox'}).count(), 0);
        await page.getByRole('button',{name:'Schedules',exact:true}).click();
        assert.equal(await page.getByRole('region',{name:'Memories',exact:true}).count(), 0);
        const consent = page.getByRole('checkbox');
        await consent.waitFor();
        const createSchedule = page.getByRole('button',{name:'Create schedule'});
        await page.locator('#schedule-name').fill('Fixture schedule');
        await page.locator('#schedule-brief').fill('A public research question');
        assert.equal(await createSchedule.isDisabled(), true);
        await consent.check();
        if (theme === 'light' && !mobile) {
          delayNextSchedule = true;
          const deadline = Date.now() + 15000;
          while (!delayedPollStarted && Date.now() < deadline) await page.waitForTimeout(100);
          assert(delayedPollStarted, 'visible Assistant did not refresh in 10 seconds');
        }
        await createSchedule.click();
        await page.getByText('Fixture schedule', {exact:true}).waitFor();
        const sent = requests.find(item => item.method === 'POST' && item.path.endsWith('/schedules'));
        assert(sent && sent.key && sent.body.public_brief === true && sent.body.interval_seconds === 86400, 'public schedule request not qualified');
        assert.equal(maxScheduleReads, 1, 'Assistant refreshes overlapped');
        mode = 'unverified'; schedulesEnabled = false;
        await page.getByRole('button',{name:'Inbox',exact:false}).click();
        await page.getByRole('button',{name:'Mark read'}).click();
        await page.getByText('research replies are model-generated and unverified', {exact:false}).waitFor();
        await page.getByRole('button',{name:'Schedules',exact:true}).click();
        assert.equal(await createSchedule.isDisabled(), true, 'disabled capability did not gate schedule');
        mode = mobile ? 'unknown' : 'unavailable';
        await page.getByRole('button',{name:'Inbox',exact:false}).click();
        await page.getByRole('button',{name:'Dismiss'}).click();
        await page.getByText('research mode is unavailable', {exact:false}).waitFor();
        await page.getByText('All caught up').waitFor();
        await page.getByRole('button',{name:'Schedules',exact:true}).click();
        assert.equal(await createSchedule.isDisabled(), true, 'missing capability did not gate schedule');
        const actions = requests.filter(item => item.method === 'POST' && (item.path.endsWith('/read') || item.path.endsWith('/dismiss')));
        assert(actions.length === 2 && actions.every(item => item.key), 'inbox actions lack idempotency');
        if (theme === 'dark' && !mobile) {
          await page.waitForTimeout(300);
          await page.evaluate(() => Object.defineProperty(document, 'visibilityState', {configurable:true, get:()=>'hidden'}));
          // Let any refresh started before hiding finish its dependent requests.
          await page.waitForTimeout(2000);
          const before = requests.filter(item => item.method === 'GET' && item.path.endsWith('/schedules')).length;
          await page.waitForTimeout(11000);
          const after = requests.filter(item => item.method === 'GET' && item.path.endsWith('/schedules')).length;
          assert.equal(after, before, 'hidden Assistant continued polling');
          await page.evaluate(() => { delete document.visibilityState; });
        }
        mode = 'unverified';
        await page.goto('http://127.0.0.1:5178/agent-platform?pane=research',{waitUntil:'domcontentloaded'});
        await page.reload({waitUntil:'domcontentloaded'});
        const concurrency = page.getByLabel('Max concurrent investigators',{exact:true});
        await concurrency.waitFor();
        assert.equal(await concurrency.inputValue(),'4');
        await page.locator('#brief').fill('A small public fixture brief');
        await page.getByRole('button',{name:'Start research',exact:true}).click();
        await page.waitForTimeout(300);
        const submission = requests.find(item => item.method === 'POST' && item.path.endsWith('/runs'));
        assert(submission && submission.key && submission.body.brief === 'A small public fixture brief');
        assert.deepEqual(submission.body.profile,{fanout:4,budget_seconds:7200,review_cycles:3});
        assert.equal(submission.body.incremental,true);
        await page.getByRole('heading',{name:'A few details before research',exact:true}).waitFor();
        const questions = page.getByRole('region',{name:'Research questions',exact:true});
        await questions.getByText('Which floor area should stay constant?',{exact:true}).waitFor();
        await page.getByText('Research clock has not started',{exact:true}).waitFor();
        await page.getByRole('button',{name:'Research sessions',exact:true}).click();
        await page.getByRole('button',{name:'Question fixture Needs input',exact:true}).click();
        await page.getByLabel('Answer research questions',{exact:true}).fill('Use 2400 square feet and keep the garage constant.');
        await page.getByRole('button',{name:'Continue research',exact:true}).click();
        await page.getByRole('heading',{name:'Planning research',exact:true}).waitFor();
        assert.equal(await page.getByText('Research clock has not started',{exact:true}).count(),0);
        assert.equal(await page.getByRole('region',{name:'Research questions',exact:true}).count(),1);
        assert.equal(await page.getByText('Which floor area should stay constant?',{exact:true}).count(),1);
        assert.equal(await page.getByText('Use 2400 square feet and keep the garage constant.',{exact:true}).count(),1,'answer duplicated outside instruction history');
        const answers = requests.filter(item => item.method === 'POST' && item.path.includes('/clarification/'));
        assert.equal(answers.length,1,'clarification was submitted more than once');
        assert(answers[0].key && answers[0].path.endsWith('/88888888-8888-4888-8888-888888888888'));
        assert.deepEqual(answers[0].body,{answer:'Use 2400 square feet and keep the garage constant.'});
        assert(!requests.some(item => item.method === 'POST' && item.path.endsWith('/commands')),'answer used generic instruction instead of revision-fenced clarification');
        const openQuestionRun = async () => {
          await page.getByRole('button',{name:'Research sessions',exact:true}).click();
          await page.getByRole('button',{name:'Question fixture '+(createdRun.awaiting_input?'Needs input':'running'),exact:true}).click();
        };
        await page.reload({waitUntil:'domcontentloaded'}); await openQuestionRun();
        await page.getByText('Which floor area should stay constant?',{exact:true}).waitFor();
        assert.equal(await page.getByText('Use 2400 square feet and keep the garage constant.',{exact:true}).count(),1);
        plannerStage = 'scope_review'; await openQuestionRun();
        await page.getByRole('heading',{name:'Checking plan scope',exact:true}).waitFor();
        await page.getByText('Step start time unavailable · Last recorded update',{exact:false}).waitFor();
        plannerStage = 'plan_correction'; stepStarted = '2026-01-01T00:04:00Z'; await openQuestionRun();
        await page.getByRole('heading',{name:'Correcting research plan',exact:true}).waitFor();
        await page.getByText('Step started',{exact:false}).waitFor();
        plannerStage = 'scope_review'; plannerAttempt = 2; await openQuestionRun();
        await page.getByRole('heading',{name:'Checking corrected plan',exact:true}).waitFor();
        createdRun = {...createdRun,awaiting_input:true,state:{...createdRun.state,revision:3,instructions:[...createdRun.state.instructions,'Keep the site scope unchanged.']}};
        clarificationHistory.push({id:'89898989-8989-4989-8989-898989898989',revision:3,questions:['Which finish level should stay constant?'],created_at:'2026-01-01T00:02:00Z',answer:null,answered_at:null});
        await page.reload({waitUntil:'domcontentloaded'}); await openQuestionRun();
        await page.getByText('Which finish level should stay constant?',{exact:true}).waitFor();
        let conversation = await page.getByLabel('Research conversation',{exact:true}).innerText();
        const ordered = ['A small public fixture brief','Which floor area should stay constant?','Use 2400 square feet and keep the garage constant.','Keep the site scope unchanged.','Which finish level should stay constant?'].map(text => conversation.indexOf(text));
        assert(ordered.every((position,index)=>position>=0 && (index===0 || position>ordered[index-1])),'conversation chronology lost');
        await page.getByLabel('Answer research questions',{exact:true}).fill('Keep the finish level consistent.');
        await page.getByRole('button',{name:'Continue research',exact:true}).click();
        await page.getByRole('heading',{name:'Checking corrected plan',exact:true}).waitFor();
        await page.reload({waitUntil:'domcontentloaded'}); await openQuestionRun();
        await page.getByText('Which finish level should stay constant?',{exact:true}).waitFor();
        assert.equal(await page.getByRole('region',{name:'Research questions',exact:true}).count(),2);
        assert.equal(await page.getByText('Use 2400 square feet and keep the garage constant.',{exact:true}).count(),1);
        assert.equal(await page.getByText('Keep the finish level consistent.',{exact:true}).count(),1);
        await page.getByRole('button',{name:'Research sessions',exact:true}).click();
        await page.getByRole('button',{name:'Long research running',exact:true}).click();
        await page.getByRole('heading',{name:'Assembling revisions',exact:true}).waitFor();
        assert.equal(await page.getByRole('region',{name:'Research questions',exact:true}).count(),0,'questions leaked into another session');
        await openQuestionRun(); await page.getByText('Which finish level should stay constant?',{exact:true}).waitFor();
        assert.equal(requests.filter(item=>item.method==='POST'&&item.path.includes('/clarification/')).length,2);

        const image = await page.screenshot();
        assert(image.length > 1000, 'empty screenshot');
        console.log(`PASS: ${mobile ? 'mobile' : 'desktop'} ${theme}, sidebar navigation and layout`);
        await context.close();
      }
    }
    assert.notEqual(colors.light, colors.dark, 'light and dark backgrounds are identical');
  } finally { await browser.close(); }
})().catch(error => { console.error('Layout test failed:', error.message); process.exitCode = 1; });
