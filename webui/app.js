(() => {
  const root = document.documentElement;
  const systemTheme = matchMedia('(prefers-color-scheme: dark)');
  let preference = null;
  try { const saved = localStorage.getItem('helper-theme'); if (saved === 'light' || saved === 'dark') preference = saved; } catch {}
  function applyTheme(theme) {
    root.dataset.theme = theme;
    const button = document.querySelector('#theme-toggle');
    if (!button) return;
    const target = theme === 'dark' ? '亮色' : '暗色';
    button.querySelector('span').textContent = target;
    button.setAttribute('aria-label', '切换到' + target); button.title = '切换到' + target;
  }
  const preferredTheme = () => preference || (systemTheme.matches ? 'dark' : 'light');
  applyTheme(preferredTheme());
  systemTheme.addEventListener('change', () => { if (!preference) applyTheme(preferredTheme()); });
  window.addEventListener('storage', event => {
    if (event.key !== 'helper-theme' && event.key !== null) return;
    preference = event.newValue === 'light' || event.newValue === 'dark' ? event.newValue : null;
    applyTheme(preferredTheme());
  });
  document.addEventListener('DOMContentLoaded', () => {
    applyTheme(preferredTheme());
    document.querySelector('#theme-toggle').onclick = () => {
      preference = root.dataset.theme === 'dark' ? 'light' : 'dark';
      try { localStorage.setItem('helper-theme', preference); } catch {}
      applyTheme(preference);
    };
const $ = (q, root = document) => root.querySelector(q);
const token = $('meta[name="helper-token"]').content;
let state = null, config = null, logCursor = 0, logs = [], paused = false, busy = false;
let selectedPlugin = '', toastTimer, pollBusy = false, serviceAvailable = true;
let pluginEditor = null, pluginEditorGeneration = 0, pluginFunctionSignature = '';
let robot = sessionStorage.getItem('helper-robot') || 'default', robotRows = [], lastRobotFetch = 0;
let pluginSignature = '', accountSignature = '', robotOptionsSignature = '';
let messages=[], messageCursor=0, messageStream='', messagePaused=false, messageError='', messageGeneration=0, messageSignature='';
let loggedAccounts = [], selectedAccounts = new Set(), accountsError = '', accountsLoading = true, accountsFetching = false, lastAccountFetch = 0, batchStarting = false;
let loginAttempt = '', loginGeneration = 0, loginTimer = null, loginStarting = false;
let sendMembers = [], mentionSelection = new Set(), sendSession = '', sendGeneration = 0, sendLoading = false, pendingSend = null, sendPolling = false;
let sendChatsAttempted = false;
let taskRows=[], taskActions=[], taskActionSignature='', taskGeneration=0, taskLoading=false, taskLastFetch=0, taskSignature='';
let groupNameDraft = new Map(), discoveredGroups = [];
let behaviorRoom = '', behaviorDraft = new Map(), behaviorDirty = false, behaviorMembers = [], memberPickGeneration = 0, membersExpanded = false, memberListRoom = '';
let personalityItems = [], personalityDirty = false;
let voiceLibraryItems = [], voiceLibraryDirty = false;
let contactData=null, contactGeneration=0, contactLoading=false, contactError='', contactIdentity='', contactDetail='', contactPage=0, contactSignature='';
let privateDirty=false, privatePeople={}, privateOrder=[], privateSelected='', privatePickRows=[], privateNameTouched=new Set();
const contactPageSize=50;
const accountKey = row => row.pid + ':' + row.wxid;
const activeStates = ['starting','running','stopping'];
const profileLabel = row => loggedAccounts.find(account=>account.wxid===row?.account)?.name || row?.account || (row?.id==='default'?'默认配置':row?.name) || '当前账号';
const pages = {overview:'运行概览', plugins:'插件管理', groups:'群聊与会话', private:'私聊对话', tasks:'定时任务', contacts:'联系人', moments:'朋友圈', articles:'公众号文章', models:'模型与语音', usage:'使用统计', logs:'运行日志'};
const pluginNames = {anti_recall_local:['本机防撤回'], anti_recall:['文字防撤回'], anti_recall_image:['图片防撤回'], anti_recall_file:['文件防撤回'], anti_recall_voice:['语音防撤回'], image_gallery:['图库图片'], image_generation:['AI 生图'], wechat_update_guard:['微信更新保护'], picture_idiom:['看图猜成语'], idiom_chain:['成语接龙'], chat_summary:['聊天总结'], mention_chat:['艾特对话'], private_chat:['私聊对话'], voice_reply:['语音回复'], group_notice:['进退群提醒'], member_identity:['群内昵称绑定'], personality:['切换人格'], friend_auto_accept:['自动通过好友'], chat_records:['聊天记录管理'], id_responder:['会话 ID 查询'], echo:['文字回声'], hero_power:['战力查询']};
const escape = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

async function api(path, body, identifier = robot) {
  const scope = (path === 'robots' || path === 'accounts' || path.startsWith('accounts/') || path.startsWith('wechat-login/')) ? '' : (path.includes('?') ? '&' : '?') + 'robot=' + encodeURIComponent(identifier);
  const response = await fetch('/api/' + path + scope, {method: body === undefined ? 'GET' : 'POST', cache:'no-store',
    headers:{'X-Helper-Token':token, ...(body === undefined ? {} : {'Content-Type':'application/json'})},
    ...(body === undefined ? {} : {body:JSON.stringify(body)})});
  const data = await response.json();
  if (!response.ok) { const error=new Error(data.error||'操作失败');error.status=response.status;throw error; }
  return data;
}
const moments = window.createMomentsComposer({api, robots:()=>robotRows, label:profileLabel, available:()=>serviceAvailable});
const articles = window.createArticlesWorkspace({api, available:()=>serviceAvailable});
function toast(message, error = false) {
  const dialogError = $('dialog[open] .dialog-error');
  if (error && dialogError) { dialogError.textContent = message; dialogError.classList.remove('hidden'); return; }
  const node = $('#toast'); node.textContent = message; node.className = 'toast' + (error ? ' error' : '');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => node.classList.add('hidden'), error ? 7000 : 3500);
}
function openDialog(selector) {
  const dialog = $(selector); $('.dialog-error', dialog).classList.add('hidden');
  $('#toast').classList.add('hidden'); dialog.showModal();
}
async function action(callback) {
  if (!serviceAvailable) { toast('管理服务尚未恢复连接，请稍候或刷新页面', true); return; }
  if (busy) return; busy = true; renderState();
  document.querySelectorAll('.dialog-error').forEach(node=>node.classList.add('hidden'));
  try { await callback(); await poll(); } catch (error) { toast(error.message, true); }
  finally { busy = false; renderState(); }
}
function navigate() {
  const name = location.hash.slice(1) in pages ? location.hash.slice(1) : 'overview';
  document.querySelectorAll('.page').forEach(node => node.classList.toggle('hidden', node.id !== 'page-' + name));
  document.querySelectorAll('[data-page]').forEach(node => node.classList.toggle('active', node.dataset.page === name));
  document.querySelectorAll('[data-page]').forEach(node => node.dataset.page === name ? node.setAttribute('aria-current','page') : node.removeAttribute('aria-current'));
  $('#page-label').textContent = pages[name]; document.title = pages[name] + ' · helper';
  if (document.body.classList.contains('nav-open')) { setNavigation(false); $('#workspace').focus({preventScroll:true}); }
  window.scrollTo(0, 0);
  moments.render();
  articles.render();
  if(name==='groups' && state?.connected && !sendChatsAttempted && !sendLoading)loadSendChats();
  if(name==='tasks')loadTasks();
  if(name==='usage')loadUsage();
}
function renderRobotOptions() {
  const names={stopped:'已停止',starting:'启动中',running:'等待连接',stopping:'停止中',error:'异常'};
  const options=robotRows.map(row=>{
    const current=row.id===robot&&state?state:row;
    return {value:row.id,label:profileLabel(row)+' · '+(!serviceAvailable?'状态待更新':current.connected?'已连接':names[current.state]||'已停止')};
  });
  for(const account of loggedAccounts) {
    if(robotRows.some(row=>row.account===account.wxid))continue;
    options.push({value:'account:'+accountKey(account),label:(account.name||account.wxid)+' · 未启动',disabled:!account.selectable});
  }
  const signature=JSON.stringify(options);
  if(signature!==robotOptionsSignature) {
    robotOptionsSignature=signature;
    $('#robot-select').innerHTML=options.map(row=>`<option value="${escape(row.value)}" ${row.disabled?'disabled':''}>${escape(row.label)}</option>`).join('');
  }
  $('#robot-select').value=robot;
}
function renderState() {
  const unavailable=!serviceAvailable;
  const articleRobot=robotRows.find(row=>row.id===robot);
  const articleAccount=state?.account ?? config?.account ?? articleRobot?.account ?? '';
  articles.setTarget(robot,articleAccount,profileLabel({...articleRobot,id:robot,account:articleAccount}));
  $('#robot-select').disabled=busy||unavailable;
  $('#discover-chats').disabled=busy||unavailable||!state||!activeStates.includes(state.state);
  renderRobotOptions();renderAccounts();renderMessages();
  const running=!!state&&activeStates.includes(state.state);
  document.querySelectorAll('form:not(#send-form):not(#friend-add-form):not(#plugin-form):not(#moments-form):not(#articles-form):not(#task-form):not(#behavior-form):not(#personality-form):not(#voice-library-form):not(#private-chat-form):not(#usage-form) .primary').forEach(node=>node.disabled=unavailable||!state||running||busy);
  $('#usage-save').disabled=unavailable||busy;
  $('#usage-refresh').disabled=unavailable||busy;
  for (const id of ['save-behavior', 'save-personalities', 'save-voice-library', 'save-private-chat']) $('#'+id).disabled=unavailable||!state||busy;
  $('#task-save').disabled=unavailable||!state||busy;
  renderSendState();
  renderContacts();
  moments.render();
  articles.render();
  document.querySelectorAll('.save-hint').forEach(node=>node.textContent=unavailable?'连接中断':!state?'正在读取':running?'停止后可保存':'启动后生效');
  if(state)$('#nav-plugin-count').textContent=state.plugins.length;
  if(!behaviorDirty && $('#behavior-plugins')) {
    paintRoomPlugins((config?.room_settings?.[behaviorRoom]?.disabled_plugins) || []);
    syncNoticePanel();
  }
  renderPlugins();
  renderPluginEditor();
  syncHeroPanel();
}
function renderPlugins() {
  if (!state) { pluginSignature=''; $('#plugin-list').innerHTML='<tr><td colspan="4" class="table-empty">正在读取插件列表…</td></tr>'; return; }
  const query = $('#plugin-search').value.trim().toLowerCase();
  const cards = state.plugins.filter(p => (p.name + (pluginNames[p.name]?.[0]||'') + p.description).toLowerCase().includes(query));
  const signature = JSON.stringify([robot,query,busy,serviceAvailable,cards]);
  if (signature === pluginSignature) return;
  pluginSignature = signature;
  const focused = document.activeElement?.closest('[data-plugin]');
  const focusKey = focused && [focused.dataset.plugin,focused.dataset.action];
  $('#plugin-list').innerHTML = cards.map(p => {
    const name = pluginNames[p.name]?.[0] || p.name;
    return `<tr class="plugin-row"><td><span class="plugin-name">${escape(name)}</span><span class="plugin-code">${escape(p.name)}</span></td><td class="plugin-description">${escape(p.description)}${p.error?`<p class="plugin-error">${escape(p.error)}</p>`:''}</td><td><span class="inline-state ${!serviceAvailable?'waiting':p.active?'active':p.error?'failed':''}">${!serviceAvailable?'待更新':p.active?'运行中':p.enabled?'已启用':'已停用'}</span></td><td><div class="plugin-actions"><button class="secondary small" data-plugin="${escape(p.name)}" data-action="${p.enabled?'disable':'enable'}" ${busy||!serviceAvailable?'disabled':''}>${p.enabled?'停用':'启用'}</button><button class="text-button" data-plugin="${escape(p.name)}" data-action="reload" ${!p.active||busy||!serviceAvailable?'disabled':''}>重载</button><button class="text-button" data-plugin="${escape(p.name)}" data-action="configure" ${busy||!serviceAvailable?'disabled':''}>配置</button><button class="text-button" data-plugin="${escape(p.name)}" data-action="reset" ${busy||!serviceAvailable?'disabled':''}>重置</button></div></td></tr>`;
  }).join('') || '<tr><td colspan="4" class="table-empty">没有匹配的插件。</td></tr>';
  if (focusKey) {
    const candidates = [...$('#plugin-list').querySelectorAll('[data-plugin]')];
    const target = candidates.find(n=>n.dataset.plugin===focusKey[0]&&n.dataset.action===focusKey[1]&&!n.disabled) || candidates.find(n=>n.dataset.plugin===focusKey[0]&&!n.disabled);
    target?.focus({preventScroll:true});
  }
}
function renderAccounts() {
  const rows=loggedAccounts.map(row=>{
    const profile=robotRows.find(profile=>profile.id===row.robot_id);
    return row.robot_id===robot&&state ? {...row,state:state.state,connected:state.connected,error:state.error||state.connection_error} : profile ? {...row,state:profile.state,connected:profile.connected} : row;
  });
  const chosen=rows.filter(row=>selectedAccounts.has(accountKey(row))&&row.selectable&&!activeStates.includes(row.state));
  $('#account-total').textContent=rows.length;
  $('#account-selection-count').textContent='已选 '+chosen.length;
  $('#refresh-accounts').disabled=busy||!serviceAvailable||accountsFetching;
  $('#start-selected').disabled=busy||!serviceAvailable||accountsLoading||!chosen.length;
  $('#start-selected').textContent=batchStarting?'正在启动…':'启动所选';
  $('#account-error').textContent=accountsError;$('#account-error').classList.toggle('hidden',!accountsError);
  const signature=JSON.stringify([rows,[...selectedAccounts],busy,serviceAvailable,accountsLoading]);
  if(signature===accountSignature)return;
  accountSignature=signature;
  const focused=document.activeElement;
  const focusKey=focused?.dataset.selectAccount||focused?.dataset.accountAction;
  const focusSelector=focused?.dataset.selectAccount?'[data-select-account]':'[data-account-action]';
  const statuses={stopped:'未启动',starting:'启动中',running:'等待连接',stopping:'正在停止',error:'异常'};
  $('#account-list').innerHTML=rows.map(row=>{
    const key=accountKey(row),running=activeStates.includes(row.state),disabled=busy||!serviceAvailable||accountsLoading||!row.selectable||running;
    const label=row.name||row.wxid;
    const stopping=row.state==='stopping',canStop=running&&!!row.robot_id;
    const buttonDisabled=busy||!serviceAvailable||stopping||(canStop?false:accountsLoading||!row.selectable);
    const buttonLabel=stopping?'停止中…':canStop?'停止':'启动';
    return `<tr class="${row.robot_id===robot?'selected':''}"><td class="account-choice"><label><input type="checkbox" data-select-account="${escape(key)}" aria-label="选择 ${escape(label)} ${escape(row.wxid)}" ${selectedAccounts.has(key)?'checked':''} ${disabled?'disabled':''}></label></td><td><span class="robot-name">${escape(label)}</span><span class="account-id">${escape(row.wxid)}</span></td><td class="account-pid">${escape(row.pid)}</td><td><span class="inline-state ${!serviceAvailable?'waiting':row.reason?'failed':row.connected?'active':row.state==='error'?'failed':running?'waiting':''}">${escape(!serviceAvailable?'待更新':row.reason|| (row.connected?'已连接':statuses[row.state]||'未启动'))}</span>${row.error?`<p class="account-error">${escape(row.error)}</p>`:''}</td><td class="account-action"><button class="secondary small" data-account-action="${escape(key)}" data-action="${canStop?'stop':'start'}" aria-label="${buttonLabel} ${escape(label)} ${escape(row.wxid)}" ${buttonDisabled?'disabled':''}>${buttonLabel}</button></td></tr>`;
  }).join('')||`<tr><td colspan="5" class="table-empty">${accountsLoading?'正在识别账号…':accountsError?'账号识别失败，请刷新重试。':'未发现已登录微信。'}</td></tr>`;
  if(focusKey){const target=[...$('#account-list').querySelectorAll(focusSelector)].find(node=>(node.dataset.selectAccount||node.dataset.accountAction)===focusKey);if(target&&!target.disabled)target.focus({preventScroll:true});}
}
async function loadAccounts(quiet=false) {
  if(accountsFetching)return;
  accountsFetching=true;accountsLoading=!quiet||!loggedAccounts.length;renderAccounts();
  try{
    const data=await api('accounts');loggedAccounts=data.accounts;accountsError='';
    const available=new Set(loggedAccounts.filter(row=>row.selectable&&!activeStates.includes(row.state)).map(accountKey));
    selectedAccounts=new Set([...selectedAccounts].filter(key=>available.has(key)));
  }catch(error){accountsError=error.message;loggedAccounts=[];selectedAccounts.clear();}
  finally{accountsFetching=false;accountsLoading=false;lastAccountFetch=Date.now();renderState();}
}
async function launchAccounts(rows) {
  if(!rows.length){toast('请先勾选账号',true);return;}
  batchStarting=true;renderAccounts();
  try{
    const result=await api('accounts/start',{accounts:rows.map(({wxid,pid})=>({wxid,pid}))});
    const summary=`已提交 ${result.started} 项启动请求`+(result.already_running?`，${result.already_running} 项已在运行`:'')+(result.failed?`，${result.failed} 项失败`:'');
    $('#batch-result').innerHTML=`<p>${escape(summary)}</p>`+result.results.filter(row=>row.status==='error').map(row=>`<p class="account-error">${escape(rows.find(account=>account.wxid===row.wxid)?.name||row.wxid)}：${escape(row.error)}</p>`).join('');
    $('#batch-result').classList.remove('hidden');
    await loadRobots();await loadAccounts();
    await loadConfig();
  }finally{batchStarting=false;renderAccounts();}
}
async function closeWechatLogin() {
  const attempt=loginAttempt; loginGeneration++; loginAttempt=''; loginStarting=false;
  clearTimeout(loginTimer); $('#wechat-login-qr').removeAttribute('src');
  $('#wechat-login-qr').classList.add('hidden'); $('#wechat-login-panel').classList.add('hidden');
  $('#login-wechat').disabled=false;
  if(attempt){try{await api('wechat-login/cancel',{attempt_id:attempt});}catch{}}
}
async function pollWechatLogin(attempt,generation) {
  if(generation!==loginGeneration || attempt!==loginAttempt)return;
  try {
    const result=await api('wechat-login/status?attempt_id='+encodeURIComponent(attempt));
    if(generation!==loginGeneration || attempt!==loginAttempt)return;
    const image=$('#wechat-login-qr'), status=$('#wechat-login-status');
    if(result.status==='qr_available'){
      image.src='data:image/png;base64,'+result.qrcode_base64; image.classList.remove('hidden');
      status.textContent='请使用手机微信扫码，并在手机确认登录。';
    }else{
      image.removeAttribute('src');image.classList.add('hidden');
      status.textContent=result.status==='logged_in'?'已登录，可在上方选择账号。':
        result.status==='exited'?'微信进程已退出，请在微信中重新打开登录窗口。':
        result.status==='starting'?'正在启动微信…':'等待二维码，请保持微信登录窗口打开且未最小化。';
    }
    if(result.status==='logged_in'){
      loginAttempt='';$('#login-wechat').disabled=false;
      try{await api('wechat-login/cancel',{attempt_id:attempt});await loadRobots();await loadAccounts();}catch{}
      return;
    }
    if(result.status==='exited'){loginAttempt='';$('#login-wechat').disabled=false;try{await api('wechat-login/cancel',{attempt_id:attempt});}catch{}return;}
    loginTimer=setTimeout(()=>pollWechatLogin(attempt,generation),2000);
  } catch(error) {
    if(generation!==loginGeneration)return;
    $('#wechat-login-qr').removeAttribute('src');$('#wechat-login-qr').classList.add('hidden');
    $('#wechat-login-status').textContent=error.message;$('#login-wechat').disabled=false;
    const old=loginAttempt;loginAttempt='';if(old){try{await api('wechat-login/cancel',{attempt_id:old});}catch{}}
  }
}
$('#login-wechat').onclick=async()=>{
  if(loginStarting || loginAttempt)return;
  loginStarting=true;const generation=++loginGeneration;$('#login-wechat').disabled=true;
  $('#wechat-login-panel').classList.remove('hidden');$('#wechat-login-status').textContent='正在启动微信…';
  try{
    const result=await api('wechat-login/start',{});
    if(generation!==loginGeneration){try{await api('wechat-login/cancel',{attempt_id:result.attempt_id});}catch{}return;}
    loginAttempt=result.attempt_id;await pollWechatLogin(loginAttempt,generation);
  }catch(error){if(generation===loginGeneration){$('#wechat-login-status').textContent=error.message;$('#login-wechat').disabled=false;}}
  finally{loginStarting=false;}
};
$('#close-wechat-login').onclick=closeWechatLogin;
function fill(form, values) {
  if (!values) return;
  for (const input of form.elements) {
    if (!(input.name in values)) continue;
    if (input.type === 'checkbox') input.checked = values[input.name] === true;
    else input.value = input.name === 'extra_body' ? JSON.stringify(values[input.name] ?? {}, null, 2) : values[input.name] ?? '';
  }
}
$('#llm-model-preset').onchange = event => {
  const preset = event.target;
  if (!preset.value) return;
  const form = preset.form;
  const baseUrl = 'https://api.worldguide.online/v1';
  if (!/^https:\/\/api\.worldguide\.online(?::443)?(?:\/|$)/i.test(form.elements.base_url.value)) {
    form.elements.api_key.value = '';
    $('.key-state', form).textContent = '请填写 WorldGuide 密钥';
  }
  const grok = preset.value.startsWith('grok-');
  fill(form, {
    base_url:baseUrl, model:preset.value, timeout_seconds:grok ? 45 : 60,
    max_tokens:grok ? 1024 : 2048, json_mode:true, token_limit_parameter:'max_tokens',
    extra_body:grok ? {reasoning_effort:'low'} : {}, clear_api_key:false
  });
  preset.value = '';
};
async function loadConfig() {
  const requested = robot, loaded = await api('config');
  if (requested !== robot) return;
  config = loaded;
  fill($('#groups-form'), {...config, groups:config.groups?.join('\n')||''});
  groupNameDraft = new Map(Object.entries(config.group_names || {}));
  renderGroupNames(); renderDiscoveredGroups();
  fill($('#scope-form'), {chat_allowlist:config.chat_allowlist.join('\n')});
  renderModelProfiles();
  fill($('#delay-form'), config.text_send_delay);
  if (config.phrase && $('#phrase-form')) {
    const phraseForm = $('#phrase-form');
    fill(phraseForm, config.phrase);
    phraseForm.elements.api_key.value = config.phrase.api_key || '';
    phraseForm.elements.clear_api_key.checked = false;
    $('.key-state', phraseForm).textContent = config.phrase.api_key_configured ? '已配置' : '尚未配置';
  }
  syncRoomBehavior();
  renderPrivateChat();
  syncHeroPanel();
}
const lines = value => [...new Set(value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean))];
function defaultPrivatePerson(id) {
  const known = privatePickRows.find(item => item.wxid === id);
  const nickname = String(known?.nickname || '').trim();
  return {name: nickname, personality: '默认', deep_thinking: true, voice_mode: 'off', voice_id: '', voice_threshold: 0.6, sing_threshold: 0.85};
}
function privateVoiceLabel(mode) {
  return mode === 'always' ? '始终语音' : mode === 'auto' ? '自动' : '文字';
}
function readPrivateEditor() {
  if (!privateSelected || $('#private-fields').classList.contains('hidden')) return;
  privatePeople[privateSelected] = {
    name: $('#private-name').value.trim(),
    personality: $('#private-personality').value || '默认',
    deep_thinking: $('#private-thinking').checked,
    voice_mode: $('#private-voice').value,
    voice_threshold: contextDecimal($('#private-voice-threshold').value, 0.6),
    sing_threshold: contextDecimal($('#private-sing').value, 0.85),
    voice_id: $('#private-voice-id').value.trim()
  };
}
function renderPrivateChat() {
  const saved = config?.private_chat || {};
  if (!privateDirty) {
    privatePeople = JSON.parse(JSON.stringify(saved.people || {}));
    privateOrder = [...(saved.contacts || [])];
    privateNameTouched = new Set();
    for (const id of privateOrder) if (!privatePeople[id]) privatePeople[id] = defaultPrivatePerson(id);
    if (!privateOrder.includes(privateSelected)) privateSelected = privateOrder[0] || '';
    $('#private-hours').value = contextNumber(saved.context_hours, 6);
    $('#private-limit').value = contextNumber(saved.context_limit, 300);
  }
  renderPrivateList();
  fillPrivateEditor();
  paintPrivatePicks();
}
function renderPrivateList() {
  const root = $('#private-list');
  root.innerHTML = privateOrder.map(id => {
    const person = privatePeople[id] || defaultPrivatePerson(id);
    const pressed = id === privateSelected;
    return `<button type="button" class="room-pick" data-private-id="${escape(id)}" aria-pressed="${pressed}"><span class="room-pick-text"><strong>${escape(person.name || id)}</strong><small>${escape(id)}</small></span><small>${escape(privateVoiceLabel(person.voice_mode))}</small></button>`;
  }).join('') || '<p class="group-name-hint">还没有联系人。</p>';
}
function fillPrivateEditor() {
  const fields = $('#private-fields');
  const person = privateSelected ? privatePeople[privateSelected] : null;
  if (!person) {
    fields.classList.add('hidden');
    $('#private-empty').classList.remove('hidden');
    $('#private-title').textContent = '当前联系人';
    return;
  }
  const personalities = ['默认', ...(config?.personalities || []).map(item => item.name)];
  const selected = personalities.includes(person.personality) ? person.personality : '默认';
  $('#private-empty').classList.add('hidden');
  fields.classList.remove('hidden');
  $('#private-title').textContent = person.name || privateSelected;
  $('#private-id').textContent = privateSelected;
  $('#private-name').value = person.name || '';
  $('#private-personality').innerHTML = personalities.map(name => `<option value="${escape(name)}">${escape(personalityOptionLabel(name))}</option>`).join('');
  $('#private-personality').value = selected;
  $('#private-thinking').checked = person.deep_thinking !== false;
  $('#private-voice').value = ['off', 'always', 'auto'].includes(person.voice_mode) ? person.voice_mode : 'off';
  $('#private-voice-threshold').value = person.voice_threshold ?? 0.6;
  $('#private-sing').value = person.sing_threshold ?? 0.85;
  $('#private-voice-id').value = person.voice_id || '';
  syncVoiceLibrarySelect($('#private-voice-library'), person.voice_id || '');
}
function selectPrivate(id) {
  if (id === privateSelected) return;
  readPrivateEditor();
  privateSelected = privateOrder.includes(id) ? id : '';
  renderPrivateList();
  fillPrivateEditor();
}
function addPrivate(id) {
  if (!id) { toast('请输入个人微信 ID', true); return; }
  readPrivateEditor();
  if (!privateOrder.includes(id)) {
    privateOrder.push(id);
    if (!privatePeople[id]) privatePeople[id] = defaultPrivatePerson(id);
  }
  privateSelected = id;
  privateDirty = true;
  renderPrivateList();
  fillPrivateEditor();
  paintPrivatePicks();
}
function paintPrivatePicks() {
  const query = $('#private-search').value.trim().toLowerCase();
  const root = $('#private-picks');
  if (!query) { root.innerHTML = ''; return; }
  const rows = privatePickRows.filter(row => [row.remark, row.nickname, row.wxid].some(value => String(value || '').toLowerCase().includes(query))).slice(0, 8);
  root.innerHTML = rows.map(row => {
    const label = row.nickname || row.remark || row.wxid;
    const joined = privateOrder.includes(row.wxid);
    return `<button type="button" class="room-pick" data-private-add="${escape(row.wxid)}" aria-pressed="${joined}"><span class="room-pick-text"><strong>${escape(label)}</strong><small>${escape(row.wxid)}</small></span><small>${joined ? '已加入' : '加入'}</small></button>`;
  }).join('') || '<p class="group-name-hint">没有匹配的联系人。</p>';
}
function readPrivateNumber(value, label) {
  const number = Number(value);
  if (!Number.isInteger(number)) throw new Error(label + '应为整数');
  return number;
}
function discoveredName(room) {
  return discoveredGroups.find(item => item.chat_id === room)?.name || '';
}
function contextNumber(value, fallback) {
  const number = Number(value);
  return Number.isInteger(number) ? number : fallback;
}
function contextDecimal(value, fallback) {
  if (value === '' || value == null) return fallback;
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}
function roomTitle(room) {
  return config?.group_names?.[room] || discoveredName(room) || '';
}
function roomLabel(room) {
  const name = roomTitle(room);
  return name ? name + ' · ' + room : room;
}
function readBehaviorForm() {
  const boxes = [...$('#behavior-plugins').querySelectorAll('[data-room-plugin]')];
  const savedDisabled = config?.room_settings?.[behaviorRoom]?.disabled_plugins || [];
  const disabled = boxes.length ? boxes.filter(node => !node.checked).map(node => node.dataset.roomPlugin)
    : savedDisabled.filter(name => !recallPlugins.includes(name));
  for (const name of recallPlugins) {
    const node = document.querySelector(`[data-recall="${name}"]`);
    const plugin = (state?.plugins || []).find(item => item.name === name);
    if (!plugin?.enabled) {
      if (savedDisabled.includes(name) && !disabled.includes(name)) disabled.push(name);
      continue;
    }
    if (!node?.checked && !disabled.includes(name)) disabled.push(name);
  }
  return {admins: lines($('#behavior-admins').value), aliases: lines($('#behavior-aliases').value),
    personality: $('#behavior-personality').value || '默认', disabled_plugins: disabled,
    context_hours: contextNumber($('#behavior-hours').value, 6),
    context_limit: contextNumber($('#behavior-limit').value, 300),
    unnamed_reply: $('#behavior-unnamed').checked,
    glance_minutes: contextNumber($('#behavior-glance').value, 2),
    hourly_limit: contextNumber($('#behavior-hourly').value, 3),
    speak_threshold: contextDecimal($('#behavior-speak').value, 0.5),
    voice_mode: $('#behavior-voice').value,
    voice_threshold: contextDecimal($('#behavior-voice-threshold').value, 0.6),
    sing_threshold: contextDecimal($('#behavior-sing').value, 0.85),
    voice_id: $('#behavior-voice-id').value.trim(),
    deep_thinking: $('#behavior-thinking').checked,
    plugin_options: readPluginOptions()};
}
function wholeRoomLimit(value) {
  const number = Number(value);
  return Number.isInteger(number) && number >= 1 && number <= 200 ? number : null;
}
function readHeroOptions() {
  const limit = wholeRoomLimit($('#hero-room-limit').value);
  if (limit === null) throw new Error('战力查询每人每天次数应为 1 到 200 的整数');
  const options = {daily_limit: limit};
  const admins = lines($('#hero-room-admins').value);
  if (admins.length) options.admins = admins;
  return options;
}
function readPluginOptions() {
  const options = readNoticeOptions();
  options.hero_power = readHeroOptions();
  return options;
}
function readNoticeOptions() {
  const options = {};
  const welcome = $('#behavior-welcome').value.trim();
  const leave = $('#behavior-leave').value.trim();
  if (welcome) options.welcome_template = welcome;
  if (leave) options.leave_template = leave;
  if ($('#behavior-welcome-switch').value === 'on') options.welcome = true;
  if ($('#behavior-welcome-switch').value === 'off') options.welcome = false;
  if ($('#behavior-leave-switch').value === 'on') options.leave_notice = true;
  if ($('#behavior-leave-switch').value === 'off') options.leave_notice = false;
  return Object.keys(options).length ? {group_notice: options} : {};
}
function syncHeroPanel() {
  const node = $('#behavior-hero-power');
  if (!node) return;
  const plugin = (state?.plugins || []).find(item => item.name === 'hero_power');
  const box = $('#behavior-plugins [data-room-plugin="hero_power"]');
  node.classList.toggle('hidden', !(plugin && plugin.enabled));
  const enabled = $('#hero-room-enabled');
  if (enabled) enabled.checked = !box || box.checked;
  paintHeroMembers();
}
function syncNoticePanel() {
  const node = $('#behavior-notice');
  if (!node) return;
  const plugin = (state?.plugins || []).find(item => item.name === 'group_notice');
  const box = $('#behavior-plugins [data-room-plugin="group_notice"]');
  node.classList.toggle('hidden', !(plugin && plugin.enabled && box && box.checked));
}
function syncRoomBehavior() {
  const rooms = config?.groups || [];
  $('#behavior-empty').classList.toggle('hidden', rooms.length > 0);
  $('#behavior-fields').classList.toggle('hidden', rooms.length === 0);
  if (!behaviorDirty) {
    if (!rooms.includes(behaviorRoom)) behaviorRoom = rooms[0] || '';
    behaviorDraft = new Map();
  }
  const selected = behaviorRoom;
  $('#behavior-room').innerHTML = rooms.map(room => `<option value="${escape(room)}">${escape(roomLabel(room))}</option>`).join('');
  if (rooms.includes(selected)) $('#behavior-room').value = selected;
  paintBehaviorRooms();
  fillPersonalityChoices();
  if (!personalityDirty) {
    personalityItems = (config?.personalities || []).map(item => ({
      name: item.name,
      prompt: item.prompt || '',
      system_prompt: item.system_prompt || '',
      post_history: item.post_history || '',
      greeting: item.greeting || '',
      world_book: (item.world_book || []).map(entry => ({
        keys: Array.isArray(entry.keys) ? entry.keys.join('，') : (entry.keys || ''),
        content: entry.content || '',
        constant: entry.constant === true,
        enabled: entry.enabled !== false
      })),
      voice: item.voice || '',
      enabled: item.enabled !== false,
      previous: item.name,
      open: false
    }));
    $('#global-prompt').value = config?.global_prompt || '';
    $('#reply-limit').value = Number.isInteger(config?.reply_limit) ? config.reply_limit : 600;
    paintPersonalities();
  }
  if (!voiceLibraryDirty) {
    voiceLibraryItems = (config?.voice_library || []).map(item => ({name: item.name, voice_id: item.voice_id, enabled: item.enabled !== false}));
    paintVoiceLibrary();
  }
  paintVoiceLibraryChoices();
  if (!behaviorDirty) {
    showBehavior(behaviorRoom);
    if (behaviorRoom) loadMemberPicks();
  }
}
function personalityOptionLabel(name) {
  if (name === '默认') return '默认（不使用人格）';
  const item = (config?.personalities || []).find(row => row.name === name);
  return item && item.enabled === false ? `${name}（已关闭）` : name;
}
function fillPersonalityChoices() {
  const names = (config?.personalities || []).map(item => item.name);
  const current = $('#behavior-personality').value;
  $('#behavior-personality').innerHTML = ['默认', ...names].map(name => `<option value="${escape(name)}">${escape(personalityOptionLabel(name))}</option>`).join('');
  if (['默认', ...names].includes(current)) $('#behavior-personality').value = current;
}
function showBehavior(room) {
  const saved = behaviorDraft.get(room) || config?.room_settings?.[room] || {};
  $('#behavior-admins').value = (saved.admins || []).join('\n');
  $('#behavior-aliases').value = (saved.aliases || []).join('\n');
  const names = (config?.personalities || []).map(item => item.name);
  const selected = names.includes(saved.personality) ? saved.personality : '默认';
  $('#behavior-personality').value = selected;
  $('#behavior-hours').value = saved.context_hours || 6;
  $('#behavior-limit').value = saved.context_limit || 300;
  $('#behavior-unnamed').checked = typeof saved.unnamed_reply === 'boolean' ? saved.unnamed_reply
    : ((Number.isInteger(saved.activity) && saved.activity > 0) || saved.proactive_enabled === true);
  $('#behavior-glance').value = Number.isInteger(saved.glance_minutes) ? saved.glance_minutes : 2;
  $('#behavior-hourly').value = Number.isInteger(saved.hourly_limit) ? saved.hourly_limit : 3;
  $('#behavior-speak').value = Number.isFinite(Number(saved.speak_threshold)) ? saved.speak_threshold : 0.5;
  const voice = config?.room_voices?.[room] || {};
  const voiceMode = saved.voice_mode || (!voice.voice_id || voice.enabled === false ? 'off' : (voice.mode === 'auto' ? 'auto' : 'always'));
  $('#behavior-voice').value = ['off', 'always', 'auto'].includes(voiceMode) ? voiceMode : 'off';
  const legacyVoice = Number.isInteger(saved.voice_rate) && saved.voice_rate >= 1 && saved.voice_rate <= 10
    ? Math.round((0.85 - 0.05 * saved.voice_rate) * 100) / 100 : 0.6;
  $('#behavior-voice-threshold').value = Number.isFinite(Number(saved.voice_threshold)) ? saved.voice_threshold : legacyVoice;
  $('#behavior-sing').value = Number.isFinite(Number(saved.sing_threshold)) ? saved.sing_threshold : 0.85;
  $('#behavior-voice-id').value = saved.voice_id != null ? saved.voice_id : (voice.voice_id || '');
  syncVoiceLibrarySelect($('#behavior-voice-library'), $('#behavior-voice-id').value.trim());
  $('#behavior-thinking').checked = saved.deep_thinking !== false;
  const voiceHint = $('#behavior-voice-hint');
  const named = voice.name && voice.voice_id && voice.name !== voice.voice_id;
  if (voiceHint) voiceHint.textContent = named
    ? `当前音色：${voice.name}。可以从音色库选择，或直接改 ID。留空时使用默认音色 ID。`
    : '可以从音色库选择，或直接填写音色 ID。留空时使用「模型与语音」里的默认音色 ID。群里发送 /切换音色 名称 也会换成对应 ID。';
  const notice = (saved.plugin_options || {}).group_notice || {};
  $('#behavior-welcome').value = notice.welcome_template || '';
  $('#behavior-leave').value = notice.leave_template || '';
  $('#behavior-welcome-switch').value = notice.welcome === true ? 'on' : notice.welcome === false ? 'off' : '';
  $('#behavior-leave-switch').value = notice.leave_notice === true ? 'on' : notice.leave_notice === false ? 'off' : '';
  const globalNotice = config?.plugins?.group_notice || {};
  $('#behavior-welcome').placeholder = globalNotice.welcome_template || '欢迎 {nickname} 加入群聊！';
  $('#behavior-leave').placeholder = globalNotice.leave_template || '{nickname} 离开了群聊。';
  const hero = (saved.plugin_options || {}).hero_power || {};
  $('#hero-room-limit').value = Number.isInteger(hero.daily_limit) ? hero.daily_limit : 10;
  $('#hero-room-admins').value = (hero.admins || []).join('\n');
  paintRoomPlugins(saved.disabled_plugins || []);
  syncHeroPanel();
  syncNoticePanel();
  const title = $('#behavior-room-title');
  if (title) title.textContent = room ? roomLabel(room) : '当前群';
}
const recallPlugins = ['anti_recall', 'anti_recall_image', 'anti_recall_file', 'anti_recall_voice'];
let roomPluginSignature = '';
function paintRecall(disabled) {
  const off = new Set(disabled || []);
  const plugins = state?.plugins || [];
  for (const name of recallPlugins) {
    const node = document.querySelector(`[data-recall="${name}"]`);
    if (!node) return;
    const plugin = plugins.find(item => item.name === name);
    node.disabled = !plugin?.enabled;
    node.checked = !!plugin?.enabled && !off.has(name);
  }
  const local = $('#behavior-recall-local');
  const localPlugin = plugins.find(item => item.name === 'anti_recall_local');
  if (!local) return;
  local.disabled = !localPlugin;
  local.checked = !!localPlugin?.enabled;
}
function paintRoomPlugins(disabled) {
  const box = $('#behavior-plugins');
  if (!box) return;
  const off = new Set(disabled || []);
  paintRecall(off);
  const plugins = (state?.plugins || []).filter(plugin => plugin.enabled && !recallPlugins.includes(plugin.name));
  const signature = JSON.stringify([behaviorRoom, plugins.map(plugin => plugin.name), [...off]]);
  if (signature === roomPluginSignature) return;
  roomPluginSignature = signature;
  box.innerHTML = plugins.length ? plugins.map(plugin => `<label class="inline"><input type="checkbox" data-room-plugin="${escape(plugin.name)}" ${off.has(plugin.name) ? '' : 'checked'}>${escape(pluginNames[plugin.name]?.[0] || plugin.description || plugin.name)}</label>`).join('')
    : '<p class="group-name-hint">插件管理里还没有启用的功能。</p>';
  syncHeroPanel();
  syncNoticePanel();
}
function paintBehaviorRooms() {
  const list = $('#behavior-room-list');
  if (!list) return;
  const rooms = config?.groups || [];
  list.innerHTML = rooms.length ? rooms.map(room => {
    const setting = behaviorDraft.get(room) || config?.room_settings?.[room] || {};
    const persona = setting.personality && setting.personality !== '默认' ? setting.personality : '默认人格';
    const alias = (setting.aliases || [])[0];
    const title = roomTitle(room) || '未命名群';
    return `<button type="button" class="room-pick" data-behavior-room="${escape(room)}" aria-pressed="${room === behaviorRoom}"><span class="room-pick-text"><strong>${escape(title)}</strong><small>${escape(room)}</small></span><small>${escape(alias ? persona + ' · ' + alias : persona)}</small></button>`;
  }).join('') : '<p class="empty">还没有已保存的群。先到「接入群聊」添加。</p>';
}
const groupsTabIds = ['send', 'rooms', 'settings', 'persona', 'voices'];
function showGroupsTab(name) {
  for (const id of groupsTabIds) {
    const active = id === name;
    const tab = $('#groups-tab-' + id);
    const panel = $('#groups-panel-' + id);
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
    panel.classList.toggle('hidden', !active);
  }
}
function voiceLibraryEntries() {
  return Array.isArray(config?.voice_library) ? config.voice_library : [];
}
function paintVoiceLibraryChoices() {
  const html = '<option value="">手动填写</option>' + voiceLibraryEntries().map(item => {
    const label = item.enabled === false ? `${item.name}（已关闭）` : item.name;
    return `<option value="${escape(item.name)}">${escape(label)}</option>`;
  }).join('');
  for (const id of ['behavior-voice-library', 'private-voice-library']) {
    const select = document.getElementById(id);
    if (!select) continue;
    const current = select.value;
    select.innerHTML = html;
    select.value = [...select.options].some(option => option.value === current) ? current : '';
  }
}
function syncVoiceLibrarySelect(select, voiceId) {
  if (!select) return;
  const chosen = voiceLibraryEntries().find(item => item.name === select.value);
  if (chosen && chosen.voice_id === voiceId) return;
  const matches = voiceLibraryEntries().filter(item => item.voice_id && item.voice_id === voiceId);
  select.value = matches.length === 1 ? matches[0].name : '';
}
function paintVoiceLibrary() {
  $('#voice-library-list').innerHTML = voiceLibraryItems.length ? voiceLibraryItems.map((item, index) =>
    `<div class="voice-row" data-index="${index}"><label>名称<input data-voice-name value="${escape(item.name)}" maxlength="16" autocomplete="off" spellcheck="false"></label><label>音色 ID<input data-voice-id value="${escape(item.voice_id)}" spellcheck="false" autocomplete="off" placeholder="音色 ID"></label><div class="voice-tail"><label class="inline library-switch"><input type="checkbox" data-voice-enabled ${item.enabled !== false ? 'checked' : ''}>启用</label><button type="button" class="text-button" data-voice-remove>删除</button></div></div>`).join('')
    : '<p class="section-description">还没有音色。添加名称和音色 ID 后，群里就可以用 /切换音色 名称。</p>';
}
function personalityVoiceChoices() {
  const items = voiceLibraryDirty ? voiceLibraryItems : voiceLibraryEntries();
  return items.filter(item => item.name && item.name.trim() && item.voice_id);
}
function personalityVoiceEntry(name) {
  if (!name || name === '默认') return null;
  const personality = personalityItems.find(item => item.name === name)
    || (config?.personalities || []).find(item => item.name === name);
  if (!personality?.voice) return null;
  return personalityVoiceChoices().find(item => item.name.trim() === personality.voice) || null;
}
function applyPersonalityVoice(voiceIdInput, librarySelect, name) {
  const entry = personalityVoiceEntry(name);
  if (!entry || !voiceIdInput) return;
  voiceIdInput.value = entry.voice_id;
  syncVoiceLibrarySelect(librarySelect, entry.voice_id);
}
function bookRows(item) {
  return (item.world_book || []).map((entry, bookIndex) =>
    `<div class="world-entry" data-book="${bookIndex}"><label>关键词<input data-book-keys value="${escape(entry.keys || '')}" placeholder="用逗号分开" spellcheck="false" autocomplete="off"></label><label>正文<textarea data-book-content rows="3" spellcheck="false">${escape(entry.content || '')}</textarea></label><div class="world-entry-actions"><label class="inline library-switch"><input type="checkbox" data-book-constant ${entry.constant ? 'checked' : ''}>常驻</label><label class="inline library-switch"><input type="checkbox" data-book-enabled ${entry.enabled !== false ? 'checked' : ''}>启用</label><button type="button" class="text-button" data-book-remove>删除</button></div></div>`).join('');
}
function paintPersonalities() {
  $('#personality-list').innerHTML = personalityItems.length ? personalityItems.map((item, index) => {
    const open = item.open === true;
    const voices = personalityVoiceChoices();
    const voiceNames = voices.map(entry => entry.name.trim());
    const voice = item.voice || '';
    const voiceOptions = [`<option value=""${voice ? '' : ' selected'}>不绑定</option>`].concat(voices.map(entry => {
      const name = entry.name.trim();
      const mark = entry.enabled === false ? '（已关闭）' : '';
      return `<option value="${escape(name)}"${name === voice ? ' selected' : ''}>${escape(name + mark)}</option>`;
    }));
    if (voice && !voiceNames.includes(voice)) voiceOptions.push(`<option value="${escape(voice)}" selected>${escape(voice)}</option>`);
    const enabled = item.enabled !== false;
    return `<div class="personality-card${open ? ' is-open' : ''}" data-index="${index}"><div class="personality-card-head"><label>名称<input data-personality-name value="${escape(item.name)}" maxlength="16" autocomplete="off" spellcheck="false" placeholder="未命名"></label><label class="inline library-switch"><input type="checkbox" data-personality-enabled ${enabled ? 'checked' : ''}>启用</label><button type="button" class="text-button" data-personality-toggle aria-expanded="${open}">${open ? '收起' : '展开'}</button><button type="button" class="text-button" data-personality-remove>删除</button></div><div class="personality-body${open ? '' : ' hidden'}"><label class="personality-voice">音色<select data-personality-voice>${voiceOptions.join('')}</select></label><label>人设正文<textarea data-personality-prompt rows="10" spellcheck="false" placeholder="这个人是谁、怎么说话、不做什么">${escape(item.prompt || '')}</textarea></label><label>开场白<textarea data-personality-greeting rows="3" spellcheck="false" placeholder="只在私聊第一次切换到这份人格、且还没有机器人消息时发送">${escape(item.greeting || '')}</textarea></label><label>系统提示<textarea data-personality-system rows="4" spellcheck="false" placeholder="角色卡的 system_prompt，放在人设前面">${escape(item.system_prompt || '')}</textarea></label><label>后置指令<textarea data-personality-post rows="4" spellcheck="false" placeholder="角色卡的 post_history_instructions，只保存，不随每轮发送">${escape(item.post_history || '')}</textarea></label><div class="section-heading"><h3>世界书</h3><button type="button" class="secondary small" data-book-add>添加条目</button></div>${bookRows(item) || '<p class="section-description">没有条目。常驻条目放进参考背景，不写进人设。其余条目在当前这句话或最近两轮里出现关键词时也放进参考背景。</p>'}</div></div>`;
  }).join('') : '<p class="section-description">还没有人格。可以手写一段人设，或从酒馆角色卡导入。</p>';
}
function syncMemberToggle() {
  const button = $('#behavior-members-toggle');
  const count = behaviorMembers.length;
  button.classList.toggle('hidden', count === 0);
  button.textContent = membersExpanded ? '收起成员' : (count ? `展开成员（${count}）` : '展开成员');
  button.setAttribute('aria-expanded', String(membersExpanded));
  $('#behavior-members').classList.toggle('hidden', !membersExpanded);
}
function paintMemberPicks() {
  const query = $('#behavior-member-search').value.trim().toLowerCase();
  const rows = behaviorMembers.filter(member => !query || [member.nickname, member.wechat_name, member.wxid].join(' ').toLowerCase().includes(query)).slice(0, 40);
  $('#behavior-members').innerHTML = rows.map(member => {
    const role = member.is_owner ? '群主' : member.is_admin ? '群管理员' : '';
    const name = member.nickname || member.wxid;
    return `<button type="button" class="secondary small" data-admin-wxid="${escape(member.wxid)}">${escape(name)}${role ? ' · ' + role : ''}</button>`;
  }).join('');
  paintHeroMembers();
  syncMemberToggle();
}
function paintHeroMembers() {
  const box = $('#hero-room-members');
  if (!box || $('#behavior-hero-power').classList.contains('hidden')) return;
  const rows = behaviorMembers.slice(0, 40);
  box.innerHTML = rows.length ? rows.map(member => {
    const name = member.nickname || member.wxid;
    return `<button type="button" class="secondary small" data-hero-admin-wxid="${escape(member.wxid)}">${escape(name)}</button>`;
  }).join('') : '';
}
async function loadMemberPicks() {
  const generation = ++memberPickGeneration, room = behaviorRoom;
  if (room !== memberListRoom) {
    membersExpanded = false;
    memberListRoom = room;
  }
  behaviorMembers = []; paintMemberPicks();
  if (!room) { $('#behavior-member-hint').textContent = ''; return; }
  $('#behavior-member-hint').textContent = '正在读取群成员…';
  try {
    const data = await api('group-members?room=' + encodeURIComponent(room));
    if (generation !== memberPickGeneration) return;
    behaviorMembers = data.members || [];
    $('#behavior-member-hint').textContent = behaviorMembers.length ? '点选成员可填入上方的管理员列表。' : '还没有读到群成员。可以先在微信里打开这个群。';
    paintMemberPicks();
  } catch {
    if (generation !== memberPickGeneration) return;
    $('#behavior-member-hint').textContent = '微信未连接时，可以直接填写微信 ID。';
  }
}
function renderGroupNames() {
  const rooms = lines($('#group-ids').value);
  const supported = !!config && Object.hasOwn(config, 'group_names');
  $('#group-name-list').innerHTML = rooms.length ? '<h3 class="group-name-heading">群名称</h3>' +
    (supported ? '' : '<p class="group-name-hint">请重启管理台后编辑群名称。</p>') + rooms.map((room, index) =>
    `<div class="group-name-row"><div class="group-name-meta"><label for="group-name-${index}">显示名称</label><small>${escape(room)}</small></div><input id="group-name-${index}" data-group-name="${escape(room)}" value="${escape(groupNameDraft.get(room) || discoveredName(room))}" maxlength="64" placeholder="例如：项目群" autocomplete="off" ${supported ? '' : 'disabled'}></div>`).join('') : '';
}
function renderDiscoveredGroups() {
  const node = $('#discovered-chats');
  node.className = discoveredGroups.length ? '' : 'empty';
  node.innerHTML = discoveredGroups.map(c => {
    const name = config?.group_names?.[c.chat_id] || c.name || '';
    return `<div class="chat-row"><div><strong>${escape(name || '未命名群')}</strong><small>${escape(c.chat_id)}</small></div><button class="secondary small" data-room="${escape(c.chat_id)}">填入列表</button></div>`;
  }).join('') || '暂无已接收消息的群。';
}
$('#group-ids').addEventListener('input', renderGroupNames);
$('#group-name-list').addEventListener('input', event => {
  const input = event.target.closest('[data-group-name]');
  if (input) groupNameDraft.set(input.dataset.groupName, input.value);
});
async function save(data, message) { await api('config',data); await loadConfig(); toast(message||'配置已保存，下次启动生效'); }
$('#behavior-room-list').onclick = event => {
  const button = event.target.closest('[data-behavior-room]');
  if (!button || button.dataset.behaviorRoom === behaviorRoom) return;
  if (behaviorDirty && behaviorRoom) behaviorDraft.set(behaviorRoom, readBehaviorForm());
  behaviorRoom = button.dataset.behaviorRoom;
  $('#behavior-room').value = behaviorRoom;
  showBehavior(behaviorRoom);
  paintBehaviorRooms();
  loadMemberPicks();
};
for (const id of groupsTabIds) {
  const tab = $('#groups-tab-' + id);
  tab.onclick = () => showGroupsTab(id);
  tab.onkeydown = event => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const index = groupsTabIds.indexOf(id);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? groupsTabIds.length - 1 : event.key === 'ArrowLeft' ? index - 1 : index + 1;
    const target = groupsTabIds[(next + groupsTabIds.length) % groupsTabIds.length];
    showGroupsTab(target);
    $('#groups-tab-' + target).focus();
  };
}
for (const id of ['behavior-admins', 'behavior-aliases', 'behavior-personality', 'behavior-hours', 'behavior-limit', 'behavior-unnamed', 'behavior-glance', 'behavior-hourly', 'behavior-speak', 'behavior-voice', 'behavior-voice-threshold', 'behavior-sing', 'behavior-voice-library', 'behavior-voice-id', 'behavior-thinking', 'behavior-welcome', 'behavior-leave', 'behavior-welcome-switch', 'behavior-leave-switch', 'hero-room-limit', 'hero-room-admins']) $('#'+id).oninput = () => { behaviorDirty = true; };
$('#behavior-personality').addEventListener('change', () => {
  behaviorDirty = true;
  applyPersonalityVoice($('#behavior-voice-id'), $('#behavior-voice-library'), $('#behavior-personality').value);
});
$('#behavior-voice-library').onchange = () => {
  const item = voiceLibraryEntries().find(entry => entry.name === $('#behavior-voice-library').value);
  if (item) $('#behavior-voice-id').value = item.voice_id;
  behaviorDirty = true;
};
$('#behavior-voice-id').addEventListener('input', () => {
  syncVoiceLibrarySelect($('#behavior-voice-library'), $('#behavior-voice-id').value.trim());
});
$('#behavior-plugins').onchange = () => { behaviorDirty = true; syncHeroPanel(); syncNoticePanel(); };
$('#hero-room-enabled').onchange = () => {
  const box = $('#behavior-plugins [data-room-plugin="hero_power"]');
  if (box) box.checked = $('#hero-room-enabled').checked;
  behaviorDirty = true;
};
$('#hero-room-members').onclick = event => {
  const button = event.target.closest('[data-hero-admin-wxid]');
  if (!button) return;
  const wxid = button.dataset.heroAdminWxid;
  const current = lines($('#hero-room-admins').value);
  $('#hero-room-admins').value = (current.includes(wxid) ? current.filter(item => item !== wxid) : [...current, wxid]).join('\n');
  behaviorDirty = true;
};
$('#behavior-recall').onchange = () => { behaviorDirty = true; };
$('#behavior-recall-local').onchange = () => { behaviorDirty = true; };
$('#behavior-member-search').oninput = () => {
  if ($('#behavior-member-search').value.trim()) membersExpanded = true;
  paintMemberPicks();
};
$('#behavior-members-toggle').onclick = () => {
  membersExpanded = !membersExpanded;
  syncMemberToggle();
};
$('#behavior-members').onclick = event => {
  const button = event.target.closest('[data-admin-wxid]');
  if (!button) return;
  const wxid = button.dataset.adminWxid;
  const current = lines($('#behavior-admins').value);
  $('#behavior-admins').value = (current.includes(wxid) ? current.filter(item => item !== wxid) : [...current, wxid]).join('\n');
  behaviorDirty = true;
};
$('#behavior-form').onsubmit = event => {
  event.preventDefault();
  action(async () => {
    const room = $('#behavior-room').value;
    if (!room) throw new Error('请先添加并保存支持的群聊');
    const setting = readBehaviorForm();
    const voiceMode = setting.voice_mode;
    const voiceId = setting.voice_id;
    delete setting.voice_mode;
    delete setting.voice_id;
    await api('room-behavior', {room, setting, voice_mode: voiceMode, voice_id: voiceId});
    const local = $('#behavior-recall-local');
    const localPlugin = (state?.plugins || []).find(item => item.name === 'anti_recall_local');
    if (local && localPlugin && local.checked !== !!localPlugin.enabled) {
      await api('plugin', {name: 'anti_recall_local', action: local.checked ? 'enable' : 'disable'});
    }
    behaviorDirty = false;
    behaviorDraft.clear();
    await loadConfig();
    toast('本群行为已生效');
  });
};
$('#global-prompt').oninput = () => { personalityDirty = true; };
$('#reply-limit').oninput = () => { personalityDirty = true; };
$('#personality-add').onclick = () => {
  personalityItems.push({name: '', prompt: '', system_prompt: '', post_history: '', greeting: '', world_book: [], voice: '', enabled: true, previous: '', open: true});
  personalityDirty = true;
  paintPersonalities();
};
$('#personality-import').onclick = () => $('#personality-file').click();
$('#personality-file').onchange = () => {
  const file = $('#personality-file').files && $('#personality-file').files[0];
  $('#personality-file').value = '';
  if (!file) return;
  action(async () => {
    const content = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const text = String(reader.result || '');
        const comma = text.indexOf(',');
        resolve(comma >= 0 ? text.slice(comma + 1) : '');
      };
      reader.onerror = () => reject(new Error('角色卡读取失败'));
      reader.readAsDataURL(file);
    });
    const card = await api('character-card', {name: file.name, content});
    personalityItems.push({
      name: card.name || '',
      prompt: card.prompt || '',
      system_prompt: card.system_prompt || '',
      post_history: card.post_history || '',
      greeting: card.greeting || '',
      world_book: (card.world_book || []).map(entry => ({
        keys: Array.isArray(entry.keys) ? entry.keys.join('，') : '',
        content: entry.content || '',
        constant: entry.constant === true,
        enabled: entry.enabled !== false
      })),
      voice: '',
      enabled: true,
      previous: '',
      open: true
    });
    personalityDirty = true;
    paintPersonalities();
    toast('角色卡已填入，保存后生效');
  });
};
function bookKeys(value) {
  return String(value || '').split(/[,，]/).map(item => item.trim()).filter(Boolean);
}
$('#personality-list').oninput = event => {
  const card = event.target.closest('[data-index]');
  if (!card) return;
  const item = personalityItems[Number(card.dataset.index)];
  if (event.target.matches('[data-personality-name]')) item.name = event.target.value;
  if (event.target.matches('[data-personality-enabled]')) item.enabled = event.target.checked;
  if (event.target.matches('[data-personality-voice]')) item.voice = event.target.value;
  if (event.target.matches('[data-personality-prompt]')) item.prompt = event.target.value;
  if (event.target.matches('[data-personality-system]')) item.system_prompt = event.target.value;
  if (event.target.matches('[data-personality-post]')) item.post_history = event.target.value;
  if (event.target.matches('[data-personality-greeting]')) item.greeting = event.target.value;
  const row = event.target.closest('[data-book]');
  if (row) {
    const entry = item.world_book[Number(row.dataset.book)];
    if (event.target.matches('[data-book-keys]')) entry.keys = event.target.value;
    if (event.target.matches('[data-book-content]')) entry.content = event.target.value;
    if (event.target.matches('[data-book-constant]')) entry.constant = event.target.checked;
    if (event.target.matches('[data-book-enabled]')) entry.enabled = event.target.checked;
  }
  personalityDirty = true;
};
$('#personality-list').onclick = event => {
  const remove = event.target.closest('[data-personality-remove]');
  if (remove) {
    personalityItems.splice(Number(remove.closest('[data-index]').dataset.index), 1);
    personalityDirty = true;
    paintPersonalities();
    return;
  }
  const toggle = event.target.closest('[data-personality-toggle]');
  if (toggle) {
    const card = toggle.closest('[data-index]');
    const item = personalityItems[Number(card.dataset.index)];
    item.open = item.open !== true;
    card.classList.toggle('is-open', item.open);
    card.querySelector('.personality-body').classList.toggle('hidden', !item.open);
    toggle.textContent = item.open ? '收起' : '展开';
    toggle.setAttribute('aria-expanded', String(item.open));
    return;
  }
  const card = event.target.closest('[data-index]');
  if (!card) return;
  const item = personalityItems[Number(card.dataset.index)];
  if (event.target.closest('[data-book-add]')) {
    item.world_book = item.world_book || [];
    item.world_book.push({keys: '', content: '', constant: false, enabled: true});
    item.open = true;
    personalityDirty = true;
    paintPersonalities();
    return;
  }
  const bookRemove = event.target.closest('[data-book-remove]');
  if (bookRemove) {
    item.world_book.splice(Number(bookRemove.closest('[data-book]').dataset.book), 1);
    personalityDirty = true;
    paintPersonalities();
  }
};
$('#personality-form').onsubmit = event => {
  event.preventDefault();
  action(async () => {
    const typedLimit = $('#reply-limit').value.trim();
    const replyLimit = typedLimit === '' ? 600 : contextNumber(typedLimit, null);
    if (!Number.isInteger(replyLimit) || replyLimit < 1 || replyLimit > 8000) throw new Error('回复字数上限应为 1–8000 的整数');
    config = await api('room-behavior', {global_prompt: $('#global-prompt').value, reply_limit: replyLimit, personalities: personalityItems.map(item => ({
      name: item.name.trim(),
      prompt: item.prompt || '',
      system_prompt: item.system_prompt || '',
      post_history: item.post_history || '',
      greeting: item.greeting || '',
      world_book: (item.world_book || []).map(entry => ({
        keys: bookKeys(entry.keys),
        content: entry.content || '',
        constant: entry.constant === true,
        enabled: entry.enabled !== false
      })),
      voice: (item.voice || '').trim(),
      enabled: item.enabled !== false,
      previous: item.previous || ''
    }))});
    personalityDirty = false;
    syncRoomBehavior();
    toast('人格提示词已生效');
  });
};
$('#voice-library-add').onclick = () => {
  voiceLibraryItems.push({name: '', voice_id: '', enabled: true});
  voiceLibraryDirty = true;
  paintVoiceLibrary();
};
$('#voice-library-list').oninput = event => {
  const card = event.target.closest('[data-index]');
  if (!card) return;
  const item = voiceLibraryItems[Number(card.dataset.index)];
  if (event.target.matches('[data-voice-name]')) item.name = event.target.value;
  if (event.target.matches('[data-voice-id]')) item.voice_id = event.target.value;
  if (event.target.matches('[data-voice-enabled]')) item.enabled = event.target.checked;
  voiceLibraryDirty = true;
};
$('#voice-library-list').onclick = event => {
  const button = event.target.closest('[data-voice-remove]');
  if (!button) return;
  voiceLibraryItems.splice(Number(button.closest('[data-index]').dataset.index), 1);
  voiceLibraryDirty = true;
  paintVoiceLibrary();
};
$('#voice-library-form').onsubmit = event => {
  event.preventDefault();
  action(async () => {
    config = await api('room-behavior', {voice_library: voiceLibraryItems.map(item => ({name: item.name.trim(), voice_id: item.voice_id.trim(), enabled: item.enabled !== false}))});
    voiceLibraryDirty = false;
    syncRoomBehavior();
    renderPrivateChat();
    toast('音色库已生效');
  });
};
$('#start-selected').onclick = () => action(()=>launchAccounts(loggedAccounts.filter(row=>selectedAccounts.has(accountKey(row))&&row.selectable&&!activeStates.includes(row.state))));
$('#refresh-accounts').onclick=()=>loadAccounts();
$('#account-list').onchange=event=>{
  const input=event.target.closest('[data-select-account]');if(!input)return;
  if(input.checked)selectedAccounts.add(input.dataset.selectAccount);else selectedAccounts.delete(input.dataset.selectAccount);
  renderAccounts();
};
$('#account-list').onclick=event=>{
  const button=event.target.closest('[data-account-action]');if(!button)return;
  const account=loggedAccounts.find(row=>accountKey(row)===button.dataset.accountAction);if(!account)return;
  if(button.dataset.action==='stop') {
    if(!account.robot_id)return;
    action(async()=>{await api('stop',{},account.robot_id);await loadRobots();await loadAccounts();toast('正在停止，等待连接清理完成');});
  } else action(()=>launchAccounts([account]));
};
$('#plugin-search').oninput = renderPlugins;
$('#plugin-list').onclick = e => {
  const button=e.target.closest('[data-plugin]');if(!button)return;
  if(['configure','reset'].includes(button.dataset.action)) {
    action(()=>openPluginEditor(button.dataset.plugin,button.dataset.action==='reset'));return;
  }
  action(async()=>{await api('plugin',{name:button.dataset.plugin,action:button.dataset.action});await loadConfig();toast('插件操作已完成');});
};
function flushPluginBuffer() {
  if(pluginEditor?.loaded&&pluginEditor.functionId)pluginEditor.functions[pluginEditor.functionId]=$('#plugin-source').value;
}
function pluginDirty() {
  return !!pluginEditor?.loaded&&(Object.keys(pluginEditor.functions).some(name=>pluginEditor.functions[name]!==pluginEditor.originalFunctions[name])||$('#plugin-options').value!==pluginEditor.originalOptions);
}
function renderPluginEditor() {
  if(!$('#plugin-dialog').open)return;
  const loaded=!!pluginEditor?.loaded, unavailable=busy||!serviceAvailable||!loaded;
  const dirty=pluginDirty();
  $('#save-plugin-source').disabled=unavailable||!dirty;
  $('#reset-plugin-source').disabled=unavailable;
  $('#confirm-plugin-reset').disabled=unavailable;
  $('#cancel-plugin-reset').disabled=busy;
  $('#reload-plugin-source').disabled=busy||!serviceAvailable;
  $('#plugin-function').disabled=unavailable;
  $('#plugin-source').readOnly=unavailable||!pluginEditor?.functionId;$('#plugin-options').readOnly=unavailable;
  $('#close-plugin-dialog').disabled=busy;
  $('#plugin-editor-status').textContent=!serviceAvailable?'连接中断，修改尚未丢失':!loaded?'正在读取…':dirty?'有未保存的修改':pluginEditor.feedback||'保存后仅对当前账号生效';
  $('#plugin-editor-status').classList.toggle('unsaved',dirty);
  if(loaded) {
    const ids=Object.keys(pluginEditor.functions), single=ids.length<2;
    $('#plugin-function').classList.toggle('hidden',single);
    $('#plugin-current-function').classList.toggle('hidden',!single);
    $('#plugin-current-function').textContent=pluginEditor.function_labels[pluginEditor.functionId]||'暂无业务函数';
    const signature=JSON.stringify(Object.keys(pluginEditor.functions).map(name=>[name,pluginEditor.function_labels[name],pluginEditor.functions[name]!==pluginEditor.originalFunctions[name]]));
    if(signature!==pluginFunctionSignature){
      pluginFunctionSignature=signature;
      $('#plugin-function').innerHTML=Object.keys(pluginEditor.functions).map(name=>`<option value="${escape(name)}">${escape(pluginEditor.function_labels[name]||name)}${pluginEditor.functions[name]!==pluginEditor.originalFunctions[name]?' *':''}</option>`).join('');
      $('#plugin-function').value=pluginEditor.functionId;
    }
    const lines=$('#plugin-source').value.split('\n').length;
    $('.code-editor').classList.toggle('compact-code',lines<12);
    $('#plugin-line-numbers').textContent=Array.from({length:lines},(_,i)=>i+1).join('\n');
    $('#plugin-line-numbers').scrollTop=$('#plugin-source').scrollTop;
  }
}
function pluginTab(name, focus=false) {
  for(const tab of ['code','options']) {
    const active=tab===name,node=$('#plugin-'+tab+'-tab');
    node.setAttribute('aria-selected',String(active));node.tabIndex=active?0:-1;
    $('#plugin-'+tab+'-panel').classList.toggle('hidden',!active);
    if(active&&focus)node.focus();
  }
}
function acceptPluginBusiness(data, feedback='') {
  const functionId=pluginEditor?.functionId in data.functions?pluginEditor.functionId:Object.keys(data.functions)[0];
  pluginEditor={...pluginEditor,...data,functionId,loaded:true,originalFunctions:{...data.functions},functions:{...data.functions},originalOptions:JSON.stringify(data.options,null,2),feedback};
  $('#plugin-source').value=data.functions[functionId]||'';
  $('#plugin-source').scrollTop=0;$('#plugin-line-numbers').scrollTop=0;
  $('#plugin-options').value=pluginEditor.originalOptions;
  $('#plugin-editor-scope').textContent=profileLabel(robotRows.find(row=>row.id===pluginEditor.robot))+' · '+(data.customized?'自定义代码':'默认代码');
  pluginFunctionSignature='';$('#plugin-reset-confirm').classList.add('hidden');renderPluginEditor();
}
async function openPluginEditor(name, reset=false) {
  const generation=++pluginEditorGeneration,identifier=robot;
  selectedPlugin=name;pluginEditor={name,robot:identifier,loaded:false};pluginFunctionSignature='';
  $('#plugin-dialog-title').textContent=(pluginNames[name]?.[0]||name)+' · 配置';
  $('#plugin-editor-scope').textContent='';$('#plugin-source').value='';$('#plugin-options').value='';$('#plugin-function').replaceChildren();$('#plugin-line-numbers').textContent='';
  $('#plugin-reset-confirm').classList.add('hidden');pluginTab('code');
  if(!$('#plugin-dialog').open)openDialog('#plugin-dialog');
  renderPluginEditor();
  const data=await api('plugin-business?name='+encodeURIComponent(name),undefined,identifier);
  if(generation!==pluginEditorGeneration||identifier!==robot)return;
  acceptPluginBusiness(data);
  if(reset)$('#plugin-reset-confirm').classList.remove('hidden');
}
async function submitPluginSource(reset=false) {
  if(!pluginEditor?.loaded||pluginEditor.robot!==robot)throw new Error('请重新打开当前账号的插件');
  flushPluginBuffer();
  const target=pluginEditor,generation=pluginEditorGeneration;
  let options;
  if(!reset){
    try{options=JSON.parse($('#plugin-options').value);}catch{throw new Error('配置的 JSON 格式有误，请检查逗号和引号');}
    if(!options||Array.isArray(options)||typeof options!=='object')throw new Error('插件配置应为 JSON 对象');
  }
  const data=await api('plugin-business',{name:target.name,revision:target.revision,action:reset?'reset':'save',...(reset?{}:{functions:target.functions,options})},target.robot);
  if(generation!==pluginEditorGeneration||target.robot!==robot)return;
  const feedback=(reset?'已重置':'已保存')+(data.applied?'并重载':data.running?'，插件保持停用':'，下次启动生效');
  acceptPluginBusiness(data,feedback);await loadConfig();
}
function closePluginEditor(){
  if(busy)return;
  flushPluginBuffer();
  if(pluginDirty()&&!confirm('有未保存的修改，确定关闭？'))return;
  $('#plugin-dialog').close();
}
$('#close-plugin-dialog').onclick=closePluginEditor;
$('#plugin-dialog').oncancel=event=>{event.preventDefault();closePluginEditor();};
$('#plugin-dialog').onclose=()=>{pluginEditorGeneration++;pluginEditor=null;selectedPlugin='';};
$('#plugin-function').onchange=()=>{
  flushPluginBuffer();pluginEditor.functionId=$('#plugin-function').value;
  $('#plugin-source').value=pluginEditor.functions[pluginEditor.functionId];$('#plugin-source').scrollTop=0;$('#plugin-line-numbers').scrollTop=0;renderPluginEditor();
};
$('#plugin-source').oninput=()=>{flushPluginBuffer();renderPluginEditor();};
$('#plugin-options').oninput=renderPluginEditor;
$('#plugin-source').onscroll=()=>{$('#plugin-line-numbers').scrollTop=$('#plugin-source').scrollTop;};
$('#plugin-source').onkeydown=event=>{
  if(event.key==='Tab'&&!event.shiftKey&&!event.target.readOnly){event.preventDefault();event.target.setRangeText('    ',event.target.selectionStart,event.target.selectionEnd,'end');event.target.dispatchEvent(new Event('input'));}
};
$('#plugin-dialog').addEventListener('keydown',event=>{if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='s'){event.preventDefault();if(!$('#save-plugin-source').disabled)$('#plugin-form').requestSubmit();}});
for(const name of ['code','options']) {
  const tab=$('#plugin-'+name+'-tab');tab.onclick=()=>pluginTab(name);
  tab.onkeydown=event=>{if(['ArrowLeft','ArrowRight','Home','End'].includes(event.key)){event.preventDefault();pluginTab(event.key==='Home'?'code':event.key==='End'?'options':name==='code'?'options':'code',true);}};
}
$('#reload-plugin-source').onclick=()=>{flushPluginBuffer();if(pluginDirty()&&!confirm('重新读取会丢弃未保存的修改，继续？'))return;action(()=>openPluginEditor(pluginEditor.name));};
$('#reset-plugin-source').onclick=()=>{$('#plugin-reset-confirm').classList.remove('hidden');$('#confirm-plugin-reset').focus();};
$('#cancel-plugin-reset').onclick=()=>{$('#plugin-reset-confirm').classList.add('hidden');$('#reset-plugin-source').focus();};
$('#confirm-plugin-reset').onclick=()=>action(()=>submitPluginSource(true));
$('#plugin-form').onsubmit=event=>{event.preventDefault();if(!$('#save-plugin-source').disabled)action(()=>submitPluginSource());};
$('#groups-form').onsubmit=e=>{e.preventDefault();const groups=lines(e.target.elements.groups.value);const data={groups,history_enabled:e.target.elements.history_enabled.checked};if(config&&Object.hasOwn(config,'group_names'))data.group_names=Object.fromEntries(groups.map(room=>[room,groupNameDraft.get(room)||'']));action(()=>save(data));};
$('#private-hours').oninput=()=>{privateDirty=true;};
$('#private-limit').oninput=()=>{privateDirty=true;};
$('#private-fields').oninput=event=>{
  privateDirty=true;
  if(!privateSelected)return;
  if(event.target.id==='private-name'){
    privateNameTouched.add(privateSelected);
    const title=event.target.value.trim()||privateSelected;
    $('#private-title').textContent=title;
    const label=document.querySelector(`[data-private-id="${CSS.escape(privateSelected)}"] strong`);
    if(label)label.textContent=title;
  }
  if(event.target.id==='private-voice'){
    const label=document.querySelector(`[data-private-id="${CSS.escape(privateSelected)}"] > small`);
    if(label)label.textContent=privateVoiceLabel(event.target.value);
  }
  if(event.target.id==='private-personality'){
    applyPersonalityVoice($('#private-voice-id'), $('#private-voice-library'), event.target.value);
    readPrivateEditor();
  }
  if(event.target.id==='private-voice-library'){
    const item=voiceLibraryEntries().find(entry=>entry.name===event.target.value);
    if(item)$('#private-voice-id').value=item.voice_id;
  }
  if(event.target.id==='private-voice-id') syncVoiceLibrarySelect($('#private-voice-library'), event.target.value.trim());
};
$('#private-search').oninput=()=>paintPrivatePicks();
$('#private-add').onclick=()=>{
  const id=$('#private-wxid').value.trim();
  if(!/^[A-Za-z0-9_.@-]{1,127}$/.test(id)||id.endsWith('@chatroom')||id==='filehelper'||id.startsWith('gh_')){
    toast('请输入个人微信 ID', true);return;
  }
  $('#private-wxid').value='';
  addPrivate(id);
};
$('#private-wxid').onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();$('#private-add').click();}};
$('#private-scan').onclick=()=>action(async()=>{
  const data=contactData?.contacts?contactData:await api('contacts');
  privatePickRows=data.contacts||[];
  readPrivateEditor();
  let filled=false;
  for (const id of privateOrder) {
    const person=privatePeople[id];
    if (!person || person.name || privateNameTouched.has(id)) continue;
    const nickname=String(privatePickRows.find(item=>item.wxid===id)?.nickname||'').trim();
    if (nickname) { person.name=nickname; filled=true; }
  }
  if (filled) { renderPrivateList(); fillPrivateEditor(); }
  paintPrivatePicks();
  if(!privatePickRows.length)toast('本地缓存中暂无好友');
});
$('#private-picks').onclick=event=>{
  const button=event.target.closest('[data-private-add]');
  if(!button)return;
  addPrivate(button.dataset.privateAdd);
};
$('#private-list').onclick=event=>{
  const button=event.target.closest('[data-private-id]');
  if(button)selectPrivate(button.dataset.privateId);
};
$('#private-remove').onclick=()=>{
  if(!privateSelected)return;
  const index=privateOrder.indexOf(privateSelected);
  if(index<0)return;
  privateOrder.splice(index,1);
  delete privatePeople[privateSelected];
  privateNameTouched.delete(privateSelected);
  privateSelected=privateOrder[index]||privateOrder[index-1]||'';
  privateDirty=true;
  renderPrivateList();
  fillPrivateEditor();
  paintPrivatePicks();
};
$('#private-chat-form').onsubmit=event=>{
  event.preventDefault();
  readPrivateEditor();
  const people={};
  for (const id of privateOrder) people[id]=privatePeople[id]||defaultPrivatePerson(id);
  action(async()=>{
    config=await api('private-chat',{contacts:[...privateOrder],people,context_hours:readPrivateNumber($('#private-hours').value,'上下文小时数'),context_limit:readPrivateNumber($('#private-limit').value,'上下文条数')});
    privateDirty=false;
    renderPrivateChat();
    toast('私聊配置已保存');
  });
};
$('#scope-form').onsubmit=e=>{e.preventDefault();action(()=>save({chat_allowlist:lines(e.target.elements.chat_allowlist.value)}));};
const profileKinds = ['llm', 'tts', 'decision', 'memory'];
let profileSelection = {llm:'', tts:'', decision:'', memory:''}, pendingProfile = null;
function profileList(name) {
  const saved = config?.model_profiles?.[name];
  if (saved?.length) return saved;
  const current = config?.[name] || {};
  const synthetic = {llm:'current-llm', tts:'current-tts', decision:'current-decision', memory:'current-memory'};
  return [{id: synthetic[name], name: '当前配置', ...current}];
}
function renderModelProfiles() {
  for (const name of profileKinds) {
    const form = $('#' + name + '-form');
    const select = form.querySelector('[data-profile-id]');
    const profiles = profileList(name);
    const active = config?.model_profiles?.active?.[name] || profiles[0]?.id || '';
    if (pendingProfile?.kind === name && pendingProfile.action === 'add') profileSelection[name] = profiles.at(-1)?.id || active;
    else if (!profiles.some(item => item.id === profileSelection[name])) profileSelection[name] = active;
    select.innerHTML = profiles.map(item => `<option value="${escape(item.id)}">${escape(item.name)}${item.id === active ? ' · 使用中' : ''}</option>`).join('');
    if (profileSelection[name]) select.value = profileSelection[name];
    showModelProfile(name);
  }
  pendingProfile = null;
}
function showModelProfile(name) {
  const form = $('#' + name + '-form');
  const id = form.querySelector('[data-profile-id]').value;
  profileSelection[name] = id;
  const chosen = profileList(name).find(item => item.id === id) || config?.[name] || {};
  fill(form, {...(name === 'llm' ? {json_mode:true, token_limit_parameter:'max_tokens', extra_body:{}} : {provider:'fish'}), ...chosen});
  form.elements.api_key.value = chosen.api_key || '';
  form.elements.clear_api_key.checked = false;
  $('.key-state', form).textContent = chosen.api_key_configured ? '已配置' : '尚未配置';
  if (name === 'llm') {
    const search = chosen.web_search || {};
    form.elements.web_search_enabled.checked = search.enabled === true;
    form.elements.web_search_provider.value = search.provider === 'doubao' ? 'doubao' : 'http';
    form.elements.web_search_base_url.value = search.base_url || '';
    form.elements.web_search_api_key.value = '';
    form.elements.web_search_timeout_seconds.value = search.timeout_seconds ?? 8;
    form.elements.web_search_count.value = search.count ?? 5;
    form.elements.clear_web_search_api_key.checked = false;
    $('.search-key-state', form).textContent = search.api_key_configured ? '已配置' : '留空则沿用模型密钥';
    const vision = chosen.vision || {};
    form.elements.vision_model.value = vision.model || '';
    form.elements.vision_base_url.value = vision.base_url || '';
    form.elements.vision_api_key.value = '';
    form.elements.clear_vision_api_key.checked = false;
    $('.vision-key-state', form).textContent = vision.api_key_configured ? '已配置' : '留空则沿用模型密钥';
  }
  if (name === 'decision') {
    const fallback = chosen.fallback || {};
    form.elements.fallback_speak.value = fallback.speak ?? 0.3;
    form.elements.fallback_voice.value = fallback.voice ?? 0.3;
  }
  if (name === 'memory') {
    const embedding = chosen.embedding || {};
    form.elements.embedding_base_url.value = embedding.base_url || '';
    form.elements.embedding_model.value = embedding.model || '';
    form.elements.embedding_timeout_seconds.value = embedding.timeout_seconds ?? 8;
    form.elements.embedding_api_key.value = '';
    form.elements.clear_embedding_api_key.checked = false;
    $('.embedding-key-state', form).textContent = embedding.api_key_configured ? '已配置' : '尚未配置';
  }
  if (name === 'tts') form.elements.sing_instructions.value = chosen.sing_instructions || '';
  form.querySelector('[data-profile-name]').value = chosen.name || '';
}
function readModelForm(form, name) {
  const values = {};
  for (const input of form.elements) {
    if (!input.name) continue;
    values[input.name] = input.type === 'checkbox' ? input.checked : input.type === 'number' ? Number(input.value) : input.value;
  }
  if (name === 'llm') {
    try { values.extra_body = JSON.parse(values.extra_body.trim() || '{}'); }
    catch { throw new Error('扩展参数的 JSON 格式有误，请检查逗号和引号'); }
    if (values.extra_body === null || Array.isArray(values.extra_body) || typeof values.extra_body !== 'object') throw new Error('扩展参数应为 JSON 对象，例如 {}');
    values.web_search = {
      enabled: values.web_search_enabled === true,
      provider: values.web_search_provider || 'http',
      base_url: String(values.web_search_base_url || '').trim(),
      api_key: values.web_search_api_key || '',
      timeout_seconds: values.web_search_timeout_seconds,
      count: values.web_search_count,
    };
    values.vision = {
      model: String(values.vision_model || '').trim(),
      base_url: String(values.vision_base_url || '').trim(),
      api_key: values.vision_api_key || '',
    };
    for (const key of ['web_search_enabled', 'web_search_provider', 'web_search_base_url', 'web_search_api_key', 'web_search_timeout_seconds', 'web_search_count',
      'vision_model', 'vision_base_url', 'vision_api_key']) delete values[key];
  }
  if (name === 'decision') {
    values.base_url = String(values.base_url || '').trim();
    values.model = String(values.model || '').trim();
    values.fallback = {speak: values.fallback_speak, voice: values.fallback_voice};
    delete values.fallback_speak;
    delete values.fallback_voice;
  }
  if (name === 'memory') {
    values.base_url = String(values.base_url || '').trim();
    values.model = String(values.model || '').trim();
    values.embedding = {
      base_url: String(values.embedding_base_url || '').trim(),
      model: String(values.embedding_model || '').trim(),
      api_key: values.embedding_api_key || '',
      timeout_seconds: values.embedding_timeout_seconds,
    };
    delete values.embedding_base_url;
    delete values.embedding_model;
    delete values.embedding_api_key;
    delete values.embedding_timeout_seconds;
  }
  return values;
}
async function testModel(name) {
  const form = $('#' + name + '-form');
  const status = form.querySelector('[data-test-status]');
  const button = form.querySelector('[data-model-test]');
  let values;
  try { values = readModelForm(form, name); }
  catch (error) { status.textContent = error.message; status.classList.add('is-error'); return; }
  button.disabled = true;
  status.classList.remove('is-error');
  status.textContent = '正在测试…';
  try {
    const result = await api('model-test', {kind: name, ...values});
    status.textContent = result.message || (result.ok ? '已连通' : '连接失败');
    status.classList.toggle('is-error', result.ok === false);
  } catch (error) {
    status.textContent = error.message;
    status.classList.add('is-error');
  } finally { button.disabled = false; }
}
function profileRequest(form, action) {
  return {action, id: form.querySelector('[data-profile-id]').value, name: form.querySelector('[data-profile-name]').value.trim()};
}
for (const name of profileKinds) {
  const form = $('#'+name+'-form');
  form.onsubmit = event => {
    event.preventDefault();
    action(() => save({[name]: readModelForm(form, name), [name + '_profile']: profileRequest(form, 'save')}));
  };
  form.querySelector('[data-profile-id]').onchange = () => showModelProfile(name);
  const testButton = form.querySelector('[data-model-test]');
  if (testButton) testButton.onclick = () => testModel(name);
  form.querySelector('[data-profile-add]').onclick = () => action(async () => {
    pendingProfile = {kind: name, action: 'add'};
    try { await save({[name]: readModelForm(form, name), [name + '_profile']: profileRequest(form, 'add')}); }
    catch (error) { pendingProfile = null; throw error; }
  });
  form.querySelector('[data-profile-use]').onclick = () => action(() => save({[name]: readModelForm(form, name), [name + '_profile']: profileRequest(form, 'use')}));
  form.querySelector('[data-profile-delete]').onclick = () => {
    if (!confirm('删除这份配置？如果它正在使用，会改成剩下的第一份。')) return;
    action(() => save({[name + '_profile']: profileRequest(form, 'delete')}));
  };
}
$('#tts-form').elements.provider.onchange = event => {
  const form = event.target.form;
  const model = form.elements.model;
  const base = form.elements.base_url;
  const provider = event.target.value;
  const foreign = value => !value || value.includes('fish.audio') || value.includes('breeze.blue') || value.includes('openspeech.bytedance.com');
  if (provider === 'breeze') {
    if (!model.value.startsWith('breeze-')) model.value = 'breeze-tts-2';
    if (foreign(base.value)) base.value = 'https://api.breeze.blue';
  } else if (provider === 'doubao') {
    if (!model.value.startsWith('seed-tts-')) model.value = 'seed-tts-2.0';
    if (foreign(base.value)) base.value = 'https://openspeech.bytedance.com';
  } else if (model.value.startsWith('breeze-') || model.value.startsWith('seed-tts-')) {
    model.value = 's2.1-pro-free';
    if (foreign(base.value)) base.value = 'https://api.fish.audio';
  }
};
$('#delay-form').onsubmit=e=>{e.preventDefault();const f=e.target.elements;action(()=>save({text_send_delay:{enabled:f.enabled.checked,characters_per_group:Number(f.characters_per_group.value),min_seconds:Number(f.min_seconds.value),max_seconds:Number(f.max_seconds.value)}}));};
$('#phrase-form [data-model-test]').onclick = () => testModel('phrase');
$('#phrase-form').onsubmit = event => {
  event.preventDefault();
  const form = event.target.elements;
  action(() => save({phrase: {
    enabled: form.enabled.checked,
    base_url: form.base_url.value.trim(),
    model: form.model.value.trim(),
    api_key: form.api_key.value,
    clear_api_key: form.clear_api_key.checked,
    timeout_seconds: Number(form.timeout_seconds.value)
  }}));
};
$('#discover-chats').onclick=()=>action(async()=>{
  const {chats}=await api('chats');discoveredGroups=chats.filter(c=>c.is_group||c.chat_id?.endsWith('@chatroom'));
  renderDiscoveredGroups();
});
$('#discovered-chats').onclick=e=>{const button=e.target.closest('[data-room]');if(!button)return;const room=button.dataset.room;const field=$('#groups-form').elements.groups;field.value=[...new Set([...lines(field.value),room])].join('\n');if(!groupNameDraft.get(room)){const known=config?.group_names?.[room]||discoveredName(room);if(known)groupNameDraft.set(room,known);}renderGroupNames();toast('已填入，停止机器人后保存群聊配置');};

const roleLabels = {owner:'群主', admin:'群管理员', member:'普通群友', unknown:'身份未知'};
function sendFeedback(text, error=false) {
  $('#send-status').textContent=text;$('#send-status').classList.toggle('error',error);
}
function renderSendState() {
  const ready=serviceAvailable&&!!state?.connected&&!busy;
  $('#refresh-send-chats').disabled=!ready||sendLoading||!!pendingSend;
  $('#refresh-send-members').disabled=!ready||sendLoading||!!pendingSend||!$('#send-chat').value.endsWith('@chatroom');
  $('#send-chat').disabled=!ready||sendLoading||!!pendingSend;
  $('#send-content').disabled=!ready||!!pendingSend;
  $('#send-text').disabled=!ready||sendLoading||!!pendingSend||!sendSession||!$('#send-chat').value||!$('#send-content').value.trim();
  $('#send-text').textContent=pendingSend?'发送中…':'发送';
  $('#friend-add-room').disabled=!ready||sendLoading||!!pendingSend;$('#friend-add-wxid').disabled=!ready||!!pendingSend;$('#friend-add-message').disabled=!ready||!!pendingSend;
  $('#friend-add-submit').disabled=!ready||sendLoading||!!pendingSend||!sendSession||!$('#friend-add-wxid').value.trim()||!$('#friend-add-message').value.trim();
  $('#friend-add-submit').textContent=pendingSend?.kind==='friend'?'发送中…':'发送好友申请';
  $('#mention-count').textContent=`已选 ${mentionSelection.size} / 8`;
  $('#send-members').querySelectorAll('input').forEach(node=>node.disabled=!ready||!!pendingSend);
}
function renderSendMembers() {
  const query=$('#member-search').value.trim().toLowerCase();
  const rows=sendMembers.filter(row=>[row.nickname,row.wxid,roleLabels[row.role]||roleLabels.unknown].some(value=>String(value||'').toLowerCase().includes(query)));
  $('#send-members').innerHTML=rows.map(row=>`<tr><td><label class="member-choice"><input type="checkbox" data-mention="${escape(row.wxid)}" ${mentionSelection.has(row.wxid)?'checked':''} aria-label="艾特 ${escape(row.nickname||row.wxid)}"></label></td><td><span class="message-sender">${escape(row.nickname||row.wxid)}</span><span class="message-id">${escape(row.wxid)}</span></td><td class="member-role">${escape(roleLabels[row.role]||roleLabels.unknown)}</td></tr>`).join('')||'<tr><td colspan="3" class="table-empty">'+(query?'没有匹配的成员。':'暂无可用的成员，请在微信打开该群后刷新。')+'</td></tr>';
  renderSendState();
}
function resetComposer() {
  sendGeneration++;sendMembers=[];mentionSelection.clear();sendSession='';sendLoading=false;pendingSend=null;
  sendChatsAttempted=false;
  $('#send-chat').innerHTML='<option value="">选择会话</option>';$('#send-content').value='';$('#member-search').value='';
  $('#friend-add-room').innerHTML='<option value="">自动匹配共同群聊</option>';$('#friend-add-wxid').value='';$('#friend-add-message').value='';$('#friend-add-status').textContent='支持添加共同群里的成员。';
  $('#send-group').classList.add('hidden');sendFeedback('');renderSendMembers();
}
async function loadSendChats() {
  const requested=robot,generation=++sendGeneration;
  let loaded=false;
  sendChatsAttempted=true;
  sendLoading=true;sendSession='';sendFeedback('正在读取会话…');renderSendState();
  try {
    const [{chats},connection,settings]=await Promise.all([api('chats',undefined,requested),api('send-connection',undefined,requested),api('config',undefined,requested)]);
    if(requested!==robot||generation!==sendGeneration)return;
    const previous=$('#send-chat').value, rows=[...chats];
    const known=new Set(rows.map(row=>row.chat_id));
    for(const room of settings.groups||[])if(!known.has(room)){rows.push({chat_id:room,is_group:true});known.add(room);}
    if(!rows.some(row=>row.chat_id==='filehelper'))rows.unshift({chat_id:'filehelper',name:'文件传输助手'});
    $('#send-chat').innerHTML='<option value="">选择会话</option>'+rows.map(row=>{const name=settings.group_names?.[row.chat_id]||row.name||'';return `<option value="${escape(row.chat_id)}">${escape(name||row.chat_id)}${name?' · '+escape(row.chat_id):''}</option>`;}).join('');
    if(rows.some(row=>row.chat_id===previous))$('#send-chat').value=previous;
    const previousRoom=$('#friend-add-room').value,groups=rows.filter(row=>row.is_group||row.chat_id?.endsWith('@chatroom'));
    $('#friend-add-room').innerHTML='<option value="">自动匹配共同群聊</option>'+groups.map(row=>{const name=settings.group_names?.[row.chat_id]||row.name||'';return `<option value="${escape(row.chat_id)}">${escape(name||row.chat_id)}${name?' · '+escape(row.chat_id):''}</option>`;}).join('');
    if(groups.some(row=>row.chat_id===previousRoom))$('#friend-add-room').value=previousRoom;
    sendSession=connection.session_id;sendFeedback('');loaded=true;
  } catch(error) {if(requested===robot&&generation===sendGeneration)sendFeedback(error.message,true);}
  finally {if(requested===robot&&generation===sendGeneration){sendLoading=false;renderSendState();}}
  if(loaded&&requested===robot&&generation===sendGeneration)await selectSendChat();
}
async function selectSendChat() {
  const room=$('#send-chat').value,requested=robot,generation=++sendGeneration;
  sendMembers=[];mentionSelection.clear();$('#member-search').value='';
  $('#send-group').classList.toggle('hidden',!room.endsWith('@chatroom'));renderSendMembers();
  if(!room){renderSendState();return;}
  sendSession='';sendLoading=true;sendFeedback('正在读取…');renderSendState();
  try {
    const connection=await api('send-connection',undefined,requested);
    if(requested!==robot||generation!==sendGeneration)return;
    if(room.endsWith('@chatroom')) {
      try {
        const data=await api('group-members?room='+encodeURIComponent(room),undefined,requested);
        if(requested!==robot||generation!==sendGeneration)return;
        if(data.session_id!==connection.session_id)throw new Error('微信连接已变化，请刷新会话');
        sendMembers=data.members||[];
      } catch(error) {
        if(requested!==robot||generation!==sendGeneration)return;
        if(error.status!==409||error.message!=='群成员缓存尚未就绪，请在微信打开该群后重试')throw error;
        sendSession=connection.session_id;sendFeedback('群成员尚未加载，可发送文字；在微信打开群聊后刷新成员。');renderSendMembers();return;
      }
    }
    sendSession=connection.session_id;sendFeedback('');renderSendMembers();
  } catch(error) {if(requested===robot&&generation===sendGeneration)sendFeedback(error.message,true);}
  finally {if(requested===robot&&generation===sendGeneration){sendLoading=false;renderSendState();}}
}
$('#refresh-send-chats').onclick=loadSendChats;
$('#send-chat').onchange=selectSendChat;$('#refresh-send-members').onclick=selectSendChat;
$('#member-search').oninput=renderSendMembers;$('#send-content').oninput=renderSendState;
$('#send-members').onchange=event=>{
  const node=event.target;if(!node.matches('[data-mention]'))return;
  if(node.checked&&mentionSelection.size>=8){node.checked=false;sendFeedback('每条消息最多艾特 8 人',true);return;}
  if(node.checked)mentionSelection.add(node.dataset.mention);else mentionSelection.delete(node.dataset.mention);
  sendFeedback('');renderSendState();
};
async function pollSendStatus() {
  const job=pendingSend;if(!job||sendPolling)return;
  sendPolling=true;
  try {
    const result=await api('send-status?id='+encodeURIComponent(job.id),undefined,job.robot);
    if(pendingSend!==job||job.robot!==robot)return;
    if(result.status==='sending')return;
    pendingSend=null;
    if(job.kind==='friend'){if(result.status==='sent'){$('#friend-add-wxid').value='';$('#friend-add-status').textContent='申请已发送，等待对方处理。';}else $('#friend-add-status').textContent=result.error||'申请未确认，请先核对微信。';}
    else if(result.status==='sent'){$('#send-content').value='';sendFeedback('已发送');}
    else sendFeedback(result.error||'发送未完成，请核对微信后再重发',true);
    renderSendState();
  } catch(error) {if(pendingSend===job){if(job.kind==='friend')$('#friend-add-status').textContent='结果暂不确定，请先核对微信；不会自动重发。';else sendFeedback('暂时无法查询发送结果，请先核对微信。不会自动重发。',true);}}
  finally {sendPolling=false;}
}
$('#send-form').onsubmit=async event=>{
  event.preventDefault();if($('#send-text').disabled||pendingSend)return;
  const requested=robot,job={id:crypto.randomUUID(),robot:requested};pendingSend=job;
  const body={request_id:job.id,session_id:sendSession,chat_id:$('#send-chat').value,content:$('#send-content').value,at_list:[...mentionSelection]};
  sendFeedback('正在发送…');renderSendState();
  try {
    await api('send-text',body,requested);
    if(pendingSend===job)await pollSendStatus();
  } catch(error) {
    if(pendingSend!==job)return;
    if(error.status){pendingSend=null;sendFeedback(error.message,true);}
    else sendFeedback('发送结果暂不确定，请先核对微信。不会自动重发。',true);
    renderSendState();
  }
};
for(const id of ['friend-add-room','friend-add-wxid','friend-add-message'])$('#'+id).addEventListener('input',renderSendState);
$('#friend-add-form').onsubmit=async event=>{
  event.preventDefault();if($('#friend-add-submit').disabled||pendingSend)return;
  const requested=robot,job={id:crypto.randomUUID(),robot:requested,kind:'friend'};pendingSend=job;
  const body={request_id:job.id,session_id:sendSession,room:$('#friend-add-room').value,wxid:$('#friend-add-wxid').value.trim(),message:$('#friend-add-message').value};
  $('#friend-add-status').textContent='正在发送申请…';renderSendState();
  try {await api('friend-request-send',body,requested);if(pendingSend===job)await pollSendStatus();}
  catch(error){if(pendingSend!==job)return;if(error.status){pendingSend=null;$('#friend-add-status').textContent=error.message;}else $('#friend-add-status').textContent='结果暂不确定，请先核对微信；不会自动重发。';renderSendState();}
};
setInterval(pollSendStatus,1500);
function renderMessages() {
  const query=$('#message-search').value.trim().toLowerCase();
  const rows=messages.filter(row=>!query||[row.chat_id,row.sender_id,row.sender_name,row.content,row.forwarded_by,row.forwarded_by_id,row.source_time,row.message_id,roleLabels[row.sender_role],row.recalled?'已撤回':''].some(value=>String(value||'').toLowerCase().includes(query)));
  $('#message-count').textContent=(query?rows.length+' / '+messages.length:messages.length)+' 条';
  $('#message-error').textContent=messageError;$('#message-error').classList.toggle('hidden',!messageError);
  const signature=JSON.stringify([robot,query,rows,rows.length?null:state?.state]);
  if(signature===messageSignature)return;
  messageSignature=signature;
  const scroll=$('#message-scroll'),previousTop=scroll.scrollTop;
  $('#message-list').innerHTML=rows.map(row=>`<tr><td class="message-time" title="${escape(row.date+' '+row.time)}">${escape(row.time)}</td><td><span class="message-context">${row.is_group?'群聊':'私聊'}</span><span class="message-id">${escape(row.chat_id)}</span></td><td><span class="message-sender">${escape(row.sender_name||row.sender_id||(row.forwarded?'原作者未提供':'未知发送者'))}</span>${row.sender_id?`<span class="message-id">${escape(row.sender_id)}</span>`:''}${row.is_group&&!row.forwarded&&row.sender_role&&row.sender_role!=='unknown'?`<span class="message-context">${escape(roleLabels[row.sender_role]||'')}</span>`:''}${row.forwarded?`<span class="message-context">由 ${escape(row.forwarded_by||'未知用户')} 转发</span>`:''}${row.direction==='outgoing'?'<span class="message-context">发出</span>':''}</td><td class="message-content">${row.forwarded?`<span class="message-context">转发记录 ${escape(row.forwarded_index)}${row.source_time?' · '+escape(row.source_time):''}</span>`:''}${row.recalled?`<span class="message-recalled" title="${escape(row.recall_notice||'')}">已撤回</span>`:''}${escape(row.content)}</td></tr>`).join('')||`<tr><td colspan="4" class="table-empty">${query?'没有匹配的消息。':state&&activeStates.includes(state.state)?'等待新消息…':'暂无消息。'}</td></tr>`;
  scroll.scrollTop=messagePaused?previousTop:scroll.scrollHeight;
}
$('#message-search').oninput=renderMessages;
$('#pause-messages').onclick=()=>{messagePaused=!messagePaused;$('#pause-messages').textContent=messagePaused?'继续滚动':'暂停滚动';if(!messagePaused)$('#message-scroll').scrollTop=$('#message-scroll').scrollHeight;};
$('#clear-messages').onclick=()=>{messages=[];renderMessages();};
async function pollMessages(requested,generation) {
  try {
    let tail=await api('messages?after='+messageCursor,undefined,requested);
    if(requested!==robot||generation!==messageGeneration)return;
    if(messageStream&&messageStream!==tail.stream_id&&!tail.reset) {
      tail=await api('messages?after=0',undefined,requested);
      if(requested!==robot||generation!==messageGeneration)return;
    }
    if((messageStream&&messageStream!==tail.stream_id)||tail.reset)messages=[];
    messageStream=tail.stream_id;messageCursor=tail.cursor;messageError='';
    const updated=new Map(tail.rows.map(row=>[row.id,row]));
    messages=messages.map(row=>{const next=updated.get(row.id);updated.delete(row.id);return next||row;});
    messages=[...messages,...updated.values()].slice(-1000);
    renderMessages();
  } catch(error) {
    if(requested!==robot||generation!==messageGeneration)return;
    messageError=error.status===404?'消息监控尚未加载，请重启管理台后刷新。':'消息读取失败，请稍后重试。';
    renderMessages();
  }
}
function renderLogs(){
  const level=$('#log-level').value;const allowed=level==='WARNING'?['WARNING','ERROR','CRITICAL']:['ERROR','CRITICAL'];
  const rows=logs.filter(r=>level==='ALL'||allowed.includes(r.level));const view=$('#log-list');const previousTop=view.scrollTop;
  view.innerHTML=rows.map(r=>`<div class="log-row" data-level="${escape(r.level)}"><span class="log-time">${escape(r.time)}</span><span class="log-level">${escape(r.level)}</span><span class="log-message">[${escape(r.logger)}] ${escape(r.message)}</span><button type="button" class="log-copy" aria-label="复制这条日志" title="复制"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg></button></div>`).join('')||'<div class="log-empty">暂无符合条件的日志。</div>';
  $('#log-count').textContent=rows.length+' 条';view.scrollTop=paused?previousTop:view.scrollHeight;
}
$('#log-list').addEventListener('click', async event => {
  const button = event.target.closest('.log-copy');
  if (!button) return;
  const row = button.closest('.log-row');
  const text = ['.log-time', '.log-level', '.log-message'].map(selector => row.querySelector(selector).textContent).join(' ');
  try {
    await copyText(text);
    toast('已复制这条日志');
  } catch {
    toast('复制失败，请手动选择文本', true);
  }
});
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {}
  // 剪贴板接口不可用时，用临时文本框复制。
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.left = '-9999px';
  document.body.appendChild(area);
  area.select();
  const copied = document.execCommand('copy');
  area.remove();
  if (!copied) throw new Error('复制失败');
}
$('#pause-logs').onclick=()=>{paused=!paused;$('#pause-logs').textContent=paused?'继续滚动':'暂停滚动';};
$('#scroll-logs').onclick=()=>{$('#log-list').scrollTop=$('#log-list').scrollHeight;};
$('#clear-logs').onclick=()=>{logs=[];renderLogs();};$('#log-level').onchange=renderLogs;
function contactConnectionIdentity() {
  return JSON.stringify([robot,state?.account,state?.pid,state?.started_at]);
}
function resetContacts(message='') {
  contactGeneration++;contactData=null;contactLoading=false;contactError=message;contactIdentity='';contactDetail='';contactPage=0;contactSignature='';
  $('#contact-search').value='';$('#contact-tag').innerHTML='<option value="">全部标签</option>';
  renderContacts();
}
function contactTagText(row) {
  return row.tags_status==='ready'?(row.tags?.length?row.tags.join('、'):'无标签'):'暂不可读取';
}
function renderContactDetails(row,index) {
  const fields=[['微信 ID',row.wxid,true],['微信号',row.alias,true],['昵称',row.nickname],['备注',row.remark],['描述',row.description],['性别',{male:'男',female:'女'}[row.sex]],['国家或地区',row.country],['省份',row.province],['城市',row.city],['个性签名',row.signature],['好友标签',contactTagText(row)]];
  return `<tr class="contact-detail"><td colspan="4"><dl id="contact-detail-${index}" class="contact-details" aria-label="${escape(row.remark||row.nickname||row.wxid)} 的资料">${fields.filter(([,value])=>value).map(([label,value,mono])=>`<div><dt>${label}</dt><dd${mono?' class="contact-id"':''}>${escape(value)}</dd></div>`).join('')}</dl></td></tr>`;
}
function renderContacts() {
  if(contactIdentity&&(!serviceAvailable||!state?.connected||contactIdentity!==contactConnectionIdentity())) {
    resetContacts(serviceAvailable&&state?.connected?'微信连接已变化，请重新扫描。':'当前账号已断开，连接后请重新扫描。');return;
  }
  const ready=serviceAvailable&&!!state?.connected;
  $('#scan-contacts').disabled=!ready||busy||contactLoading;
  $('#scan-contacts').textContent=contactLoading?'正在扫描…':'扫描联系人';
  $('#contact-search').disabled=!ready||!contactData||contactLoading;
  $('#contact-tag').disabled=!ready||!contactData||contactLoading;
  const query=$('#contact-search').value.trim().toLowerCase(),tag=$('#contact-tag').value;
  const all=contactData?.contacts||[];
  const rows=all.filter(row=>(!query||[row.wxid,row.alias,row.nickname,row.remark,...(row.tags||[])].some(value=>String(value||'').toLowerCase().includes(query)))&&(!tag||(tag==='__untagged'?row.tags_status==='ready'&&!row.tag_ids?.length&&!row.tags?.length:tag==='__unavailable'?row.tags_status!=='ready':row.tag_ids?.includes(tag))));
  const pageCount=Math.max(1,Math.ceil(rows.length/contactPageSize));contactPage=Math.min(contactPage,pageCount-1);
  $('#contact-count').textContent=contactData?((query||tag?rows.length+' / ':'')+all.length+' 位'):'';
  let status=!serviceAvailable?'管理服务连接中断，恢复后请重新扫描。':!state?'正在读取账号状态…':!ready?'当前账号未连接，请先启动机器人。':contactLoading?'正在扫描当前账号的联系人…':contactError;
  if(!status&&contactData) {
    const date=new Date(contactData.scanned_at),time=Number.isNaN(date.getTime())?'本次':date.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'});
    status=time+' 扫描 · 微信本地缓存'+(contactData.complete?'':' · 名单可能尚未同步完整');
  }
  const statusText=status||'点击“扫描联系人”读取当前账号的好友。';
  if($('#contact-status').textContent!==statusText)$('#contact-status').textContent=statusText;
  $('#contact-status').classList.toggle('error',!!contactError&&ready);
  $('#contact-pagination').classList.toggle('hidden',!contactData||rows.length<=contactPageSize);
  $('#contact-page').textContent=`第 ${contactPage+1} / ${pageCount} 页`;
  $('#contact-previous').disabled=contactPage===0||contactLoading;
  $('#contact-next').disabled=contactPage>=pageCount-1||contactLoading;
  const signature=JSON.stringify([contactGeneration,contactLoading,ready,query,tag,contactPage,contactDetail,contactError]);
  if(signature===contactSignature)return;
  contactSignature=signature;
  const focusId=document.activeElement?.dataset.contact;
  const empty=contactLoading?'正在读取联系人…':!ready?'连接后点击“扫描联系人”。':contactError?'未显示联系人，请重新扫描。':!contactData?'尚未扫描联系人。':query||tag?'没有匹配的联系人。':'本地缓存中暂无好友，请在微信打开通讯录后重新扫描。';
  $('#contact-list').innerHTML=rows.slice(contactPage*contactPageSize,(contactPage+1)*contactPageSize).map(row=>{
    const index=all.indexOf(row),expanded=contactDetail===row.wxid;
    return `<tr class="contact-row${expanded?' selected':''}"><td><span class="contact-name">${escape(row.remark||row.nickname||row.wxid)}</span>${row.remark&&row.nickname&&row.remark!==row.nickname?`<span class="contact-nickname">${escape(row.nickname)}</span>`:''}<span class="contact-id">${escape(row.wxid)}</span></td><td class="contact-alias"><span class="sr-only">微信号：</span>${escape(row.alias||'未提供')}</td><td class="contact-tags"><span class="sr-only">好友标签：</span>${escape(contactTagText(row))}</td><td class="contact-action"><button type="button" class="text-button small" data-contact="${escape(row.wxid)}" aria-expanded="${expanded}"${expanded?` aria-controls="contact-detail-${index}"`:''} aria-label="${expanded?'收起':'查看'} ${escape(row.remark||row.nickname||row.wxid)} 的资料">${expanded?'收起':'详情'}</button></td></tr>`+(expanded?renderContactDetails(row,index):'');
  }).join('')||`<tr><td colspan="4" class="table-empty">${empty}</td></tr>`;
  if(focusId)[...$('#contact-list').querySelectorAll('[data-contact]')].find(node=>node.dataset.contact===focusId)?.focus({preventScroll:true});
}
async function scanContacts() {
  if($('#scan-contacts').disabled)return;
  resetContacts();
  const requested=robot,generation=contactGeneration;
  contactIdentity=contactConnectionIdentity();contactLoading=true;renderContacts();
  try {
    const connection=await api('send-connection',undefined,requested);
    if(requested!==robot||generation!==contactGeneration)return;
    const data=await api('contacts',undefined,requested);
    if(requested!==robot||generation!==contactGeneration)return;
    if(!connection.session_id||data.session_id!==connection.session_id||state?.account&&data.account!==state.account)throw new Error('微信连接已变化，请重新扫描');
    if(!Array.isArray(data.contacts)||!Array.isArray(data.tags))throw new Error('联系人返回格式不正确，请更新管理台');
    data.contacts.sort((a,b)=>String(a.remark||a.nickname||a.wxid).localeCompare(String(b.remark||b.nickname||b.wxid),'zh-CN'));
    contactData=data;
    $('#contact-tag').innerHTML='<option value="">全部标签</option>'+data.tags.map(tag=>`<option value="${escape(tag.id)}">${escape(tag.name)}</option>`).join('')+(data.contacts.some(row=>row.tags_status==='ready'&&!row.tag_ids?.length&&!row.tags?.length)?'<option value="__untagged">无标签</option>':'')+(data.contacts.some(row=>row.tags_status!=='ready')?'<option value="__unavailable">标签暂不可读取</option>':'');
  } catch(error) {
    if(requested===robot&&generation===contactGeneration)contactError=error.status===404?'联系人接口尚未加载，请重新打开管理台。':error.message||'扫描失败，请重试。';
  } finally {
    if(requested===robot&&generation===contactGeneration){contactLoading=false;renderContacts();}
  }
}
async function validateContactSession(requested,generation) {
  if(!contactData||contactLoading||!state?.connected)return;
  const session=contactData.session_id,scannedGeneration=contactGeneration;
  try {
    const connection=await api('send-connection',undefined,requested);
    if(requested!==robot||generation!==messageGeneration||scannedGeneration!==contactGeneration)return;
    if(connection.session_id!==session)resetContacts('微信连接已变化，请重新扫描。');
  } catch {
    if(requested===robot&&generation===messageGeneration&&scannedGeneration===contactGeneration)resetContacts('无法确认微信连接，请重新扫描。');
  }
}
$('#scan-contacts').onclick=scanContacts;
$('#contact-search').oninput=()=>{contactPage=0;contactDetail='';renderContacts();};
$('#contact-tag').onchange=()=>{contactPage=0;contactDetail='';renderContacts();};
$('#contact-list').onclick=event=>{const button=event.target.closest('[data-contact]');if(!button)return;contactDetail=contactDetail===button.dataset.contact?'':button.dataset.contact;renderContacts();};
for(const [id,direction] of [['previous',-1],['next',1]])$('#contact-'+id).onclick=()=>{contactPage+=direction;contactDetail='';renderContacts();$('#contact-list').closest('table').scrollIntoView({block:'start'});};
function serviceDisconnected() {
  serviceAvailable=false;
  resetContacts('管理服务连接中断，恢复后请重新扫描。');
  $('#service-banner').textContent='连接中断，状态待更新。服务重启后请刷新页面。';
  $('#service-banner').classList.remove('hidden'); renderState();
}
async function poll(){
  if(pollBusy)return;pollBusy=true;
  const requested=robot,generation=messageGeneration;
  try{
    const [next,tail]=await Promise.all([api('state'),api('logs?after='+logCursor)]);
    if(requested!==robot||generation!==messageGeneration)return;
    state=next;serviceAvailable=true;
    if(!next.connected)sendChatsAttempted=false;
    $('#service-banner').classList.add('hidden');renderState();
    if(next.connected && location.hash==='#groups' && !sendChatsAttempted && !sendLoading)loadSendChats();
    if(location.hash==='#tasks' && Date.now()-taskLastFetch>5000)loadTasks();
    if(tail.cursor<logCursor)logs=[];logCursor=tail.cursor;
    if(tail.rows.length){logs=[...logs,...tail.rows].slice(-1000);renderLogs();}
    await pollMessages(requested,generation);
    await validateContactSession(requested,generation);
    if(requested!==robot||generation!==messageGeneration)return;
    if(Date.now()-lastRobotFetch>4000){lastRobotFetch=Date.now();await loadRobots();}
    if(Date.now()-lastAccountFetch>10000)await loadAccounts(true);
  }catch(error){serviceDisconnected();}
  finally{pollBusy=false;}
}
function taskKind() {
  const daily=$('#task-form').elements.kind.value==='daily';
  $('#task-interval-label').classList.toggle('hidden',daily);
  $('#task-time-label').classList.toggle('hidden',!daily);
  $('#task-form').elements.interval_minutes.required=!daily;
  $('#task-form').elements.daily_time.required=daily;
}
function resetTaskForm() {
  const f=$('#task-form');f.reset();f.elements.id.value='';
  if(taskActions.length)f.elements.action_id.value='builtin.send_text';
  $('#task-form-heading').textContent='新建任务';$('#task-cancel').classList.add('hidden');taskKind();renderTaskFields();
}
function renderTaskFields(values={}) {
  const id=$('#task-action').value, action=taskActions.find(item=>item.id===id);
  $('#task-parameters').innerHTML=(action?.fields||[]).map(field=>{
    const name=escape(field.name), label=escape(field.label), required=field.required?'required':'';
    if(field.type==='boolean')return `<label class="inline"><input type="checkbox" data-task-field="${name}" ${values[field.name]?'checked':''}>${label}</label>`;
    if(field.type==='textarea')return `<label>${label}<textarea data-task-field="${name}" rows="3" ${required}>${escape(values[field.name]??'')}</textarea></label>`;
    const kind=field.type==='integer'?'number':'text';
    return `<label>${label}<input type="${kind}" ${field.type==='chat'?'list="task-chat-options" spellcheck="false"':''} data-task-field="${name}" value="${escape(values[field.name]??'')}" ${required}></label>`;
  }).join('');
}
function renderTaskActions() {
  const signature=JSON.stringify(taskActions);if(signature===taskActionSignature)return;
  taskActionSignature=signature;const select=$('#task-action'),previous=select.value;
  const values=Object.fromEntries([...$('#task-parameters').querySelectorAll('[data-task-field]')].map(node=>[node.dataset.taskField,node.type==='checkbox'?node.checked:node.value]));
  select.innerHTML=taskActions.map(item=>`<option value="${escape(item.id)}">${escape(item.label)}${item.plugin?' · '+escape(pluginNames[item.plugin]?.[0]||item.plugin):''}</option>`).join('');
  if(previous&&$('#task-form').elements.id.value&&!taskActions.some(item=>item.id===previous))select.insertAdjacentHTML('beforeend',`<option value="${escape(previous)}" disabled>原动作已不可用</option>`);
  select.value=[...select.options].some(item=>item.value===previous)?previous:'builtin.send_text';
  renderTaskFields(select.value===previous?values:{});
}
function taskTime(timestamp) { return timestamp ? new Date(timestamp*1000).toLocaleString('zh-CN',{hour12:false}) : '—'; }
function renderTasks() {
  const signature=JSON.stringify([taskRows,taskActions,serviceAvailable]);if(signature===taskSignature)return;taskSignature=signature;
  $('#task-list').innerHTML=taskRows.map(row=>{const id=row.action_id||'builtin.send_text', action=taskActions.find(item=>item.id===id), target=row.params?.chat_id||row.chat_id||'';return `<tr><td><span class="robot-name">${escape(row.name)}</span><span class="account-id">${escape(action?.label||'动作已不可用')}${target?' · '+escape(target):''}</span></td><td>${row.kind==='daily'?'每天 '+escape(row.daily_time):'每 '+escape(row.interval_seconds/60)+' 分钟'}<span class="account-id">${row.enabled?'下次 '+escape(taskTime(row.next_run)):'已暂停'}</span></td><td>${row.enabled?'已启用':'已停用'}<span class="account-id">${escape(row.last_status||'尚未执行')}${row.last_time?' · '+escape(taskTime(row.last_time)):''}</span></td><td><div class="plugin-actions"><button class="secondary small" type="button" data-task="${escape(row.id)}" data-task-action="edit">编辑</button><button class="text-button small" type="button" data-task="${escape(row.id)}" data-task-action="toggle">${row.enabled?'停用':'启用'}</button><button class="text-button small danger-text" type="button" data-task="${escape(row.id)}" data-task-action="delete">删除</button></div></td></tr>`;}).join('')||'<tr><td colspan="4" class="table-empty">暂无任务。</td></tr>';
}
async function loadTasks() {
  if(taskLoading||!serviceAvailable)return;
  taskLoading=true;taskLastFetch=Date.now();const requested=robot, generation=taskGeneration;
  try {
    const [data,types]=await Promise.all([api('scheduled-tasks',undefined,requested),api('scheduled-actions',undefined,requested)]);
    if(requested!==robot||generation!==taskGeneration)return;
    taskRows=data.tasks;taskActions=types.actions;$('#task-status').textContent='';renderTaskActions();renderTasks();
    const chats=await api('chats',undefined,requested).catch(()=>({chats:[]}));
    if(requested!==robot||generation!==taskGeneration)return;
    const options=[{chat_id:'filehelper',name:'文件传输助手'},...(chats.chats||[]),...(config?.groups||[]).map(chat_id=>({chat_id}))];
    const unique=[...new Map(options.map(row=>[row.chat_id,row])).values()];
    $('#task-chat-options').innerHTML=unique.map(row=>`<option value="${escape(row.chat_id)}">${escape(config?.group_names?.[row.chat_id]||row.name||row.chat_id)}</option>`).join('');
  } catch(error) {if(requested===robot&&generation===taskGeneration)$('#task-status').textContent=error.message;}
  finally {taskLoading=false;}
}
$('#task-form').elements.kind.onchange=taskKind;
$('#task-action').onchange=()=>renderTaskFields();
$('#task-cancel').onclick=resetTaskForm;
$('#task-refresh').onclick=loadTasks;
$('#task-form').onsubmit=event=>{
  event.preventDefault();const f=event.target.elements;
  const selected=taskActions.find(item=>item.id===f.action_id.value);if(!selected){toast('请选择有效的任务类型',true);return;}
  const params={};for(const field of selected.fields){const node=$(`[data-task-field="${field.name}"]`);params[field.name]=field.type==='boolean'?node.checked:field.type==='integer'&&node.value!==''?Number(node.value):node.value;}
  const payload={id:f.id.value||undefined,name:f.name.value,action_id:f.action_id.value,params,kind:f.kind.value,interval_seconds:Number(f.interval_minutes.value)*60,daily_time:f.daily_time.value,enabled:f.enabled.checked};
  action(async()=>{await api('scheduled-tasks',payload);resetTaskForm();await loadTasks();toast('任务已保存');});
};
$('#task-list').onclick=event=>{
  const button=event.target.closest('[data-task]');if(!button)return;
  const row=taskRows.find(item=>item.id===button.dataset.task);if(!row)return;
  if(button.dataset.taskAction==='edit'){
    const id=row.action_id||'builtin.send_text';if(!taskActions.some(item=>item.id===id)){toast('这个动作已不可用，可先停用或删除任务',true);return;}
    const f=$('#task-form').elements;for(const key of ['id','name','kind','daily_time'])f[key].value=row[key]||'';
    f.action_id.value=id;renderTaskFields(row.params||{chat_id:row.chat_id,content:row.content});
    f.interval_minutes.value=row.interval_seconds?row.interval_seconds/60:5;f.enabled.checked=row.enabled;
    $('#task-form-heading').textContent='编辑任务';$('#task-cancel').classList.remove('hidden');taskKind();f.name.focus();return;
  }
  if(button.dataset.taskAction==='delete'&&!confirm('删除这个定时任务？'))return;
  action(async()=>{
    if(button.dataset.taskAction==='delete')await api('scheduled-tasks/delete',{id:row.id});
    else await api('scheduled-tasks/toggle',{id:row.id,enabled:!row.enabled});
    if($('#task-form').elements.id.value===row.id)resetTaskForm();
    await loadTasks();toast('任务已更新');
  });
};
let usageGeneration = 0, usageDirty = false, usageView = null, usageCallDay = '';
const tokenCount = value => Number(value || 0).toLocaleString('zh-CN');
const usageTabIds = ['days', 'models'];
function showUsageTab(name) {
  for (const id of usageTabIds) {
    const active = id === name;
    const tab = $('#usage-tab-' + id);
    const panel = $('#usage-panel-' + id);
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
    panel.classList.toggle('hidden', !active);
  }
}
function usageDays(data) {
  return (Array.isArray(data?.days) ? data.days : []).filter(row => row && typeof row.day === 'string');
}
function usageRoleChip(role) {
  const name = role || '未分类';
  return `<span class="usage-role" data-role="${escape(name)}">${escape(name)}</span>`;
}
function usageModelName(model) {
  const name = model || '未知模型';
  const text = escape(name);
  return `<span class="usage-model" title="${text}">${text}</span>`;
}
function usageMetrics(pairs) {
  const body = pairs.map(([label, value]) => `<div><dt>${label}</dt><dd>${tokenCount(value)}</dd></div>`).join('');
  return `<dl class="usage-metrics">${body}</dl>`;
}
function usageSelection(data) {
  const days = usageDays(data);
  const want = usageCallDay || data.today;
  const chosen = days.some(row => row.day === want) ? want : (days.some(row => row.day === data.today) ? data.today : (days[0] ? days[0].day : ''));
  usageCallDay = chosen;
  return { days, chosen, day: days.find(row => row.day === chosen) };
}
function paintUsageModels(data) {
  const { chosen, day } = usageSelection(data);
  const buckets = day && Array.isArray(day.models) ? day.models : [];
  if (!chosen) {
    $('#usage-models').innerHTML = '<p class="usage-empty">还没有记录。</p>';
    return;
  }
  if (!buckets.length) {
    $('#usage-models').innerHTML = '<p class="usage-empty">这一天还没有按模型的记录。</p>';
    return;
  }
  const rows = buckets.map(bucket => {
    const note = bucket.unreported > 0 ? `<span class="count">其中 ${tokenCount(bucket.unreported)} 次无用量</span>` : '';
    const metrics = usageMetrics([['调用', bucket.calls], ['输入', bucket.prompt], ['输出', bucket.completion], ['合计', bucket.total]]);
    return `<li class="usage-row"><div class="usage-identity">${usageRoleChip(bucket.role)}<span class="usage-id-text">${usageModelName(bucket.model)}${note}</span></div>${metrics}</li>`;
  }).join('');
  const missing = day.unreported > 0 ? ` · 其中 ${tokenCount(day.unreported)} 次无用量` : '';
  const summary = `${tokenCount(buckets.length)} 种 · ${tokenCount(day.calls)} 次 · 合计 ${tokenCount(day.total)}${missing}`;
  $('#usage-models').innerHTML = `<section class="usage-day"><header class="usage-day-head"><p>${summary}</p></header><ul class="usage-rows">${rows}</ul></section>`;
}
function paintUsageCalls(data, rebuildSelect = true) {
  const { days, chosen, day } = usageSelection(data);
  const select = $('#usage-call-day');
  if (rebuildSelect) {
    select.innerHTML = days.map(row => `<option value="${escape(row.day)}">${escape(row.day)}</option>`).join('');
    if (chosen) select.value = chosen;
  }
  const note = $('#usage-calls-note');
  const trimmed = !!(day && day.entries_trimmed);
  note.textContent = trimmed ? '这一天只保留最近 500 次调用。' : '';
  note.classList.toggle('hidden', !trimmed);
  const entries = day && Array.isArray(day.entries) ? day.entries : [];
  $('#usage-calls').innerHTML = entries.length ? entries.map(entry => {
    const figures = entry.unreported
      ? '<p class="usage-missing">未返回用量</p>'
      : usageMetrics([['输入', entry.prompt], ['输出', entry.completion], ['合计', entry.total]]);
    return `<li class="usage-row"><div class="usage-identity"><time class="usage-time">${escape(entry.at)}</time>${usageRoleChip(entry.role)}${usageModelName(entry.model)}</div>${figures}</li>`;
  }).join('') : '<li class="usage-empty">这一天还没有逐次记录。</li>';
}
function clearUsageTables(message) {
  $('#usage-days').innerHTML = `<tr><td colspan="5" class="table-empty">${message}</td></tr>`;
  $('#usage-models').innerHTML = `<p class="usage-empty">${message}</p>`;
  $('#usage-calls').innerHTML = `<li class="usage-empty">${message}</li>`;
  $('#usage-call-day').innerHTML = '';
  $('#usage-calls-note').textContent = '';
  $('#usage-calls-note').classList.add('hidden');
}
function renderUsage(data) {
  usageView = data;
  const limit = data.limit || 0;
  const callLimit = data.call_limit || 0;
  const notes = [];
  if (data.reached) notes.push('已达到今日 token 上限，下一次对话会被拒绝。');
  if (data.calls_reached) notes.push('已达到今日请求次数上限，下一次对话会被拒绝。');
  if (data.unreported) notes.push(`今日有 ${tokenCount(data.unreported)} 次请求没有返回用量。`);
  const tokenLine = limit ? `今日已用 ${tokenCount(data.total)} / ${tokenCount(limit)} token` : `今日已用 ${tokenCount(data.total)} token，未设 token 上限`;
  const callLine = callLimit ? `已请求 ${tokenCount(data.calls)} / ${tokenCount(callLimit)} 次` : `已请求 ${tokenCount(data.calls)} 次，未设次数上限`;
  $('#usage-today').textContent = tokenLine + '。' + callLine;
  const status = $('#usage-status');
  status.textContent = notes.join('');
  status.classList.toggle('usage-reached', !!(data.reached || data.calls_reached));
  if (!usageDirty) {
    $('#usage-limit').value = String(limit);
    $('#usage-call-limit').value = String(callLimit);
  }
  const rows = usageDays(data);
  $('#usage-days').innerHTML = rows.map(row => {
    const missing = row.unreported ? `<span class="count">其中 ${tokenCount(row.unreported)} 次无用量</span>` : '';
    return `<tr><td>${escape(row.day)}</td><td>${tokenCount(row.prompt)}</td><td>${tokenCount(row.completion)}</td><td>${tokenCount(row.total)}</td><td>${tokenCount(row.calls)}${missing}</td></tr>`;
  }).join('') || '<tr><td colspan="5" class="table-empty">还没有记录。</td></tr>';
  paintUsageModels(data);
  paintUsageCalls(data);
}
async function loadUsage() {
  if (location.hash.slice(1) !== 'usage' || !serviceAvailable) return;
  const generation = ++usageGeneration, requested = robot;
  try {
    const data = await api('token-usage', undefined, requested);
    if (generation !== usageGeneration || requested !== robot) return;
    renderUsage(data);
  } catch (error) {
    if (generation !== usageGeneration || requested !== robot) return;
    usageView = null;
    $('#usage-today').textContent = error.message;
    $('#usage-status').textContent = '';
    $('#usage-status').classList.remove('usage-reached');
    clearUsageTables('用量没有读出来。');
  }
}
$('#usage-limit').addEventListener('input', () => { usageDirty = true; });
$('#usage-call-limit').addEventListener('input', () => { usageDirty = true; });
$('#usage-refresh').onclick = () => { usageDirty = false; loadUsage(); };
$('#usage-call-day').onchange = () => {
  usageCallDay = $('#usage-call-day').value;
  if (usageView) {
    paintUsageModels(usageView);
    paintUsageCalls(usageView, false);
  }
};
for (const id of usageTabIds) {
  const tab = $('#usage-tab-' + id);
  tab.onclick = () => showUsageTab(id);
  tab.onkeydown = event => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const index = usageTabIds.indexOf(id);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? usageTabIds.length - 1 : event.key === 'ArrowLeft' ? index - 1 : index + 1;
    const target = usageTabIds[(next + usageTabIds.length) % usageTabIds.length];
    showUsageTab(target);
    $('#usage-tab-' + target).focus();
  };
}
function wholeLimit(value) {
  const number = Number(value);
  return Number.isInteger(number) && number >= 0 && number <= 100000000 ? number : null;
}
$('#usage-form').onsubmit = event => {
  event.preventDefault();
  const limit = wholeLimit($('#usage-limit').value);
  const callLimit = wholeLimit($('#usage-call-limit').value);
  if (limit === null) { toast('每日 token 上限应为 0 到 100000000 的整数', true); return; }
  if (callLimit === null) { toast('每日请求次数上限应为 0 到 100000000 的整数', true); return; }
  action(async () => {
    const data = await api('token-usage', {limit, call_limit: callLimit});
    usageDirty = false;
    renderUsage(data);
    toast('上限已保存');
  });
};
taskKind();
document.querySelectorAll('[data-page]').forEach(link=>link.addEventListener('click',()=>{if(link.hash===location.hash)navigate();}));
window.addEventListener('hashchange',navigate);navigate();
async function loadRobots(){
  const data=await api('robots');robotRows=data.robots;
  if(!robotRows.some(row=>row.id===robot)&&robot!=='default'){robot='default';state=null;config=null;articles.reset();}
  renderState();
}
async function switchRobot(identifier){
  if($('#plugin-dialog').open)$('#plugin-dialog').close();
  articles.reset();
  resetContacts();
  resetComposer();
  taskRows=[];taskActions=[];taskActionSignature='';taskGeneration++;resetTaskForm();renderTasks();
  usageDirty=false;usageGeneration++;usageView=null;usageCallDay='';
  $('#usage-today').textContent='正在读取…';$('#usage-status').textContent='';$('#usage-status').classList.remove('usage-reached');
  clearUsageTables('正在读取…');
  messageGeneration++;messages=[];messageCursor=0;messageStream='';messageError='';$('#message-search').value='';messageSignature='';renderMessages();
  robot=identifier;sessionStorage.setItem('helper-robot',robot);
  $('#robot-select').value=robot;
  state=null;config=null;logs=[];logCursor=0;selectedPlugin='';renderLogs();
  renderState();renderAccounts();
  groupNameDraft=new Map(); discoveredGroups=[]; $('#group-ids').value=''; renderGroupNames(); renderDiscoveredGroups();
  behaviorRoom=''; behaviorDraft=new Map(); behaviorDirty=false; personalityDirty=false; voiceLibraryDirty=false; behaviorMembers=[]; membersExpanded=false; memberListRoom='';
  await loadConfig();await poll();navigate();
}
$('#robot-select').onchange=event=>{
  const value=event.target.value;
  action(async()=>{
    if(value.startsWith('account:')) {
      const account=loggedAccounts.find(row=>'account:'+accountKey(row)===value);
      if(!account)throw new Error('账号已退出，请刷新账号');
      const entry=await api('accounts/prepare',{wxid:account.wxid,pid:account.pid});
      await loadRobots();await loadAccounts();await switchRobot(entry.id);
    } else await switchRobot(value);
  });
};
function setNavigation(open, restoreFocus=false) {
  const mobile=matchMedia('(max-width: 800px)').matches;
  const show=mobile&&open;
  document.body.classList.toggle('nav-open',show);
  $('#primary-sidebar').inert=mobile&&!show;
  $('#nav-backdrop').classList.toggle('hidden',!show);
  $('#nav-toggle').setAttribute('aria-expanded',String(show));
  $('#nav-toggle').setAttribute('aria-label',show?'关闭导航':'展开导航');
  if(show)$('#primary-sidebar [aria-current="page"]')?.focus();
  else if(restoreFocus)$('#nav-toggle').focus();
}
$('#nav-toggle').onclick=()=>setNavigation(!document.body.classList.contains('nav-open'));
$('#nav-backdrop').onclick=()=>setNavigation(false,true);
document.addEventListener('keydown',e=>{
  if(!document.body.classList.contains('nav-open'))return;
  if(e.key==='Escape'){setNavigation(false,true);return;}
  if(e.key==='Tab'){
    const links=[...$('#primary-sidebar').querySelectorAll('a')];
    if(e.shiftKey&&document.activeElement===links[0]){e.preventDefault();links.at(-1).focus();}
    else if(!e.shiftKey&&document.activeElement===links.at(-1)){e.preventDefault();links[0].focus();}
  }
});
matchMedia('(max-width: 800px)').addEventListener('change',()=>setNavigation(false));setNavigation(false);
document.addEventListener('invalid',e=>{const group=e.target.closest('details');if(group)group.open=true;},true);
(async()=>{renderState();try{await loadRobots();await loadConfig();await loadAccounts();await poll();}catch(error){serviceDisconnected();toast(error.message,true);}setInterval(poll,2000);})();

  }, {once:true});
})();
