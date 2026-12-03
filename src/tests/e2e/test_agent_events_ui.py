"""Offline UI workflows for event detail and database policy controls."""
import json
import pytest
from playwright.sync_api import expect
from .test_shared_diff_modal import browser,static_server  # noqa: F401
from .control_helpers import shot


@pytest.mark.parametrize('reduced_motion', ['no-preference', 'reduce'])
def test_live_feed_motion_handles_bursts_and_preserves_detail(browser,static_server,reduced_motion):
    page=browser.new_page(viewport={'width':1100,'height':900},reduced_motion=reduced_motion)
    errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
    row={'id':1,'query_id':'test','seq':1,'kind':'tool','ts':1,'rev':1,'summary':'First step','agent_id':'codex'}
    detail_requests=[]
    def handle(route):
        if '/events/1' in route.request.url:
            detail_requests.append(route.request.url)
            body={'detail':{'output':'Loaded detail'}}
        else:
            body={'events':[row],'next_cursor':1,'stream_cursor':1}
        route.fulfill(content_type='application/json',body=json.dumps(body))
    page.route('**/api/agent-events**',handle)
    page.add_init_script('''
        window.EventSource=class {
            constructor() { window.feedSource=this; }
            close() {}
        };
        window.feedAnimations=[];
        const animate=Element.prototype.animate;
        Element.prototype.animate=function(frames,options) {
            const animation=animate.call(this,frames,options);
            feedAnimations.push({id:this.dataset.id,frames,options,animation});
            return animation;
        };
    ''')
    try:
        page.goto(static_server+'/agent_feed.html')
        expect(page.locator('.feed-step')).to_have_count(1)
        page.wait_for_function('!!window.feedSource')
        assert page.evaluate('feedAnimations.length')==0  # History loads quietly.
        page.locator('.feed-step summary').click()
        expect(page.locator('.feed-step pre')).to_have_text('Loaded detail')
        page.evaluate('''() => {
            window.originalStep=document.querySelector('.feed-step');
            originalStep.querySelector('summary').focus();
            window.originalTop=originalStep.getBoundingClientRect().top;
        }''')
        incoming=[dict(row,id=i,seq=i,ts=i,summary=f'Step {i}') for i in range(2,8)]
        page.evaluate('''events => {
            for(const row of events) feedSource.onmessage({data:JSON.stringify({events:[row]})});
        }''',incoming)
        expect(page.locator('.feed-step')).to_have_count(7)
        assert page.evaluate("document.querySelector('[data-id=\"1\"]')===originalStep")
        assert page.evaluate("originalStep.open && document.activeElement===originalStep.querySelector('summary')")
        assert len(detail_requests)==1
        if reduced_motion=='reduce':
            assert page.evaluate('feedAnimations.length')==0
        else:
            assert page.evaluate("feedAnimations.some(a=>a.id==='1' && a.frames[0].transform!=='translateY(0)')")
            assert page.evaluate("feedAnimations.some(a=>a.id==='7' && a.frames[0].opacity===0)")
            assert page.evaluate('feedAnimations.every(a=>a.options.duration===250)')
        # Interrupt motion with a second burst; all effects must settle promptly.
        incoming=[dict(row,id=i,seq=i,ts=i) for i in range(8,38)]
        page.evaluate('events => feedSource.onmessage({data:JSON.stringify({events})})',incoming)
        expect(page.locator('.feed-step')).to_have_count(37)
        page.wait_for_function('document.getAnimations().length===0')
        assert page.locator('.feed-step').first.get_attribute('data-id')=='37'
        assert page.evaluate("originalStep.getBoundingClientRect().top>originalTop")
        assert page.evaluate("getComputedStyle(originalStep).transform==='none'")
        assert not errors
    finally:page.close()


def test_feed_and_full_detail(browser,static_server):
    page=browser.new_page(viewport={'width':1100,'height':800})
    errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
    row={'id':1,'query_id':'test','seq':1,'kind':'edit','ts':1,'rev':1,'summary':'Edit example.py','agent_id':'codex','model':'cheap','chat_session_id':'1066'}
    def handle(route):
        url=route.request.url
        if '/stream' in url:
            route.fulfill(content_type='text/event-stream',body=': offline test\n\n');return
        body={'events':[row],'next_cursor':1,'stream_cursor':1} if '/api/agent-events?' in url else {'detail':{'patch':'-before\n+after\n','source':'native'}}
        route.fulfill(content_type='application/json',body=json.dumps(body))
    page.route('**/api/agent-events**',handle)
    try:
        page.goto(static_server+'/agent_feed.html')
        expect(page.locator('.feed-step')).to_have_count(1)
        page.locator('.feed-step summary').click()
        expect(page.locator('.feed-step pre')).to_contain_text('+after')
        assert page.locator('.feed-step a').get_attribute('href').endswith('&seq=1')
        assert page.locator('.feed-run a').last.get_attribute('href')=='/chat_page.html?chat=1066'
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        page.screenshot(path=shot('agent-feed-desktop.png'),full_page=True)
        page.set_viewport_size({'width':390,'height':800})
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        page.screenshot(path=shot('agent-feed-phone.png'),full_page=True)
        page.locator('.feed-advanced summary').click()
        expect(page.locator('[name=agent]')).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        page.locator('[name=agent]').fill('codex')
        page.get_by_role('button',name='Apply filters').click()
        expect(page.locator('#feedFilterCount')).to_have_text('· 1')
        expect(page.locator('[name=agent]')).to_be_hidden()
        assert not errors
    finally:page.close()


def test_feed_running_tree_and_finish_states(browser,static_server):
    page=browser.new_page(viewport={'width':1100,'height':900})
    errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
    ok={'id':1,'query_id':'q1','seq':1,'kind':'finish','ts':1,'rev':1,'summary':'finish','failed':0,'agent_id':'codex'}
    fail={'id':2,'query_id':'q2','seq':1,'kind':'finish','ts':2,'rev':1,'summary':'finish','failed':1,'agent_id':'cursor'}
    def handle(route):
        url=route.request.url
        if '/stream' in url:
            route.fulfill(content_type='text/event-stream',body=': offline test\n\n');return
        body={'events':[ok,fail],'next_cursor':2,'stream_cursor':2}
        route.fulfill(content_type='application/json',body=json.dumps(body))
    page.route('**/api/agent-events**',handle)
    proc=lambda pid,name,**kw:{'pid':pid,'ppid':1,'name':name,'create_time':1000.5,'cmdline':'/usr/bin/'+name+' --x',
                              'rss':50*1024*1024,'detached':False,'parent_chat':None,'children':[],**kw}
    owner={'chat_session_id':'1821','handle':'CH-001821','title':'Multiplayer orchestrator','project':'/p',
           'state':'waiting','label':'Waiting on: fg12','run':None,'started_at':1000,
           'waits':[{'job_id':'claude-bg-1821-x','label':'Waiting on: fg12','started_at':1000}],
           'watches':[],'schedules':[],'process_count':3,'detached_count':1,'parent':None,'children':[],
           'processes':[proc(10,'claude',children=[proc(11,'bash')]),proc(20,'run-gate.sh',detached=True,run_id='20750a06')]}
    sup={'chat_session_id':'1822','handle':'CH-001822','title':'Supervisor','project':'','state':'scheduled',
         'label':'Supervise CH-001821 · every 15m','run':None,'started_at':None,'waits':[],'watches':[],
         'schedules':[{'id':'op1','label':'Supervise CH-001821','detail':'every 15m','status':'running',
                       'target':'CH-001821','cancellable':True}],
         'process_count':0,'detached_count':0,'parent':None,'children':[],'processes':[]}
    tree={'schema_version':1,'owners':[owner,sup],'mesh':[],'totals':{'chats':2,'processes':3,'detached':1}}
    posts=[]
    def on_jobs(route):
        if route.request.method=='POST':
            posts.append((route.request.url.split('/api/')[1],json.loads(route.request.post_data or '{}')))
            body={'success':True,'ended':[{'ended':2}] if 'end-processes' in route.request.url else 1,'name':'run-gate.sh'}
        else:body=tree
        route.fulfill(content_type='application/json',body=json.dumps(body))
    page.route('**/api/jobs/**',on_jobs)
    def on_cancel(route):
        posts.append(('chat-cancel',json.loads(route.request.post_data or '{}')))
        route.fulfill(content_type='application/json',body=json.dumps({'success':True,'cancelled':True}))
    page.route('**/api/chat-cancel',on_cancel)
    page.on('dialog',lambda dialog:dialog.accept())
    try:
        page.goto(static_server+'/agent_feed.html')
        expect(page.locator('#feedActive')).to_be_visible()
        expect(page.locator('.work-totals')).to_have_text('2 chats · 3 processes · 1 detached')
        row=page.locator('.work-owner[data-chat="1821"]')
        expect(row.locator('.work-state')).to_have_text('Waiting in background')
        expect(row.locator('.work-label')).to_have_text('Waiting on: fg12')
        assert row.locator('.work-chat').get_attribute('href')=='/chat_page.html?chat=1821'
        expect(row.locator('.work-badge.is-detached').first).to_have_text('1 detached')
        assert row.locator('summary .typing-orbit--feed').count()==1
        # Collapsed until clicked; the tree then shows the CLI, its child and the detached gate.
        expect(row.locator('.work-proc[data-pid="11"]')).to_be_hidden()
        row.locator('summary .work-title').click()
        expect(row.locator('.work-proc[data-pid="11"]')).to_be_visible()
        expect(row.locator('.work-proc[data-pid="20"] .work-badge.is-detached')).to_have_text('detached')
        row.locator('.work-proc[data-pid="10"] > .work-proc-row .work-proc-toggle').click()
        expect(row.locator('.work-proc[data-pid="11"]')).to_be_hidden()
        row.locator('.work-proc[data-pid="20"] .work-proc-end').click()
        expect(page.locator('#feedStatus')).to_contain_text('Ended run-gate.sh')
        assert posts[-1]==('jobs/processes/20/end',{'create_time':1000.5})
        row.locator('summary .work-end').click()
        expect(page.locator('#feedStatus')).to_contain_text('Ended CH-001821 · 2 processes')
        assert posts[-2:]==[('chat-cancel',{'session_id':'1821','cancel_jobs':True}),('jobs/chats/1821/end-processes',{})]
        sup_row=page.locator('.work-owner[data-chat="1822"]')
        expect(sup_row.locator('.work-state')).to_have_text('Supervising')
        assert sup_row.locator('summary .work-end').count()==0
        sup_row.locator('summary .work-title').click()
        sup_row.locator('.work-line-end').click()
        assert posts[-1]==('jobs/chat_op/op1/cancel',{})
        expect(page.locator('.feed-step[data-state=ok]')).to_have_count(1)
        expect(page.locator('.feed-step[data-state=error]')).to_have_count(1)
        assert page.locator('.feed-step[data-state=ok] .feed-title').inner_text()=='Finished'
        assert page.locator('.feed-step[data-state=error] .feed-title').inner_text()=='Failed'
        assert not errors
    finally:page.close()


def test_database_controls(browser,static_server):
    page=browser.new_page(viewport={'width':900,'height':800})
    errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
    sent=[]
    agent_policy={'retention_days':90,'thinking_full_days':14,'quota_mb':5000,'thinking_mode':'full_then_summary','starred_retention_days':-1}
    stores=[{'id':'agent_events','label':'Agent events','bytes':123456,'events':42,'configurable':True,'reset':True,'reset_policy':'typed_confirm','supports_prune':True,'supports_vacuum':True,'policy':agent_policy},
            {'id':'query_logs','label':'Legacy query logs','bytes':789,'configurable':True,'reset':True,'reset_policy':'typed_confirm','supports_prune':True,'supports_vacuum':False,'policy':{'retention_days':90}},
            {'id':'chats','label':'Chats and accounts','bytes':456,'configurable':False,'reset':False,'reset_policy':'never','supports_prune':False,'supports_vacuum':False,'policy':None}]
    def handle(route):
        if route.request.method=='POST':
            sent.append((route.request.url,route.request.post_data_json))
            body={'success':True,'policy':sent[-1][1]}
        else:body={'stores':stores}
        route.fulfill(content_type='application/json',body=json.dumps(body))
    page.route('**/api/settings/storage**',handle)
    # Isolate the new component with production settings CSS and JS. Other
    # settings components are verified by their existing page suites.
    try:
        page.goto(static_server+'/agent_feed.html')
        page.set_content('<link rel="stylesheet" href="'+static_server+'/css/landing_page.css"><link rel="stylesheet" href="'+static_server+'/css/settings_page.css"><link rel="stylesheet" href="'+static_server+'/css/storage_settings.css"><div id="storageStores"></div>')
        page.add_script_tag(url=static_server+'/js/settings/settings_storage.js')
        expect(page.get_by_role('heading',name='Agent events')).to_be_visible()
        expect(page.get_by_role('heading',name='Legacy query logs')).to_be_visible()
        expect(page.get_by_role('heading',name='Chats and accounts')).to_be_visible()
        page.locator('[name="quota_mb"]').fill('6000')
        page.get_by_role('button',name='Save policy').first.click()
        expect(page.get_by_role('status').first).to_contain_text('Policy saved')
        assert sent[-1][0].endswith('/api/settings/storage/agent_events')
        assert sent[-1][1]=={'retention_days':90,'thinking_full_days':14,'quota_mb':6000,'thinking_mode':'full_then_summary','starred_retention_days':-1}
        expect(page.get_by_role('button',name='Reset Agent events')).to_be_disabled()
        logs_section=page.locator('section',has=page.get_by_role('heading',name='Legacy query logs'))
        logs_section.locator('[name="retention_days"]').fill('30')
        assert logs_section.locator('[name="quota_mb"]').count()==0
        logs_section.get_by_role('button',name='Save policy').click()
        expect(logs_section.get_by_role('status')).to_contain_text('Policy saved')
        assert sent[-1][1]=={'retention_days':30}
        expect(logs_section.get_by_role('button',name='Prune now')).to_be_visible()
        assert logs_section.get_by_role('button',name='Vacuum').count()==0
        chats_section=page.locator('section',has=page.get_by_role('heading',name='Chats and accounts'))
        assert chats_section.get_by_text('Size monitoring only').count()==1
        assert chats_section.get_by_role('button').count()==0
        assert not errors
    finally:page.close()


def test_feed_experiment_controls_apps_and_saved_pin(browser,static_server):
    page=browser.new_page()
    enabled=False
    def handle(route):
        if '/api/experimental/flags' in route.request.url:
            body={'flags':[{'id':'agent_feed','enabled':enabled}],'kill_switch':False}
        elif '/api/settings/ui-layout' in route.request.url:
            body={'ui_layout':{'layout_version':8,'rail_items':['nav-chat','nav-apps','nav-agent-feed'],'rail_hidden':[]}}
        else:body={}
        route.fulfill(content_type='application/json',body=json.dumps(body))
    page.route('**/api/**',handle)
    try:
        page.goto(static_server+'/app_shell.html')
        page.wait_for_function('typeof getAppsList === "function"')
        assert not page.evaluate('getAppsList().some(app=>app.id==="nav-agent-feed")')
        expect(page.locator('[data-id="nav-agent-feed"]').first).to_be_hidden()
        enabled=True
        page.evaluate('refreshAgentFeedAvailability()')
        page.wait_for_function('getAppsList().some(app=>app.id==="nav-agent-feed")')
        expect(page.locator('.rail-items [data-id="nav-agent-feed"]').first).to_be_visible()
        enabled=False
        page.evaluate('refreshAgentFeedAvailability()')
        page.wait_for_function('!getAppsList().some(app=>app.id==="nav-agent-feed")')
        expect(page.locator('[data-id="nav-agent-feed"]').first).to_be_hidden()
        assert page.evaluate('lastUILayout.rail_items.includes("nav-agent-feed")')
    finally:page.close()


@pytest.mark.parametrize('viewport,zoom', [({'width': 1280, 'height': 800}, 1),
                                           ({'width': 1024, 'height': 768}, 1.25),
                                           ({'width': 390, 'height': 844}, 1)])
def test_data_page_has_no_nested_scrollbars(browser, static_server, viewport, zoom):
    """Exercise production shell and full Settings CSS, including large figures."""
    from .test_shared_diff_modal import apply_request_guard
    context = browser.new_context(viewport=viewport, reduced_motion='reduce')
    apply_request_guard(context, static_server)
    page = context.new_page()
    stores = [
        {'id': 'agent_events', 'label': 'Agent events', 'bytes': 123456789012345678,
         'events': 42, 'configurable': True, 'reset': True, 'reset_policy': 'typed_confirm',
         'supports_prune': True, 'supports_vacuum': True,
         'policy': {'retention_days': 90, 'thinking_full_days': 14, 'quota_mb': 5000,
                    'thinking_mode': 'full_then_summary', 'starred_retention_days': -1}},
        {'id': 'chats', 'label': 'Chats and accounts', 'bytes': 456000,
         'configurable': False, 'reset': False, 'policy': None},
    ]
    def handle(route):
        url = route.request.url
        if url.endswith('/api/settings/storage/location'):
            body = {'success': True, 'location': {'version': 1, 'current': '/home/owner/.local/share/cuttle',
                    'pending': '/mnt/storage/apps/cuttle', 'error': None, 'available': True, 'reason': None}}
        elif url.endswith('/api/settings/storage'):
            body = {'stores': stores}
        else:
            body = {'success': True, 'data': [], 'agents': [], 'flags': []}
        route.fulfill(content_type='application/json', body=json.dumps(body))
    page.route('**/api/**', handle)
    try:
        page.goto(static_server + '/app_shell.html', wait_until='domcontentloaded')
        page.evaluate("(zoom) => { document.documentElement.style.zoom = zoom; }", zoom)
        page.locator('#contentFrame').first.evaluate(
            "(frame, url) => { frame.src = url; }", static_server + '/settings_page.html?tab=data')
        frame = page.frame_locator('#contentFrame').first
        expect(frame.locator('.settings-stat-value')).to_have_count(2)
        frame.locator('html').evaluate('(el, zoom) => { el.style.zoom = zoom; }', zoom)
        # The phone layout starts at the category index. Select Data through the
        # page's normal tab owner so the complete panel is laid out.
        frame.locator('#tab-data').evaluate("el => el.click()")
        expect(frame.locator('#panel-data')).to_be_visible()
        stats = frame.locator('.settings-stat-value')
        expect(stats.first).to_have_text('123456789.01 GB')
        geometry = frame.locator('#panel-data').evaluate("""panel => {
            const root = document.documentElement;
            const nested = [...panel.querySelectorAll('*')].filter(el => {
                if (!el.getClientRects().length) return false;
                const style = getComputedStyle(el);
                return (['auto', 'scroll'].includes(style.overflowX) && el.scrollWidth > el.clientWidth) ||
                       (['auto', 'scroll'].includes(style.overflowY) && el.scrollHeight > el.clientHeight);
            }).map(el => ({tag: el.tagName, className: el.className,
                           width: [el.clientWidth, el.scrollWidth], height: [el.clientHeight, el.scrollHeight]}));
            return {width: [root.clientWidth, root.scrollWidth],
                    height: [root.clientHeight, root.scrollHeight], nested,
                    stats: [...panel.querySelectorAll('.settings-stat-value')].map(el => ({
                        width: [el.clientWidth, el.scrollWidth], height: [el.clientHeight, el.scrollHeight]}))};
        }""")
        assert geometry['width'][0] == geometry['width'][1], geometry
        assert geometry['height'][1] > geometry['height'][0], geometry
        assert not geometry['nested'], geometry
        assert all(w == sw and h == sh for (w, sw), (h, sh) in
                   ((stat['width'], stat['height']) for stat in geometry['stats'])), geometry
        # The one page scrollbar must actually reach the last Data control.
        frame.locator('#panel-data').evaluate('el => el.lastElementChild.scrollIntoView({block: "end"})')
        assert frame.locator('html').evaluate('el => el.scrollTop > 0')
    finally:
        context.close()
