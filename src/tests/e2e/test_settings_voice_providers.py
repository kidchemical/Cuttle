"""Production Voice settings, fake account catalogs, no vendor/Flask calls."""
import base64
import json
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import expect
from .control_helpers import choose, shot
from .test_settings_agents import AgentWorld, open_settings
from .test_shared_diff_modal import browser, static_server  # noqa: F401


class VoiceWorld(AgentWorld):
    def __init__(self):
        super().__init__()
        self.conf={'enabled':True,'summarize':True,'provider':'openai','models':{'openai':'tts-old'},
                   'voices':{'openai':'alloy'},'speed':1,'stability':.5,'summarize_provider':'anthropic',
                   'summarize_models':{'anthropic':'haiku-new'},'summarize_efforts':{'anthropic':{'haiku-new':'high'}}}
        self.requests=[]; self.pending=None; self.delay=False; self.fail_models=False
        self.realtime={'model':'gpt-realtime-2.1','voice':'marin','transcription_model':'gpt-4o-mini-transcribe'}
        self.realtime_saves=[]; self.realtime_enabled=False
        self.live_enabled=False; self.voice_chat={'engine':'auto','model':'gpt-live-1','voice':'marin','idle_seconds':150};self.engine_saves=[]
        self.live_previews=[]; self.realtime_previews=[]

    def models(self,pid,op):
        mids=['haiku-new','haiku-budget'] if pid=='anthropic' else ['gpt-text'] if op=='text_generation' else ['tts-new','tts-old'] if pid=='openai' else ['speech-new']
        return {'success':True,'source':'provider_api','models':[{'id':mid,'label':mid,'compatibility':'supported',
                'availability':'available','capabilities':{'reasoning_efforts':['low','high'] if mid=='haiku-new' else []}} for mid in mids] +
                [{'id':'wrong-operation','compatibility':'unsupported'}]}

    def handle(self,route):
        parsed=urlparse(route.request.url); path=parsed.path; query=parse_qs(parsed.query)
        if path=='/api/tts/providers':
            data={'success':True,'providers':[{'id':pid,'label':pid.title(),'configured':True,'default_model':'tts-new' if pid=='openai' else 'speech-new',
                    'models':[{'id':'tts-new' if pid=='openai' else 'speech-new'}],'voices':[{'id':'alloy' if pid=='openai' else 'custom-voice'}],
                    'speed_range':[.25,4] if pid=='openai' else [.7,1.2],'supports_stability':pid=='elevenlabs','supports_fetch_voices':pid=='elevenlabs'} for pid in ('openai','elevenlabs')],
                  'summarize_providers':[{'id':pid,'label':pid.title(),'configured':True,'default_model':'haiku-new' if pid=='anthropic' else 'gpt-text',
                    'effective_model':'haiku-new' if pid=='anthropic' else 'gpt-text','suggested_models':['haiku-new'] if pid=='anthropic' else ['gpt-text']} for pid in ('openai','anthropic')]}
        elif path=='/api/voice-stt/realtime/settings':
            if route.request.method=='POST':
                self.realtime_saves.append(json.loads(route.request.post_data))
                self.realtime=self.realtime_saves[-1].get('voice_realtime',self.realtime)
            data={'success':True,'voice_realtime':self.realtime,
                  'models':[{'id':'gpt-realtime-2.1','label':'gpt-realtime-2.1'},{'id':'gpt-realtime-2.1-mini','label':'mini'}],
                  'voices':[{'id':'marin','label':'marin'},{'id':'cedar','label':'cedar'}],
                  'transcription_models':[{'id':'gpt-4o-mini-transcribe','label':'mini'},{'id':'whisper-1','label':'whisper-1'}],
                  'defaults':{'model':'gpt-realtime-2.1','voice':'marin','transcription_model':'gpt-4o-mini-transcribe'},
                  'enabled':self.realtime_enabled,'configured':True}
        elif path=='/api/settings/voice-chat':
            if route.request.method=='POST':
                patch=json.loads(route.request.post_data);self.engine_saves.append(patch);self.voice_chat.update(patch)
            engine=self.voice_chat['engine']
            if engine=='auto':engine='live' if self.live_enabled else 'realtime' if self.realtime_enabled else 'tts'
            data={'success':True,'voice_chat':self.voice_chat,'engine':engine,'live_enabled':self.live_enabled,'realtime_enabled':self.realtime_enabled,'configured':True,
                  'models':[{'id':'gpt-live-1'}],'voices':[{'id':'marin','preview':True},{'id':'cedar','preview':True},{'id':'juni','preview':False}]}
        elif path=='/api/settings/chat-tts':
            if route.request.method=='POST':
                self.saves.append(json.loads(route.request.post_data))
                if self.fail_save:
                    route.fulfill(status=500,content_type='application/json',body='{"success":false,"error":"Save failed"}'); return
                self.conf=self.saves[-1]
            data={'success':True,'chat_tts':self.conf}
        elif path=='/api/voice-stt/live/preview':
            self.live_previews.append(json.loads(route.request.post_data))
            voice=self.live_previews[-1].get('voice','marin')
            data={'success':True,'voice':voice,'content_type':'audio/mpeg',
                  'audio_base64':base64.b64encode(b'MP3:sample').decode()}
        elif path=='/api/voice-stt/realtime/preview':
            self.realtime_previews.append(json.loads(route.request.post_data))
            data={'success':True,'content_type':'audio/wav','cached':False,'cost':0.0021,
                  'audio_base64':base64.b64encode(b'RIFF:sample').decode()}
        elif path.startswith('/api/settings/model-providers/'):
            pid=path.split('/')[-2]; op=query.get('operation',['text_generation'])[0]; self.requests.append(route.request.url)
            if self.delay and pid=='openai' and op=='speech_generation': self.pending=route; return
            if self.fail_models:
                route.fulfill(status=502,content_type='application/json',body='{"success":false,"error":"Catalog unavailable"}'); return
            data=self.models(pid,op)
        elif path=='/api/tts/voices':
            pid=query['provider'][0]
            data={'success':True,'source':'provider_api','voices':[{'id':'alloy','label':'Alloy'},{'id':'coral','label':'Coral'}] if pid=='openai' else [{'id':'custom-voice','label':'My voice'}]}
        else: return super().handle(route)
        route.fulfill(content_type='application/json',body=json.dumps(data))


def show_voice(page):
    expect(page.locator('.agent-card[data-agent-id="opencode"]')).to_be_visible()
    page.evaluate("CuttleSettingsTabs.setTab('voice')")
    page.evaluate("document.getElementById('voiceModeSelect').value = 'tts'; onVoiceModeChanged();")
    page.locator('#voiceDetails').evaluate('(element) => element.open = true')


def test_voice_and_narrator_catalogs_efforts_custom_defaults_and_save(browser,static_server):
    world=VoiceWorld(); page=open_settings(browser,static_server,world,width=390); errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    try:
        show_voice(page)
        model=page.locator('#chatTtsModel'); narrator=page.locator('#chatTtsNarratorModel'); effort=page.locator('#chatTtsNarratorEffort')
        expect(model).to_have_value('tts-old'); expect(narrator).to_have_value('haiku-new'); expect(effort).to_have_value('high')
        expect(effort).to_be_enabled(); assert model.locator('option[value="wrong-operation"]').count()==0
        choose(page, narrator, 'haiku-budget'); expect(effort).to_be_disabled()
        choose(page, narrator, 'haiku-new'); expect(effort).to_have_value('high'); choose(page, effort, 'low')
        choose(page, model, 'tts-new'); choose(page, page.locator('#chatTtsVoice'), 'coral')
        choose(page, page.locator('#chatTtsProvider'), 'elevenlabs'); expect(model).to_contain_text('speech-new')
        expect(page.locator('#chatTtsStabilityRow')).to_be_visible()
        choose(page, page.locator('#chatTtsProvider'), 'openai'); expect(model).to_have_value('tts-new')
        expect(page.locator('#chatTtsVoice')).to_have_value('coral'); expect(page.locator('#chatTtsStabilityRow')).to_be_hidden()
        page.evaluate('refreshNarratorModels()'); assert any('refresh=1' in url for url in world.requests)
        expect(effort).to_have_value('low')
        world.fail_models=True; page.evaluate('refreshChatTtsModels()')
        expect(page.locator('#chatTtsModelStatus')).to_contain_text('selection is preserved'); expect(model).to_have_value('tts-new')
        choose(page, model, '__custom_model__'); page.locator('#chatTtsCustomModel').fill('future-tts')
        choose(page, narrator, '__custom_model__'); page.locator('#chatTtsNarratorCustomModel').fill('future-text')
        world.fail_save=True; page.evaluate('saveChatTtsSettings()')
        expect(page.locator('.cuttle-toast').last).to_contain_text('Save failed')
        expect(page.locator('#chatTtsCustomModel')).to_have_value('future-tts')
        world.fail_save=False; world.fail_models=False; page.evaluate('saveChatTtsSettings()')
        expect(model).to_have_value('future-tts'); assert world.conf['summarize_models']['anthropic']=='future-text'
        assert world.conf['summarize_efforts']['anthropic']['haiku-new']=='low'
        choose(page, model, ''); choose(page, narrator, ''); page.evaluate('saveChatTtsSettings()')
        expect(model).to_have_value(''); assert world.conf['models']['openai']=='' and world.conf['summarize_models']['anthropic']==''
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        for selector in ('#chatTtsModel', '#chatTtsNarratorModel'):
            assert 34 <= page.locator(selector).locator('..').locator('.cuttle-combo-trigger').bounding_box()['height'] <= 65
        page.locator('#panel-voice').screenshot(path=shot('voice-providers-phone.png'))
        page.set_viewport_size({'width':1280,'height':900}); assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert not errors,errors
    finally: page.close()


def test_slow_previous_speech_catalog_cannot_replace_new_provider(browser,static_server):
    world=VoiceWorld(); world.delay=True; page=open_settings(browser,static_server,world)
    try:
        show_voice(page); expect(page.locator('#chatTtsModelStatus')).to_contain_text('Loading')
        choose(page, page.locator('#chatTtsProvider'), 'elevenlabs')
        expect(page.locator('#chatTtsModel')).to_contain_text('speech-new')
        assert world.pending is not None
        world.pending.fulfill(content_type='application/json',body=json.dumps(world.models('openai','speech_generation')))
        assert page.locator('#chatTtsModel option[value="tts-old"]').count()==0
    finally: page.close()


def test_voice_realtime_mode_configures_and_saves(browser,static_server):
    world=VoiceWorld(); world.realtime_enabled=True
    page=open_settings(browser,static_server,world,width=390); errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    try:
        expect(page.locator('.agent-card[data-agent-id="opencode"]')).to_be_visible()
        page.evaluate("CuttleSettingsTabs.setTab('voice')")
        expect(page.locator('#voiceRealtimeConfig')).to_be_visible()
        # Stock spoken replies stay configurable beside the experiment.
        expect(page.locator('#voiceTtsConfig')).to_be_visible()
        expect(page.locator('#voiceModeSelect option[value="live"]')).to_have_count(0)
        expect(page.locator('#voiceRealtimeModel')).to_have_value('gpt-realtime-2.1')
        choose(page, page.locator('#voiceRealtimeModel'), 'gpt-realtime-2.1-mini')
        choose(page, page.locator('#voiceRealtimeVoice'), 'cedar')
        page.evaluate('saveVoiceRealtimeSettings()')
        expect(page.locator('.cuttle-toast').last).to_contain_text('Realtime settings saved')
        assert world.realtime['model']=='gpt-realtime-2.1-mini' and world.realtime['voice']=='cedar'
        page.evaluate("document.getElementById('voiceModeSelect').value = 'tts'; onVoiceModeChanged();")
        expect(page.locator('#voiceRealtimeConfig')).to_be_hidden()
        assert world.engine_saves[-1]=={'engine':'tts'}
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert not errors,errors
    finally: page.close()


def test_live_mode_is_gated_and_saved_as_actual_engine(browser, static_server):
    world=VoiceWorld();world.live_enabled=True
    page=open_settings(browser,static_server,world)
    try:
        expect(page.locator('.agent-card[data-agent-id="opencode"]')).to_be_visible()
        page.evaluate("CuttleSettingsTabs.setTab('voice')")
        expect(page.locator('#voiceLiveConfig')).to_be_visible()
        expect(page.locator('#voiceRealtimeConfig')).to_be_hidden()
        expect(page.locator('#voiceModeSelect')).to_have_value('live')
        choose(page,page.locator('#voiceLiveVoice'),'cedar')
        page.locator('#voiceLiveIdle').fill('300')
        page.locator('#voiceLiveSpeed').fill('0.8')
        expect(page.locator('#voiceLiveSpeedValue')).to_have_text('0.80×')
        page.locator('#voiceLiveProgress').fill('45')
        with page.expect_response('**/api/settings/voice-chat'):
            page.get_by_role('button',name='Save GPT-Live settings').click()
        expect(page.locator('#voiceLiveVoice')).to_have_value('cedar')
        page.wait_for_function("document.getElementById('voiceLiveStatus').textContent.includes('Cuttle agent')")
        assert world.voice_chat['engine']=='live'
        assert world.voice_chat['voice']=='cedar'
        assert world.voice_chat['idle_seconds']==300
        assert world.voice_chat['speed']==0.8
        assert world.voice_chat['progress_seconds']==45
        world.live_enabled=False
        page.evaluate('voiceProvidersController().load()')
        expect(page.locator('#voiceLiveConfig')).to_be_hidden()
        expect(page.locator('#voiceConversationGroup')).to_be_hidden()
        expect(page.locator('#voiceModeSelect option[value="live"]')).to_have_count(0)
    finally:page.close()


def test_live_voice_preview_button_requests_and_plays_sample(browser, static_server):
    world=VoiceWorld();world.live_enabled=True
    page=open_settings(browser,static_server,world); errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    try:
        expect(page.locator('.agent-card[data-agent-id="opencode"]')).to_be_visible()
        page.evaluate("CuttleSettingsTabs.setTab('voice')")
        expect(page.locator('#voiceLiveConfig')).to_be_visible()
        page.evaluate("() => { window.Audio = class { constructor(){} play(){ return Promise.resolve(); } }; }")
        choose(page,page.locator('#voiceLiveVoice'),'cedar')
        with page.expect_response('**/api/voice-stt/live/preview'):
            page.locator('#voiceLivePreviewBtn').click()
        expect(page.locator('#voiceLivePreviewStatus')).to_contain_text('Preview played')
        assert world.live_previews[-1]['voice']=='cedar'
        assert not errors,errors
    finally:page.close()


def test_live_only_voice_cannot_be_previewed(browser, static_server):
    world=VoiceWorld();world.live_enabled=True
    page=open_settings(browser,static_server,world)
    try:
        expect(page.locator('.agent-card[data-agent-id="opencode"]')).to_be_visible()
        page.evaluate("CuttleSettingsTabs.setTab('voice')")
        expect(page.locator('#voiceLivePreviewBtn')).to_be_enabled()
        choose(page,page.locator('#voiceLiveVoice'),'juni')
        expect(page.locator('#voiceLivePreviewBtn')).to_be_disabled()
        expect(page.locator('#voiceLivePreviewStatus')).to_contain_text('No preview')
        assert world.live_previews==[]
    finally:page.close()


def test_realtime_preview_requests_selected_model_and_voice(browser, static_server):
    world=VoiceWorld();world.realtime_enabled=True
    page=open_settings(browser,static_server,world); errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    try:
        expect(page.locator('.agent-card[data-agent-id="opencode"]')).to_be_visible()
        page.evaluate("CuttleSettingsTabs.setTab('voice')")
        expect(page.locator('#voiceRealtimeConfig')).to_be_visible()
        page.evaluate("() => { window.Audio = class { constructor(){} play(){ return Promise.resolve(); } }; }")
        choose(page,page.locator('#voiceRealtimeModel'),'gpt-realtime-2.1-mini')
        choose(page,page.locator('#voiceRealtimeVoice'),'cedar')
        with page.expect_response('**/api/voice-stt/realtime/preview'):
            page.locator('#voiceRealtimePreviewBtn').click()
        expect(page.locator('#voiceRealtimePreviewStatus')).to_contain_text('$0.0021')
        assert world.realtime_previews[-1]=={'model':'gpt-realtime-2.1-mini','voice':'cedar'}
        assert not errors,errors
    finally:page.close()


def test_voice_tab_without_experiments_shows_only_stock_settings(browser, static_server):
    world=VoiceWorld()
    page=open_settings(browser,static_server,world); errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    try:
        expect(page.locator('.agent-card[data-agent-id="opencode"]')).to_be_visible()
        page.evaluate("CuttleSettingsTabs.setTab('voice')")
        expect(page.locator('#chatTtsModel')).to_have_value('tts-old')
        page.evaluate('voiceProvidersController().load()')
        expect(page.locator('#voiceTtsConfig')).to_be_visible()
        for hidden in ('#voiceConversationGroup','#voiceLiveConfig','#voiceRealtimeConfig'):
            expect(page.locator(hidden)).to_be_hidden()
        text=page.locator('#panel-voice').inner_text()
        for word in ('GPT-Live','Realtime','Experimental','Conversation engine'):
            assert word not in text, word
        assert world.engine_saves==[] and world.realtime_saves==[]
        assert not errors,errors
    finally:page.close()


def test_read_aloud_off_hides_dependent_settings_and_guide_compares_models(browser, static_server):
    world=VoiceWorld()
    original=world.handle
    def handle(route):
        path=urlparse(route.request.url).path
        if path=='/api/tts/providers':
            data={'success':True,'providers':[{'id':'openai','label':'OpenAI','configured':True,'default_model':'tts-new',
                    'models':[{'id':'tts-new','label':'tts-new (recommended)','description':'Natural speech.','price':{'per_reply_usd':0.012,'rate':'$12 per 1M characters'}},
                              {'id':'tts-old','label':'tts-old','description':'Older and flatter.','price':None}],
                    'voices':[{'id':'alloy'}],'speed_range':[.25,4],'supports_stability':False,'supports_fetch_voices':False}],
                  'summarize_providers':[{'id':'openai','label':'OpenAI','configured':True,'default_model':'gpt-text','suggested_models':['gpt-text']}]}
        elif path=='/api/experimental/flags':
            data={'success':True,'flags':[{'id':'voice_narrator','label':'Voice narrator','enabled':True},
                                          {'id':'voice_live','label':'Voice: GPT-Live','enabled':False}]}
        else: return original(route)
        route.fulfill(content_type='application/json',body=json.dumps(data))
    world.handle=handle
    page=open_settings(browser,static_server,world); errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    try:
        expect(page.locator('.agent-card[data-agent-id="opencode"]')).to_be_visible()
        page.evaluate("CuttleSettingsTabs.setTab('voice')")
        page.evaluate('voiceProvidersController().load()')
        guide=page.locator('#chatTtsModelGuide')
        expect(guide).to_contain_text('Natural speech.'); expect(guide).to_contain_text('≈ 1.2¢')
        expect(guide.locator('tr.is-selected')).to_contain_text('tts-old')
        expect(page.locator('#voiceExperimentMap')).to_be_visible()
        expect(page.locator('#voiceExperimentList li')).to_have_count(1)
        expect(page.locator('#voiceExperimentList')).to_contain_text('Voice narrator')
        page.locator('#chatTtsEnabledToggle').click()
        for hidden in ('#chatTtsDetails','#chatTtsPreviewBtn'):
            expect(page.locator(hidden)).to_be_hidden()
        expect(page.locator('#chatTtsEnabledHint')).to_contain_text('text only')
        page.evaluate('saveChatTtsSettings()')
        expect(page.locator('.cuttle-toast').last).to_contain_text('Chat voice saved')
        assert world.conf['enabled'] is False
        expect(page.locator('#chatTtsDetails')).to_be_hidden()
        page.locator('#chatTtsEnabledToggle').click()
        expect(page.locator('#chatTtsDetails')).to_be_visible()
        assert not errors,errors
    finally:page.close()


def test_reloading_voice_tab_never_overwrites_saved_engine(browser, static_server):
    world=VoiceWorld();world.live_enabled=True;world.voice_chat['engine']='live'
    page=open_settings(browser,static_server,world)
    try:
        expect(page.locator('.agent-card[data-agent-id="opencode"]')).to_be_visible()
        page.evaluate("CuttleSettingsTabs.setTab('voice')")
        expect(page.locator('#voiceModeSelect')).to_have_value('live')
        page.evaluate('voiceProvidersController().load()')
        page.evaluate('voiceProvidersController().load()')
        expect(page.locator('#voiceModeSelect')).to_have_value('live')
        assert world.engine_saves==[]
    finally:page.close()


def test_experimental_conflicts_disable_toggle_with_explanation(browser, static_server):
    world=VoiceWorld()
    page=open_settings(browser,static_server,world)
    try:
        html=page.evaluate("renderExperimentalFlag({id:'voice_live',label:'GPT-Live',enabled:false,configured_enabled:false,blocked_by:[{id:'voice_realtime',label:'OpenAI Realtime'}]})")
        page.evaluate("html=>{document.getElementById('experimentalFlagList').innerHTML=html;}",html)
        expect(page.locator('#expFlag-voice_live')).to_be_disabled()
        warning = page.locator('[data-experimental-flag="voice_live"] .experimental-conflict-warning')
        expect(warning).to_have_attribute('data-tooltip', __import__('re').compile('OpenAI Realtime'))
        expect(warning).to_have_attribute('data-tooltip', __import__('re').compile('Turn off the conflicting features first'))
    finally:page.close()
